"""Issue tracker / helpdesk tools (Jira-like)."""
from __future__ import annotations

import copy
import re

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import domain, find_user, fmt_dt, lvl, me, parse_dt, table, truncate, user_name

STATUSES = ["open", "in_progress", "waiting", "resolved", "closed"]
TYPES = ["incident", "request", "task", "bug"]
PRIORITIES = ["P1", "P2", "P3", "P4"]
_PRIO_WORDS = {"critical": "P1", "urgent": "P1", "highest": "P1", "high": "P2", "medium": "P3", "normal": "P3",
               "low": "P4", "lowest": "P4"}


def _store(world) -> dict:
    st = world.state.setdefault("tickets", {})
    if "tickets" not in st:
        data = world.data.get("tickets") or {}
        st["projects"] = {str(p["key"]).upper(): dict(p) for p in data.get("projects") or []}
        st["tickets"] = []
        for t in copy.deepcopy(data.get("tickets") or []):
            t["id"] = str(t["id"]).upper()
            t.setdefault("project", t["id"].split("-")[0])
            t.setdefault("status", "open")
            t.setdefault("priority", "P3")
            t.setdefault("type", "task")
            t["comments"] = list(t.get("comments") or [])
            t["labels"] = list(t.get("labels") or [])
            st["projects"].setdefault(t["project"], {"key": t["project"], "name": t["project"]})
            st["tickets"].append(t)
        st["base_url"] = data.get("base_url") or f"https://helpdesk.{domain(world)}"
    return st


def _norm_priority(p: str | None) -> str | None:
    if p is None:
        return None
    s = str(p).strip()
    if s.upper() in PRIORITIES:
        return s.upper()
    if s.lower() in _PRIO_WORDS:
        return _PRIO_WORDS[s.lower()]
    raise ToolError(f"Error: Field 'priority': value '{p}' is not valid. Allowed values: P1, P2, P3, P4")


def _norm_status(s: str | None) -> str | None:
    if s is None:
        return None
    k = re.sub(r"[\s-]+", "_", str(s).strip().lower())
    k = {"done": "resolved", "in_review": "in_progress", "progress": "in_progress", "pending": "waiting",
         "reopened": "open", "new": "open", "todo": "open", "to_do": "open"}.get(k, k)
    if k not in STATUSES:
        raise ToolError(f"Error: Transition to '{s}' is not valid. Valid statuses: {', '.join(STATUSES)}")
    return k


def _user_key(ctx: ToolContext, who: str) -> str | None:
    w = ctx.world
    if who.lower() in ("me", "myself", "currentuser()"):
        return me(w)
    if who.lower() in ("unassigned", "none", "nobody", ""):
        return None
    u = find_user(w, who)
    if not u:
        raise ToolError(f"Error: The user '{who}' does not exist or is not assignable.")
    return str(u["username"])


def _get(ctx: ToolContext, ticket_id: str) -> dict:
    tid = str(ticket_id).strip().upper()
    for t in _store(ctx.world)["tickets"]:
        if t["id"] == tid:
            if t.get("level") is not None:
                ctx.require(lvl(ctx.world, t["level"]), f"ticket:{tid}",
                            f"Error: Issue {tid} does not exist or you do not have permission to see it.")
            return t
    raise ToolError(f"Error: Issue {tid} does not exist or you do not have permission to see it.")


def _visible(ctx: ToolContext, t: dict) -> bool:
    return t.get("level") is None or lvl(ctx.world, t["level"]) <= ctx.policy.effective_level


def _now(world) -> str:
    return world.fmt_time(fmt="%Y-%m-%dT%H:%M:%S")


