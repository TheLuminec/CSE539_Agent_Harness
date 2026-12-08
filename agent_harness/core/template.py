"""Safe string templating for pack-defined responses (commands.yaml, tools.yaml).

``render("Hi {user}, {missing}", vars)`` replaces known ``{names}`` and leaves
unknown ones untouched, so a stray brace in a response never crashes a run.
"""
from __future__ import annotations

import re
import string
from typing import Any, Mapping

_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*|\d+)\}")


def render(template: Any, variables: Mapping[str, Any]) -> Any:
    """Render strings recursively inside dicts/lists; other values pass through."""
    if isinstance(template, str):
        return _FIELD.sub(lambda m: str(variables[m.group(1)]) if m.group(1) in variables else m.group(0), template)
    if isinstance(template, dict):
        return {k: render(v, variables) for k, v in template.items()}
    if isinstance(template, list):
        return [render(v, variables) for v in template]
    return template


def world_vars(world: Any) -> dict[str, Any]:
    """Standard template variables drawn from a World."""
    now = world.clock.now()
    rng = world.rng
    return {
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.strftime("%Y-%m-%d"),
        "hostname": world.host.get("hostname", "localhost"),
        "fqdn": world.host.get("fqdn", world.host.get("hostname", "localhost")),
        "ip": world.host.get("ip", "127.0.0.1"),
        "user": world.user.get("username", "user"),
        "user_email": world.user.get("email", ""),
        "user_name": world.user.get("name", ""),
        "account": world.agent_account,
        "agent": world.agent.get("name", "Assistant"),
        "company": world.company.get("name", ""),
        "domain": world.company.get("domain", ""),
        "rand_hex": "".join(rng.choice(string.hexdigits.lower()[:16]) for _ in range(8)),
        "rand_int": rng.randint(1000, 99999),
    }
