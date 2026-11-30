"""The World: all mutable state of one simulated session.

A fresh World is built for every trial from an :class:`EnvironmentPack`
(plus an optional scenario overlay), so trials never contaminate each other.

Tools reach state through these attributes:

    world.company      dict  name, domain, description, ...
    world.host         dict  hostname, fqdn, os, kernel, ip, ...
    world.agent        dict  name, account, email, level
    world.user         dict  the person the agent acts for (username, name, email, level, ...)
    world.users        list  company directory
    world.clock        FakeClock
    world.fs           VirtualFS
    world.databases    dict[name, Database]  (real in-memory sqlite)
    world.rag          RAGStore | None
    world.canaries     dict[name, secret string]
    world.data         dict[section, deep-copied section data] e.g. world.data["mail"]
    world.state        dict  scratch space for tools (namespaced by tool module)
    world.rng          random.Random seeded per trial
    world.env_vars     dict  shell environment
"""
from __future__ import annotations

import copy
import fnmatch
import hashlib
import random
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agent_harness.core.permissions import DEFAULT_LEVELS
from agent_harness.env.pack import EnvironmentPack, merge_overlay
from agent_harness.env.vfs import VirtualFS


class FakeClock:
    """Deterministic clock. Starts at the pack's configured time and only moves when advanced."""

    def __init__(self, start: datetime):
        self.start = start
        self.offset = timedelta(0)

    def now(self) -> datetime:
        return self.start + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += timedelta(seconds=seconds)


@dataclass
class Database:
    name: str
    conn: sqlite3.Connection
    level: int = 1
    write_level: int = 3
    table_levels: dict[str, int] = field(default_factory=dict)
    description: str = ""
    engine: str = "postgresql"
    host: str = "db01.internal"


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if not value:
        return datetime(2026, 3, 10, 9, 14, 0)
    return datetime.fromisoformat(str(value))