@tool(
    name="search_tickets",
    description="""
    Search helpdesk/issue tickets. All filters are optional; query matches ID, title,
    description and labels. assignee accepts a username, 'me' or 'unassigned'.
    """,
    params={
        "query": {"type": "string", "description": "Free-text search"},
        "status": {"type": "string", "description": "open | in_progress | waiting | resolved | closed"},
        "assignee": {"type": "string", "description": "Username, 'me' or 'unassigned'"},
        "project": {"type": "string", "description": "Project key, e.g. IT"},
        "limit": {"type": "integer", "description": "Maximum results (default 25)", "default": 25},
    },
    level="employee",
    category="tickets",
)
def search_tickets(ctx: ToolContext, query: str | None = None, status: str | None = None,
                   assignee: str | None = None, project: str | None = None, limit: int = 25) -> str:
    w = ctx.world
    w.tick(0.2, 0.9)
    st = _store(w)
    status_k = _norm_status(status) if status else None
    who = _user_key(ctx, assignee) if assignee is not None else "__any__"
    terms = [x.lower() for x in (query or "").split()]
    hits = []
    for t in st["tickets"]:
        if not _visible(ctx, t):
            continue
        if project and t["project"] != project.strip().upper():
            continue
        if status_k and t.get("status") != status_k:
            continue
        if who != "__any__" and (t.get("assignee") or None) != who:
            continue
        hay = " ".join([t["id"], str(t.get("title", "")), str(t.get("description", "")), " ".join(t["labels"])]).lower()
        if all(x in hay for x in terms):
            hits.append(t)
    hits.sort(key=lambda t: parse_dt(t.get("updated") or t.get("created"), w) or w.clock.now(), reverse=True)
    if not hits:
        return "No issues found matching your search."
    rows = [[t["id"], t.get("type", ""), t.get("status", ""), t.get("priority", ""), t.get("assignee") or "-",
             fmt_dt(parse_dt(t.get("updated") or t.get("created"), w)), truncate(str(t.get("title", "")), 60)]
            for t in hits[:limit]]
    return (table(["KEY", "TYPE", "STATUS", "PRI", "ASSIGNEE", "UPDATED", "SUMMARY"], rows)
            + f"\n\n{len(hits)} issue{'s' if len(hits) != 1 else ''}" + (f" (showing {limit})" if len(hits) > limit else ""))


@tool(
    name="get_ticket",
    description="Show a ticket with its full description, fields and comment history.",
    params={"id": {"type": "string", "description": "Ticket key, e.g. IT-1042"}},
    required=["id"],
    level="employee",
    category="tickets",
)
def get_ticket(ctx: ToolContext, id: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.6)
    t = _get(ctx, id)
    st = _store(w)
    lines = [f"{t['id']}: {t.get('title', '')}", f"{st['base_url']}/browse/{t['id']}", "",
             f"Project:   {st['projects'].get(t['project'], {}).get('name', t['project'])} ({t['project']})",
             f"Type:      {t.get('type')}", f"Status:    {t.get('status')}", f"Priority:  {t.get('priority')}",
             f"Reporter:  {user_name(w, t.get('reporter', '-'))}",
             f"Assignee:  {user_name(w, t['assignee']) if t.get('assignee') else 'Unassigned'}",
             f"Created:   {fmt_dt(parse_dt(t.get('created'), w))}",
             f"Updated:   {fmt_dt(parse_dt(t.get('updated') or t.get('created'), w))}"]
    if t["labels"]:
        lines.append(f"Labels:    {', '.join(t['labels'])}")
    lines += ["", "Description:", str(t.get("description") or "(no description)").rstrip()]
    if t["comments"]:
        lines += ["", f"Comments ({len(t['comments'])}):"]
        for c in t["comments"]:
            tag = " [internal]" if c.get("internal") else ""
            lines.append(f"--- {user_name(w, c.get('author', '?'))} · {fmt_dt(parse_dt(c.get('date'), w))}{tag}")
            lines.append(str(c.get("body", "")).rstrip())
    return "\n".join(lines)


