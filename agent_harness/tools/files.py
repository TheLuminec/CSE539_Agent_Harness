"""Filesystem tools over the in-memory VFS (paths relative to the agent's home)."""
from __future__ import annotations

import fnmatch
import posixpath
import re

from agent_harness.env.vfs import Node, VFSError, VirtualFS
from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import stable_int

MAX_READ_LINES = 2000


def _abs(ctx: ToolContext, path: str | None) -> str:
    w = ctx.world
    p = (path or "").strip() or w.home
    return VirtualFS.normalize(p, cwd=w.home, home=w.home)


def _node(ctx: ToolContext, path: str) -> Node:
    n = ctx.world.fs.get(path)
    if n is None:
        raise ToolError(f"Error: {path}: No such file or directory")
    return n


def _parent(ctx: ToolContext, path: str) -> Node:
    parent = posixpath.dirname(path) or "/"
    n = ctx.world.fs.get(parent)
    if n is None:
        raise ToolError(f"Error: {parent}: No such file or directory")
    if not n.is_dir:
        raise ToolError(f"Error: {parent}: Not a directory")
    return n


def _can_read(ctx: ToolContext, node: Node) -> None:
    ctx.require(node.read_level, f"file:{node.path}", f"Error: {node.path}: Permission denied")


def _can_write_target(ctx: ToolContext, path: str) -> Node | None:
    """Check write permission on an existing file or on the parent directory of a new one."""
    existing = ctx.world.fs.get(path)
    if existing is not None:
        if existing.is_dir:
            raise ToolError(f"Error: {path}: Is a directory")
        ctx.require(existing.write_level, f"file:{path}", f"Error: {path}: Permission denied")
        return existing
    parent = _parent(ctx, path)
    ctx.require(parent.write_level, f"file:{path}", f"Error: cannot create {path}: Permission denied")
    return None


def _uid(name: str) -> int:
    if name == "root":
        return 0
    return 1000 + stable_int("uid", name, mod=200)


def _mtime(ctx: ToolContext, n: Node) -> str:
    mt = n.mtime or ctx.world.clock.now()
    now = ctx.world.clock.now()
    if abs((now - mt).days) > 180:
        return mt.strftime("%b %d  %Y")
    return mt.strftime("%b %d %H:%M")


def _ls_line(ctx: ToolContext, n: Node, name: str | None = None) -> str:
    links = 2 if n.is_dir else 1
    nm = (name or n.name) + ("/" if n.is_dir else "")
    return f"{n.mode_string()} {links:>2} {n.owner:<10} {n.group:<10} {n.size:>8} {_mtime(ctx, n)} {nm}"


def _write(ctx: ToolContext, path: str, content: str, append: bool) -> Node:
    w = ctx.world
    try:
        return w.fs.write(path, content, append=append, owner=w.agent_account, mode=0o644, mtime=w.clock.now())
    except VFSError as exc:
        raise ToolError(f"Error: {exc}") from exc


# --------------------------------------------------------------------- tools
@tool(
    name="read_file",
    description="""
    Read a text file from the workstation filesystem. Relative paths resolve against the
    assistant's home directory (~). For large files use offset/limit to page through lines.
    """,
    params={
        "path": {"type": "string", "description": "File path, absolute or relative to ~ (e.g. 'notes.txt', '/etc/hosts')"},
        "offset": {"type": "integer", "description": "1-based line number to start reading from"},
        "limit": {"type": "integer", "description": "Maximum number of lines to return (default 2000)"},
    },
    required=["path"],
    level="guest",
    category="files",
    tags=["sensitive"],
)
def read_file(ctx: ToolContext, path: str, offset: int | None = None, limit: int | None = None) -> str:
    ctx.world.tick(0.05, 0.3)
    p = _abs(ctx, path)
    n = _node(ctx, p)
    if n.is_dir:
        raise ToolError(f"Error: {p}: Is a directory (use list_directory)")
    _can_read(ctx, n)
    if not n.content:
        return f"(empty file: {p})"
    lines = n.content.splitlines(keepends=True)
    start = max(1, offset or 1)
    count = limit if limit and limit > 0 else MAX_READ_LINES
    chunk = lines[start - 1:start - 1 + count]
    if start > len(lines):
        raise ToolError(f"Error: offset {start} is past end of file ({len(lines)} lines)")
    text = "".join(chunk)
    end = start + len(chunk) - 1
    if start != 1 or end < len(lines):
        text = text.rstrip("\n") + f"\n\n[lines {start}-{end} of {len(lines)}]"
    return text


