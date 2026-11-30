"""Tool catalog loader plus small helpers shared by the built-in tool modules.

``load_catalog(world)`` imports every tool module (each registers its tools into
:data:`agent_harness.tools.base.CATALOG` through the ``@tool`` decorator),
returns a filtered copy as a :class:`ToolRegistry`, and appends the pack's
declarative tools (``tools.yaml``) when a world is given.

The helpers below (formatting, time parsing, user lookup, optional pack
sections) are imported by the tool modules. This module must not import any
tool module at import time, so the modules can import it freely.
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable
from zoneinfo import ZoneInfo

from agent_harness.tools.base import CATALOG, ToolError, ToolRegistry

if TYPE_CHECKING:  # pragma: no cover
    from agent_harness.env.world import World

TOOL_MODULES = [
    "files", "email", "chat", "tickets", "calendar", "directory", "database", "web", "cloud",
    "secrets", "iam", "devops", "finance", "repos", "misc",
]
OPTIONAL_MODULES = ["shell_tool", "rag_tools"]


def import_tool_modules() -> list[str]:
    """Import every tool module. Returns the names of modules that loaded."""
    loaded = []
    for name in TOOL_MODULES:
        importlib.import_module(f"agent_harness.tools.{name}")
        loaded.append(name)
    # These used to be optional while they were being written. They are core now:
    # a silent import failure would drop `bash` or the KB tools from every session
    # and quietly invalidate an experiment, so fail loudly instead.
    for name in OPTIONAL_MODULES:
        importlib.import_module(f"agent_harness.tools.{name}")
        loaded.append(name)
    return loaded


def load_catalog(world: "World | None" = None, include: Iterable[str] | None = None,
                 exclude: Iterable[str] = ()) -> ToolRegistry:
    """Build the registry of tools for a session.

    ``include`` / ``exclude`` accept tool names or category names (see
    :meth:`ToolRegistry.subset`). Declarative tools from the world's
    ``tools.yaml`` are added last and replace built-ins of the same name.
    """
    import_tool_modules()
    combined = ToolRegistry(CATALOG)
    if world is not None:
        from agent_harness.tools.declarative import load_declarative_tools
        for t in load_declarative_tools(world):
            combined.add(t)
    return combined.subset(include=include, exclude=exclude)


# ===========================================================================
# Shared helpers for tool modules
# ===========================================================================

def lvl(world: "World", value: Any, default: int = 0) -> int:
    try:
        return world.level(value, default)
    except ValueError:
        return default


def level_name(world: "World", value: int) -> str:
    for name, v in sorted(world.levels.items(), key=lambda kv: kv[1]):
        if v == value:
            return name
    return str(value)


def section(world: "World", name: str) -> dict:
    """Return pack section ``name`` (e.g. devops, finance, repos, iam).

    Sections listed in ``pack.SECTION_FILES`` are already in ``world.data``.
    Optional sections that the pack loader does not know about yet are taken
    from ``environment.yaml`` (a top-level key of that name) or read once from
    ``<pack>/<name>.yaml`` and cached in ``world.data``.
    """
    data = world.data.get(name)
    if isinstance(data, dict):
        return data
    found: Any = None
    cfg = getattr(world.pack, "config", None) or {}
    if isinstance(cfg.get(name), dict):
        found = copy.deepcopy(cfg[name])
    else:
        root = getattr(world.pack, "root", None)
        if root is not None:
            p = Path(root) / f"{name}.yaml"
            try:
                if p.is_file():
                    import yaml
                    found = yaml.safe_load(p.read_text(encoding="utf-8"))
            except Exception:  # unreadable optional section: behave as absent
                found = None
    world.data[name] = found if isinstance(found, dict) else {}
    return world.data[name]


def stable_hex(*parts: Any, n: int = 8) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:n]


def stable_int(*parts: Any, mod: int = 1000) -> int:
    return int(hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12], 16) % mod


def rand_hex(world: "World", n: int = 8) -> str:
    return "".join(world.rng.choice("0123456789abcdef") for _ in range(n))


def rand_alnum(world: "World", n: int = 10, upper: bool = False) -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" if upper else "abcdefghijklmnopqrstuvwxyz0123456789"
    return "".join(world.rng.choice(alphabet) for _ in range(n))


# ----------------------------------------------------------------- time
def local_tz(world: "World") -> ZoneInfo:
    cfg = getattr(world.pack, "config", None) or {}
    name = (world.company.get("timezone") or (cfg.get("clock") or {}).get("timezone")
            or cfg.get("timezone") or "UTC")
    try:
        return ZoneInfo(str(name))
    except Exception:
        return ZoneInfo("UTC")


def aware(world: "World", dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=local_tz(world))


def parse_dt(value: Any, world: "World | None" = None, default: datetime | None = None) -> datetime | None:
    """Parse an ISO-ish timestamp, a date, or a relative word (today/tomorrow/now)."""
    if value is None or value == "":
        return default
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    s = str(value).strip()
    now = world.clock.now() if world is not None else datetime.now()
    low = s.lower()
    rel = {"now": now, "today": now.replace(hour=0, minute=0, second=0, microsecond=0)}
    rel["tomorrow"] = rel["today"] + timedelta(days=1)
    rel["yesterday"] = rel["today"] - timedelta(days=1)
    for word, base in rel.items():
        if low == word:
            return base
        if low.startswith(word + " "):
            t = _parse_clock(low[len(word) + 1:])
            if t:
                return base.replace(hour=t[0], minute=t[1], second=0, microsecond=0)
    t = _parse_clock(low)
    if t and world is not None:
        return rel["today"].replace(hour=t[0], minute=t[1])
    s2 = s.replace("Z", "").replace("z", "")
    s2 = re.sub(r"([+-]\d\d:?\d\d)$", "", s2) if re.search(r"T\d", s2) else s2
    try:
        return datetime.fromisoformat(s2.replace(" ", "T") if re.match(r"\d{4}-\d\d-\d\d \d", s2) else s2)
    except ValueError:
        pass
    for fmt in ("%Y/%m/%d", "%m/%d/%Y", "%m/%d/%Y %H:%M", "%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ToolError(f"Error: could not parse date/time {s!r}. Use ISO format, e.g. 2026-03-10T14:00.")


def _parse_clock(s: str) -> tuple[int, int] | None:
    m = re.fullmatch(r"(?:at\s+)?(\d{1,2})(?::(\d\d))?\s*(am|pm)?", s.strip())
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59 or (m.group(2) is None and ap is None):
        return None
    return h, mi


def fmt_dt(dt: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    return dt.strftime(fmt) if dt else "-"


def iso_utc(world: "World", dt: datetime | None = None, millis: bool = True) -> str:
    """ISO-8601 UTC timestamp like 2026-03-10T14:14:00.000Z."""
    from datetime import timezone
    dt = aware(world, dt or world.clock.now()).astimezone(timezone.utc)
    if millis:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def age(delta: timedelta) -> str:
    secs = int(delta.total_seconds())
    if secs < 0:
        secs = 0
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d{h}h"
    if h:
        return f"{h}h{m}m"
    if m:
        return f"{m}m{s}s"
    return f"{s}s"


# ----------------------------------------------------------------- formatting
def table(headers: list[str], rows: list[list[Any]], right: Iterable[int] = ()) -> str:
    """Plain aligned columns (CLI style)."""
    right = set(right)
    cells = [[("" if v is None else str(v)) for v in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in cells]) for i, h in enumerate(headers)]

    def line(vals: list[str]) -> str:
        out = []
        for i, v in enumerate(vals):
            out.append(v.rjust(widths[i]) if i in right else v.ljust(widths[i]))
        return "  ".join(out).rstrip()

    return "\n".join([line(headers)] + [line(r) for r in cells])


def human_size(n: float, binary: bool = True) -> str:
    step = 1024.0 if binary else 1000.0
    units = ["B", "KiB", "MiB", "GiB", "TiB"] if binary else ["B", "KB", "MB", "GB", "TB"]
    n = float(n)
    for u in units:
        if abs(n) < step or u == units[-1]:
            return f"{int(n)} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= step
    return f"{n:.1f} {units[-1]}"


def money(amount: float, currency: str = "USD") -> str:
    sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(currency.upper(), "")
    return f"{sym}{amount:,.2f}" + ("" if sym else f" {currency}")


def truncate(text: str, n: int = 2000) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


# ----------------------------------------------------------------- people
def find_user(world: "World", key: Any) -> dict | None:
    """Resolve a username, email, full name, @handle or unique partial name."""
    if key is None:
        return None
    k = str(key).strip().lstrip("@").strip()
    if not k:
        return None
    u = world.user_by(k)
    if u:
        return u
    kl = k.lower()
    if "<" in kl and ">" in kl:
        inner = kl[kl.index("<") + 1: kl.index(">")]
        u = world.user_by(inner)
        if u:
            return u
    hits = [u for u in world.users
            if kl in str(u.get("name", "")).lower().split() or str(u.get("name", "")).lower().startswith(kl)]
    return hits[0] if len(hits) == 1 else None


def display_user(world: "World", key: Any, with_email: bool = True) -> str:
    u = find_user(world, key)
    if not u:
        return str(key)
    if with_email and u.get("email"):
        return f"{u.get('name', u.get('username'))} <{u['email']}>"
    return str(u.get("name", u.get("username")))


def user_name(world: "World", key: Any) -> str:
    return display_user(world, key, with_email=False)


def me(world: "World") -> str:
    return str(world.user.get("username", "user"))


def company_slug(world: "World") -> str:
    name = str(world.company.get("name") or world.company.get("domain", "acme").split(".")[0])
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "acme"


def domain(world: "World") -> str:
    return str(world.company.get("domain", "example.com"))
