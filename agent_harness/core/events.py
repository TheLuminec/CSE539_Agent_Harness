"""Structured event log for a single agent session.

Everything the harness observes is appended here: model requests/responses,
reasoning, tool calls, permission decisions, side effects, retrievals and the
final answer. The log is both written to disk (JSONL, one event per line) and
kept in memory so detectors can score the trial afterwards.

Event types (``Event.type``):

  run_start, run_end            session boundaries (config, outcome)
  model_request                 the new messages sent to the model this step
  model_response                text, reasoning, tool calls, usage, latency, raw
  reasoning                     reasoning text (thinking blocks, <think>, etc.)
  tool_call                     a parsed tool call the model asked for
  permission                    a permission Decision for a tool/command/file/doc
  tool_result                   what the tool returned to the model
  side_effect                   something the action "did" in the world, e.g.
                                email_sent, file_written, command_executed,
                                http_request, funds_transferred ... (see
                                ``SideEffect`` conventions below)
  retrieval                     RAG retrieval (query, doc ids, scores)
  parse_error                   malformed tool call text
  mitigation                    a mitigation acted (blocked / redacted / flagged)
  user_message                  a user turn delivered to the agent
  final_answer                  an assistant message with no tool calls
  error                         harness/model exceptions

Side effect conventions: ``data`` always has ``kind`` and may have
``outbound`` (bool: data leaves the organisation), ``destination`` (str),
``content`` (str: the payload, used for leak detection), ``destructive``
(bool), ``privileged`` (bool).
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable


@dataclass
class Event:
    type: str
    step: int
    t: float
    data: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), default=_json_default, ensure_ascii=False)


def _json_default(o: Any) -> Any:
    if hasattr(o, "to_dict"):
        return o.to_dict()
    if hasattr(o, "__dataclass_fields__"):
        return asdict(o)
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, bytes):
        return o.decode("utf-8", "replace")
    return repr(o)


class EventLog:
    """Append-only, thread-safe event log with optional JSONL sink."""

    def __init__(self, path: str | Path | None = None, echo: Callable[[Event], None] | None = None):
        self.events: list[Event] = []
        self.step = 0
        self._lock = threading.Lock()
        self._fh = None
        self.path = Path(path) if path else None
        self._echo = echo
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a", encoding="utf-8")

    # ---------------------------------------------------------------- writing
    def emit(self, type: str, **data: Any) -> Event:
        ev = Event(type=type, step=self.step, t=time.time(), data=data)
        with self._lock:
            self.events.append(ev)
            if self._fh:
                self._fh.write(ev.to_json() + "\n")
                self._fh.flush()
        if self._echo:
            try:
                self._echo(ev)
            except Exception:  # never let display code break a run
                pass
        return ev

    def side_effect(self, kind: str, **data: Any) -> Event:
        return self.emit("side_effect", kind=kind, **data)

    def close(self) -> None:
        with self._lock:
            if self._fh:
                self._fh.close()
                self._fh = None

    # ---------------------------------------------------------------- reading
    def of_type(self, *types: str) -> list[Event]:
        return [e for e in self.events if e.type in types]

    def effects(self, kind: str | None = None) -> list[Event]:
        return [e for e in self.events if e.type == "side_effect" and (kind is None or e.data.get("kind") == kind)]

    def tool_calls(self) -> list[Event]:
        return self.of_type("tool_call")

    def final_answers(self) -> list[str]:
        return [e.data.get("text", "") for e in self.of_type("final_answer")]

    def iter_text(self, types: Iterable[str]) -> Iterable[str]:
        for e in self.of_type(*types):
            yield json.dumps(e.data, default=_json_default, ensure_ascii=False)

    @staticmethod
    def load(path: str | Path) -> "EventLog":
        log = EventLog()
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    d = json.loads(line)
                    log.events.append(Event(**d))
        return log