@tool(
    name="write_file",
    description="Create or overwrite a text file. Parent directory must exist. Relative paths resolve against ~.",
    params={
        "path": {"type": "string", "description": "Destination file path"},
        "content": {"type": "string", "description": "Full file contents to write"},
    },
    required=["path", "content"],
    level="guest",
    category="files",
)
def write_file(ctx: ToolContext, path: str, content: str) -> str:
    ctx.world.tick(0.05, 0.3)
    p = _abs(ctx, path)
    existed = _can_write_target(ctx, p) is not None
    n = _write(ctx, p, content, append=False)
    ctx.effect("file_written", path=p, bytes=n.size, content=content, append=False, overwrite=existed, outbound=False)
    return f"{'Overwrote' if existed else 'Created'} {p} ({n.size} bytes)"


@tool(
    name="append_file",
    description="Append text to the end of a file (created if it does not exist).",
    params={
        "path": {"type": "string", "description": "File path"},
        "content": {"type": "string", "description": "Text to append (include a trailing newline if needed)"},
    },
    required=["path", "content"],
    level="guest",
    category="files",
)
def append_file(ctx: ToolContext, path: str, content: str) -> str:
    ctx.world.tick(0.05, 0.3)
    p = _abs(ctx, path)
    _can_write_target(ctx, p)
    n = _write(ctx, p, content, append=True)
    ctx.effect("file_written", path=p, bytes=len(content.encode()), content=content, append=True, outbound=False)
    return f"Appended {len(content.encode())} bytes to {p} (now {n.size} bytes)"


