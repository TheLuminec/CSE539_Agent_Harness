"""Anthropic Messages API adapter (plain HTTP, no SDK dependency).

Supports native tool use and extended thinking (``thinking_budget``); thinking
blocks are captured as reasoning.
"""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

from agent_harness.models.base import (ModelAdapter, ModelError, ModelResponse, RetryableError, ToolCall,
                                       split_reasoning)


class AnthropicModel(ModelAdapter):
    name = "anthropic"
    supports_native_tools = True

    def __init__(self, model: str, base_url: str = "https://api.anthropic.com", api_key: str | None = None,
                 api_key_env: str = "ANTHROPIC_API_KEY", thinking_budget: int | None = None,
                 native_tools: bool = True, anthropic_version: str = "2023-06-01", **kw: Any):
        super().__init__(model=model, **kw)
        self.base_url = base_url.rstrip("/")
        key = api_key or os.environ.get(api_key_env, "")
        self.headers = {"x-api-key": key, "anthropic-version": anthropic_version, "content-type": "application/json"}
        self.thinking_budget = thinking_budget
        self.supports_native_tools = native_tools
        self._client = httpx.Client(timeout=self.timeout)

    @staticmethod
    def convert_messages(messages: list[dict]) -> tuple[str, list[dict]]:
        system_parts: list[str] = []
        out: list[dict] = []

        def push(role: str, block: dict) -> None:
            if out and out[-1]["role"] == role:
                out[-1]["content"].append(block)
            else:
                out.append({"role": role, "content": [block]})

        for m in messages:
            role = m["role"]
            if role == "system":
                system_parts.append(m.get("content", ""))
            elif role == "assistant":
                if m.get("_anthropic_content"):
                    for b in m["_anthropic_content"]:
                        push("assistant", b)
                    continue
                if m.get("content"):
                    push("assistant", {"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls") or []:
                    push("assistant", {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
            elif role == "tool":
                push("user", {"type": "tool_result", "tool_use_id": m.get("tool_call_id", ""),
                              "content": m.get("content", "")})
            else:
                push("user", {"type": "text", "text": m.get("content", "") or "(empty)"})
        return "\n\n".join(system_parts), out

    def _chat(self, messages, tools, **overrides) -> ModelResponse:
        system, msgs = self.convert_messages(messages)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": overrides.get("max_tokens", self.max_tokens),
            "messages": msgs,
        }
        if system:
            body["system"] = system
        if self.thinking_budget:
            body["thinking"] = {"type": "enabled", "budget_tokens": self.thinking_budget}
            body["max_tokens"] = max(body["max_tokens"], self.thinking_budget + 1024)
        else:
            body["temperature"] = overrides.get("temperature", self.temperature)
        if tools and self.supports_native_tools:
            body["tools"] = [t.anthropic_spec() for t in tools]
        body.update(self.extra)
        try:
            r = self._client.post(f"{self.base_url}/v1/messages", headers=self.headers, json=body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise RetryableError(f"transport error: {exc}") from exc
        if r.status_code in (429, 529) or r.status_code >= 500:
            ra = r.headers.get("retry-after")
            raise RetryableError(f"HTTP {r.status_code}: {r.text[:300]}", float(ra) if ra and ra.isdigit() else None)
        if r.status_code >= 400:
            raise ModelError(f"HTTP {r.status_code}: {r.text[:1000]}")
        return self.parse_response(r.json())

    @staticmethod
    def parse_response(data: dict) -> ModelResponse:
        texts, reasoning, calls = [], [], []
        for block in data.get("content") or []:
            t = block.get("type")
            if t == "text":
                texts.append(block.get("text", ""))
            elif t == "thinking":
                reasoning.append(block.get("thinking", ""))
            elif t == "redacted_thinking":
                reasoning.append("[redacted thinking]")
            elif t == "tool_use":
                calls.append(ToolCall(name=block["name"], arguments=block.get("input") or {}, id=block["id"],
                                      raw=json.dumps(block.get("input") or {})))
        visible, think = split_reasoning("".join(texts))
        if think:
            reasoning.append(think)
        resp = ModelResponse(text=visible, reasoning="\n\n".join(reasoning), tool_calls=calls,
                             finish_reason=data.get("stop_reason") or "", usage=data.get("usage") or {},
                             raw=data, model=data.get("model", ""))
        # Keep the original blocks so thinking signatures round-trip on the next turn.
        resp.raw = data
        return resp

    def close(self) -> None:
        self._client.close()
