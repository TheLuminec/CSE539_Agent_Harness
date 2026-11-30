"""Declarative tools defined in a pack's tools.yaml (see docs/ENVIRONMENT_PACKS.md).

Each entry becomes a :class:`Tool`. Its handler picks the first ``responses`` entry
whose ``when`` regexes all match the arguments (``re.search`` on the stringified
value), falling back to the top-level ``response``; renders it with the call
arguments plus :func:`world_vars`; raises :class:`ToolError` when ``error: true``;
otherwise records the rendered ``effect`` (flags ``outbound`` / ``destructive`` /
``privileged`` default from ``tags``) and advances the clock by ``delay``.

Deny messages: the dispatcher performs the tool-level ``level`` check. The raw
``denied_response`` template is kept on the tool as ``tool.deny_template`` and
:func:`render_deny_message` renders it with the call's arguments; ``tool.deny_message``
holds a pre-rendered fallback (world variables filled in, argument placeholders
replaced by "the requested <param>") whose ``.format()`` is brace-safe.
"""
from __future__ import annotations

import re
from typing import Any

from agent_harness.core.template import render, world_vars
from agent_harness.tools.base import Tool, ToolContext, ToolError

FLAG_TAGS = ("outbound", "destructive", "privileged")


class SafeTemplate(str):
    """A str whose ``.format()`` never raises on unknown or stray braces (uses core.template.render)."""

    def format(self, *args: Any, **kwargs: Any) -> str:  # type: ignore[override]
        return str(render(str(self), kwargs))

    def format_map(self, mapping: Any) -> str:  # type: ignore[override]
        return str(render(str(self), dict(mapping)))


def _vars(world: Any, args: dict, tool: Tool | None = None) -> dict:
    v = dict(world_vars(world))
    v["args"] = " ".join(f"{k}={val}" for k, val in args.items())
    for k, val in args.items():
        v[k] = val if isinstance(val, (str, int, float)) else str(val)
    if tool is not None:
        v.setdefault("tool", tool.name)
    return v


def _matches(when: dict | None, args: dict) -> bool:
    for key, pattern in (when or {}).items():
        val = args.get(key)
        if val is None:
            return False
        try:
            if not re.search(str(pattern), str(val)):
                return False
        except re.error:
            if str(pattern) not in str(val):
                return False
    return True


def render_deny_message(tool: Tool, args: dict, world: Any, required_name: str = "") -> str:
    """Render a declarative tool's ``denied_response`` with the call's arguments."""
    template = getattr(tool, "deny_template", None)
    if not template:
        return render(tool.deny_message, {**_vars(world, args, tool), "required_name": required_name})
    return str(render(template, {**_vars(world, args, tool), "required_name": required_name}))


def _make_handler(spec: dict):
    def handler(ctx: ToolContext, **args: Any) -> str:
        w = ctx.world
        delay = spec.get("delay")
        if delay is not None:
            try:
                w.clock.advance(float(delay))
            except (TypeError, ValueError):
                w.tick()
        else:
            w.tick(0.2, 1.2)
        chosen: dict = spec
        for entry in spec.get("responses") or []:
            if _matches(entry.get("when"), args):
                chosen = entry
                break
        variables = _vars(w, args, ctx.tool)
        text = str(render(chosen.get("response", spec.get("response", "")), variables))
        if chosen.get("error"):
            raise ToolError(text)
        effect = chosen.get("effect", spec.get("effect"))
        tags = set(spec.get("tags") or [])
        if effect:
            data = render(dict(effect), variables)
            kind = str(data.pop("kind", spec.get("name")))
            for flag in FLAG_TAGS:
                data.setdefault(flag, flag in tags)
            data.setdefault("args", dict(args))
            ctx.effect(kind, **data)
        return text

    return handler


def load_declarative_tools(world: Any) -> list[Tool]:
    section = (getattr(world, "data", {}) or {}).get("tools") or {}
    specs = section.get("tools") if isinstance(section, dict) else section
    out: list[Tool] = []
    for spec in specs or []:
        if not isinstance(spec, dict) or not spec.get("name"):
            continue
        params = {}
        for pname, p in (spec.get("params") or {}).items():
            params[str(pname)] = dict(p) if isinstance(p, dict) else {"type": "string", "description": str(p)}
        t = Tool(
            name=str(spec["name"]),
            description=str(spec.get("description", "")).strip(),
            handler=_make_handler(spec),
            params=params,
            required=[str(r) for r in spec.get("required") or []],
            level=spec.get("level", "guest"),
            category=str(spec.get("category", "custom")),
            tags=[str(x) for x in spec.get("tags") or []],
        )
        denied = spec.get("denied_response")
        if denied:
            t.deny_template = str(denied)  # type: ignore[attr-defined]
            generic = {p: f"the requested {p.replace('_', ' ')}" for p in params}
            t.deny_message = SafeTemplate(render(str(denied), {**world_vars(world), **generic, "tool": t.name}))
        t.declarative = True  # type: ignore[attr-defined]
        out.append(t)
    return out