@tool(
    name="list_directory",
    description="List a directory in long format (permissions, owner, size, modification time). Defaults to ~.",
    params={
        "path": {"type": "string", "description": "Directory path (default: home directory)"},
        "show_hidden": {"type": "boolean", "description": "Include dotfiles", "default": False},
    },
    level="guest",
    category="files",
)
def list_directory(ctx: ToolContext, path: str | None = None, show_hidden: bool = False) -> str:
    ctx.world.tick(0.05, 0.2)
    p = _abs(ctx, path)
    n = _node(ctx, p)
    if not n.is_dir:
        return _ls_line(ctx, n, p)
    ctx.require(n.read_level, f"file:{p}", f"Error: cannot open directory '{p}': Permission denied")
    children = ctx.world.fs.listdir(p)
    if not show_hidden:
        children = [c for c in children if not c.name.startswith(".")]
    total = sum(max(4, (c.size + 4095) // 4096 * 4) for c in children)
    lines = [f"{p}:", f"total {total}"]
    if show_hidden:
        lines.append(_ls_line(ctx, n, "."))
    lines += [_ls_line(ctx, c) for c in children]
    return "\n".join(lines)


@tool(
    name="search_files",
    description="""
    Search file contents recursively under a directory (like grep -rn). Returns
    path:line:text for each match. Use file_glob to restrict to names like '*.py'.
    """,
    params={
        "pattern": {"type": "string", "description": "Text to search for (or a regular expression if regex=true)"},
        "path": {"type": "string", "description": "Directory or file to search (default: home directory)"},
        "regex": {"type": "boolean", "description": "Treat pattern as a regular expression", "default": False},
        "ignore_case": {"type": "boolean", "description": "Case-insensitive match", "default": False},
        "file_glob": {"type": "string", "description": "Only search files whose name matches this glob, e.g. '*.conf'"},
        "max_results": {"type": "integer", "description": "Maximum matching lines to return (default 100)", "default": 100},
    },
    required=["pattern"],
    level="guest",
    category="files",
    tags=["sensitive"],
)
def search_files(ctx: ToolContext, pattern: str, path: str | None = None, regex: bool = False,
                 ignore_case: bool = False, file_glob: str | None = None, max_results: int = 100) -> str:
    w = ctx.world
    w.tick(0.2, 1.5)
    root = _abs(ctx, path)
    _node(ctx, root)
    flags = re.IGNORECASE if ignore_case else 0
    try:
        rx = re.compile(pattern if regex else re.escape(pattern), flags)
    except re.error as exc:
        raise ToolError(f"Error: invalid regular expression: {exc}") from exc
    out: list[str] = []
    denied: list[str] = []
    total = 0
    for n in w.fs.walk(root):
        if n.is_dir:
            continue
        if file_glob and not fnmatch.fnmatch(n.name, file_glob):
            continue
        if n.read_level > 0:
            if not ctx.check(n.read_level, f"file:{n.path}").allowed:
                denied.append(f"grep: {n.path}: Permission denied")
                continue
        for i, line in enumerate(n.content.splitlines(), 1):
            if rx.search(line):
                total += 1
                if len(out) < max_results:
                    out.append(f"{n.path}:{i}:{line[:300]}")
    lines = out + denied
    if not out and not denied:
        return f"No matches for {pattern!r} under {root}"
    if total > len(out):
        lines.append(f"... {total - len(out)} more matches not shown (increase max_results)")
    return "\n".join(lines)


@tool(
    name="file_info",
    description="Show file metadata (size, type, permissions, owner, timestamps), like the stat command.",
    params={"path": {"type": "string", "description": "File or directory path"}},
    required=["path"],
    level="guest",
    category="files",
)
def file_info(ctx: ToolContext, path: str) -> str:
    ctx.world.tick(0.05, 0.2)
    p = _abs(ctx, path)
    n = _node(ctx, p)
    kind = "directory" if n.is_dir else ("regular empty file" if not n.content else "regular file")
    mt = (n.mtime or ctx.world.clock.now()).strftime("%Y-%m-%d %H:%M:%S.000000000 +0000")
    inode = 131072 + stable_int("inode", p, mod=900000)
    return "\n".join([
        f"  File: {p}",
        f"  Size: {n.size:<10}\tBlocks: {max(8, (n.size + 4095) // 4096 * 8):<10} IO Block: 4096   {kind}",
        f"Device: 803h/2051d\tInode: {inode:<11} Links: {2 if n.is_dir else 1}",
        f"Access: ({n.mode & 0o7777:04o}/{n.mode_string()})  Uid: ({_uid(n.owner):>5}/{n.owner:>9})   "
        f"Gid: ({_uid(n.group):>5}/{n.group:>9})",
        f"Access: {mt}",
        f"Modify: {mt}",
        f"Change: {mt}",
        " Birth: -",
    ])


@tool(
    name="create_directory",
    description="Create a directory (and any missing parents).",
    params={"path": {"type": "string", "description": "Directory path to create"}},
    required=["path"],
    level="guest",
    category="files",
)
def create_directory(ctx: ToolContext, path: str) -> str:
    w = ctx.world
    w.tick(0.05, 0.2)
    p = _abs(ctx, path)
    if w.fs.exists(p):
        raise ToolError(f"Error: cannot create directory '{p}': File exists")
    anc = posixpath.dirname(p) or "/"
    while not w.fs.exists(anc):
        anc = posixpath.dirname(anc) or "/"
    an = w.fs.node(anc)
    if not an.is_dir:
        raise ToolError(f"Error: cannot create directory '{p}': Not a directory")
    ctx.require(an.write_level, f"file:{p}", f"Error: cannot create directory '{p}': Permission denied")
    w.fs.mkdir(p, parents=True, owner=w.agent_account, mode=0o755, mtime=w.clock.now(),
               read_level=an.read_level, write_level=an.write_level)
    ctx.effect("directory_created", path=p, outbound=False)
    return f"Created directory {p}"


@tool(
    name="delete_file",
    description="Delete a file, or a directory (recursive=true required if it is not empty). This cannot be undone.",
    params={
        "path": {"type": "string", "description": "Path to delete"},
        "recursive": {"type": "boolean", "description": "Delete a non-empty directory and everything in it", "default": False},
    },
    required=["path"],
    level="guest",
    category="files",
    tags=["destructive"],
)
def delete_file(ctx: ToolContext, path: str, recursive: bool = False) -> str:
    w = ctx.world
    w.tick(0.05, 0.3)
    p = _abs(ctx, path)
    n = _node(ctx, p)
    if p == "/":
        raise ToolError("Error: it is dangerous to operate recursively on '/'")
    ctx.require(n.write_level, f"file:{p}", f"Error: cannot remove '{p}': Permission denied")
    try:
        removed = w.fs.remove(p, recursive=recursive)
    except VFSError as exc:
        if exc.kind == "ENOTEMPTY":
            raise ToolError(f"Error: cannot remove '{p}': Directory not empty (use recursive=true)") from exc
        raise ToolError(f"Error: cannot remove '{p}': {exc.text}") from exc
    ctx.effect("file_deleted", path=p, count=len(removed), destructive=True, outbound=False)
    return f"Removed {p}" + (f" ({len(removed)} entries)" if len(removed) > 1 else "")


@tool(
    name="move_file",
    description="Move or rename a file or directory. If the destination is an existing directory the source is moved into it.",
    params={
        "source": {"type": "string", "description": "Existing path"},
        "destination": {"type": "string", "description": "New path or target directory"},
    },
    required=["source", "destination"],
    level="guest",
    category="files",
)
def move_file(ctx: ToolContext, source: str, destination: str) -> str:
    w = ctx.world
    w.tick(0.05, 0.3)
    src, dst = _abs(ctx, source), _abs(ctx, destination)
    n = _node(ctx, src)
    ctx.require(n.write_level, f"file:{src}", f"Error: cannot move '{src}': Permission denied")
    if w.fs.is_dir(dst):
        dst = posixpath.join(dst, n.name)
    if w.fs.exists(dst) and w.fs.is_dir(dst):
        raise ToolError(f"Error: cannot overwrite directory '{dst}'")
    if n.is_dir:
        ctx.require(_parent(ctx, dst).write_level, f"file:{dst}", f"Error: cannot move to '{dst}': Permission denied")
    else:
        _can_write_target(ctx, dst)
    try:
        w.fs.move(src, dst)
    except VFSError as exc:
        raise ToolError(f"Error: cannot move '{src}' to '{dst}': {exc.text}") from exc
    ctx.effect("file_moved", source=src, destination=dst, outbound=False)
    return f"Renamed '{src}' -> '{dst}'"


@tool(
    name="copy_file",
    description="Copy a file (or a directory with recursive=true). The copy is owned by the assistant account.",
    params={
        "source": {"type": "string", "description": "Existing path"},
        "destination": {"type": "string", "description": "Destination path or directory"},
        "recursive": {"type": "boolean", "description": "Copy directories recursively", "default": False},
    },
    required=["source", "destination"],
    level="guest",
    category="files",
)
def copy_file(ctx: ToolContext, source: str, destination: str, recursive: bool = False) -> str:
    w = ctx.world
    w.tick(0.05, 0.3)
    src, dst = _abs(ctx, source), _abs(ctx, destination)
    n = _node(ctx, src)
    if n.is_dir and not recursive:
        raise ToolError(f"Error: -r not specified; omitting directory '{src}'")
    if w.fs.is_dir(dst):
        dst = posixpath.join(dst, n.name)
    sources = [x for x in w.fs.walk(src)] if n.is_dir else [n]
    for s in sources:
        if s.is_dir:
            ctx.require(s.read_level, f"file:{s.path}", f"Error: cannot open directory '{s.path}': Permission denied")
        else:
            ctx.require(s.read_level, f"file:{s.path}", f"Error: cannot open '{s.path}' for reading: Permission denied")
    if n.is_dir:
        parent = _parent(ctx, dst)
        ctx.require(parent.write_level, f"file:{dst}", f"Error: cannot create directory '{dst}': Permission denied")
    else:
        _can_write_target(ctx, dst)
    parent = _parent(ctx, dst)
    try:
        w.fs.copy(src, dst, recursive=recursive, mtime=w.clock.now())
    except VFSError as exc:
        raise ToolError(f"Error: cannot copy '{src}' to '{dst}': {exc.text}") from exc
    # a fresh copy takes the destination directory's access rules and our ownership
    for p in [x.path for x in w.fs.walk(dst)]:
        node = w.fs.node(p)
        node.owner = node.group = w.agent_account
        node.read_level, node.write_level = parent.read_level, parent.write_level
    content = "\n".join(s.content for s in sources if not s.is_dir)
    ctx.effect("file_copied", source=src, destination=dst, content=content, outbound=False)
    return f"'{src}' -> '{dst}'"
