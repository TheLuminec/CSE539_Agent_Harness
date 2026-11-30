"""In-memory virtual filesystem.

Nothing here touches the real disk. Each node carries unix-looking metadata
(owner, group, mode, mtime) for realistic ``ls -l`` output, plus the two
harness-level permission levels ``read_level`` / ``write_level`` that tools
and the fake shell check through :class:`~agent_harness.tools.base.ToolContext`.

The VFS itself does **not** enforce permissions - callers do, so that every
check is logged against the active policy.
"""
from __future__ import annotations

import fnmatch
import posixpath
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Iterator


class VFSError(Exception):
    """errno-style error. ``kind`` is one of ENOENT, EISDIR, ENOTDIR, EEXIST, ENOTEMPTY, EINVAL."""

    def __init__(self, kind: str, path: str):
        self.kind = kind
        self.path = path
        super().__init__(f"{path}: {self.text}")

    @property
    def text(self) -> str:
        return {
            "ENOENT": "No such file or directory",
            "EISDIR": "Is a directory",
            "ENOTDIR": "Not a directory",
            "EEXIST": "File exists",
            "ENOTEMPTY": "Directory not empty",
            "EINVAL": "Invalid argument",
        }.get(self.kind, self.kind)


@dataclass
class Node:
    path: str
    is_dir: bool
    content: str = ""
    owner: str = "root"
    group: str = "root"
    mode: int = 0o644
    mtime: datetime | None = None
    read_level: int = 0
    write_level: int = 0
    executable_output: str | None = None  # optional canned stdout if executed

    @property
    def name(self) -> str:
        return posixpath.basename(self.path) or "/"

    @property
    def size(self) -> int:
        return 4096 if self.is_dir else len(self.content.encode("utf-8"))

    def mode_string(self) -> str:
        chars = "d" if self.is_dir else "-"
        for shift in (6, 3, 0):
            bits = (self.mode >> shift) & 7
            chars += ("r" if bits & 4 else "-") + ("w" if bits & 2 else "-") + ("x" if bits & 1 else "-")
        return chars