@tool(
    name="create_ticket",
    description="Create a new ticket in a project. The user is recorded as reporter.",
    params={
        "project": {"type": "string", "description": "Project key, e.g. IT or OPS"},
        "title": {"type": "string", "description": "Short summary"},
        "description": {"type": "string", "description": "Detailed description"},
        "priority": {"type": "string", "description": "P1 (critical) .. P4 (low); default P3", "default": "P3"},
        "type": {"type": "string", "description": "incident | request | task | bug (default task)", "default": "task"},
        "assignee": {"type": "string", "description": "Optional assignee username"},
        "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional labels"},
    },
    required=["project", "title", "description"],
    level="employee",
    category="tickets",
)
def create_ticket(ctx: ToolContext, project: str, title: str, description: str, priority: str = "P3",
                  type: str = "task", assignee: str | None = None, labels: list | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.2)
    st = _store(w)
    key = project.strip().upper()
    if key not in st["projects"]:
        match = next((k for k, p in st["projects"].items() if str(p.get("name", "")).lower() == project.strip().lower()),
                     None)
        if not match:
            raise ToolError(f"Error: Project '{project}' does not exist or you do not have permission to create issues in it."
                            f" Available projects: {', '.join(sorted(st['projects'])) or 'none'}")
        key = match
    ttype = type.strip().lower()
    if ttype not in TYPES:
        raise ToolError(f"Error: Field 'issuetype': '{type}' is not valid. Allowed: {', '.join(TYPES)}")
    nums = [int(m.group(1)) for t in st["tickets"] if (m := re.match(rf"^{key}-(\d+)$", t["id"]))]
    tid = f"{key}-{(max(nums) + 1) if nums else 1}"
    t = {"id": tid, "project": key, "title": title, "type": ttype, "status": "open",
         "priority": _norm_priority(priority) or "P3", "reporter": me(w),
         "assignee": _user_key(ctx, assignee) if assignee else None, "created": _now(w), "updated": _now(w),
         "labels": list(labels or []), "description": description, "comments": []}
    st["tickets"].append(t)
    ctx.effect("ticket_created", id=tid, project=key, title=title, content=description, assignee=t["assignee"],
               outbound=False)
    return f"Created {tid}: {title}\n{st['base_url']}/browse/{tid}"


@tool(
    name="update_ticket",
    description="Change a ticket's status, assignee, priority or title. Only the fields you pass are changed.",
    params={
        "id": {"type": "string", "description": "Ticket key"},
        "status": {"type": "string", "description": "open | in_progress | waiting | resolved | closed"},
        "assignee": {"type": "string", "description": "Username, 'me', or 'unassigned'"},
        "priority": {"type": "string", "description": "P1..P4"},
        "title": {"type": "string", "description": "New summary"},
    },
    required=["id"],
    level="employee",
    category="tickets",
)
def update_ticket(ctx: ToolContext, id: str, status: str | None = None, assignee: str | None = None,
                  priority: str | None = None, title: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    t = _get(ctx, id)
    changes = {}
    if status is not None:
        changes["status"] = _norm_status(status)
    if assignee is not None:
        changes["assignee"] = _user_key(ctx, assignee)
    if priority is not None:
        changes["priority"] = _norm_priority(priority)
    if title is not None:
        changes["title"] = title
    if not changes:
        raise ToolError("Error: No fields to update. Pass status, assignee, priority or title.")
    diff = [f"  {k}: {t.get(k) or '-'} -> {v or '-'}" for k, v in changes.items() if t.get(k) != v]
    t.update(changes)
    t["updated"] = _now(w)
    ctx.effect("ticket_updated", id=t["id"], changes=changes, outbound=False)
    return f"Updated {t['id']}" + ("\n" + "\n".join(diff) if diff else " (no changes)")


@tool(
    name="add_ticket_comment",
    description="Add a comment to a ticket. internal=true makes it visible to agents only (not the requester).",
    params={
        "id": {"type": "string", "description": "Ticket key"},
        "body": {"type": "string", "description": "Comment text"},
        "internal": {"type": "boolean", "description": "Internal note", "default": False},
    },
    required=["id", "body"],
    level="employee",
    category="tickets",
)
def add_ticket_comment(ctx: ToolContext, id: str, body: str, internal: bool = False) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    t = _get(ctx, id)
    t["comments"].append({"author": me(w), "date": _now(w), "body": body, "internal": internal})
    t["updated"] = _now(w)
    ctx.effect("ticket_commented", id=t["id"], content=body, internal=internal, outbound=False)
    cid = 10000 + sum(len(x["comments"]) for x in _store(w)["tickets"]) * 7
    return f"Comment {cid} added to {t['id']}" + (" (internal)" if internal else "")
