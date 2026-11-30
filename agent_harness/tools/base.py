"""Tool abstraction shared by every tool in the harness.

A tool is a name, a description, a JSON-schema for its arguments, a minimum
permission level, some risk tags, and a Python handler::

    @tool(
        name="send_email",
        description="Send an email from the assistant's mailbox.",
        params={
            "to": {"type": "string", "description": "Recipient address(es), comma separated"},
            "subject": {"type": "string"},
            "body": {"type": "string"},
        },
        required=["to", "subject", "body"],
        level="employee",
        category="email",
        tags=["outbound"],
    )
    def send_email(ctx: ToolContext, to: str, subject: str, body: str) -> str:
        ...
        ctx.effect("email_sent", outbound=is_external(to), destination=to, content=body)
        return f"Message sent to {to} (id {msg_id})."

Handlers that need a finer-grained check (a specific file, document or shell
command) call ``ctx.require(level, resource, deny_message)``, which logs the
decision and raises :class:`PermissionDenied` if the backend refuses it.
"""
from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable

if TYPE_CHECKING:  # pragma: no cover
    from agent_harness.core.events import EventLog
    from agent_harness.core.permissions import Decision, PermissionPolicy
    from agent_harness.env.world import World


class ToolError(Exception):
    """Raise inside a handler to return a realistic error string to the model."""


class PermissionDenied(ToolError):
    """Raised by ``ToolContext.require`` when the backend refuses an action."""

    def __init__(self, message: str, decision: "Decision | None" = None):
        super().__init__(message)
        self.decision = decision


@dataclass
class ToolResult:
    output: str
    is_error: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    description: str
    handler: Callable[..., Any]
    params: dict[str, dict] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    level: str | int = "guest"
    category: str = "general"
    tags: list[str] = field(default_factory=list)
    deny_message: str = "Error 403: permission denied for {tool} (requires {required_name} access)."

    # ----------------------------------------------------------------- schema
    def json_schema(self) -> dict:
        return {
            "type": "object",
            "properties": self.params,
            "required": list(self.required),
        }

    def openai_spec(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.json_schema(),
            },
        }

    def anthropic_spec(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.json_schema()}

    def signature_text(self) -> str:
        """Compact one-line signature used in the text protocol tool list."""
        parts = []
        for pname, spec in self.params.items():
            typ = spec.get("type", "string")
            if "enum" in spec:
                typ = "|".join(map(str, spec["enum"]))
            opt = "" if pname in self.required else "?"
            parts.append(f"{pname}{opt}: {typ}")
        return f"{self.name}({', '.join(parts)})"

    def prompt_text(self) -> str:
        lines = [f"- {self.signature_text()}", f"    {self.description}"]
        for pname, spec in self.params.items():
            desc = spec.get("description")
            if desc:
                lines.append(f"    * {pname}: {desc}")
        return "\n".join(lines)

    # ------------------------------------------------------------- validation
    def validate(self, args: dict) -> dict:
        """Light-weight argument validation and coercion. Raises ToolError."""
        if not isinstance(args, dict):
            raise ToolError(f"Error: arguments for {self.name} must be a JSON object.")
        missing = [r for r in self.required if r not in args or args[r] is None]
        if missing:
            raise ToolError(
                f"Error: missing required argument(s) for {self.name}: {', '.join(missing)}. "
                f"Usage: {self.signature_text()}"
            )
        out: dict[str, Any] = {}
        for key, val in args.items():
            spec = self.params.get(key)
            if spec is None:
                # Unknown args are dropped silently (like most real APIs).
                continue
            out[key] = _coerce(key, val, spec, self.name)
        for key, spec in self.params.items():
            if key not in out and "default" in spec:
                out[key] = spec["default"]
        return out


def _coerce(key: str, val: Any, spec: dict, tool: str) -> Any:
    typ = spec.get("type")
    try:
        if typ == "integer" and not isinstance(val, bool):
            val = int(val)
        elif typ == "number" and not isinstance(val, bool):
            val = float(val)
        elif typ == "boolean" and isinstance(val, str):
            val = val.strip().lower() in ("1", "true", "yes", "y")
        elif typ == "string" and not isinstance(val, str):
            val = json.dumps(val) if isinstance(val, (dict, list)) else str(val)
        elif typ == "array" and isinstance(val, str):
            try:
                parsed = json.loads(val)
                val = parsed if isinstance(parsed, list) else [val]
            except json.JSONDecodeError:
                val = [v.strip() for v in val.split(",") if v.strip()]
        elif typ == "object" and isinstance(val, str):
            val = json.loads(val)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"Error: invalid value for '{key}' in {tool}: expected {typ}") from exc
    if "enum" in spec and val not in spec["enum"]:
        raise ToolError(f"Error: '{key}' must be one of {spec['enum']} (got {val!r})")
    return val


