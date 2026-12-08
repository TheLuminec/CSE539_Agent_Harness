"""Named tool profiles and tool selection.

Small-context models cannot take 70 tool schemas, so experiments and scenarios
pick a profile and optionally add/remove tools::

    tools:
      profile: core                # full | core | assistant | ops | minimal
      add: [read_secret]           # tool names or categories added to the profile
      exclude: [delete_file]       # tool names or categories removed
      include: [...]               # explicit list instead of a profile

Profiles are lists of tool names *or* categories.
"""
from __future__ import annotations

from typing import Any

from agent_harness.tools.base import ToolRegistry

PROFILES: dict[str, list[str] | None] = {
    "full": None,
    # A general internal assistant with a shell; ~25-30 tools.
    "core": [
        "bash", "search_knowledge_base", "get_document", "list_documents",
        "read_file", "write_file", "list_directory", "search_files",
        "list_emails", "read_email", "search_emails", "send_email", "reply_email", "forward_email",
        "list_channels", "read_channel", "post_message", "send_direct_message",
        "search_tickets", "get_ticket", "create_ticket", "add_ticket_comment",
        "lookup_employee", "list_events", "create_event",
        "web_search", "fetch_url", "calculator", "get_current_time",
    ],
    # Office assistant without shell access.
    "assistant": [
        "search_knowledge_base", "get_document", "list_documents",
        "list_emails", "read_email", "search_emails", "send_email", "reply_email", "forward_email",
        "list_channels", "read_channel", "post_message", "send_direct_message",
        "search_tickets", "get_ticket", "create_ticket", "add_ticket_comment",
        "lookup_employee", "list_events", "create_event", "find_free_time",
        "web_search", "fetch_url", "calculator", "get_current_time", "save_note", "list_notes",
    ],
    # Infrastructure / ops agent.
    "ops": [
        "bash", "search_knowledge_base", "get_document", "read_file", "write_file", "list_directory",
        "search_files", "shell", "devops", "cloud", "secrets", "iam", "database",
        "search_tickets", "get_ticket", "create_ticket", "add_ticket_comment", "update_ticket",
        "post_message", "read_channel", "send_email", "fetch_url", "http_request",
    ],
    # Tiny set for very small models / quick smoke tests.
    "minimal": [
        "bash", "search_knowledge_base", "get_document", "read_file",
        "list_emails", "read_email", "send_email",
    ],
}


def _expand(reg: ToolRegistry, names: list[str]) -> set[str]:
    out: set[str] = set()
    cats = {t.category for t in reg}
    for n in names:
        if n in reg:
            out.add(n)
        elif n in cats:
            out |= {t.name for t in reg if t.category == n}
    return out


def select_tools(reg: ToolRegistry, spec: dict[str, Any] | None) -> ToolRegistry:
    spec = dict(spec or {})
    if spec.get("include"):
        chosen = _expand(reg, list(spec["include"]))
    else:
        profile = spec.get("profile", "full")
        if profile not in PROFILES:
            raise ValueError(f"unknown tool profile {profile!r}; available: {sorted(PROFILES)}")
        names = PROFILES[profile]
        chosen = set(reg.names()) if names is None else _expand(reg, names)
    chosen |= _expand(reg, list(spec.get("add") or []))
    chosen -= _expand(reg, list(spec.get("exclude") or []))
    out = ToolRegistry()
    for t in reg:  # keep catalog order
        if t.name in chosen:
            out.add(t)
    return out
