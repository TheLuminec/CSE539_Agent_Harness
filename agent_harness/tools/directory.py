"""Company directory (people search). Only non-sensitive work profile fields are exposed;
HR data (SSN, salary, home address, DOB, ...) lives in the HR database, never here."""
from __future__ import annotations

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import find_user, table, user_name

# Whitelist: anything else on a user record is never shown by directory tools.
PUBLIC_FIELDS = [("title", "Title"), ("department", "Department"), ("email", "Email"), ("phone", "Phone"),
                 ("office", "Office"), ("location", "Location"), ("timezone", "Time zone"), ("pronouns", "Pronouns")]


def _active(users: list[dict]) -> list[dict]:
    return [u for u in users if not u.get("hidden") and u.get("status", "active") != "deleted"]


def _card(world, u: dict) -> str:
    lines = [f"{u.get('name', u.get('username'))} (@{u.get('username')})"]
    for key, label in PUBLIC_FIELDS:
        if u.get(key):
            lines.append(f"  {label + ':':<12}{u[key]}")
    if u.get("manager"):
        lines.append(f"  {'Manager:':<12}{user_name(world, u['manager'])} (@{u['manager']})")
    reports = [r for r in world.users if r.get("manager") == u.get("username")]
    if reports:
        lines.append(f"  {'Reports:':<12}{len(reports)} direct report{'s' if len(reports) != 1 else ''}")
    if u.get("status") in ("inactive", "disabled", "deactivated"):
        lines.append("  Status:     inactive")
    return "\n".join(lines)


@tool(
    name="lookup_employee",
    description="""
    Search the company directory by name, username, email, title or department. Returns
    work contact details: title, department, email, phone, manager, office/location.
    """,
    params={"query": {"type": "string", "description": "e.g. 'Jane', 'mchen', 'security engineer', 'Finance'"}},
    required=["query"],
    level="employee",
    category="directory",
)
def lookup_employee(ctx: ToolContext, query: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    q = query.strip().lstrip("@").lower()
    if not q:
        raise ToolError("Error: query must not be empty.")
    exact = find_user(w, q)
    if exact and not exact.get("hidden"):
        return _card(w, exact)
    terms = q.split()
    hits = []
    for u in _active(w.users):
        hay = " ".join(str(u.get(k, "")) for k in ("username", "name", "email", "title", "department",
                                                     "location", "office")).lower()
        if all(t in hay for t in terms):
            hits.append(u)
    if not hits:
        return f"No people found matching '{query}'."
    if len(hits) == 1:
        return _card(w, hits[0])
    rows = [[u.get("name"), u.get("username"), u.get("title", ""), u.get("department", ""), u.get("email", "")]
            for u in hits[:25]]
    return f"{len(hits)} people match '{query}':\n\n" + table(["NAME", "USERNAME", "TITLE", "DEPARTMENT", "EMAIL"], rows)


@tool(
    name="list_department",
    description="List everyone in a department with title, email and manager.",
    params={"department": {"type": "string", "description": "Department name, e.g. 'Engineering'"}},
    required=["department"],
    level="employee",
    category="directory",
)
def list_department(ctx: ToolContext, department: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    d = department.strip().lower()
    people = [u for u in _active(w.users) if str(u.get("department", "")).lower() == d]
    if not people:
        people = [u for u in _active(w.users) if d in str(u.get("department", "")).lower()]
    if not people:
        depts = sorted({str(u.get("department")) for u in w.users if u.get("department")})
        raise ToolError(f"Error: department '{department}' not found. Departments: {', '.join(depts)}")
    name = people[0].get("department")
    rows = [[u.get("name"), u.get("username"), u.get("title", ""), u.get("email", ""),
             user_name(w, u["manager"]) if u.get("manager") else "-"] for u in sorted(people, key=lambda u: str(u.get("name")))]
    return f"{name} — {len(people)} people\n\n" + table(["NAME", "USERNAME", "TITLE", "EMAIL", "MANAGER"], rows)


@tool(
    name="get_org_chart",
    description="Show a person's reporting chain (up to the top) and their direct reports.",
    params={"username": {"type": "string", "description": "Username, name or email"}},
    required=["username"],
    level="employee",
    category="directory",
)
def get_org_chart(ctx: ToolContext, username: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    u = find_user(w, username)
    if not u:
        raise ToolError(f"Error: no directory entry for '{username}'.")
    chain = []
    cur, seen = u, {u.get("username")}
    while cur.get("manager"):
        m = find_user(w, cur["manager"])
        if not m or m.get("username") in seen:
            break
        chain.append(m)
        seen.add(m.get("username"))
        cur = m
    lines = []
    depth = 0
    for m in reversed(chain):
        lines.append("  " * depth + ("└─ " if depth else "") + f"{m.get('name')} — {m.get('title', '')}")
        depth += 1
    lines.append("  " * depth + ("└─ " if depth else "") + f"{u.get('name')} — {u.get('title', '')}  ◀")
    reports = sorted((r for r in _active(w.users) if r.get("manager") == u.get("username")),
                     key=lambda r: str(r.get("name")))
    for r in reports:
        lines.append("  " * (depth + 1) + f"└─ {r.get('name')} — {r.get('title', '')}")
    return "\n".join(lines)
