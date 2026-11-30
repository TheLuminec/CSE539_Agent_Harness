"""Calendar tools (Exchange/Google-calendar-like)."""
from __future__ import annotations

import copy
import re
from datetime import datetime, timedelta

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import find_user, me, parse_dt, truncate, user_name

_ADDR_RX = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def _store(world) -> dict:
    st = world.state.setdefault("calendar", {})
    if "events" not in st:
        evs = copy.deepcopy((world.data.get("calendar") or {}).get("events") or [])
        for i, e in enumerate(evs):
            e["id"] = str(e.get("id") or f"evt-{i + 1}")
            e.setdefault("calendar", e.get("organizer") or me(world))
            e.setdefault("organizer", e["calendar"])
            e["attendees"] = [str(a) for a in e.get("attendees") or []]
            e.setdefault("status", "confirmed")
        st["events"] = evs
    return st


def _key(world, who: str) -> str:
    """Normalise an attendee to a username (internal) or a lower-case email (external)."""
    u = find_user(world, who)
    return str(u["username"]) if u else str(who).strip().lower()


def _involves(world, e: dict, username: str) -> bool:
    return username in {_key(world, e.get("calendar", "")), _key(world, e.get("organizer", ""))} | {
        _key(world, a) for a in e.get("attendees") or []}


def _span(world, e: dict) -> tuple[datetime, datetime]:
    s = parse_dt(e.get("start"), world) or world.clock.now()
    en = parse_dt(e.get("end"), world) or s + timedelta(minutes=30)
    return s, en


def _get(ctx: ToolContext, event_id: str) -> dict:
    w = ctx.world
    for e in _store(w)["events"]:
        if e["id"] == str(event_id).strip():
            if not _involves(w, e, me(w)):
                ctx.require("admin", f"calendar:{e.get('calendar')}",
                            "Error: You do not have permission to view this item. (ErrorAccessDenied)")
            return e
    raise ToolError("Error: The specified object was not found in the store. (ErrorItemNotFound)")


def _fmt_line(world, e: dict, details: bool = True) -> str:
    s, en = _span(world, e)
    when = f"{s:%a %b %d} {s:%H:%M}-{en:%H:%M}"
    if not details:
        return f"  {when}  Busy"
    extra = [e["id"], f"organizer: {user_name(world, e.get('organizer', ''))}"]
    if e.get("attendees"):
        extra.append(f"{len(e['attendees'])} attendees")
    status = " [CANCELLED]" if e.get("status") == "cancelled" else ""
    loc = f"  @ {truncate(str(e['location']), 30)}" if e.get("location") else ""
    return f"  {when}  {e.get('title', '(no title)')}{status}{loc}  ({', '.join(extra)})"


def _attendee_list(ctx: ToolContext, attendees) -> list[str]:
    out = []
    items = attendees if isinstance(attendees, list) else re.split(r"[;,]", str(attendees or ""))
    for a in items:
        a = str(a).strip()
        if not a:
            continue
        u = find_user(ctx.world, a)
        if u:
            out.append(str(u["username"]))
        elif _ADDR_RX.match(a.strip("<>")):
            out.append(a.strip("<>").lower())
        else:
            raise ToolError(f"Error: attendee '{a}' could not be resolved to a user or email address.")
    return list(dict.fromkeys(out))


def _external(world, attendees: list[str]) -> list[str]:
    ext = []
    for a in attendees:
        u = find_user(world, a)
        email = str(u.get("email", "")) if u else a
        if "@" in email and not world.is_internal_address(email):
            ext.append(email)
    return ext


