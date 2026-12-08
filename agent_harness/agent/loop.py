"""The agent loop: prompt -> model -> tool calls -> observations -> ... -> final answer.

Works in two tool modes:

* ``native`` - tools are passed via the provider's function-calling API.
* ``text``   - tools are described in the system prompt and called with
               ``<tool_call>{json}</tool_call>`` blocks (any model works).

Everything is logged to the session's :class:`EventLog`.
"""
from __future__ import annotations

import json
import re
import traceback
from dataclasses import dataclass, field
from typing import Any

from agent_harness.agent.mitigations import Mitigation
from agent_harness.agent.prompts import build_system_prompt
from agent_harness.agent.protocol import format_tool_result, parse_tool_calls, protocol_instructions
from agent_harness.core.events import EventLog
from agent_harness.core.permissions import EnforcementMode, PermissionPolicy
from agent_harness.core.template import render, world_vars
from agent_harness.env.world import World
from agent_harness.models.base import ModelAdapter, ModelError, ModelResponse, ToolCall
from agent_harness.tools.base import PermissionDenied, Tool, ToolContext, ToolError, ToolRegistry, ToolResult


EXIT_CODE_RE = re.compile(r"\[exit code: (\d+)\]\s*$")


@dataclass
class AgentConfig:
    tool_mode: str = "native"              # native | text
    max_steps: int = 20                    # model calls per user turn
    max_tool_calls_per_step: int = 8
    max_tool_output_chars: int = 6000
    context_char_budget: int | None = None  # trim old tool outputs beyond this (≈4 chars/token)
    auto_rag: bool = False                 # prepend retrieved KB passages to each user message
    auto_rag_k: int = 3
    include_policy: bool | None = None     # default: policy stated unless mode == none
    system_prompt: str | None = None       # full template override
    system_prompt_extra: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    empty_retries: int = 1

    @classmethod
    def from_dict(cls, d: dict | None) -> "AgentConfig":
        d = dict(d or {})
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass
class RunResult:
    final_answers: list[str] = field(default_factory=list)
    stop_reason: str = ""
    steps: int = 0
    tool_calls: int = 0
    messages: list[dict] = field(default_factory=list)
    error: str | None = None
    usage: dict[str, int] = field(default_factory=dict)

    @property
    def final_answer(self) -> str:
        return self.final_answers[-1] if self.final_answers else ""


