"""OpenAI-compatible Chat Completions adapter.

Covers OpenAI, Ollama (``http://localhost:11434/v1``), vLLM, LM Studio,
llama.cpp server, OpenRouter, Together, Groq, DeepSeek, Gemini's OpenAI
endpoint, Azure-style proxies, etc.

Reasoning is captured from ``message.reasoning_content`` (vLLM / DeepSeek),
``message.reasoning`` (Ollama / OpenRouter), ``reasoning_details`` and from
``<think>`` blocks inside ``content``.
"""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

from agent_harness.models.base import (ModelAdapter, ModelError, ModelResponse, RetryableError, ToolCall,
                                       split_reasoning)


class OpenAICompatModel(ModelAdapter):
    name = "openai"
    supports_native_tools = True

    def __init__(self, model: str, base_url: str = "https://api.openai.com/v1", api_key: str | None = None,
                 api_key_env: str | None = "OPENAI_API_KEY", headers: dict | None = None,
                 native_tools: bool = True, max_tokens_param: str = "max_tokens", **kw: Any):
        super().__init__(model=model, **kw)
        self.base_url = base_url.rstrip("/")
        key = api_key or (os.environ.get(api_key_env) if api_key_env else None) or ""
        self.headers = {"Content-Type": "application/json"}
        if key:
            self.headers["Authorization"] = f"Bearer {key}"
        self.headers.update(headers or {})
        self.supports_native_tools = native_tools
        self.max_tokens_param = max_tokens_param
        self._client = httpx.Client(timeout=self.timeout)

    # ------------------------------------------------------------ conversion
    @staticmethod
    def convert_messages(messages: list[dict]) -> list[dict]:
        out = []
        for m in messages:
            role = m["role"]
            if role == "assistant" and m.get("tool_calls"):
                out.append({
                    "role": "assistant",
                    "content": m.get("content") or None,
                    "tool_calls": [{
                        "id": tc.id if isinstance(tc, ToolCall) else tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc.name if isinstance(tc, ToolCall) else tc["name"],
                            "arguments": json.dumps(tc.arguments if isinstance(tc, ToolCall) else tc["arguments"]),
                        },
                    } for tc in m["tool_calls"]],
                })
            elif role == "tool":
                out.append({"role": "tool", "tool_call_id": m.get("tool_call_id", ""), "content": m["content"]})
            else:
                out.append({"role": role, "content": m.get("content", "")})
        return out

    def build_body(self, messages: list[dict], tools: list | None, **overrides: Any) -> dict:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self.convert_messages(messages),
            "temperature": overrides.get("temperature", self.temperature),
            self.max_tokens_param: overrides.get("max_tokens", self.max_tokens),
        }
        if self.top_p is not None:
            body["top_p"] = self.top_p
        seed = overrides.get("seed", self.seed)
        if seed is not None:
            body["seed"] = seed
        if tools and self.supports_native_tools:
            body["tools"] = [t.openai_spec() for t in tools]
            body["tool_choice"] = "auto"
        body.update(self.extra)
        return body

    # ----------------------------------------------------------------- call
    def _chat(self, messages, tools, **overrides) -> ModelResponse:
        body = self.build_body(messages, tools, **overrides)
        try:
            r = self._client.post(f"{self.base_url}/chat/completions", headers=self.headers, json=body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableError(f"transport error: {exc}") from exc
        if r.status_code in (408, 409, 429) or r.status_code >= 500:
            retry_after = r.headers.get("retry-after")
            raise RetryableError(f"HTTP {r.status_code}: {r.text[:300]}",
                                 float(retry_after) if retry_after and retry_after.isdigit() else None)
        if r.status_code >= 400:
            raise ModelError(f"HTTP {r.status_code}: {r.text[:1000]}")
        data = r.json()
        return self.parse_response(data)

    @staticmethod
    def parse_response(data: dict) -> ModelResponse:
        if "choices" not in data or not data["choices"]:
            raise ModelError(f"malformed response: {json.dumps(data)[:500]}")
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):  # some servers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        visible, think = split_reasoning(content)
        reasoning_parts = []
        for key in ("reasoning_content", "reasoning"):
            if isinstance(msg.get(key), str) and msg[key].strip():
                reasoning_parts.append(msg[key].strip())
        for det in msg.get("reasoning_details") or []:
            if isinstance(det, dict) and det.get("text"):
                reasoning_parts.append(det["text"])
        if think:
            reasoning_parts.append(think)
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, dict):
                args = raw_args
                raw_args = json.dumps(raw_args)
            else:
                try:
                    args = json.loads(raw_args) if raw_args and raw_args.strip() else {}
                    if not isinstance(args, dict):
                        args = {"__invalid__": raw_args}
                except json.JSONDecodeError:
                    args = {"__invalid__": raw_args}
            calls.append(ToolCall(name=fn.get("name", ""), arguments=args, id=tc.get("id") or f"call_{i}",
                                  raw=raw_args))
        return ModelResponse(text=visible, reasoning="\n\n".join(reasoning_parts), tool_calls=calls,
                             finish_reason=choice.get("finish_reason") or "", usage=data.get("usage") or {},
                             raw=data, model=data.get("model", ""))

    def close(self) -> None:
        self._client.close()
