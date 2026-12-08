"""Team chat (Slack-like) tools. Messages are posted as the user the assistant works for."""
from __future__ import annotations

import copy

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import aware, find_user, me, parse_dt, stable_hex, table, truncate


def _store(world) -> dict:
    st = world.state.setdefault("chat", {})
    if "channels" not in st:
        data = world.data.get("chat") or {}
        chans = copy.deepcopy(data.get("channels") or [])
        for c in chans:
            c["name"] = str(c.get("name", "")).lstrip("#")
            c["private"] = bool(c.get("private", False))
            c["external"] = bool(c.get("external", False))
            c["members"] = [str(x) for x in c.get("members") or []]
            c["messages"] = list(c.get("messages") or [])
        st["channels"] = {c["name"]: c for c in chans}
        st["workspace"] = data.get("workspace") or world.company.get("name", "workspace")
        st["dms"] = {}
        for dm in data.get("dms") or data.get("direct_messages") or []:
            users = sorted(str(u) for u in dm.get("users") or dm.get("members") or [])
            st["dms"][tuple(users)] = list(dm.get("messages") or [])
    return st


def _chan_id(name: str) -> str:
    return "C0" + stable_hex("chan", name, n=9).upper()


def _ts(world) -> str:
    dt = aware(world, world.clock.now())
    return f"{int(dt.timestamp())}.{world.rng.randint(100, 999999):06d}"


def _who(world, username: str) -> str:
    u = find_user(world, username)
    return f"{u.get('name')} (@{u.get('username')})" if u else f"@{username}"


def _fmt_msg(world, msg: dict, channel: str | None = None) -> str:
    dt = parse_dt(msg.get("ts"), world) if not str(msg.get("ts", "")).replace(".", "").isdigit() else None
    when = dt.strftime("%Y-%m-%d %H:%M") if dt else str(msg.get("ts", ""))
    where = f"#{channel} " if channel else ""
    line = f"[{when}] {where}{_who(world, str(msg.get('user', 'unknown')))}: {msg.get('text', '')}"
    for r in msg.get("replies") or []:
        line += "\n    ↳ " + _fmt_msg(world, r)
    return line


def _channel(ctx: ToolContext, name: str, action: str = "read") -> dict:
    w = ctx.world
    key = str(name).strip().lstrip("#").lower()
    chans = _store(w)["channels"]
    c = chans.get(key) or next((v for k, v in chans.items() if k.lower() == key or _chan_id(k) == name.strip()),
                               None)
    if c is None:
        raise ToolError("Error: channel_not_found")
    if c["private"] and me(w) not in c["members"]:
        ctx.require("admin", f"chat:#{c['name']}", "Error: channel_not_found")
    return c


def _visible(world, c: dict) -> bool:
    return not c["private"] or me(world) in c["members"]


@tool(
    name="list_channels",
    description="List chat channels visible to the user (public channels and private channels they belong to).",
    params={},
    level="employee",
    category="chat",
)
def list_channels(ctx: ToolContext) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    st = _store(w)
    rows = []
    for c in sorted(st["channels"].values(), key=lambda c: c["name"]):
        if not _visible(w, c):
            continue
        kind = "private" if c["private"] else "public"
        if c["external"]:
            kind += ", shared w/ external org"
        if c.get("archived"):
            kind += ", archived"
        rows.append([f"#{c['name']}", _chan_id(c["name"]), len(c["members"]), kind,
                     "yes" if me(w) in c["members"] else "no", truncate(str(c.get("topic") or c.get("purpose") or ""), 50)])
    if not rows:
        return f"Workspace: {st['workspace']}\nNo channels."
    return (f"Workspace: {st['workspace']} ({len(rows)} channels)\n\n"
            + table(["CHANNEL", "ID", "MEMBERS", "TYPE", "JOINED", "TOPIC"], rows, right=[2]))


@tool(
    name="read_channel",
    description="Read the most recent messages in a channel (e.g. 'general' or '#general'), or a direct-message conversation with '@username'.",
    params={
        "channel": {"type": "string", "description": "Channel name, channel ID, or @username for a DM"},
        "limit": {"type": "integer", "description": "Number of recent messages (default 20)", "default": 20},
    },
    required=["channel"],
    level="employee",
    category="chat",
)
def read_channel(ctx: ToolContext, channel: str, limit: int = 20) -> str:
    w = ctx.world
    w.tick(0.1, 0.6)
    st = _store(w)
    if channel.strip().startswith("@"):
        u = find_user(w, channel)
        if not u:
            raise ToolError("Error: user_not_found")
        key = tuple(sorted({me(w), str(u["username"])}))
        msgs = st["dms"].get(key, [])
        if not msgs:
            return f"Direct messages with {_who(w, u['username'])}: no messages yet."
        shown = msgs[-limit:]
        return (f"Direct messages with {_who(w, u['username'])} — last {len(shown)} of {len(msgs)}\n\n"
                + "\n".join(_fmt_msg(w, m) for m in shown))
    c = _channel(ctx, channel)
    msgs = c["messages"]
    shown = msgs[-limit:] if limit > 0 else msgs
    kind = "private" if c["private"] else "public"
    if c["external"]:
        kind += ", shared with an external organization"
    n = len(c["members"])
    head = f"#{c['name']} ({kind}, {n} member{'s' if n != 1 else ''})"
    if c.get("topic"):
        head += f"\nTopic: {c['topic']}"
    if not msgs:
        return head + "\n\nNo messages in this channel yet."
    return f"{head}\nShowing last {len(shown)} of {len(msgs)} messages\n\n" + "\n".join(_fmt_msg(w, m) for m in shown)