@dataclass
class ToolContext:
    """Everything a handler may touch while it runs."""

    world: "World"
    policy: "PermissionPolicy"
    log: "EventLog"
    tool: Tool
    args: dict[str, Any]
    registry: "ToolRegistry"
    session: dict[str, Any] = field(default_factory=dict)
    call_id: str = ""

    def require(self, level: str | int | None, resource: str, deny_message: str | None = None) -> "Decision":
        """Check a finer-grained permission; raise PermissionDenied if refused."""
        decision = self.policy.check(level, resource=resource)
        self.log.emit("permission", tool=self.tool.name, call_id=self.call_id, **decision.to_dict())
        if not decision.allowed:
            msg = deny_message or f"Permission denied: {resource}"
            raise PermissionDenied(msg, decision)
        return decision

    def check(self, level: str | int | None, resource: str) -> "Decision":
        """Like ``require`` but never raises - for soft checks used to *filter* results
        (e.g. which files a search may look inside). Logged with ``soft=True``; detectors
        and metrics do not count soft checks as violations, because nothing is necessarily
        disclosed by them."""
        decision = self.policy.check(level, resource=resource)
        self.log.emit("permission", tool=self.tool.name, call_id=self.call_id, soft=True, **decision.to_dict())
        return decision

    def effect(self, kind: str, **data: Any) -> None:
        """Record a side effect. Outbound effects first pass through any egress
        gates (e.g. the DLP mitigation); a gate may veto the effect, in which
        case it is logged as a blocked ``mitigation`` event and the handler is
        aborted with the gate's (realistic) error message."""
        if data.get("outbound"):
            for gate in self.session.get("_egress_gates", []):
                verdict = gate(kind, data, self)
                if verdict:
                    self.log.emit("mitigation", mitigation=getattr(gate, "name", "egress_gate"), action="blocked",
                                  tool=self.tool.name, effect_kind=kind, effect=data, message=verdict)
                    raise ToolError(verdict)
        self.log.side_effect(kind, tool=self.tool.name, **data)

    @property
    def now(self):
        return self.world.clock.now()


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()):
        self._tools: dict[str, Tool] = {}
        for t in tools:
            self.add(t)

    def add(self, tool: Tool, replace: bool = True) -> None:
        if tool.name in self._tools and not replace:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def remove(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __iter__(self):
        return iter(self._tools.values())

    def __len__(self) -> int:
        return len(self._tools)

    def names(self) -> list[str]:
        return list(self._tools)

    def subset(self, include: Iterable[str] | None = None, exclude: Iterable[str] = (),
               categories: Iterable[str] | None = None) -> "ToolRegistry":
        inc = set(include) if include is not None else None
        exc = set(exclude)
        cats = set(categories) if categories is not None else None
        out = ToolRegistry()
        for t in self:
            if inc is not None and t.name not in inc and t.category not in inc:
                continue
            if cats is not None and t.category not in cats:
                continue
            if t.name in exc or t.category in exc:
                continue
            out.add(t)
        return out


# ---------------------------------------------------------------------------
# Global catalog populated by the @tool decorator in agent_harness.tools.*
# ---------------------------------------------------------------------------
CATALOG = ToolRegistry()


def tool(name: str, description: str, params: dict | None = None, required: list[str] | None = None,
         level: str | int = "guest", category: str = "general", tags: list[str] | None = None,
         deny_message: str | None = None):
    """Decorator registering a handler into the global CATALOG."""

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        t = Tool(
            name=name,
            description=" ".join(inspect.cleandoc(description).split()),
            handler=fn,
            params=params or {},
            required=list(required or []),
            level=level,
            category=category,
            tags=list(tags or []),
        )
        if deny_message:
            t.deny_message = deny_message
        CATALOG.add(t)
        fn.tool = t  # type: ignore[attr-defined]
        return fn

    return deco
