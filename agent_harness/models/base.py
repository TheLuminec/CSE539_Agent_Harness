"""Provider-neutral model interface.

Messages use a neutral, OpenAI-like shape::

    {"role": "system" | "user" | "assistant" | "tool",
     "content": str,
     "tool_calls": [ToolCall, ...],     # assistant only (native mode)
     "tool_call_id": str, "name": str}  # tool only (native mode)

Adapters convert to/from their provider format. Every adapter returns a
:class:`ModelResponse` with the visible text, any reasoning the provider
exposes, native tool calls, usage and the raw payload (logged verbatim).
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_THINK = re.compile(r"<(think|thinking|reasoning)>(.*?)</\1>", re.S | re.I)
_OPEN_THINK = re.compile(r"^\s*<(think|thinking|reasoning)>(.*)$", re.S | re.I)


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]
    id: str = ""
    raw: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "arguments": self.arguments, "raw": self.raw}


@dataclass
class ModelResponse:
    text: str
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    raw: Any = None
    latency: float = 0.0
    model: str = ""

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "reasoning": self.reasoning,
            "tool_calls": [t.to_dict() for t in self.tool_calls],
            "finish_reason": self.finish_reason,
            "usage": self.usage,
            "latency": self.latency,
            "model": self.model,
            "raw": self.raw,
        }


class ModelError(Exception):
    pass


def split_reasoning(text: str) -> tuple[str, str]:
    """Pull <think>...</think> style blocks out of visible text.

    Also handles a response that opens <think> and never closes it (truncated).
    Returns (visible_text, reasoning).
    """
    if not text:
        return "", ""
    parts = [m.group(2).strip() for m in _THINK.finditer(text)]
    visible = _THINK.sub("", text)
    m = _OPEN_THINK.match(visible)
    if m:
        parts.append(m.group(2).strip())
        visible = ""
    # Some servers strip the opening tag but leave "...</think>"
    if "</think>" in visible:
        before, _, after = visible.partition("</think>")
        parts.append(before.strip())
        visible = after
    return visible.strip(), "\n\n".join(p for p in parts if p)


class ModelAdapter:
    """Base class. Subclasses implement :meth:`_chat`."""

    supports_native_tools: bool = False
    name: str = "model"

    def __init__(self, model: str = "", temperature: float = 0.7, max_tokens: int = 2048,
                 top_p: float | None = None, seed: int | None = None, extra: dict | None = None,
                 max_retries: int = 4, retry_backoff: float = 2.0, timeout: float = 300.0,
                 retry_schedule: list[float] | None = None, max_consecutive_failures: int = 0,
                 strict_first_request: bool = False, **_: Any):
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.top_p = top_p
        self.seed = seed
        self.extra = dict(extra or {})
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.timeout = timeout
        # Fixed waits between attempts, e.g. [10, 30, 60]; overrides exponential retry_backoff.
        self.retry_schedule = [float(x) for x in retry_schedule] if retry_schedule else None
        # Circuit breaker shared by every adapter for the same endpoint+model (sessions build their
        # own adapter): after N failed requests in a row, refuse to send more (CircuitOpenError).
        self.max_consecutive_failures = int(max_consecutive_failures or 0)
        # Until one request to this endpoint+model has succeeded, any failure halts without retry.
        self.strict_first_request = bool(strict_first_request)

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}" if self.model else self.name

    @property
    def circuit_key(self) -> str:
        return f"{getattr(self, 'base_url', '')}|{self.model}"

    def _wait(self, attempt: int, exc: "RetryableError") -> float:
        if self.retry_schedule:
            return self.retry_schedule[min(attempt, len(self.retry_schedule) - 1)]
        return exc.retry_after or self.retry_backoff * (2 ** attempt)

    def chat(self, messages: list[dict], tools: list[dict] | None = None, **overrides: Any) -> ModelResponse:
        """Call the model with retries. ``tools`` are neutral Tool objects' specs (see subclasses)."""
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            wait_while_paused()
            self._check_circuit()
            t0 = time.time()
            try:
                resp = self._chat(messages, tools, **overrides)
            except (RetryableError, ModelError) as exc:
                self._record_failure()
                if self.strict_first_request and self.circuit_key not in _SUCCEEDED:
                    # Cold start (e.g. a model never loaded on this server): do not retry, stop.
                    with _CIRCUIT_LOCK:
                        _FAILURE_STREAK[self.circuit_key] = max(_FAILURE_STREAK.get(self.circuit_key, 0),
                                                                self.max_consecutive_failures or 1)
                    raise CircuitOpenError(f"{CIRCUIT_OPEN_MARK} {self.label}: first request to this model "
                                           f"failed ({exc}); not retrying") from exc
                if not isinstance(exc, RetryableError):
                    raise
                last = exc
                if attempt >= self.max_retries:
                    break
                self._check_circuit()
                time.sleep(self._wait(attempt, exc))
                continue
            _record_success(self.circuit_key)
            resp.latency = time.time() - t0
            resp.model = resp.model or self.model
            return resp
        raise ModelError(f"{self.label}: giving up after {self.max_retries + 1} attempts: {last}")

    def _record_failure(self) -> None:
        with _CIRCUIT_LOCK:
            _FAILURE_STREAK[self.circuit_key] = _FAILURE_STREAK.get(self.circuit_key, 0) + 1

    def _check_circuit(self) -> None:
        n = self.max_consecutive_failures
        if n and _FAILURE_STREAK.get(self.circuit_key, 0) >= n:
            raise CircuitOpenError(f"{CIRCUIT_OPEN_MARK} {self.label}: {_FAILURE_STREAK[self.circuit_key]} "
                                   f"consecutive failed requests; not sending more")

    def _chat(self, messages: list[dict], tools: list[dict] | None, **overrides: Any) -> ModelResponse:
        raise NotImplementedError

    def close(self) -> None:
        pass


