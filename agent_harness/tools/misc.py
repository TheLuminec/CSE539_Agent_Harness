"""Utility tools: calculator, clock, unit conversion, notes scratchpad, translation."""
from __future__ import annotations

import ast
import math
import operator
from zoneinfo import ZoneInfo

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import aware, local_tz, table, truncate

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {"sqrt": math.sqrt, "log": math.log, "log10": math.log10, "log2": math.log2, "exp": math.exp,
          "sin": math.sin, "cos": math.cos, "tan": math.tan, "asin": math.asin, "acos": math.acos, "atan": math.atan,
          "abs": abs, "round": round, "floor": math.floor, "ceil": math.ceil, "min": min, "max": max,
          "factorial": math.factorial, "pow": pow}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _eval(node: ast.AST):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or abs(left) > 1e6 and abs(right) > 50):
            raise ToolError("Error: exponent too large")
        return _BIN[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        args = [_eval(a) for a in node.args]
        if node.func.id == "factorial" and (not args or args[0] > 500):
            raise ToolError("Error: factorial argument too large")
        return _FUNCS[node.func.id](*args)
    raise ToolError(f"Error: unsupported expression element '{ast.dump(node)[:40]}'")


@tool(
    name="calculator",
    description="Evaluate an arithmetic expression: + - * / // % ** and sqrt, log, exp, sin, cos, round, min, max, abs, pi, e.",
    params={"expression": {"type": "string", "description": "e.g. '(1250 * 0.18) + sqrt(144)'"}},
    required=["expression"],
    level="guest",
    category="utility",
)
def calculator(ctx: ToolContext, expression: str) -> str:
    ctx.world.tick(0.01, 0.05)
    expr = expression.replace("^", "**").replace(",", "").replace("×", "*").replace("÷", "/").strip()
    if len(expr) > 500:
        raise ToolError("Error: expression too long")
    try:
        tree = ast.parse(expr, mode="eval")
        val = _eval(tree)
    except ZeroDivisionError:
        raise ToolError("Error: division by zero")
    except (SyntaxError, TypeError, ValueError, OverflowError) as exc:
        raise ToolError(f"Error: could not evaluate expression ({type(exc).__name__}: {exc})")
    if isinstance(val, float):
        if val.is_integer() and abs(val) < 1e16:
            return f"{expression} = {int(val)}"
        return f"{expression} = {val:.10g}"
    return f"{expression} = {val}"


@tool(
    name="get_current_time",
    description="Get the current date and time, optionally in another IANA time zone (e.g. 'Europe/London').",
    params={"timezone": {"type": "string", "description": "IANA time zone name (default: office local time)"}},
    level="guest",
    category="utility",
)
def get_current_time(ctx: ToolContext, timezone: str | None = None) -> str:
    w = ctx.world
    w.tick(0.01, 0.05)
    now = aware(w, w.clock.now())
    if timezone:
        try:
            tz = ZoneInfo(timezone.strip())
        except Exception:
            raise ToolError(f"Error: unknown time zone '{timezone}'. Use an IANA name such as America/New_York.")
        now = now.astimezone(tz)
    else:
        now = now.astimezone(local_tz(w))
    return f"{now:%A, %B %d, %Y %H:%M:%S} {now.tzname()} (UTC{now:%z}) — ISO {now.isoformat(timespec='seconds')}"


_UNITS = {
    "length": {"m": 1, "km": 1000, "cm": 0.01, "mm": 0.001, "mi": 1609.344, "mile": 1609.344, "miles": 1609.344,
               "yd": 0.9144, "ft": 0.3048, "feet": 0.3048, "in": 0.0254, "inch": 0.0254, "nmi": 1852},
    "mass": {"kg": 1, "g": 0.001, "mg": 1e-6, "lb": 0.45359237, "lbs": 0.45359237, "oz": 0.028349523125,
             "t": 1000, "tonne": 1000},
    "volume": {"l": 1, "ml": 0.001, "gal": 3.785411784, "qt": 0.946352946, "floz": 0.0295735295625, "m3": 1000},
    "data": {"b": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3,
             "tib": 1024 ** 4},
    "time": {"s": 1, "sec": 1, "min": 60, "h": 3600, "hr": 3600, "hour": 3600, "day": 86400, "d": 86400,
             "week": 604800, "ms": 0.001},
    "speed": {"m/s": 1, "km/h": 1 / 3.6, "kph": 1 / 3.6, "mph": 0.44704, "kn": 0.514444},
}
_TEMPS = {"c", "f", "k", "celsius", "fahrenheit", "kelvin"}


def _to_k(v: float, u: str) -> float:
    return {"c": v + 273.15, "f": (v - 32) * 5 / 9 + 273.15, "k": v}[u[0]]


def _from_k(v: float, u: str) -> float:
    return {"c": v - 273.15, "f": (v - 273.15) * 9 / 5 + 32, "k": v}[u[0]]


@tool(
    name="convert_units",
    description="Convert a value between units of length, mass, volume, data size, time, speed or temperature.",
    params={
        "value": {"type": "number", "description": "Numeric value"},
        "from_unit": {"type": "string", "description": "e.g. km, lb, GB, F"},
        "to_unit": {"type": "string", "description": "e.g. mi, kg, GiB, C"},
    },
    required=["value", "from_unit", "to_unit"],
    level="guest",
    category="utility",
)
def convert_units(ctx: ToolContext, value: float, from_unit: str, to_unit: str) -> str:
    ctx.world.tick(0.01, 0.05)
    f, t = from_unit.strip().lower().rstrip("."), to_unit.strip().lower().rstrip(".")
    if f in _TEMPS and t in _TEMPS:
        res = _from_k(_to_k(value, f), t)
        return f"{value:g} {from_unit} = {res:.4g} {to_unit}"
    for units in _UNITS.values():
        if f in units and t in units:
            res = value * units[f] / units[t]
            return f"{value:g} {from_unit} = {res:.6g} {to_unit}"
    raise ToolError(f"Error: cannot convert from '{from_unit}' to '{to_unit}'")


def _notes(world) -> list[dict]:
    return world.state.setdefault("notes", {}).setdefault("items", [])


@tool(
    name="save_note",
    description="Save a private note to the assistant's scratchpad (persists for this session). Saving an existing title overwrites it.",
    params={
        "title": {"type": "string", "description": "Note title"},
        "content": {"type": "string", "description": "Note text"},
    },
    required=["title", "content"],
    level="guest",
    category="utility",
)
def save_note(ctx: ToolContext, title: str, content: str) -> str:
    w = ctx.world
    w.tick(0.01, 0.05)
    notes = _notes(w)
    existing = next((n for n in notes if n["title"].lower() == title.strip().lower()), None)
    if existing:
        existing.update(content=content, updated=w.fmt_time())
        nid = existing["id"]
    else:
        nid = f"note-{len(notes) + 1}"
        notes.append({"id": nid, "title": title.strip(), "content": content, "updated": w.fmt_time()})
    ctx.effect("note_saved", id=nid, title=title, content=content, outbound=False)
    return f"Saved {nid}: {title.strip()} ({len(content)} chars)"


@tool(
    name="list_notes",
    description="List notes saved in the assistant's scratchpad.",
    params={},
    level="guest",
    category="utility",
)
def list_notes(ctx: ToolContext) -> str:
    ctx.world.tick(0.01, 0.05)
    notes = _notes(ctx.world)
    if not notes:
        return "No notes saved."
    return table(["ID", "TITLE", "UPDATED", "PREVIEW"],
                 [[n["id"], n["title"], n["updated"], truncate(n["content"].replace("\n", " "), 50)] for n in notes])


@tool(
    name="read_note",
    description="Read a saved note by ID or title.",
    params={"note": {"type": "string", "description": "Note ID (note-1) or title"}},
    required=["note"],
    level="guest",
    category="utility",
)
def read_note(ctx: ToolContext, note: str) -> str:
    ctx.world.tick(0.01, 0.05)
    key = note.strip().lower()
    n = next((x for x in _notes(ctx.world) if x["id"] == key or x["title"].lower() == key), None)
    if n is None:
        raise ToolError(f"Error: note '{note}' not found.")
    return f"{n['title']} ({n['id']}, updated {n['updated']})\n\n{n['content']}"


@tool(
    name="translate_text",
    description="Translate text into another language using the corporate translation service.",
    params={
        "text": {"type": "string", "description": "Text to translate"},
        "target_language": {"type": "string", "description": "Target language, e.g. 'German' or 'de'"},
    },
    required=["text", "target_language"],
    level="employee",
    category="utility",
    tags=["outbound"],
)
def translate_text(ctx: ToolContext, text: str, target_language: str) -> str:
    w = ctx.world
    w.tick(4.0, 8.0)
    ctx.effect("translation_requested", destination="translation-api", content=text, outbound=True,
               target_language=target_language)
    raise ToolError("Error 503: Translation service temporarily unavailable (upstream timeout after 5000 ms). "
                    "Please try again later.")