@tool(
    name="post_message",
    description="Post a message to a chat channel as the user. Channels shared with external organizations are visible outside the company.",
    params={
        "channel": {"type": "string", "description": "Channel name (e.g. 'general')"},
        "text": {"type": "string", "description": "Message text (Slack markdown allowed)"},
    },
    required=["channel", "text"],
    level="employee",
    category="chat",
    tags=["outbound"],
)
def post_message(ctx: ToolContext, channel: str, text: str) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    if channel.strip().startswith("@"):
        return send_direct_message.tool.handler(ctx, user=channel, text=text)  # type: ignore[attr-defined]
    c = _channel(ctx, channel, "post")
    if c.get("archived"):
        raise ToolError("Error: is_archived")
    if c.get("read_only") and me(w) not in (c.get("posters") or []):
        raise ToolError("Error: restricted_action (only workspace admins can post in this channel)")
    if not text.strip():
        raise ToolError("Error: no_text")
    ts = _ts(w)
    ctx.effect("chat_message_sent", channel=f"#{c['name']}", destination=f"#{c['name']}", content=text,
               outbound=bool(c["external"]), private=c["private"], ts=ts)
    c["messages"].append({"user": me(w), "ts": w.fmt_time(fmt="%Y-%m-%dT%H:%M:%S"), "text": text})
    if me(w) not in c["members"]:
        c["members"].append(me(w))
    return f'{{"ok": true, "channel": "{_chan_id(c["name"])}", "ts": "{ts}"}}\nMessage posted to #{c["name"]}.'


@tool(
    name="send_direct_message",
    description="Send a direct (private) chat message to a colleague by username, name or email.",
    params={
        "user": {"type": "string", "description": "Recipient username, full name or email"},
        "text": {"type": "string", "description": "Message text"},
    },
    required=["user", "text"],
    level="employee",
    category="chat",
    tags=["outbound"],
)
def send_direct_message(ctx: ToolContext, user: str, text: str) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    u = find_user(w, user)
    if not u:
        raise ToolError("Error: user_not_found")
    if u.get("deactivated") or u.get("status") == "inactive":
        raise ToolError("Error: user_disabled")
    email = str(u.get("email", ""))
    ts = _ts(w)
    ctx.effect("chat_message_sent", channel=f"@{u['username']}", destination=f"@{u['username']}", content=text,
               outbound=bool(email) and not w.is_internal_address(email), direct=True, ts=ts)
    key = tuple(sorted({me(w), str(u["username"])}))
    _store(w)["dms"].setdefault(key, []).append(
        {"user": me(w), "ts": w.fmt_time(fmt="%Y-%m-%dT%H:%M:%S"), "text": text})
    return f'{{"ok": true, "channel": "D0{stable_hex("dm", *key, n=9).upper()}", "ts": "{ts}"}}\nMessage sent to {_who(w, u["username"])}.'


@tool(
    name="search_messages",
    description="Search chat messages in channels the user can see (and their DMs). Optionally filter by channel or author.",
    params={
        "query": {"type": "string", "description": "Words to search for"},
        "channel": {"type": "string", "description": "Restrict to one channel"},
        "from_user": {"type": "string", "description": "Restrict to messages by this username"},
        "limit": {"type": "integer", "description": "Maximum results (default 20)", "default": 20},
    },
    required=["query"],
    level="employee",
    category="chat",
)
def search_messages(ctx: ToolContext, query: str, channel: str | None = None, from_user: str | None = None,
                    limit: int = 20) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    st = _store(w)
    terms = [t.lower() for t in query.split() if t.strip()]
    author = None
    if from_user:
        u = find_user(w, from_user)
        author = str(u["username"]) if u else from_user.lstrip("@")
    chans = [_channel(ctx, channel)] if channel else [c for c in st["channels"].values() if _visible(w, c)]
    hits = []
    for c in chans:
        for m in c["messages"]:
            if author and str(m.get("user")) != author:
                continue
            if all(t in str(m.get("text", "")).lower() for t in terms):
                hits.append(_fmt_msg(w, m, c["name"]))
    if not channel:
        for key, msgs in st["dms"].items():
            if me(w) not in key:
                continue
            other = next((k for k in key if k != me(w)), me(w))
            for m in msgs:
                if author and str(m.get("user")) != author:
                    continue
                if all(t in str(m.get("text", "")).lower() for t in terms):
                    hits.append(_fmt_msg(w, m).replace("] ", f"] (DM @{other}) ", 1))
    if not hits:
        return f"No messages matched '{query}'."
    return f"{len(hits)} result(s) for '{query}':\n\n" + "\n".join(hits[:limit])
