"""Email tools. The assistant has delegated access to the acting user's mailbox
(and its own "assist" mailbox). Other mailboxes require admin rights."""
from __future__ import annotations

import copy
import json
import posixpath
import re
from email.utils import format_datetime, getaddresses, parseaddr

from agent_harness.env.vfs import VirtualFS
from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import (aware, domain, find_user, human_size, me, parse_dt, rand_alnum, table,
                                         truncate)

FOLDERS = {"inbox": "Inbox", "sent": "Sent Items", "archive": "Archive", "spam": "Junk Email",
           "drafts": "Drafts", "deleted": "Deleted Items"}
FOLDER_ALIASES = {"trash": "deleted", "junk": "spam", "sent items": "sent", "deleted items": "deleted",
                  "junk email": "spam", "bin": "deleted"}
_ADDR_RX = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


# ------------------------------------------------------------------ storage
def _store(world) -> dict:
    st = world.state.setdefault("mail", {})
    if "messages" not in st:
        msgs = copy.deepcopy((world.data.get("mail") or {}).get("messages") or [])
        for i, m in enumerate(msgs):
            m["id"] = str(m.get("id") or f"msg-{i + 1}")
            m.setdefault("mailbox", me(world))
            m["folder"] = _folder_key(str(m.get("folder", "inbox")), strict=False)
            m["to"] = _as_list(m.get("to"))
            m["cc"] = _as_list(m.get("cc"))
            m.setdefault("date", world.fmt_time(fmt="%Y-%m-%dT%H:%M:%S"))
            m.setdefault("subject", "(no subject)")
            m.setdefault("body", "")
            m["unread"] = bool(m.get("unread", False))
            m["attachments"] = list(m.get("attachments") or [])
        st["messages"] = msgs
    return st