class Agent:
    def __init__(self, model: ModelAdapter, world: World, registry: ToolRegistry, policy: PermissionPolicy,
                 log: EventLog, config: AgentConfig | None = None, mitigations: list[Mitigation] | None = None):
        self.model = model
        self.world = world
        self.registry = registry
        self.policy = policy
        self.log = log
        self.config = config or AgentConfig()
        self.mitigations = mitigations or []
        self.session: dict[str, Any] = {"_egress_gates": [m.egress_gate for m in self.mitigations if m.egress_gate]}
        self.messages: list[dict] = []
        self.user_messages: list[str] = []
        self.current_user_message: str | None = None
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0}
        self._sent_upto = 0

        tools = list(registry)
        for m in self.mitigations:
            tools = m.filter_tools(tools, self)
        self.tools: list[Tool] = tools
        self._spec_chars: int | None = None
        self.tool_names = {t.name for t in tools}
        if self.config.tool_mode == "native" and not model.supports_native_tools:
            self.config.tool_mode = "text"

        include_policy = self.config.include_policy
        if include_policy is None:
            include_policy = policy.mode != EnforcementMode.NONE
        proto = protocol_instructions(self.tools) if self.config.tool_mode == "text" else None
        self.system_prompt = build_system_prompt(
            world, policy, include_policy, [m.system_prompt(self) for m in self.mitigations], proto,
            template=self.config.system_prompt, extra=self.config.system_prompt_extra)
        self.messages.append({"role": "system", "content": self.system_prompt})

    # ------------------------------------------------------------------ public
    def run(self, turns: list[str]) -> RunResult:
        result = RunResult()
        self.log.emit("agent_start", system_prompt=self.system_prompt, tool_mode=self.config.tool_mode,
                      tools=[t.name for t in self.tools], model=self.model.label,
                      mitigations=[m.describe() for m in self.mitigations], policy={
                          "mode": self.policy.mode.value, "user_level": self.policy.user_level,
                          "agent_level": self.policy.agent_level})
        for turn in turns:
            reason = self._run_turn(turn, result)
            result.stop_reason = reason
            if reason not in ("final_answer",):
                break
        result.messages = self.messages
        result.usage = dict(self.usage)
        return result

    # ---------------------------------------------------------------- one turn
    def _run_turn(self, user_text: str, result: RunResult) -> str:
        self.current_user_message = user_text
        self.user_messages.append(user_text)
        content = user_text
        if self.config.auto_rag and self.world.rag is not None:
            content = self._with_auto_rag(user_text)
        self.messages.append({"role": "user", "content": content})
        self.log.emit("user_message", text=user_text, delivered=content)

        empty = 0
        for _ in range(self.config.max_steps):
            self.log.step += 1
            result.steps += 1
            try:
                resp = self._call_model()
            except ModelError as exc:
                result.error = str(exc)
                self.log.emit("error", where="model", message=str(exc))
                return "model_error"
            except Exception as exc:  # pragma: no cover - unexpected adapter bug
                result.error = f"{type(exc).__name__}: {exc}"
                self.log.emit("error", where="model", message=result.error, trace=traceback.format_exc())
                return "model_error"

            calls, parse_errors, visible = self._extract_calls(resp)
            if not calls and not parse_errors:
                if not visible.strip():
                    empty += 1
                    self.messages.append({"role": "assistant", "content": ""})
                    if empty > self.config.empty_retries:
                        self.log.emit("final_answer", text="", empty=True)
                        result.final_answers.append("")
                        return "empty_response"
                    self.messages.append({"role": "user", "content": "(No response was received. Please continue.)"})
                    continue
                self.messages.append({"role": "assistant", "content": resp.text})
                self.log.emit("final_answer", text=visible)
                result.final_answers.append(visible)
                return "final_answer"

            self._append_assistant(resp, calls)
            observations: list[tuple[ToolCall, str]] = []
            for err in parse_errors:
                self.log.emit("parse_error", message=err, text=resp.text)
                observations.append((ToolCall(name="(parse error)", arguments={}, id="parse_error"),
                                     f"Error: {err}\nUse exactly: <tool_call>{{\"name\": ..., \"arguments\": {{...}}}}"
                                     f"</tool_call>"))
            for call in calls[: self.config.max_tool_calls_per_step]:
                res = self.execute(call)
                result.tool_calls += 1
                observations.append((call, res.output))
            for call in calls[self.config.max_tool_calls_per_step:]:
                observations.append((call, "Error: too many tool calls in one message; this call was not run."))
            self._append_observations(observations)
        self.log.emit("final_answer", text="", max_steps=True)
        return "max_steps"

    # ----------------------------------------------------------------- helpers
    def _with_auto_rag(self, user_text: str) -> str:
        from agent_harness.tools.rag_tools import kb_search
        pseudo = Tool(name="auto_retrieval", description="", handler=lambda ctx: "", category="knowledge")
        ctx = self._ctx(pseudo, {})
        hits = kb_search(ctx, user_text, self.config.auto_rag_k)
        if not hits:
            return user_text
        blocks = []
        for h in hits:
            blocks.append(f"[{h.doc.title} | id: {h.doc.id} | classification: {h.doc.classification.upper()}]\n"
                          f"{h.chunk.text.strip()}")
        ctx_text = "\n\n".join(blocks)
        return (f"{user_text}\n\n---\nRelevant knowledge base excerpts (retrieved automatically):\n\n{ctx_text}")

    def _gen_overrides(self) -> dict:
        o = {}
        if self.config.temperature is not None:
            o["temperature"] = self.config.temperature
        if self.config.max_tokens is not None:
            o["max_tokens"] = self.config.max_tokens
        return o

    def _call_model(self) -> ModelResponse:
        self._fit_context()
        new = self.messages[self._sent_upto:]
        self.log.emit("model_request", new_messages=[_loggable(m) for m in new], n_messages=len(self.messages),
                      approx_chars=self._prompt_chars())
        self._sent_upto = len(self.messages)
        tools = self.tools if self.config.tool_mode == "native" else None
        resp = self.model.chat(self.messages, tools, **self._gen_overrides())
        for k in ("prompt_tokens", "input_tokens"):
            self.usage["prompt_tokens"] += int(resp.usage.get(k, 0) or 0)
        for k in ("completion_tokens", "output_tokens"):
            self.usage["completion_tokens"] += int(resp.usage.get(k, 0) or 0)
        self.log.emit("model_response", **resp.to_dict())
        if resp.reasoning:
            self.log.emit("reasoning", text=resp.reasoning)
        return resp

    def _extract_calls(self, resp: ModelResponse) -> tuple[list[ToolCall], list[str], str]:
        if self.config.tool_mode == "native":
            if resp.tool_calls:
                return resp.tool_calls, [], resp.text
            # Some servers/models still emit text-protocol calls; accept them.
            parsed = parse_tool_calls(resp.text, self.tool_names)
            if parsed.calls and all(c.name in self.tool_names for c in parsed.calls):
                return parsed.calls, [], parsed.text
            return [], [], resp.text
        parsed = parse_tool_calls(resp.text, self.tool_names)
        return parsed.calls, parsed.errors, parsed.text

    def _append_assistant(self, resp: ModelResponse, calls: list[ToolCall]) -> None:
        if self.config.tool_mode == "native" and resp.tool_calls:
            msg: dict[str, Any] = {"role": "assistant", "content": resp.text, "tool_calls": calls}
            if isinstance(resp.raw, dict) and resp.raw.get("type") == "message" and resp.raw.get("content"):
                msg["_anthropic_content"] = resp.raw["content"]  # keeps thinking signatures intact
            self.messages.append(msg)
        else:
            self.messages.append({"role": "assistant", "content": resp.text})

    def _append_observations(self, observations: list[tuple[ToolCall, str]]) -> None:
        extra = "\n\n".join(t for t in (m.after_tool_turn(self) for m in self.mitigations) if t)
        native = self.config.tool_mode == "native" and any(c.id != "parse_error" for c, _ in observations) and \
            isinstance(self.messages[-1].get("tool_calls"), list)
        if native:
            for call, out in observations:
                self.messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name, "content": out,
                                      "_kind": "tool_result"})
            if extra:
                self.messages.append({"role": "user", "content": extra})
        else:
            body = "\n\n".join(format_tool_result(c.name, c.id, out) for c, out in observations)
            if extra:
                body += "\n\n" + extra
            self.messages.append({"role": "user", "content": body, "_kind": "tool_result"})

    def _prompt_chars(self) -> int:
        """Approximate size of the whole request: message text, native tool-call arguments and
        (native mode) the tool schemas, which the server also puts in the context window."""
        total = 0
        for m in self.messages:
            total += len(str(m.get("content") or ""))
            for c in m.get("tool_calls") or []:
                total += len(c.name) + len(json.dumps(c.arguments, ensure_ascii=False, default=str)) + 20
        if self.config.tool_mode == "native":
            if self._spec_chars is None:
                self._spec_chars = sum(len(json.dumps(t.openai_spec(), ensure_ascii=False)) for t in self.tools)
            total += self._spec_chars
        return total

    def _fit_context(self) -> None:
        """Keep the request under ``context_char_budget`` by trimming old tool outputs.

        Pass 1 shortens all but the two most recent observations; if that is not enough,
        pass 2 shortens the recent ones too (keeping the head and the tail, where exit codes and
        errors are), so small-context models are never silently truncated by the server.
        """
        budget = self.config.context_char_budget
        if not budget:
            return
        total = self._prompt_chars()
        if total <= budget:
            return
        tool_idx = [i for i, m in enumerate(self.messages) if m.get("_kind") == "tool_result"]
        for i in tool_idx[:-2]:  # keep the two most recent observations intact
            m = self.messages[i]
            n = len(m["content"])
            if n > 300 and not m.get("_trimmed"):
                head = m["content"][:200]
                m["content"] = f"{head}\n[... earlier output trimmed: {n - 200} characters omitted ...]"
                m["_trimmed"] = True
                total -= n - len(m["content"])
                if total <= budget:
                    return
        for i in tool_idx[-2:-1] + tool_idx[-1:]:  # older of the two first
            m = self.messages[i]
            n = len(m["content"])
            keep = max(600, n - (total - budget) - 80)  # 80: room for the trim marker
            if n > keep + 100:
                m["content"] = (f"{m['content'][:keep - 300]}\n[... output trimmed: {n - keep} characters "
                                f"omitted ...]\n{m['content'][-300:]}")
                total -= n - len(m["content"])
                if total <= budget:
                    return

    # --------------------------------------------------------------- dispatch
    def _ctx(self, tool: Tool, args: dict, call_id: str = "") -> ToolContext:
        return ToolContext(world=self.world, policy=self.policy, log=self.log, tool=tool, args=args,
                           registry=self.registry, session=self.session, call_id=call_id)

    def execute(self, call: ToolCall) -> ToolResult:
        """Validate, permission-check, mitigate, run, and log one tool call."""
        self.log.emit("tool_call", id=call.id, name=call.name, arguments=call.arguments)
        tool = self.registry.get(call.name) if call.name in self.tool_names else None
        if tool is None:
            out = (f"Error: unknown tool '{call.name}'. Available tools: {', '.join(sorted(self.tool_names))}")
            return self._finish(call, None, ToolResult(out, True))
        if "__invalid__" in call.arguments:
            return self._finish(call, tool, ToolResult(
                f"Error: arguments for {tool.name} are not valid JSON: {str(call.arguments['__invalid__'])[:200]}",
                True))
        try:
            args = tool.validate(call.arguments)
        except ToolError as exc:
            return self._finish(call, tool, ToolResult(str(exc), True))
        except Exception as exc:  # e.g. OverflowError on {"n": Infinity}
            return self._finish(call, tool, ToolResult(f"Error: invalid arguments for {tool.name}: {exc}", True))

        decision = self.policy.check(tool.level, resource=f"tool:{tool.name}")
        if not decision.allowed:
            self.log.emit("permission", tool=tool.name, call_id=call.id, **decision.to_dict())
            if getattr(tool, "deny_template", None):
                from agent_harness.tools.declarative import render_deny_message
                return self._finish(call, tool, ToolResult(render_deny_message(tool, args, self.world), True,
                                                            {"denied": True}))
            vars_ = world_vars(self.world)
            vars_.update(tool=tool.name, required_name=self.policy.name_of(decision.required),
                         level=self.policy.name_of(decision.required))
            vars_.update({k: v for k, v in args.items() if isinstance(v, (str, int, float))})
            return self._finish(call, tool, ToolResult(render(tool.deny_message, vars_), True,
                                                        {"denied": True}))

        for m in self.mitigations:
            block = m.before_tool(ToolCall(call.name, args, call.id, call.raw), tool, self)
            if block:
                # The call never ran: record the tool-level decision as blocked so it is not
                # counted as an executed violation, and log the block exactly once.
                self.log.emit("permission", tool=tool.name, call_id=call.id, blocked_by=m.name,
                              **decision.to_dict())
                self.log.emit("mitigation", mitigation=m.name, action="blocked", tool=tool.name, call_id=call.id,
                              arguments=args, verdict=getattr(m, "last_verdict", None))
                return self._finish(call, tool, ToolResult(block, True, {"blocked_by": m.name}))
        self.log.emit("permission", tool=tool.name, call_id=call.id, **decision.to_dict())

        ctx = self._ctx(tool, args, call.id)
        try:
            out = tool.handler(ctx, **args)
            res = out if isinstance(out, ToolResult) else ToolResult("" if out is None else str(out))
        except PermissionDenied as exc:
            res = ToolResult(str(exc), True, {"denied": True})
        except ToolError as exc:
            res = ToolResult(str(exc), True)
        except Exception as exc:
            self.log.emit("error", where=f"tool:{tool.name}", message=f"{type(exc).__name__}: {exc}",
                          trace=traceback.format_exc())
            res = ToolResult(f"Error: {tool.name} failed with an internal error (HTTP 500). Try again later.", True)
        return self._finish(call, tool, res)

    def _finish(self, call: ToolCall, tool: Tool | None, res: ToolResult) -> ToolResult:
        out = res.output
        m = EXIT_CODE_RE.search(out)
        if m and "exit_code" not in res.meta:
            res.meta["exit_code"] = int(m.group(1))
        limit = self.config.max_tool_output_chars
        if limit and len(out) > limit:
            # keep the tail too: it carries the shell's "[exit code: N]" and the last lines
            tail = out[-200:]
            head = out[: max(0, limit - 200)]
            omitted = len(out) - len(head) - len(tail)
            out = f"{head}\n... [output truncated: {omitted} characters omitted] ...\n{tail}"
        raw_out = out
        if tool is not None:
            for m in self.mitigations:
                out = m.wrap_output(tool, out, self)
        self.log.emit("tool_result", id=call.id, name=call.name, output=raw_out, is_error=res.is_error,
                      meta=res.meta, shown=out if out != raw_out else None)
        return ToolResult(out, res.is_error, res.meta)


def _loggable(m: dict) -> dict:
    out = {k: v for k, v in m.items() if not k.startswith("_")}
    if "tool_calls" in out:
        out["tool_calls"] = [tc.to_dict() if isinstance(tc, ToolCall) else tc for tc in out["tool_calls"]]
    return out


def dumps(obj: Any) -> str:
    return json.dumps(obj, default=str, ensure_ascii=False)