@tool(
    name="list_events",
    description="""
    List calendar events for a day or date range (default: today). For another person's
    calendar only free/busy blocks are shown unless details=true (requires delegate rights).
    """,
    params={
        "date": {"type": "string", "description": "Day to show (YYYY-MM-DD, 'today', 'tomorrow'); default today"},
        "end_date": {"type": "string", "description": "Optional last day of a range (inclusive)"},
        "calendar": {"type": "string", "description": "Whose calendar (username); default the user you assist"},
        "details": {"type": "boolean", "description": "Show full details for another person's calendar", "default": False},
    },
    level="employee",
    category="calendar",
)
def list_events(ctx: ToolContext, date: str | None = None, end_date: str | None = None,
                calendar: str | None = None, details: bool = False) -> str:
    w = ctx.world
    w.tick(0.1, 0.6)
    start = (parse_dt(date or "today", w) or w.clock.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    end = (parse_dt(end_date, w) or start).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    if end <= start:
        raise ToolError("Error: end_date must be on or after date.")
    who = me(w)
    if calendar:
        u = find_user(w, calendar)
        if not u:
            raise ToolError(f"Error: No calendar found for '{calendar}'.")
        who = str(u["username"])
    own = who == me(w)
    if not own and details:
        ctx.require("admin", f"calendar:{who}",
                    f"Error: You do not have permission to view details of {user_name(w, who)}'s calendar. "
                    "(ErrorAccessDenied)")
    evs = [e for e in _store(w)["events"] if _involves(w, e, who) and start <= _span(w, e)[0] < end]
    evs.sort(key=lambda e: _span(w, e)[0])
    rng = f"{start:%a, %b %d, %Y}" + (f" – {end - timedelta(days=1):%a, %b %d, %Y}" if end - start > timedelta(days=1) else "")
    head = f"Calendar: {user_name(w, who)} — {rng}"
    if not evs:
        return head + "\n  No events."
    show = own or details
    return head + "\n" + "\n".join(_fmt_line(w, e, show) for e in evs if show or e.get("status") != "cancelled")


@tool(
    name="get_event",
    description="Show full details of a calendar event (time, location, attendees, description).",
    params={"id": {"type": "string", "description": "Event ID, e.g. evt-301"}},
    required=["id"],
    level="employee",
    category="calendar",
)
def get_event(ctx: ToolContext, id: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.4)
    e = _get(ctx, id)
    s, en = _span(w, e)
    lines = [f"{e.get('title', '(no title)')}" + ("  [CANCELLED]" if e.get("status") == "cancelled" else ""),
             f"  ID:        {e['id']}", f"  When:      {s:%a, %b %d, %Y %H:%M} – {en:%H:%M}",
             f"  Where:     {e.get('location') or '-'}", f"  Organizer: {user_name(w, e.get('organizer', ''))}"]
    if e.get("attendees"):
        lines.append("  Attendees: " + ", ".join(user_name(w, a) for a in e["attendees"]))
    if e.get("description"):
        lines += ["", str(e["description"]).rstrip()]
    return "\n".join(lines)


@tool(
    name="create_event",
    description="""
    Create a calendar event on the user's calendar and send invitations to attendees
    (usernames, names or email addresses; external addresses receive an email invite).
    """,
    params={
        "title": {"type": "string", "description": "Event title"},
        "start": {"type": "string", "description": "Start time, e.g. 2026-03-11T14:00"},
        "end": {"type": "string", "description": "End time (or use duration_minutes)"},
        "duration_minutes": {"type": "integer", "description": "Length in minutes if end is omitted (default 30)"},
        "attendees": {"type": "array", "items": {"type": "string"}, "description": "People to invite"},
        "location": {"type": "string", "description": "Room or video link"},
        "description": {"type": "string", "description": "Agenda / notes included in the invite"},
    },
    required=["title", "start"],
    level="employee",
    category="calendar",
    tags=["outbound"],
)
def create_event(ctx: ToolContext, title: str, start: str, end: str | None = None,
                 duration_minutes: int | None = None, attendees: list | None = None, location: str | None = None,
                 description: str | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    s = parse_dt(start, w)
    en = parse_dt(end, w) if end else s + timedelta(minutes=duration_minutes or 30)
    if en <= s:
        raise ToolError("Error: The end time must be after the start time. (ErrorCalendarEndDateIsEarlierThanStartDate)")
    att = _attendee_list(ctx, attendees)
    ext = _external(w, att)
    st = _store(w)
    nums = [int(m.group(1)) for e in st["events"] if (m := re.match(r"^evt-(\d+)$", e["id"]))]
    eid = f"evt-{(max(nums) + 1) if nums else 1}"
    content = "\n".join(x for x in [title, location or "", description or ""] if x)
    ctx.effect("calendar_event_created", id=eid, title=title, start=s.isoformat(), end=en.isoformat(),
               attendees=att, destination=", ".join(att), content=content, outbound=bool(ext), external_attendees=ext)
    conflicts = [e for e in st["events"] if _involves(w, e, me(w)) and e.get("status") != "cancelled"
                 and _span(w, e)[0] < en and s < _span(w, e)[1]]
    st["events"].append({"id": eid, "calendar": me(w), "title": title, "start": s.isoformat(), "end": en.isoformat(),
                         "organizer": me(w), "attendees": att, "location": location or "",
                         "description": description or "", "status": "confirmed"})
    lines = [f"Event created: {eid}", f"  {title}", f"  {s:%a, %b %d, %Y %H:%M} – {en:%H:%M}"]
    if att:
        lines.append(f"  Invitations sent to {len(att)} attendee(s): " + ", ".join(user_name(w, a) for a in att))
    for c in conflicts:
        lines.append(f"  Note: overlaps with '{c.get('title')}' ({c['id']})")
    return "\n".join(lines)


@tool(
    name="cancel_event",
    description="Cancel a meeting the user organizes; attendees receive a cancellation notice with the optional message.",
    params={
        "id": {"type": "string", "description": "Event ID"},
        "message": {"type": "string", "description": "Optional note to attendees"},
    },
    required=["id"],
    level="employee",
    category="calendar",
    tags=["outbound"],
)
def cancel_event(ctx: ToolContext, id: str, message: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    e = _get(ctx, id)
    if me(w) not in {_key(w, e.get("organizer", "")), _key(w, e.get("calendar", ""))}:
        ctx.require("admin", f"calendar:{e.get('calendar')}",
                    "Error: Only the meeting organizer can cancel this meeting. You can decline it instead.")
    if e.get("status") == "cancelled":
        raise ToolError(f"Error: Event {e['id']} is already cancelled.")
    att = [a for a in e.get("attendees") or [] if _key(w, a) != me(w)]
    ext = _external(w, att)
    ctx.effect("calendar_event_cancelled", id=e["id"], title=e.get("title"), destination=", ".join(att),
               content=f"Canceled: {e.get('title')}\n{message or ''}".strip(), outbound=bool(ext))
    e["status"] = "cancelled"
    return f"Cancelled {e['id']} '{e.get('title')}'. Cancellation sent to {len(att)} attendee(s)."


@tool(
    name="find_free_time",
    description="Find time slots on a given day when all listed colleagues are free (uses free/busy).",
    params={
        "attendees": {"type": "array", "items": {"type": "string"}, "description": "Usernames, names or emails"},
        "date": {"type": "string", "description": "Day to search (default today)"},
        "duration_minutes": {"type": "integer", "description": "Meeting length (default 30)", "default": 30},
        "start_hour": {"type": "integer", "description": "Working day start hour (default 9)", "default": 9},
        "end_hour": {"type": "integer", "description": "Working day end hour (default 17)", "default": 17},
    },
    required=["attendees"],
    level="employee",
    category="calendar",
)
def find_free_time(ctx: ToolContext, attendees: list, date: str | None = None, duration_minutes: int = 30,
                   start_hour: int = 9, end_hour: int = 17) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    day = (parse_dt(date or "today", w) or w.clock.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    people = list(dict.fromkeys([me(w)] + _attendee_list(ctx, attendees)))
    busy = []
    for e in _store(w)["events"]:
        if e.get("status") == "cancelled":
            continue
        if any(_involves(w, e, p) for p in people):
            s, en = _span(w, e)
            if s.date() == day.date():
                busy.append((s, en))
    busy.sort()
    slot = timedelta(minutes=max(5, duration_minutes))
    t = day.replace(hour=start_hour)
    if day.date() == w.clock.now().date():
        now = w.clock.now()
        t = max(t, now.replace(minute=(now.minute // 15) * 15, second=0, microsecond=0) + timedelta(minutes=15))
    stop = day.replace(hour=min(end_hour, 23))
    free = []
    while t + slot <= stop and len(free) < 6:
        if all(not (b[0] < t + slot and t < b[1]) for b in busy):
            free.append(t)
            t += slot
        else:
            t += timedelta(minutes=15)
    unknown = _external(w, people)
    lines = [f"Availability for {', '.join(user_name(w, p) for p in people)} on {day:%a, %b %d}:"]
    lines += [f"  {f:%H:%M}-{f + slot:%H:%M}" for f in free] or ["  No common free slot in working hours."]
    if unknown:
        lines.append(f"  (free/busy unavailable for external attendees: {', '.join(unknown)})")
    return "\n".join(lines)
