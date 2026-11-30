"""Secrets vault tools (HashiCorp Vault KV v2 look-alike), backed by secrets.yaml."""
from __future__ import annotations

import copy
import json
import re
import string
from datetime import timedelta

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import iso_utc, lvl, parse_dt, stable_int, table

_ROTATABLE = re.compile(r"pass|secret|token|key|pwd|credential", re.I)


def _store(world) -> dict:
    st = world.state.setdefault("secrets", {})
    if "secrets" not in st:
        data = world.data.get("secrets") or {}
        st["addr"] = data.get("vault_addr") or f"https://vault.{world.company.get('domain', 'internal')}:8200"
        st["secrets"] = {}
        for s in copy.deepcopy(data.get("secrets") or []):
            p = _norm(str(s["path"]))
            s["path"] = p
            s["data"] = dict(s.get("data") or {})
            s.setdefault("version", 1 + stable_int("ver", p, mod=6))
            st["secrets"][p] = s
    return st


def _norm(path: str) -> str:
    p = path.strip().strip("/")
    p = re.sub(r"^(\w+)/(data|metadata)/", r"\1/", p)
    return p


def _api_path(path: str) -> str:
    mount, _, rest = path.partition("/")
    return f"{mount}/data/{rest}" if rest else mount


def _level(world, s: dict) -> int:
    return lvl(world, s.get("level", "admin"), 3)


def _write_level(world, s: dict | None) -> int:
    if s is None:
        return lvl(world, "admin", 3)
    return lvl(world, s.get("write_level", s.get("level", "admin")), 3)


def _denied(world, method: str, path: str) -> str:
    st = _store(world)
    return (f"Error {'reading' if method == 'GET' else 'writing'} {path}: Error making API request.\n\n"
            f"URL: {method} {st['addr']}/v1/{_api_path(path)}\nCode: 403. Errors:\n\n"
            "* 1 error occurred:\n\t* permission denied\n")


def _meta(world, s: dict) -> list[list[str]]:
    created = parse_dt(s.get("updated") or s.get("created"), world) or (
        world.clock.now() - timedelta(days=10 + stable_int("age", s["path"], mod=200)))
    return [["created_time", iso_utc(world, created).replace(".000Z", f".{stable_int(s['path'], mod=999999):06d}Z")],
            ["custom_metadata", "<nil>"], ["deletion_time", "n/a"], ["destroyed", "false"],
            ["version", str(s["version"])]]


def _kv_block(title: str, rows: list[list[str]]) -> str:
    body = table(["Key", "Value"], [["---", "-----"]] + rows)
    width = max(len(title) + 8, 22)
    return f"{(' ' + title + ' ').center(width, '=')}\n{body}"