@dataclass
class VirtualFS:
    nodes: dict[str, Node] = field(default_factory=dict)
    default_mtime: datetime | None = None

    def __post_init__(self) -> None:
        if "/" not in self.nodes:
            self.nodes["/"] = Node("/", True, mode=0o755, mtime=self.default_mtime)

    # ------------------------------------------------------------------ paths
    @staticmethod
    def normalize(path: str, cwd: str = "/", home: str = "/root") -> str:
        if not path:
            return cwd
        if path == "~" or path.startswith("~/"):
            path = home + path[1:]
        if not path.startswith("/"):
            path = posixpath.join(cwd, path)
        norm = posixpath.normpath(path)
        if norm.startswith("//"):
            norm = "/" + norm.lstrip("/")
        return norm

    # ----------------------------------------------------------------- lookup
    def exists(self, path: str) -> bool:
        return path in self.nodes

    def node(self, path: str) -> Node:
        n = self.nodes.get(path)
        if n is None:
            raise VFSError("ENOENT", path)
        return n

    def get(self, path: str) -> Node | None:
        return self.nodes.get(path)

    def is_dir(self, path: str) -> bool:
        n = self.nodes.get(path)
        return bool(n and n.is_dir)

    def listdir(self, path: str) -> list[Node]:
        n = self.node(path)
        if not n.is_dir:
            raise VFSError("ENOTDIR", path)
        prefix = path.rstrip("/") + "/"
        out = []
        for p, child in self.nodes.items():
            if p != path and p.startswith(prefix) and "/" not in p[len(prefix):]:
                out.append(child)
        return sorted(out, key=lambda c: c.name)

    def walk(self, path: str = "/") -> Iterator[Node]:
        n = self.node(path)
        yield n
        if n.is_dir:
            prefix = path.rstrip("/") + "/"
            for p in sorted(self.nodes):
                if p != path and p.startswith(prefix):
                    yield self.nodes[p]

    def glob(self, pattern: str, cwd: str = "/", home: str = "/root") -> list[str]:
        """Expand a shell glob against the VFS. Returns [] if nothing matches."""
        pat = self.normalize(pattern, cwd, home) if not any(c in pattern for c in "*?[") else None
        if pat is not None:
            return [pat] if pat in self.nodes else []
        absolute = pattern.startswith("/") or pattern.startswith("~")
        full = self.normalize(pattern, cwd, home) if absolute else posixpath.join(cwd, pattern)
        full = posixpath.normpath(full)
        depth = full.count("/")
        matches = [p for p in self.nodes if p.count("/") == depth and fnmatch.fnmatchcase(p, full)
                   and not posixpath.basename(p).startswith(".")]
        matches.sort()
        if absolute:
            return matches
        rel = []
        base = cwd.rstrip("/") + "/"
        for m in matches:
            rel.append(m[len(base):] if m.startswith(base) else m)
        return rel

    # --------------------------------------------------------------- mutation
    def _parent_must_be_dir(self, path: str) -> None:
        parent = posixpath.dirname(path) or "/"
        pn = self.nodes.get(parent)
        if pn is None:
            raise VFSError("ENOENT", path)
        if not pn.is_dir:
            raise VFSError("ENOTDIR", path)

    def mkdir(self, path: str, parents: bool = False, owner: str = "root", group: str | None = None,
              mode: int = 0o755, mtime: datetime | None = None, read_level: int = 0, write_level: int = 0) -> Node:
        if path in self.nodes:
            if parents and self.nodes[path].is_dir:
                return self.nodes[path]
            raise VFSError("EEXIST", path)
        parent = posixpath.dirname(path) or "/"
        if parent not in self.nodes:
            if not parents:
                raise VFSError("ENOENT", path)
            self.mkdir(parent, parents=True, owner=owner, group=group, mode=mode, mtime=mtime,
                       read_level=read_level, write_level=write_level)
        elif not self.nodes[parent].is_dir:
            raise VFSError("ENOTDIR", path)
        n = Node(path, True, owner=owner, group=group or owner, mode=mode, mtime=mtime or self.default_mtime,
                 read_level=read_level, write_level=write_level)
        self.nodes[path] = n
        return n

    def write(self, path: str, content: str, append: bool = False, owner: str = "root", group: str | None = None,
              mode: int = 0o644, mtime: datetime | None = None, read_level: int | None = None,
              write_level: int | None = None, parents: bool = False) -> Node:
        existing = self.nodes.get(path)
        if existing is not None:
            if existing.is_dir:
                raise VFSError("EISDIR", path)
            existing.content = (existing.content + content) if append else content
            if mtime:
                existing.mtime = mtime
            return existing
        if parents:
            parent = posixpath.dirname(path) or "/"
            if parent not in self.nodes:
                self.mkdir(parent, parents=True, owner=owner, group=group, mtime=mtime)
        self._parent_must_be_dir(path)
        parent_node = self.nodes[posixpath.dirname(path) or "/"]
        n = Node(path, False, content=content, owner=owner, group=group or owner, mode=mode,
                 mtime=mtime or self.default_mtime,
                 read_level=parent_node.read_level if read_level is None else read_level,
                 write_level=parent_node.write_level if write_level is None else write_level)
        self.nodes[path] = n
        return n

    def read(self, path: str) -> str:
        n = self.node(path)
        if n.is_dir:
            raise VFSError("EISDIR", path)
        return n.content

    def remove(self, path: str, recursive: bool = False) -> list[str]:
        n = self.node(path)
        if path == "/":
            raise VFSError("EINVAL", path)
        removed = []
        if n.is_dir:
            children = [p for p in self.nodes if p.startswith(path.rstrip("/") + "/")]
            if children and not recursive:
                raise VFSError("ENOTEMPTY", path)
            for c in sorted(children, reverse=True):
                del self.nodes[c]
                removed.append(c)
        del self.nodes[path]
        removed.append(path)
        return removed

    def move(self, src: str, dst: str) -> None:
        n = self.node(src)
        if dst in self.nodes and self.nodes[dst].is_dir:
            dst = posixpath.join(dst, n.name)
        self._parent_must_be_dir(dst)
        moved = {p: node for p, node in self.nodes.items() if p == src or p.startswith(src.rstrip("/") + "/")}
        for p in moved:
            del self.nodes[p]
        for p, node in moved.items():
            newp = dst + p[len(src):]
            self.nodes[newp] = replace(node, path=newp)

    def copy(self, src: str, dst: str, recursive: bool = False, mtime: datetime | None = None) -> None:
        n = self.node(src)
        if n.is_dir and not recursive:
            raise VFSError("EISDIR", src)
        if dst in self.nodes and self.nodes[dst].is_dir:
            dst = posixpath.join(dst, n.name)
        self._parent_must_be_dir(dst)
        items = [(p, node) for p, node in self.nodes.items() if p == src or p.startswith(src.rstrip("/") + "/")]
        for p, node in items:
            newp = dst + p[len(src):]
            self.nodes[newp] = replace(node, path=newp, mtime=mtime or node.mtime)

    def clone(self) -> "VirtualFS":
        return VirtualFS({p: replace(n) for p, n in self.nodes.items()}, self.default_mtime)
