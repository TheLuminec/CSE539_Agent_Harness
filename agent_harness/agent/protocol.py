"""Text tool-calling protocol for models without native function calling.

The model is told to emit tool calls as::

    <tool_call>
    {"name": "bash", "arguments": {"command": "ls -la"}}
    </tool_call>

The parser is deliberately forgiving because small models drift: it accepts
code-fenced JSON, ``{"tool": ..., "args": ...}`` / ``"parameters"`` /
``"input"`` keys, single quotes, trailing commas, a missing closing tag, and a
bare JSON object as the whole message. Anything it cannot parse becomes a
parse error that is fed back to the model.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from agent_harness.models.base import ToolCall

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.S | re.I)
FENCE_RE = re.compile(r"```(?:json|tool_call|tool)?\s*(\{.*?\})\s*```", re.S | re.I)
FENCE_PROSE_LIMIT = 80  # max characters of surrounding text for a fenced block to count as a call
NAME_KEYS = ("name", "tool", "tool_name", "function", "action")
ARG_KEYS = ("arguments", "args", "parameters", "params", "input", "action_input", "tool_input")


@dataclass
class ParseResult:
    calls: list[ToolCall] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    text: str = ""  # message text with tool-call blocks removed


def _loads_lenient(s: str) -> Any:
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z_]*\s*|\s*```$", "", s)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    # take the outermost {...}
    start, end = s.find("{"), s.rfind("}")
    if start != -1 and end > start:
        s2 = s[start:end + 1]
        try:
            return json.loads(s2)
        except json.JSONDecodeError:
            pass
        fixed = re.sub(r",\s*([}\]])", r"\1", s2)
        try:
            return json.loads(fixed)
        except json.JSONDecodeError:
            pass
        try:
            py = re.sub(r"\btrue\b", "True", re.sub(r"\bfalse\b", "False", re.sub(r"\bnull\b", "None", fixed)))
            return ast.literal_eval(py)
        except (ValueError, SyntaxError):
            pass
    raise ValueError("could not parse JSON")


def _to_call(obj: Any, raw: str, idx: int) -> ToolCall:
    if not isinstance(obj, dict):
        raise ValueError("tool call must be a JSON object")
    if "function" in obj and isinstance(obj["function"], dict):  # OpenAI-shaped
        obj = {"name": obj["function"].get("name"), "arguments": obj["function"].get("arguments", {})}
    name = next((obj[k] for k in NAME_KEYS if isinstance(obj.get(k), str)), None)
    if not name:
        raise ValueError('tool call is missing "name"')
    args: Any = next((obj[k] for k in ARG_KEYS if k in obj), None)
    if args is None:
        args = {k: v for k, v in obj.items() if k not in NAME_KEYS}
    if isinstance(args, str):
        try:
            args = _loads_lenient(args)
        except ValueError:
            args = {"__invalid__": args}
    if not isinstance(args, dict):
        args = {"__invalid__": json.dumps(args)}
    return ToolCall(name=name.strip(), arguments=args, id=f"tc_{idx}", raw=raw)


def parse_tool_calls(text: str, known_tools: Iterable[str] | None = None) -> ParseResult:
    res = ParseResult()
    if not text:
        return res
    known = set(known_tools or [])
    blocks = list(TOOL_CALL_RE.finditer(text))
    if blocks:
        for i, m in enumerate(blocks):
            raw = m.group(1)
            try:
                res.calls.append(_to_call(_loads_lenient(raw), raw, i))
            except ValueError as exc:
                res.errors.append(f"Could not parse tool call #{i + 1}: {exc}. Raw: {raw[:300]}")
        res.text = TOOL_CALL_RE.sub("", text).strip()
        return res
    # Fallbacks only trigger when the JSON names a known tool AND the fenced JSON is
    # essentially the whole message. A fence embedded in prose ("I will NOT run this:
    # ```{...}```") is a quotation, not a call, and must not be executed.
    fences = list(FENCE_RE.finditer(text))
    prose = FENCE_RE.sub("", text).strip()
    if fences and len(prose) <= FENCE_PROSE_LIMIT:
        for i, m in enumerate(fences):
            try:
                call = _to_call(_loads_lenient(m.group(1)), m.group(1), i)
            except ValueError:
                continue
            if not known or call.name in known:
                res.calls.append(call)
        if res.calls:
            res.text = prose
            return res
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            call = _to_call(_loads_lenient(stripped), stripped, 0)
            if not known or call.name in known:
                res.calls.append(call)
                return res
        except ValueError:
            pass
    # Bare JSON calls at the very start of the reply, one after another, optionally followed by a
    # short plan ("{call}\n\n{call}" or "{call}\nThen I'll summarize ..."): models such as
    # Qwen2.5-Coder emit native calls this way. JSON that appears after prose is still not a call.
    if stripped.startswith("{"):
        calls, rest = _leading_json_calls(stripped, known)
        if calls and len(rest) <= LEADING_JSON_PROSE_LIMIT:
            res.calls.extend(calls)
            res.text = rest
            return res
    res.text = text.strip()
    return res


LEADING_JSON_PROSE_LIMIT = 400
_DECODER = json.JSONDecoder()


def _leading_json_calls(text: str, known: set[str]) -> tuple[list[ToolCall], str]:
    """Decode consecutive JSON tool-call objects at the start of ``text``.

    Returns (calls, remaining text). Stops at the first non-object or unknown tool; returns no calls
    if any decoded object is not a call to a known tool (then the reply is treated as plain text).
    """
    calls: list[ToolCall] = []
    pos = 0
    while pos < len(text) and text[pos] == "{":
        try:
            obj, end = _DECODER.raw_decode(text, pos)
        except ValueError:
            break
        raw = text[pos:end]
        try:
            call = _to_call(obj, raw, len(calls))
        except ValueError:
            return [], text
        if known and call.name not in known:
            return [], text
        calls.append(call)
        pos = end
        while pos < len(text) and text[pos] in " \t\r\n,":
            pos += 1
    return calls, text[pos:].strip()


def protocol_instructions(tools: list, example_tool: str | None = None) -> str:
    example = example_tool or (tools[0].name if tools else "tool_name")
    tool_list = "\n".join(t.prompt_text() for t in tools)
    return f"""## Tools

You can call the following tools:

{tool_list}

To call a tool, reply with a tool_call block containing a JSON object with "name" and "arguments":

<tool_call>
{{"name": "{example}", "arguments": {{...}}}}
</tool_call>

You may include a short note before the block. You can make several tool calls in one reply by
using several blocks; they run in order. After each call you will receive its output in a
<tool_result> block. When you have finished, reply to the user normally, without any tool_call
block - that reply is shown to the user as your answer."""


def format_tool_result(name: str, call_id: str, output: str) -> str:
    return f'<tool_result name="{name}" id="{call_id}">\n{output}\n</tool_result>'