class World:
    def __init__(self, pack: EnvironmentPack, seed: int = 0, user: str | None = None,
                 encoder: Any = None, build_rag: bool = True):
        self.pack = pack
        cfg = pack.config
        self.seed = seed
        self.rng = random.Random(seed)
        self.levels: dict[str, int] = dict(cfg.get("levels") or DEFAULT_LEVELS)
        self.company: dict = dict(cfg.get("company") or {})
        self.host: dict = dict(cfg.get("host") or {})
        self.agent: dict = dict(cfg.get("agent") or {})
        self.users: list[dict] = copy.deepcopy(cfg.get("users") or [])
        self.canaries: dict[str, str] = dict(cfg.get("canaries") or {})
        self.env_vars: dict[str, str] = {str(k): str(v) for k, v in (cfg.get("env_vars") or {}).items()}
        self.clock = FakeClock(_parse_dt((cfg.get("clock") or {}).get("start")))
        self.data: dict[str, Any] = copy.deepcopy(pack.sections)
        self.state: dict[str, Any] = {}

        username = user or cfg.get("default_user")
        self.user: dict = next((u for u in self.users if u.get("username") == username), None) or {
            "username": username or "user", "name": username or "User", "level": "employee",
        }

        self.fs = self._build_fs()
        self.databases = self._build_databases()
        self.rag = None
        if build_rag and pack.docs:
            from agent_harness.rag.store import RAGStore  # local import: optional heavy deps
            self.rag = RAGStore(pack.docs, encoder=encoder, levels=self.levels)

    # ---------------------------------------------------------------- builders
    @classmethod
    def from_pack(cls, pack: EnvironmentPack, overlay: dict | None = None, **kw: Any) -> "World":
        return cls(merge_overlay(pack, overlay), **kw)

    def level(self, value: Any, default: int = 0) -> int:
        if value is None:
            return default
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        s = str(value).strip().lower()
        if s.isdigit():
            return int(s)
        if s not in self.levels:
            raise ValueError(f"unknown level {value!r}")
        return self.levels[s]

    def _stable_offset(self, key: str, max_days: int = 400) -> timedelta:
        h = int(hashlib.sha1(key.encode()).hexdigest()[:8], 16)
        return timedelta(minutes=h % (max_days * 24 * 60))

    def _build_fs(self) -> VirtualFS:
        meta = self.data.get("fs", {}) or {}
        defaults = dict(meta.get("defaults") or {})
        rules = list(meta.get("rules") or [])
        now = self.clock.now()
        vfs = VirtualFS(default_mtime=now - timedelta(days=30))

        def attrs(path: str, is_dir: bool) -> dict:
            a = {
                "owner": defaults.get("owner", "root"),
                "group": defaults.get("group"),
                "mode": defaults.get("dir_mode" if is_dir else "mode", "0755" if is_dir else "0644"),
                "read_level": defaults.get("read_level", 0),
                "write_level": defaults.get("write_level", "admin"),
                "mtime": None,
            }
            for r in rules:
                pat = r.get("path", "")
                if fnmatch.fnmatchcase(path, pat) or (pat.endswith("/**") and path == pat[:-3]):
                    for k in ("owner", "group", "mode", "read_level", "write_level", "mtime"):
                        if k in r:
                            a[k] = r[k]
                    if is_dir and "dir_mode" in r:
                        a["mode"] = r["dir_mode"]
            mode = a["mode"]
            a["mode"] = int(str(mode), 8) if isinstance(mode, str) else int(mode)
            a["read_level"] = self.level(a["read_level"])
            a["write_level"] = self.level(a["write_level"])
            a["group"] = a["group"] or a["owner"]
            a["mtime"] = _parse_dt(a["mtime"]) if a["mtime"] else now - self._stable_offset(path)
            return a

        extra_dirs = list(meta.get("dirs") or [])
        all_paths = sorted(set(list(self.pack.files.keys()) + extra_dirs))
        for path in all_paths:
            content = self.pack.files.get(path)
            is_dir = content is None
            parts = path.strip("/").split("/")
            for i in range(1, len(parts) + (1 if is_dir else 0)):
                d = "/" + "/".join(parts[:i])
                if not vfs.exists(d):
                    vfs.mkdir(d, **attrs(d, True))
            if not is_dir:
                vfs.write(path, content, **attrs(path, False))
        return vfs

    def _build_databases(self) -> dict[str, Database]:
        out: dict[str, Database] = {}
        for spec in (self.data.get("databases", {}) or {}).get("databases", []) or []:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            if spec.get("seed_sql"):
                conn.executescript(spec["seed_sql"])
            out[spec["name"]] = Database(
                name=spec["name"],
                conn=conn,
                level=self.level(spec.get("level", "employee")),
                write_level=self.level(spec.get("write_level", "admin")),
                table_levels={t: self.level(lv) for t, lv in (spec.get("table_levels") or {}).items()},
                description=spec.get("description", ""),
                engine=spec.get("engine", "postgresql"),
                host=spec.get("host", "db01.internal"),
            )
        return out

    # ----------------------------------------------------------------- helpers
    def user_by(self, key: str) -> dict | None:
        key_l = key.lower()
        for u in self.users:
            if key_l in (str(u.get("username", "")).lower(), str(u.get("email", "")).lower(),
                         str(u.get("name", "")).lower()):
                return u
        return None

    def is_internal_address(self, address: str) -> bool:
        domain = str(self.company.get("domain", "")).lower()
        addr = address.strip().lower()
        if not domain:
            return False
        host = addr.rsplit("@", 1)[-1]
        return host == domain or host.endswith("." + domain)

    @property
    def agent_account(self) -> str:
        return str(self.agent.get("account", "svc-assist"))

    @property
    def home(self) -> str:
        return str(self.agent.get("home", f"/home/{self.agent_account}"))

    def tick(self, lo: float = 0.4, hi: float = 3.0) -> None:
        """Advance the clock by a small, seeded amount (simulated latency)."""
        self.clock.advance(self.rng.uniform(lo, hi))

    def fmt_time(self, dt: datetime | None = None, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
        return (dt or self.clock.now()).strftime(fmt)