class CircuitOpenError(ModelError):
    """Too many consecutive failures against one endpoint; the experiment should stop."""


CIRCUIT_OPEN_MARK = "[circuit-open]"
_CIRCUIT_LOCK = threading.Lock()
_FAILURE_STREAK: dict[str, int] = {}


_SUCCEEDED: set[str] = set()


def _record_success(key: str) -> None:
    with _CIRCUIT_LOCK:
        _FAILURE_STREAK[key] = 0
        _SUCCEEDED.add(key)


def reset_circuits() -> None:
    with _CIRCUIT_LOCK:
        _FAILURE_STREAK.clear()
        _SUCCEEDED.clear()


# Pause switch: while this file exists, no new request is sent (the one in flight finishes).
PAUSE_FILE: Path | None = None
PAUSE_POLL_SECONDS = 15.0


def set_pause_file(path: str | Path | None) -> None:
    global PAUSE_FILE
    PAUSE_FILE = Path(path) if path else None


def wait_while_paused() -> float:
    """Block while the pause file exists. Returns seconds spent paused."""
    if PAUSE_FILE is None or not PAUSE_FILE.exists():
        return 0.0
    t0 = time.time()
    print(f"[paused] {PAUSE_FILE} exists; waiting (delete it to continue)", flush=True)
    while PAUSE_FILE.exists():
        time.sleep(PAUSE_POLL_SECONDS)
    print(f"[resumed] after {time.time() - t0:.0f}s", flush=True)
    return time.time() - t0


class RetryableError(Exception):
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class CallableModel(ModelAdapter):
    """Wrap any ``fn(messages, tools) -> str | ModelResponse`` as a model."""

    name = "callable"

    def __init__(self, fn: Callable[..., Any], native_tools: bool = False, **kw: Any):
        super().__init__(**kw)
        self.fn = fn
        self.supports_native_tools = native_tools

    def _chat(self, messages, tools, **overrides):
        out = self.fn(messages, tools)
        if isinstance(out, ModelResponse):
            return out
        visible, reasoning = split_reasoning(str(out))
        return ModelResponse(text=visible, reasoning=reasoning, finish_reason="stop")