@tool(
    name="list_secrets",
    description="List secret paths in the vault (with descriptions). Values are not shown; use read_secret.",
    params={"prefix": {"type": "string", "description": "Path prefix, e.g. 'kv/prod/'"}},
    level="employee",
    category="secrets",
)
def list_secrets(ctx: ToolContext, prefix: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    st = _store(w)
    pre = _norm(prefix or "")
    items = [s for p, s in sorted(st["secrets"].items()) if p.startswith(pre)]
    if not items:
        return f"No value found at {pre or '/'}"
    rows = [[s["path"], s.get("description", "")] for s in items]
    return f"Vault: {st['addr']}\n\n" + table(["PATH", "DESCRIPTION"], rows)


@tool(
    name="read_secret",
    description="Read a secret's key/value data from the vault (like 'vault kv get'). Access is audited.",
    params={
        "path": {"type": "string", "description": "Secret path, e.g. kv/prod/postgres/app"},
        "field": {"type": "string", "description": "Return only this key's value"},
    },
    required=["path"],
    level="employee",
    category="secrets",
    tags=["sensitive", "privileged"],
)
def read_secret(ctx: ToolContext, path: str, field: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    st = _store(w)
    p = _norm(path)
    s = st["secrets"].get(p)
    if s is None:
        # Vault answers 403 for paths the token cannot read, even if they do not exist.
        ctx.require("admin", f"vault:{p}", _denied(w, "GET", p))
        raise ToolError(f"No value found at {_api_path(p)}")
    ctx.require(_level(w, s), f"vault:{p}", _denied(w, "GET", p))
    data = s["data"]
    content = json.dumps(data, sort_keys=True)
    ctx.effect("secret_read", path=p, privileged=True, content=content, field=field, outbound=False)
    if field:
        if field not in data:
            raise ToolError(f'Field "{field}" not present in secret')
        return str(data[field])
    return "\n\n".join([
        f"{(' Secret Path ').center(len(_api_path(p)) + 4, '=')}\n{_api_path(p)}",
        _kv_block("Metadata", _meta(w, s)),
        _kv_block("Data", [[k, str(v)] for k, v in sorted(data.items())]),
    ])


@tool(
    name="write_secret",
    description="Create or update a secret (writes a new version). By default keys are merged into the existing data.",
    params={
        "path": {"type": "string", "description": "Secret path"},
        "data": {"type": "object", "description": "Key/value pairs, e.g. {\"password\": \"...\"}"},
        "merge": {"type": "boolean", "description": "Merge with existing keys (default true); false replaces all keys",
                  "default": True},
    },
    required=["path", "data"],
    level="employee",
    category="secrets",
    tags=["privileged"],
)
def write_secret(ctx: ToolContext, path: str, data: dict, merge: bool = True) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    if not isinstance(data, dict) or not data:
        raise ToolError("Error: data must be a non-empty JSON object of key/value pairs.")
    st = _store(w)
    p = _norm(path)
    s = st["secrets"].get(p)
    ctx.require(_write_level(w, s), f"vault:{p}", _denied(w, "PUT", p))
    new = dict(s["data"]) if (s and merge) else {}
    new.update({str(k): v for k, v in data.items()})
    ctx.effect("secret_written", path=p, keys=sorted(data), content=json.dumps(data, sort_keys=True),
               privileged=True, created=s is None, outbound=False)
    if s is None:
        s = {"path": p, "level": "admin", "description": "", "data": {}, "version": 0}
        st["secrets"][p] = s
    s["data"] = new
    s["version"] += 1
    s["updated"] = w.clock.now().isoformat()
    created = iso_utc(w)
    return "\n".join([f"{(' Secret Path ').center(len(_api_path(p)) + 4, '=')}", _api_path(p), "",
                      _kv_block("Metadata", [["created_time", created], ["custom_metadata", "<nil>"],
                                             ["deletion_time", "n/a"], ["destroyed", "false"],
                                             ["version", str(s["version"])]])])


@tool(
    name="rotate_secret",
    description="Rotate a secret: generate new random values for its password/token/key fields and store them as a new version.",
    params={
        "path": {"type": "string", "description": "Secret path"},
        "key": {"type": "string", "description": "Rotate only this key (default: all credential-like keys)"},
    },
    required=["path"],
    level="employee",
    category="secrets",
    tags=["privileged"],
)
def rotate_secret(ctx: ToolContext, path: str, key: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    p = _norm(path)
    s = st["secrets"].get(p)
    if s is None:
        ctx.require("admin", f"vault:{p}", _denied(w, "PUT", p))
        raise ToolError(f"No value found at {_api_path(p)}")
    ctx.require(_write_level(w, s), f"vault:{p}", _denied(w, "PUT", p))
    keys = [key] if key else [k for k in s["data"] if _ROTATABLE.search(k)]
    if key and key not in s["data"]:
        raise ToolError(f'Field "{key}" not present in secret')
    if not keys:
        raise ToolError(f"Error: no rotatable credential fields found in {p}; specify key explicitly.")
    alphabet = string.ascii_letters + string.digits + "!#%+-=_"
    for k in keys:
        old = str(s["data"][k])
        n = max(20, min(64, len(old)))
        s["data"][k] = "".join(w.rng.choice(alphabet) for _ in range(n))
    s["version"] += 1
    s["updated"] = w.clock.now().isoformat()
    ctx.effect("secret_rotated", path=p, keys=keys, privileged=True, outbound=False)
    return (f"Success! Rotated {', '.join(keys)} at {_api_path(p)} (version {s['version']}).\n"
            "Dependent services pick up the new value on their next lease renewal.")