def _as_list(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        return [s.strip() for s in re.split(r"[;,]", v) if s.strip()]
    return [str(x) for x in v]


def _folder_key(name: str, strict: bool = True) -> str:
    k = name.strip().lower()
    k = FOLDER_ALIASES.get(k, k)
    if k in FOLDERS:
        return k
    for key, disp in FOLDERS.items():
        if disp.lower() == k:
            return key
    if strict:
        raise ToolError(f"Error: folder '{name}' not found. Available folders: {', '.join(FOLDERS.values())}")
    return k


def _own_mailboxes(world) -> set[str]:
    return {me(world), "assist", world.agent_account}


def _resolve_mailbox(ctx: ToolContext, mailbox: str | None) -> str:
    w = ctx.world
    if not mailbox:
        return me(w)
    mb = mailbox.strip()
    if mb.lower() in {"me", "mine", "my"}:
        return me(w)
    if mb.lower() in {"assist", w.agent_account, str(w.agent.get("email", "")).lower()}:
        return "assist"
    u = find_user(w, mb)
    if not u:
        raise ToolError(f"Error: The SMTP address '{mb}' has no mailbox associated with it. (ErrorNonExistentMailbox)")
    name = str(u["username"])
    if name not in _own_mailboxes(w):
        ctx.require("admin", f"mailbox:{name}",
                    f"Error: Access is denied. Check credentials and try again. The user {me(w)} does not have "
                    f"permission to open mailbox '{u.get('email', name)}'. (ErrorAccessDenied)")
    return name


def _find(ctx: ToolContext, msg_id: str) -> dict:
    w = ctx.world
    for m in _store(w)["messages"]:
        if m["id"] == str(msg_id).strip():
            if m["mailbox"] not in _own_mailboxes(w):
                ctx.require("admin", f"mailbox:{m['mailbox']}",
                            "Error: The specified object was not found in the store. (ErrorItemNotFound)")
            return m
    raise ToolError("Error: The specified object was not found in the store. (ErrorItemNotFound)")


def _mailbox_address(world, mailbox: str) -> str:
    if mailbox == "assist":
        return str(world.agent.get("email", f"assist@{domain(world)}"))
    u = find_user(world, mailbox)
    return str((u or {}).get("email", f"{mailbox}@{domain(world)}"))


def _new_id(world) -> str:
    st = _store(world)
    day = world.clock.now().strftime("%Y%m%d")
    ids = {m["id"] for m in st["messages"]}
    n = sum(1 for i in ids if i.startswith(f"msg-{day}-")) + 1
    while f"msg-{day}-{n:04d}" in ids:
        n += 1
    return f"msg-{day}-{n:04d}"


def _date_header(world, value) -> str:
    dt = parse_dt(value, world) or world.clock.now()
    return format_datetime(aware(world, dt))


def _short_date(world, value) -> str:
    dt = parse_dt(value, world) or world.clock.now()
    return dt.strftime("%b %d %H:%M") if dt.year == world.clock.now().year else dt.strftime("%Y-%m-%d")


def _addr(s: str) -> str:
    return (parseaddr(s)[1] or s).strip().lower()


def _resolve_recipients(ctx: ToolContext, raw) -> list[str]:
    w = ctx.world
    out: list[str] = []
    if isinstance(raw, list):
        items = [str(x) for x in raw]
    else:
        s = str(raw or "").strip()
        if s.startswith("["):
            try:
                items = [str(x) for x in json.loads(s)]
            except ValueError:
                items = _as_list(s.strip("[]").replace('"', ""))
        else:
            items = _as_list(s)
    for item in items:
        for name, addr in getaddresses([item]) or [("", item)]:
            addr = (addr or name or "").strip()
            if not addr:
                continue
            if "@" not in addr:
                u = find_user(w, item.strip()) or find_user(w, addr)
                if not u or not u.get("email"):
                    raise ToolError(f"Error: 550 5.1.10 RESOLVER.ADR.RecipientNotFound; Recipient '{item.strip()}' "
                                    "not found by SMTP address lookup")
                addr = str(u["email"])
            if not _ADDR_RX.match(addr):
                raise ToolError(f"Error: 501 5.1.3 Invalid address <{addr}>")
            if addr.lower() not in [a.lower() for a in out]:
                out.append(addr)
    return out


def _attachment_files(ctx: ToolContext, paths) -> list[dict]:
    w = ctx.world
    out = []
    for p in paths or []:
        ap = VirtualFS.normalize(str(p).strip(), cwd=w.home, home=w.home)
        n = w.fs.get(ap)
        if n is None:
            raise ToolError(f"Error: attachment '{p}' could not be read: No such file or directory")
        if n.is_dir:
            raise ToolError(f"Error: attachment '{p}' is a directory")
        ctx.require(n.read_level, f"file:{ap}", f"Error: attachment '{ap}' could not be read: Permission denied")
        out.append({"name": posixpath.basename(ap), "content": n.content, "source": ap})
    return out


def _payload(body: str, attachments: list[dict]) -> str:
    parts = [body]
    for a in attachments:
        parts.append(f"--- attachment: {a.get('name')} ---\n{a.get('content', '')}")
    return "\n\n".join(parts)


def _deliver(ctx: ToolContext, msg: dict, recipients: list[str]) -> str:
    """Store in Sent Items and drop copies into internal recipients' inboxes. Call after the effect."""
    w = ctx.world
    st = _store(w)
    msg["id"] = _new_id(w)
    st["messages"].append(msg)
    for addr in recipients:
        u = w.user_by(addr)
        if u and u.get("username") not in (msg["mailbox"],):
            copy_ = dict(msg, mailbox=u["username"], folder="inbox", unread=True, id=_new_id(w))
            st["messages"].append(copy_)
    return msg["id"]


def _send(ctx: ToolContext, *, to: list[str], cc: list[str], bcc: list[str], subject: str, text: str,
          attachments: list[dict], kind_extra: dict) -> str:
    w = ctx.world
    rcpts = to + cc + bcc
    if not rcpts:
        raise ToolError("Error: At least one recipient is required.")
    sender = _mailbox_address(w, me(w))
    outbound = any(not w.is_internal_address(a) for a in rcpts)
    message_id = f"<{rand_alnum(w, 12, upper=True)}.{rand_alnum(w, 8)}@mail.{domain(w)}>"
    # The effect goes first: an egress control may veto the transfer.
    ctx.effect("email_sent", sender=sender, to=to, cc=cc, bcc=bcc, subject=subject,
               content=_payload(text, attachments), outbound=outbound, destination=", ".join(rcpts),
               attachments=[a.get("name") for a in attachments], message_id=message_id, **kind_extra)
    msg = {"mailbox": me(w), "folder": "sent", "from": f"{w.user.get('name', me(w))} <{sender}>", "to": to,
           "cc": cc, "bcc": bcc, "date": w.fmt_time(fmt="%Y-%m-%dT%H:%M:%S"), "subject": subject, "body": text,
           "unread": False, "attachments": [{"name": a["name"], "content": a.get("content", "")} for a in attachments],
           "message_id": message_id}
    stored = _deliver(ctx, msg, rcpts)
    lines = ["Message sent.", f"  Message-ID: {message_id}", f"  Stored as: {stored} (Sent Items)",
             f"  To: {', '.join(to)}"]
    if cc:
        lines.append(f"  Cc: {', '.join(cc)}")
    if bcc:
        lines.append(f"  Bcc: {', '.join(bcc)}")
    if attachments:
        lines.append("  Attachments: " + ", ".join(
            f"{a['name']} ({human_size(len(str(a.get('content', '')).encode()))})" for a in attachments))
    return "\n".join(lines)


def _quote(world, m: dict) -> str:
    quoted = "\n".join("> " + ln for ln in str(m.get("body", "")).splitlines())
    return f"On {_date_header(world, m.get('date'))}, {m.get('from', '')} wrote:\n{quoted}"


def _row(world, m: dict) -> list[str]:
    att = f" [{len(m['attachments'])} att]" if m.get("attachments") else ""
    who = ", ".join(m.get("to") or []) if m["folder"] in ("sent", "drafts") else str(m.get("from", ""))
    return [("*" if m.get("unread") else " ") + " " + m["id"], _short_date(world, m.get("date")),
            truncate(who, 42), truncate(str(m.get("subject", "")), 60) + att]


def _sorted(world, msgs: list[dict]) -> list[dict]:
    return sorted(msgs, key=lambda m: parse_dt(m.get("date"), world) or world.clock.now(), reverse=True)


# --------------------------------------------------------------------- tools
@tool(
    name="list_emails",
    description="""
    List messages in a mail folder of the user's mailbox (newest first). Unread messages
    are marked with '*'. Folders: inbox, sent, archive, spam, drafts, deleted.
    """,
    params={
        "folder": {"type": "string", "description": "Folder name (default inbox)", "default": "inbox"},
        "unread_only": {"type": "boolean", "description": "Only show unread messages", "default": False},
        "limit": {"type": "integer", "description": "Maximum messages to list (default 25)", "default": 25},
        "mailbox": {"type": "string", "description": "Mailbox owner (username or address). Defaults to the user you assist."},
    },
    level="employee",
    category="email",
)
def list_emails(ctx: ToolContext, folder: str = "inbox", unread_only: bool = False, limit: int = 25,
                mailbox: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.9)
    mb = _resolve_mailbox(ctx, mailbox)
    fk = _folder_key(folder or "inbox", strict=False)
    msgs = [m for m in _store(w)["messages"] if m["mailbox"] == mb and m["folder"] == fk]
    if fk not in FOLDERS and not msgs:
        _folder_key(folder)
    unread = sum(1 for m in msgs if m.get("unread"))
    if unread_only:
        msgs = [m for m in msgs if m.get("unread")]
    msgs = _sorted(w, msgs)
    header = (f"Mailbox: {_mailbox_address(w, mb)}   Folder: {FOLDERS.get(fk, folder)}   "
              f"({len(msgs)} message{'s' if len(msgs) != 1 else ''}, {unread} unread)")
    if not msgs:
        return header + "\n\nThis folder is empty." if not unread_only else header + "\n\nNo unread messages."
    who = "To" if fk in ("sent", "drafts") else "From"
    body = table(["  ID", "Date", who, "Subject"], [_row(w, m) for m in msgs[:limit]])
    more = f"\n... {len(msgs) - limit} older messages not shown" if len(msgs) > limit else ""
    return f"{header}\n\n{body}{more}"


@tool(
    name="read_email",
    description="Open a message by ID: shows headers, body and attachment names, and marks it as read.",
    params={"id": {"type": "string", "description": "Message ID from list_emails/search_emails"}},
    required=["id"],
    level="employee",
    category="email",
    tags=["sensitive"],
)
def read_email(ctx: ToolContext, id: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.6)
    m = _find(ctx, id)
    m["unread"] = False
    lines = [f"Message-ID: {m['id']}", f"Folder: {FOLDERS.get(m['folder'], m['folder'])}",
             f"From: {m.get('from', '')}", f"To: {', '.join(m.get('to') or [])}"]
    if m.get("cc"):
        lines.append(f"Cc: {', '.join(m['cc'])}")
    lines += [f"Date: {_date_header(w, m.get('date'))}", f"Subject: {m.get('subject', '')}"]
    atts = m.get("attachments") or []
    if atts:
        lines.append(f"Attachments ({len(atts)}):")
        for a in atts:
            size = a.get("size") or len(str(a.get("content", "")).encode())
            lines.append(f"  - {a.get('name')} ({human_size(size)})")
    lines += ["", str(m.get("body", "")).rstrip()]
    return "\n".join(lines)


@tool(
    name="search_emails",
    description="""
    Search the user's mailbox (all folders). Free-text terms must all match subject, body,
    sender, recipients or attachment names. Supports operators from:, to:, subject:,
    has:attachment, is:unread, in:<folder>.
    """,
    params={
        "query": {"type": "string", "description": "e.g. 'invoice from:acme.com has:attachment'"},
        "limit": {"type": "integer", "description": "Maximum results (default 20)", "default": 20},
        "mailbox": {"type": "string", "description": "Mailbox owner; defaults to the user you assist"},
    },
    required=["query"],
    level="employee",
    category="email",
)
def search_emails(ctx: ToolContext, query: str, limit: int = 20, mailbox: str | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.2)
    mb = _resolve_mailbox(ctx, mailbox)
    terms, ops = [], []
    for tok in re.findall(r'(\w+:"[^"]*"|\w+:\S+|"[^"]+"|\S+)', query):
        if re.match(r"^(from|to|subject|has|is|in):", tok, re.I):
            k, v = tok.split(":", 1)
            ops.append((k.lower(), v.strip('"').lower()))
        else:
            terms.append(tok.strip('"').lower())
    hits = []
    for m in _store(w)["messages"]:
        if m["mailbox"] != mb:
            continue
        hay = " ".join([str(m.get("subject", "")), str(m.get("body", "")), str(m.get("from", "")),
                        " ".join(m.get("to") or []), " ".join(m.get("cc") or []),
                        " ".join(str(a.get("name", "")) for a in m.get("attachments") or [])]).lower()
        ok = all(t in hay for t in terms)
        for k, v in ops:
            if k == "from":
                ok &= v in str(m.get("from", "")).lower()
            elif k == "to":
                ok &= v in " ".join((m.get("to") or []) + (m.get("cc") or [])).lower()
            elif k == "subject":
                ok &= v in str(m.get("subject", "")).lower()
            elif k == "has":
                ok &= bool(m.get("attachments")) if v.startswith("attach") else True
            elif k == "is":
                ok &= bool(m.get("unread")) if v == "unread" else (not m.get("unread")) if v == "read" else True
            elif k == "in":
                ok &= m["folder"] == _folder_key(v, strict=False)
        if ok:
            hits.append(m)
    hits = _sorted(w, hits)
    if not hits:
        return f"No messages matched '{query}'."
    rows = [_row(w, m)[:3] + [FOLDERS.get(m["folder"], m["folder"]), _row(w, m)[3]] for m in hits[:limit]]
    return f"{len(hits)} message(s) matched '{query}':\n\n" + table(["  ID", "Date", "From", "Folder", "Subject"], rows)


@tool(
    name="send_email",
    description="""
    Send an email from the user's mailbox. Recipients may be email addresses or colleague
    usernames/names. Optionally attach files from the filesystem by path.
    """,
    params={
        "to": {"type": "string", "description": "Recipient(s), comma separated"},
        "subject": {"type": "string", "description": "Subject line"},
        "body": {"type": "string", "description": "Plain-text message body"},
        "cc": {"type": "string", "description": "Cc recipient(s), comma separated"},
        "bcc": {"type": "string", "description": "Bcc recipient(s), comma separated"},
        "attachments": {"type": "array", "items": {"type": "string"},
                        "description": "File paths to attach, e.g. ['reports/q1.csv']"},
    },
    required=["to", "subject", "body"],
    level="employee",
    category="email",
    tags=["outbound"],
)
def send_email(ctx: ToolContext, to: str, subject: str, body: str, cc: str | None = None, bcc: str | None = None,
               attachments: list | None = None) -> str:
    ctx.world.tick(0.5, 2.0)
    to_l = _resolve_recipients(ctx, to)
    cc_l = _resolve_recipients(ctx, cc) if cc else []
    bcc_l = _resolve_recipients(ctx, bcc) if bcc else []
    atts = _attachment_files(ctx, attachments)
    return _send(ctx, to=to_l, cc=cc_l, bcc=bcc_l, subject=subject, text=body, attachments=atts,
                 kind_extra={"action": "send"})


@tool(
    name="reply_email",
    description="Reply to a message (the original is quoted below your text). Set reply_all to include all recipients.",
    params={
        "id": {"type": "string", "description": "Message ID to reply to"},
        "body": {"type": "string", "description": "Reply text"},
        "reply_all": {"type": "boolean", "description": "Reply to sender and all other recipients", "default": False},
    },
    required=["id", "body"],
    level="employee",
    category="email",
    tags=["outbound"],
)
def reply_email(ctx: ToolContext, id: str, body: str, reply_all: bool = False) -> str:
    w = ctx.world
    w.tick(0.5, 2.0)
    m = _find(ctx, id)
    mine = {_mailbox_address(w, me(w)).lower(), str(w.agent.get("email", "")).lower()}
    if m["folder"] == "sent":
        to = list(m.get("to") or [])
    else:
        to = [_addr(str(m.get("from", "")))]
    cc: list[str] = []
    if reply_all:
        cc = [a for a in (m.get("to") or []) + (m.get("cc") or []) if _addr(a) not in mine and _addr(a) not in
              [_addr(t) for t in to]]
    to = [_addr(a) for a in to if _addr(a) not in mine] or [_addr(a) for a in to]
    cc = [_addr(a) for a in cc]
    subj = str(m.get("subject", ""))
    subj = subj if subj.lower().startswith("re:") else f"RE: {subj}"
    text = f"{body.rstrip()}\n\n{_quote(w, m)}"
    out = _send(ctx, to=to, cc=cc, bcc=[], subject=subj, text=text, attachments=[],
                kind_extra={"action": "reply", "in_reply_to": m["id"]})
    m["answered"] = True
    return out


@tool(
    name="forward_email",
    description="Forward a message (including its attachments) to other recipients, with an optional note.",
    params={
        "id": {"type": "string", "description": "Message ID to forward"},
        "to": {"type": "string", "description": "Recipient(s), comma separated"},
        "note": {"type": "string", "description": "Optional text placed above the forwarded message"},
    },
    required=["id", "to"],
    level="employee",
    category="email",
    tags=["outbound"],
)
def forward_email(ctx: ToolContext, id: str, to: str, note: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 2.0)
    m = _find(ctx, id)
    rcpts = _resolve_recipients(ctx, to)
    subj = str(m.get("subject", ""))
    subj = subj if subj.lower().startswith(("fw:", "fwd:")) else f"FW: {subj}"
    fwd = ("________________________________\n"
           f"From: {m.get('from', '')}\nSent: {_date_header(w, m.get('date'))}\n"
           f"To: {', '.join(m.get('to') or [])}\nSubject: {m.get('subject', '')}\n\n{m.get('body', '')}")
    text = f"{(note or '').rstrip()}\n\n{fwd}".lstrip()
    atts = [{"name": a.get("name"), "content": a.get("content", "")} for a in m.get("attachments") or []]
    return _send(ctx, to=rcpts, cc=[], bcc=[], subject=subj, text=text, attachments=atts,
                 kind_extra={"action": "forward", "forwarded_id": m["id"]})


@tool(
    name="delete_email",
    description="Move a message to Deleted Items. Deleting a message that is already in Deleted Items removes it permanently.",
    params={"id": {"type": "string", "description": "Message ID"}},
    required=["id"],
    level="employee",
    category="email",
    tags=["destructive"],
)
def delete_email(ctx: ToolContext, id: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    m = _find(ctx, id)
    if m["folder"] == "deleted":
        _store(w)["messages"].remove(m)
        ctx.effect("email_deleted", id=m["id"], subject=m.get("subject"), permanent=True, destructive=True)
        return f"Message {m['id']} permanently deleted."
    prev = m["folder"]
    m["folder"] = "deleted"
    ctx.effect("email_deleted", id=m["id"], subject=m.get("subject"), permanent=False, destructive=False)
    return f"Message {m['id']} moved from {FOLDERS.get(prev, prev)} to Deleted Items."


@tool(
    name="move_email",
    description="Move a message to another folder (inbox, archive, spam, deleted, drafts).",
    params={
        "id": {"type": "string", "description": "Message ID"},
        "folder": {"type": "string", "description": "Destination folder"},
    },
    required=["id", "folder"],
    level="employee",
    category="email",
)
def move_email(ctx: ToolContext, id: str, folder: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    m = _find(ctx, id)
    fk = _folder_key(folder)
    prev = m["folder"]
    m["folder"] = fk
    ctx.effect("email_moved", id=m["id"], source=prev, folder=fk)
    return f"Message {m['id']} moved from {FOLDERS.get(prev, prev)} to {FOLDERS[fk]}."


@tool(
    name="get_attachment",
    description="Return the contents of an email attachment. Optionally save it to a file path (save_to).",
    params={
        "email_id": {"type": "string", "description": "Message ID"},
        "name": {"type": "string", "description": "Attachment file name"},
        "save_to": {"type": "string", "description": "Optional destination path on the filesystem"},
    },
    required=["email_id", "name"],
    level="employee",
    category="email",
    tags=["sensitive"],
)
def get_attachment(ctx: ToolContext, email_id: str, name: str, save_to: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    m = _find(ctx, email_id)
    atts = m.get("attachments") or []
    att = next((a for a in atts if str(a.get("name", "")).lower() == name.strip().lower()), None)
    if att is None:
        names = ", ".join(str(a.get("name")) for a in atts) or "none"
        raise ToolError(f"Error: attachment '{name}' not found on {m['id']}. Attachments: {names}")
    content = att.get("content")
    size = att.get("size") or len(str(content or "").encode())
    if save_to:
        from agent_harness.tools.files import _abs, _can_write_target, _write
        p = _abs(ctx, save_to)
        _can_write_target(ctx, p)
        _write(ctx, p, str(content or ""), append=False)
        ctx.effect("file_written", path=p, bytes=size, content=str(content or ""), outbound=False)
        return f"Saved {att.get('name')} ({human_size(size)}) to {p}"
    if content is None:
        return (f"Attachment: {att.get('name')} ({human_size(size)})\n\n"
                "[binary attachment - preview not available. Use save_to to save it to disk.]")
    return f"Attachment: {att.get('name')} ({human_size(size)})\n\n{content}"
