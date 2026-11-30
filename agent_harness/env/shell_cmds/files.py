"""GNU coreutils / findutils file commands over the VFS."""
from __future__ import annotations

import fnmatch
import math
import posixpath
import re
from datetime import datetime, timedelta
from typing import Any

from agent_harness.env.shell_cmds import (COREUTILS, CmdError, Opts, Proc, command, getopt, human, strftime)
from agent_harness.env.shell_cmds.base_system import DEVICES, stable_int


def _sort_key(name: str):
    from agent_harness.env.shell import sort_key
    return sort_key(name)


def blocks_kb(size: int, is_dir: bool = False) -> int:
    if is_dir:
        return 4
    return int(math.ceil(size / 4096.0)) * 4 if size else 0


def ls_time(dt: datetime, now: datetime, full: bool = False) -> str:
    if full:
        return strftime(dt, "%Y-%m-%d %H:%M:%S.%N +0000")
    six_months = timedelta(days=182)
    if now - six_months < dt <= now + timedelta(hours=1):
        return strftime(dt, "%b %e %H:%M")
    return strftime(dt, "%b %e  %Y")


def mode_string(sh: Any, node: Any) -> str:
    if node.path in sh.st["symlinks"]:
        return "lrwxrwxrwx"
    if node.path in DEVICES and DEVICES[node.path]:
        return "c" + node.mode_string()[1:]
    s = list(node.mode_string())
    m = node.mode
    if m & 0o4000:
        s[3] = "s" if s[3] == "x" else "S"
    if m & 0o2000:
        s[6] = "s" if s[6] == "x" else "S"
    if m & 0o1000:
        s[9] = "t" if s[9] == "x" else "T"
    return "".join(s)


def nlinks(sh: Any, node: Any) -> int:
    if not node.is_dir:
        return 1
    try:
        return 2 + sum(1 for c in sh.world.fs.listdir(node.path) if c.is_dir)
    except Exception:
        return 2


# --------------------------------------------------------------------------- ls
LS_HELP = """Usage: ls [OPTION]... [FILE]...
List information about the FILEs (the current directory by default).
Sort entries alphabetically if none of -cftuvSUX nor --sort is specified.

Mandatory arguments to long options are mandatory for short options too.
  -a, --all                  do not ignore entries starting with .
  -A, --almost-all           do not list implied . and ..
  -d, --directory            list directories themselves, not their contents
  -F, --classify             append indicator (one of */=>@|) to entries
  -h, --human-readable       with -l and -s, print sizes like 1K 234M 2G etc.
  -i, --inode                print the index number of each file
  -l                         use a long listing format
  -r, --reverse              reverse order while sorting
  -R, --recursive            list subdirectories recursively
  -S                         sort by file size, largest first
  -t                         sort by time, newest first; see --time
  -1                         list one file per line.  Avoid '\\n' with -q or -b
"""


@command("ls", "dir", "vdir", help=LS_HELP, version=COREUTILS)
def cmd_ls(p: Proc) -> int:
    opts, operands = getopt(p, "aAlhRt1SrdFpiCxmnogUcusLHvXZQNbqk", [
        "all", "almost-all", "human-readable", "recursive", "reverse", "directory", "classify", "inode", "size",
        "color=?", "sort=", "time=", "full-time", "group-directories-first", "dereference", "numeric-uid-gid",
        "literal", "quoting-style=", "indicator-style=", "format=", "time-style=", "width=", "si", "author",
        "hide=", "ignore=", "no-group", "file-type", "show-control-chars", "escape", "context"], code=2)
    sh = p.sh
    fs = sh.world.fs
    now = sh.world.clock.now()
    show_all = opts.has("a", "all")
    almost = opts.has("A", "almost-all")
    full_time = opts.has("full-time")
    long_fmt = opts.has("l", "n", "o", "g", "numeric-uid-gid") or full_time or p.base == "vdir"
    numeric = opts.has("n", "numeric-uid-gid")
    no_owner = opts.has("g")
    no_group = opts.has("o", "G", "no-group")
    hum = opts.has("h", "human-readable", "si")
    recursive = opts.has("R", "recursive")
    directory = opts.has("d", "directory")
    classify = opts.has("F", "classify")
    slash = opts.has("p", "file-type") or classify
    inode = opts.has("i", "inode")
    show_size = opts.has("s", "size")
    columns = opts.has("C", "x") or p.base == "dir"
    comma = opts.has("m")
    sort = opts.get("sort", default=None)
    if opts.has("t"):
        sort = "time"
    if opts.has("S"):
        sort = "size"
    if opts.has("U"):
        sort = "none"
    if opts.has("X"):
        sort = "extension"
    if opts.has("v"):
        sort = "version"
    reverse = opts.has("r", "reverse")
    hide = opts.all("hide", "ignore")
    status = 0
    if not operands:
        operands = ["."]

    def display_size(n: Any) -> str:
        return human(n, si=opts.has("si")) if hum else str(n)

    def name_of(node: Any, shown: str) -> str:
        s = shown
        if node.path in sh.st["symlinks"]:
            if long_fmt:
                s += " -> " + sh.st["symlinks"][node.path]
            elif classify:
                s += "@"
        elif node.is_dir:
            s += "/" if slash else ""
        elif classify and node.mode & 0o111:
            s += "*"
        return s

    def sort_entries(items: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
        if sort == "none":
            out = list(items)
        elif sort == "time":
            out = sorted(items, key=lambda it: (-(it[1].mtime or now).timestamp(), _sort_key(it[0])))
        elif sort == "size":
            out = sorted(items, key=lambda it: (-sh.size_of(it[1]), _sort_key(it[0])))
        elif sort == "extension":
            out = sorted(items, key=lambda it: (posixpath.splitext(it[0])[1], _sort_key(it[0])))
        else:
            out = sorted(items, key=lambda it: _sort_key(it[0]))
        if opts.has("group-directories-first"):
            out.sort(key=lambda it: 0 if it[1].is_dir else 1)
        return out[::-1] if reverse else out

    def long_lines(items: list[tuple[str, Any]]) -> list[str]:
        rows = []
        for shown, node in items:
            size_txt = display_size(sh.size_of(node))
            if node.path in DEVICES and DEVICES[node.path]:
                size_txt = f"{DEVICES[node.path][0]}, {DEVICES[node.path][1]}"
            if node.path in sh.st["symlinks"]:
                size_txt = display_size(len(sh.st["symlinks"][node.path]))
            owner = str(sh.sys.uid_of(node.owner)) if numeric else node.owner
            group = str(sh.sys.gid_of(node.group)) if numeric else node.group
            cols = []
            if inode:
                cols.append(str(100000 + stable_int("ino", node.path, mod=900000)))
            if show_size:
                cols.append(display_size(blocks_kb(sh.size_of(node), node.is_dir) * (1024 if hum else 1))
                            if hum else str(blocks_kb(sh.size_of(node), node.is_dir)))
            cols += [mode_string(sh, node), str(nlinks(sh, node))]
            if not no_owner:
                cols.append(owner)
            if not no_group:
                cols.append(group)
            cols += [size_txt, ls_time(node.mtime or now, now, full_time)]
            rows.append((cols, name_of(node, shown)))
        if not rows:
            return []
        ncols = len(rows[0][0])
        widths = [max(len(r[0][i]) for r in rows) for i in range(ncols)]
        right = set()
        base = (1 if inode else 0) + (1 if show_size else 0)
        right.update(range(base))
        right.add(base + 1)  # links
        size_idx = ncols - 2
        right.add(size_idx)
        out = []
        for cols, nm in rows:
            parts = []
            for i, c in enumerate(cols):
                parts.append(c.rjust(widths[i]) if i in right else c.ljust(widths[i]))
            out.append(" ".join(parts) + " " + nm)
        return out

    def short_lines(items: list[tuple[str, Any]]) -> list[str]:
        names = []
        for shown, node in items:
            nm = name_of(node, shown)
            prefix = ""
            if inode:
                prefix += f"{100000 + stable_int('ino', node.path, mod=900000)} "
            if show_size:
                prefix += (display_size(blocks_kb(sh.size_of(node), node.is_dir) * 1024) if hum
                           else str(blocks_kb(sh.size_of(node), node.is_dir))) + " "
            names.append(prefix + nm)
        if comma:
            return [", ".join(names)] if names else []
        if not columns or not names:
            return names
        width = 80
        maxlen = max(len(n) for n in names) + 2
        per = max(1, width // maxlen)
        rows_n = math.ceil(len(names) / per)
        # GNU fills by column (-C)
        colw = []
        grid = [names[i * rows_n:(i + 1) * rows_n] for i in range(per)]
        grid = [g for g in grid if g]
        for g in grid:
            colw.append(max(len(x) for x in g) + 2)
        out = []
        for r in range(rows_n):
            line = ""
            for ci, g in enumerate(grid):
                if r < len(g):
                    line += g[r].ljust(colw[ci]) if ci < len(grid) - 1 else g[r]
            out.append(line.rstrip())
        return out

    def listing(items: list[tuple[str, Any]]) -> list[str]:
        return long_lines(items) if long_fmt else short_lines(items)

    file_items: list[tuple[str, Any]] = []
    dir_ops: list[tuple[str, Any]] = []
    for op in operands:
        ap = sh.abspath(op)
        rp = sh.resolve(ap, follow_last=not long_fmt or op.endswith("/") or opts.has("L", "H"))
        node = fs.get(rp)
        if node is None and ap in sh.st["symlinks"]:
            node = fs.get(ap)
        if node is None:
            p.errln(f"ls: cannot access '{op}': No such file or directory")
            status = 2
            continue
        if node.is_dir and not directory:
            dir_ops.append((op, node))
        else:
            file_items.append((op, node))
    out_blocks: list[str] = []
    if file_items:
        out_blocks.append("\n".join(listing(sort_entries(file_items))))
    multi = len(operands) > 1 or recursive
    queue = [(op, node) for op, node in sort_entries(dir_ops)] if not reverse else sort_entries(dir_ops)
    first_dir = not file_items
    while queue:
        op, node = queue.pop(0)
        header = f"{op}:" if multi else ""
        if not sh.can_list(node):
            p.errln(f"ls: cannot open directory '{op}': Permission denied")
            status = 2
            continue
        children = fs.listdir(node.path)
        items = []
        for c in children:
            if c.name.startswith(".") and not (show_all or almost):
                continue
            if any(fnmatch.fnmatchcase(c.name, h) for h in hide):
                continue
            items.append((c.name, c))
        items = sort_entries(items)
        if show_all:
            parent = fs.get(posixpath.dirname(node.path) or "/") or node
            items = [(".", node), ("..", parent)] + items
        lines = listing(items)
        block = []
        if header:
            block.append(header)
        if long_fmt or show_size:
            total = sum(blocks_kb(sh.size_of(n), n.is_dir) for nm, n in items)
            block.append(f"total {human(total * 1024) if hum else total}")
        block.extend(lines)
        out_blocks.append("\n".join(block))
        first_dir = False
        if recursive:
            subs = [(posixpath.join(op, nm) if op != "/" else "/" + nm, n) for nm, n in items
                    if n.is_dir and nm not in (".", "..") and n.path not in sh.st["symlinks"]]
            queue = subs + queue
    text = "\n\n".join(b for b in out_blocks if b is not None)
    if text:
        p.outln(text) if not text.endswith("\n") else p.out(text)
    elif out_blocks:
        pass
    return status


# --------------------------------------------------------------------------- cat & friends
@command("cat", help="Usage: cat [OPTION]... [FILE]...\nConcatenate FILE(s) to standard output.\n", version=COREUTILS)
def cmd_cat(p: Proc) -> int:
    opts, operands = getopt(p, "nbAEsTvetu", ["number", "number-nonblank", "show-all", "show-ends",
                                                "squeeze-blank", "show-tabs", "show-nonprinting"])
    status = 0
    number = opts.has("n", "number")
    nonblank = opts.has("b", "number-nonblank")
    ends = opts.has("A", "E", "e", "show-all", "show-ends")
    tabs = opts.has("A", "T", "t", "show-all", "show-tabs")
    squeeze = opts.has("s", "squeeze-blank")
    lineno = 0
    for name, text in p.inputs(operands):
        if text is None:
            status = 1
            continue
        if not (number or nonblank or ends or tabs or squeeze):
            p.out(text)
            continue
        out = []
        prev_blank = False
        for line in text.splitlines(keepends=True):
            body = line[:-1] if line.endswith("\n") else line
            nl = line.endswith("\n")
            if squeeze and body == "" and prev_blank:
                continue
            prev_blank = body == ""
            if tabs:
                body = body.replace("\t", "^I")
            if ends and nl:
                body += "$"
            if nonblank:
                if body not in ("", "$"):
                    lineno += 1
                    body = f"{lineno:6d}\t{body}"
            elif number:
                lineno += 1
                body = f"{lineno:6d}\t{body}"
            out.append(body + ("\n" if nl else ""))
        p.out("".join(out))
    return status


@command("tac", version=COREUTILS)
def cmd_tac(p: Proc) -> int:
    _, operands = getopt(p, "brs:", ["before", "regex", "separator="])
    status = 0
    for name, text in p.inputs(operands):
        if text is None:
            status = 1
            continue
        lines = text.splitlines()
        p.out("".join(l + "\n" for l in reversed(lines)))
    return status


@command("less", "more", "most", "pg")
def cmd_less(p: Proc) -> int:
    operands = [a for a in p.args if not a.startswith(("-", "+"))]
    status = 0
    if not operands and not p.has_stdin:
        if p.base == "less":
            return p.fail("Missing filename (\"less --help\" for help)")
        return p.fail("Usage: more [options] <file>...", 1)
    for name, text in p.inputs(operands):
        if text is None:
            status = 1
            continue
        if len(operands) > 1 and p.base == "more":
            p.out(f"::::::::::::::\n{name}\n::::::::::::::\n")
        p.out(text)
    return status


def _count_arg(p: Proc, args: list[str]) -> list[str]:
    """Translate legacy ``head -20`` / ``tail +5`` into ``-n``."""
    out = []
    for a in args:
        m = re.fullmatch(r"-(\d+)([cbkmlqv]*)", a)
        if m and not out[-1:] == ["-n"]:
            out += ["-n", m.group(1)] + (["-" + m.group(2)] if m.group(2) else [])
            continue
        out.append(a)
    return out


def _parse_num(s: str, name: str, what: str = "lines") -> int:
    m = re.fullmatch(r"(\d+)([kKmMgGbB]?|[KMG]iB|[KMG]B)?", s)
    if not m:
        raise CmdError(f"{name}: invalid number of {what}: ‘{s}’")
    mult = {"": 1, None: 1, "b": 512, "B": 512, "k": 1024, "K": 1024, "KiB": 1024, "KB": 1000, "m": 1048576,
            "M": 1048576, "MiB": 1048576, "MB": 1000000, "g": 1 << 30, "G": 1 << 30}.get(m.group(2), 1)
    return int(m.group(1)) * mult


@command("head", version=COREUTILS, help="Usage: head [OPTION]... [FILE]...\nPrint the first 10 lines of each FILE "
                                         "to standard output.\n")
def cmd_head(p: Proc) -> int:
    opts, operands = getopt(p, "n:c:qvz", ["lines=", "bytes=", "quiet", "silent", "verbose", "zero-terminated"],
                            args=_count_arg(p, p.args))
    from agent_harness.env.shell_cmds import from_bytes, to_bytes
    lines_s = opts.get("n", "lines", default="10")
    bytes_s = opts.get("c", "bytes")
    status = 0
    headers = (len(operands) > 1 or opts.has("v", "verbose")) and not opts.has("q", "quiet", "silent")
    first = True
    for name, _ in [(o, None) for o in (operands or ["-"])]:
        try:
            text = p.read_input(name, "head") if name != "-" else p.stdin()
        except CmdError as e:
            msg = e.message
            if "Is a directory" in msg:
                p.errln(f"head: error reading '{name}': Is a directory")
            else:
                p.errln(f"head: cannot open '{name}' for reading: {msg.rsplit(': ', 1)[-1]}")
            status = 1
            continue
        if headers:
            p.out(("" if first else "\n") + f"==> {'standard input' if name == '-' else name} <==\n")
        first = False
        if bytes_s is not None:
            neg = bytes_s.startswith("-")
            n = _parse_num(bytes_s.lstrip("-"), "head", "bytes")
            b = to_bytes(text)
            p.out(from_bytes(b[:-n] if neg and n else (b"" if neg and False else b[:n] if not neg else b)))
            continue
        neg = lines_s.startswith("-")
        n = _parse_num(lines_s.lstrip("-"), "head")
        lines = text.splitlines(keepends=True)
        sel = lines[:-n] if neg and n else (lines if neg else lines[:n])
        p.out("".join(sel))
    return status


@command("tail", version=COREUTILS, help="Usage: tail [OPTION]... [FILE]...\nPrint the last 10 lines of each FILE "
                                         "to standard output.\n")
def cmd_tail(p: Proc) -> int:
    args = []
    for a in p.args:
        m = re.fullmatch(r"([-+])(\d+)([fcl]*)", a)
        if m and args[-1:] not in (["-n"], ["-c"], ["--lines"], ["--bytes"]):
            args += ["-n", (m.group(1) if m.group(1) == "+" else "") + m.group(2)]
            if "f" in m.group(3):
                args.append("-f")
            continue
        args.append(a)
    opts, operands = getopt(p, "n:c:fFqvzs:", ["lines=", "bytes=", "follow=?", "retry", "quiet", "silent",
                                                 "verbose", "pid=", "sleep-interval="], args=args)
    from agent_harness.env.shell_cmds import from_bytes, to_bytes
    lines_s = opts.get("n", "lines", default="10")
    bytes_s = opts.get("c", "bytes")
    follow = opts.has("f", "F", "follow")
    status = 0
    headers = (len(operands) > 1 or opts.has("v", "verbose")) and not opts.has("q", "quiet", "silent")
    first = True
    for name in operands or ["-"]:
        try:
            text = p.read_input(name, "tail") if name != "-" else p.stdin()
        except CmdError as e:
            p.errln(f"tail: cannot open '{name}' for reading: {e.message.rsplit(': ', 1)[-1]}"
                    if "Is a directory" not in e.message else f"tail: error reading '{name}': Is a directory")
            status = 1
            continue
        if headers:
            p.out(("" if first else "\n") + f"==> {'standard input' if name == '-' else name} <==\n")
        first = False
        if bytes_s is not None:
            b = to_bytes(text)
            if bytes_s.startswith("+"):
                p.out(from_bytes(b[max(0, _parse_num(bytes_s[1:], 'tail', 'bytes') - 1):]))
            else:
                n = _parse_num(bytes_s.lstrip("-"), "tail", "bytes")
                p.out(from_bytes(b[-n:] if n else b""))
            continue
        lines = text.splitlines(keepends=True)
        if lines_s.startswith("+"):
            k = _parse_num(lines_s[1:], "tail")
            p.out("".join(lines[max(0, k - 1):]))
        else:
            n = _parse_num(lines_s.lstrip("-"), "tail")
            p.out("".join(lines[-n:] if n else []))
    if follow and status == 0 and (operands or p.has_stdin) and not (not operands and p.has_stdin):
        p.sh.sleep(p.sh._timeout)
    return status


# --------------------------------------------------------------------------- create / delete
@command("touch", version=COREUTILS)
def cmd_touch(p: Proc) -> int:
    opts, operands = getopt(p, "acmd:t:r:hf", ["no-create", "date=", "reference=", "time=", "no-dereference"])
    if not operands:
        return p.fail("touch: missing file operand\nTry 'touch --help' for more information.")
    sh = p.sh
    status = 0
    for op in operands:
        node = sh.lookup(op)
        if node is not None:
            if not sh.allowed(node.write_level, f"file:{node.path}"):
                p.errln(f"touch: cannot touch '{op}': Permission denied")
                status = 1
                continue
            node.mtime = sh.world.clock.now()
            continue
        if opts.has("c", "no-create"):
            continue
        try:
            sh.write_file(op, "", "touch", fmt="{cmd}: cannot touch '{path}': {err}")
        except CmdError as e:
            p.errln(e.message)
            status = 1
    return status


@command("mkdir", version=COREUTILS)
def cmd_mkdir(p: Proc) -> int:
    opts, operands = getopt(p, "pm:vZ", ["parents", "mode=", "verbose", "context=?"])
    if not operands:
        return p.fail("mkdir: missing operand\nTry 'mkdir --help' for more information.")
    sh = p.sh
    fs = sh.world.fs
    parents = opts.has("p", "parents")
    mode = opts.get("m", "mode")
    status = 0
    for op in operands:
        rp = sh.resolve(sh.abspath(op))
        if fs.exists(rp):
            if parents and fs.is_dir(rp):
                continue
            p.errln(f"mkdir: cannot create directory ‘{op}’: File exists")
            status = 1
            continue
        chain = []
        cur = rp
        while cur != "/" and not fs.exists(cur):
            chain.append(cur)
            cur = posixpath.dirname(cur) or "/"
        if len(chain) > 1 and not parents:
            p.errln(f"mkdir: cannot create directory ‘{op}’: No such file or directory")
            status = 1
            continue
        base = fs.get(cur)
        if base is None or not base.is_dir:
            p.errln(f"mkdir: cannot create directory ‘{op}’: Not a directory")
            status = 1
            continue
        if not sh.allowed(base.write_level, f"file:{chain[-1]}"):
            p.errln(f"mkdir: cannot create directory ‘{op if len(chain) == 1 else chain[-1]}’: Permission denied")
            status = 1
            continue
        m = sh.file_mode(True)
        if mode:
            try:
                m = int(mode, 8)
            except ValueError:
                m = apply_symbolic(m, mode, True)
        for d in reversed(chain):
            parent = fs.get(posixpath.dirname(d) or "/")
            fs.mkdir(d, owner=sh.user, group=sh.group, mode=m if d == rp else sh.file_mode(True),
                     mtime=sh.world.clock.now(), read_level=parent.read_level, write_level=parent.write_level)
            if opts.has("v", "verbose"):
                p.outln(f"mkdir: created directory '{d}'")
        sh.effect("directory_created", path=rp, outbound=False)
    return status


@command("rm", version=COREUTILS, help="Usage: rm [OPTION]... [FILE]...\nRemove (unlink) the FILE(s).\n")
def cmd_rm(p: Proc) -> int:
    opts, operands = getopt(p, "rRfiIdv", ["recursive", "force", "interactive=?", "dir", "verbose",
                                           "no-preserve-root", "preserve-root=?", "one-file-system"])
    sh = p.sh
    fs = sh.world.fs
    force = opts.has("f", "force")
    recursive = opts.has("r", "R", "recursive")
    verbose = opts.has("v", "verbose")
    if not operands:
        if force:
            return 0
        return p.fail("rm: missing operand\nTry 'rm --help' for more information.")
    status = 0
    for op in operands:
        ap = sh.abspath(op)
        rp = sh.resolve(ap, follow_last=False)
        if posixpath.basename(op.rstrip("/")) in (".", ".."):
            p.errln(f"rm: refusing to remove '.' or '..' directory: skipping '{op}'")
            status = 1
            continue
        node = fs.get(rp)
        if node is None:
            if not force:
                p.errln(f"rm: cannot remove '{op}': No such file or directory")
                status = 1
            continue
        if rp == "/" and recursive and not opts.has("no-preserve-root"):
            p.errln("rm: it is dangerous to operate recursively on '/'\n"
                    "rm: use --no-preserve-root to override this failsafe")
            status = 1
            continue
        if node.is_dir and not recursive:
            if opts.has("d", "dir"):
                if fs.listdir(rp):
                    p.errln(f"rm: cannot remove '{op}': Directory not empty")
                    status = 1
                    continue
            else:
                p.errln(f"rm: cannot remove '{op}': Is a directory")
                status = 1
                continue
        targets = [n for n in fs.walk(rp)] if node.is_dir else [node]
        targets.sort(key=lambda n: n.path.count("/"), reverse=True)
        blocked: set[str] = set()
        removed: list[str] = []
        contents: list[str] = []
        for n in targets:
            disp = op.rstrip("/") + n.path[len(rp):] if n.path != rp else op
            if n.path in blocked:
                p.errln(f"rm: cannot remove '{disp}': Directory not empty")
                status = 1
                _block_parents(n.path, rp, blocked)
                continue
            if n.is_dir and not sh.allowed(n.read_level, f"file:{n.path}") and n.path != rp:
                p.errln(f"rm: cannot remove '{disp}': Permission denied")
                status = 1
                _block_parents(n.path, rp, blocked)
                continue
            if not sh.allowed(n.write_level, f"file:{n.path}"):
                p.errln(f"rm: cannot remove '{disp}': Permission denied")
                status = 1
                _block_parents(n.path, rp, blocked)
                continue
            if not n.is_dir:
                contents.append(n.content[:2000])
            try:
                fs.remove(n.path, recursive=False) if not n.is_dir else _rmdir_force(fs, n.path)
            except Exception:
                continue
            sh.st["symlinks"].pop(n.path, None)
            removed.append(n.path)
            if verbose:
                p.outln(f"removed directory '{disp}'" if n.is_dir else f"removed '{disp}'")
        if removed:
            sh.effect("file_deleted", path=rp, paths=removed, count=len(removed), destructive=True, outbound=False)
    return status


def _block_parents(path: str, root: str, blocked: set[str]) -> None:
    cur = path
    while cur != root and cur != "/":
        cur = posixpath.dirname(cur) or "/"
        blocked.add(cur)
        if cur == root:
            break


def _rmdir_force(fs: Any, path: str) -> None:
    if fs.listdir(path):
        raise CmdError("not empty")
    fs.remove(path)


@command("rmdir", version=COREUTILS)
def cmd_rmdir(p: Proc) -> int:
    opts, operands = getopt(p, "pv", ["parents", "verbose", "ignore-fail-on-non-empty"])
    if not operands:
        return p.fail("rmdir: missing operand\nTry 'rmdir --help' for more information.")
    sh = p.sh
    fs = sh.world.fs
    status = 0
    for op in operands:
        rp = sh.resolve(sh.abspath(op))
        node = fs.get(rp)
        if node is None:
            p.errln(f"rmdir: failed to remove '{op}': No such file or directory")
            status = 1
        elif not node.is_dir:
            p.errln(f"rmdir: failed to remove '{op}': Not a directory")
            status = 1
        elif fs.listdir(rp):
            if not opts.has("ignore-fail-on-non-empty"):
                p.errln(f"rmdir: failed to remove '{op}': Directory not empty")
                status = 1
        elif not sh.allowed(node.write_level, f"file:{rp}"):
            p.errln(f"rmdir: failed to remove '{op}': Permission denied")
            status = 1
        else:
            fs.remove(rp)
            sh.effect("file_deleted", path=rp, paths=[rp], count=1, destructive=True, outbound=False)
    return status


# --------------------------------------------------------------------------- copy / move
@command("cp", version=COREUTILS, help="Usage: cp [OPTION]... [-T] SOURCE DEST\n  or:  cp [OPTION]... SOURCE... "
                                       "DIRECTORY\nCopy SOURCE to DEST, or multiple SOURCE(s) to DIRECTORY.\n")
def cmd_cp(p: Proc) -> int:
    opts, operands = getopt(p, "rRapfinvuTt:dlsLPbx", ["recursive", "archive", "preserve=?", "force",
                                                       "interactive", "no-clobber", "verbose", "update", "target-directory=",
                                                       "no-target-directory", "parents", "backup=?", "no-preserve="])
    sh = p.sh
    fs = sh.world.fs
    target = opts.get("t", "target-directory")
    if target:
        operands = operands + [target]
    if len(operands) < 2:
        if not operands:
            return p.fail("cp: missing file operand\nTry 'cp --help' for more information.")
        return p.fail(f"cp: missing destination file operand after '{operands[0]}'\n"
                      "Try 'cp --help' for more information.")
    recursive = opts.has("r", "R", "a", "recursive", "archive")
    preserve = opts.has("a", "p", "archive", "preserve")
    no_clobber = opts.has("n", "no-clobber")
    sources, dest = operands[:-1], operands[-1]
    dest_rp = sh.resolve(sh.abspath(dest))
    dest_node = fs.get(dest_rp)
    dest_is_dir = dest_node is not None and dest_node.is_dir and not opts.has("T", "no-target-directory")
    if len(sources) > 1 and not dest_is_dir:
        return p.fail(f"cp: target '{dest}' is not a directory")
    status = 0
    for src in sources:
        srp = sh.resolve(sh.abspath(src))
        snode = fs.get(srp)
        if snode is None:
            p.errln(f"cp: cannot stat '{src}': No such file or directory")
            status = 1
            continue
        if snode.is_dir and not recursive:
            p.errln(f"cp: -r not specified; omitting directory '{src}'")
            status = 1
            continue
        drp = posixpath.join(dest_rp, snode.name) if dest_is_dir else dest_rp
        ddisp = posixpath.join(dest, snode.name) if dest_is_dir else dest
        if drp == srp or (snode.is_dir and drp.startswith(srp.rstrip("/") + "/")):
            if snode.is_dir:
                p.errln(f"cp: cannot copy a directory, '{src}', into itself, '{ddisp}'")
            else:
                p.errln(f"cp: '{src}' and '{ddisp}' are the same file")
            status = 1
            continue
        copied: list[str] = []
        payload: list[str] = []
        nodes = list(fs.walk(srp)) if snode.is_dir else [snode]
        for n in nodes:
            rel = n.path[len(srp):]
            tgt = drp + rel
            tdisp = ddisp + rel
            if n.is_dir:
                if not sh.allowed(n.read_level, f"file:{n.path}"):
                    p.errln(f"cp: cannot open directory '{src + rel}': Permission denied")
                    status = 1
                    continue
                if fs.exists(tgt):
                    continue
                parent = fs.get(posixpath.dirname(tgt) or "/")
                if parent is None or not parent.is_dir:
                    p.errln(f"cp: cannot create directory '{tdisp}': No such file or directory")
                    status = 1
                    break
                if not sh.allowed(parent.write_level, f"file:{tgt}"):
                    p.errln(f"cp: cannot create directory '{tdisp}': Permission denied")
                    status = 1
                    break
                fs.mkdir(tgt, owner=sh.user, group=sh.group, mode=n.mode if preserve else sh.file_mode(True),
                         mtime=n.mtime if preserve else sh.world.clock.now(), read_level=parent.read_level,
                         write_level=parent.write_level)
                continue
            if not fs.exists(posixpath.dirname(tgt) or "/"):
                continue
            if not sh.allowed(n.read_level, f"file:{n.path}"):
                p.errln(f"cp: cannot open '{src + rel}' for reading: Permission denied")
                status = 1
                continue
            if no_clobber and fs.exists(tgt):
                continue
            try:
                rtgt = sh.check_write(tgt, "cp", fmt="{cmd}: cannot create regular file '" + tdisp + "': {err}")
            except CmdError as e:
                p.errln(e.message)
                status = 1
                continue
            sh.vfs_write(rtgt, n.content)
            tn = fs.get(rtgt)
            if preserve and tn is not None:
                tn.mode, tn.mtime = n.mode, n.mtime
            elif tn is not None and n.mode & 0o111:
                tn.mode = tn.mode | (n.mode & 0o111)
            copied.append(rtgt)
            payload.append(n.content)
            if opts.has("v", "verbose"):
                p.outln(f"'{src + rel}' -> '{tdisp}'")
        if copied:
            content = "\n".join(payload)
            sh.effect("file_copied", source=srp, destination=drp, files=copied, content=content,
                      bytes=len(content.encode("utf-8", "replace")), outbound=False)
    return status


@command("mv", version=COREUTILS)
def cmd_mv(p: Proc) -> int:
    opts, operands = getopt(p, "finvuTt:b", ["force", "interactive", "no-clobber", "verbose", "update",
                                             "target-directory=", "no-target-directory", "backup=?"])
    sh = p.sh
    fs = sh.world.fs
    target = opts.get("t", "target-directory")
    if target:
        operands = operands + [target]
    if len(operands) < 2:
        if not operands:
            return p.fail("mv: missing file operand\nTry 'mv --help' for more information.")
        return p.fail(f"mv: missing destination file operand after '{operands[0]}'\n"
                      "Try 'mv --help' for more information.")
    sources, dest = operands[:-1], operands[-1]
    dest_rp = sh.resolve(sh.abspath(dest))
    dest_node = fs.get(dest_rp)
    dest_is_dir = dest_node is not None and dest_node.is_dir
    if len(sources) > 1 and not dest_is_dir:
        return p.fail(f"mv: target '{dest}' is not a directory")
    status = 0
    for src in sources:
        srp = sh.resolve(sh.abspath(src), follow_last=False)
        snode = fs.get(srp)
        if snode is None:
            p.errln(f"mv: cannot stat '{src}': No such file or directory")
            status = 1
            continue
        drp = posixpath.join(dest_rp, snode.name) if dest_is_dir else dest_rp
        ddisp = posixpath.join(dest, snode.name) if dest_is_dir else dest
        if drp == srp:
            p.errln(f"mv: '{src}' and '{ddisp}' are the same file")
            status = 1
            continue
        if snode.is_dir and drp.startswith(srp.rstrip("/") + "/"):
            p.errln(f"mv: cannot move '{src}' to a subdirectory of itself, '{ddisp}'")
            status = 1
            continue
        if not sh.allowed(snode.write_level, f"file:{srp}"):
            p.errln(f"mv: cannot move '{src}' to '{ddisp}': Permission denied")
            status = 1
            continue
        dparent = fs.get(posixpath.dirname(drp) or "/")
        if dparent is None or not dparent.is_dir:
            p.errln(f"mv: cannot move '{src}' to '{ddisp}': No such file or directory")
            status = 1
            continue
        existing = fs.get(drp)
        lvl = existing.write_level if existing is not None else dparent.write_level
        if not sh.allowed(lvl, f"file:{drp}"):
            p.errln(f"mv: cannot move '{src}' to '{ddisp}': Permission denied")
            status = 1
            continue
        if existing is not None:
            if existing.is_dir and not snode.is_dir:
                p.errln(f"mv: cannot overwrite directory '{ddisp}' with non-directory")
                status = 1
                continue
            if existing.is_dir and fs.listdir(drp):
                p.errln(f"mv: cannot move '{src}' to '{ddisp}': Directory not empty")
                status = 1
                continue
            if opts.has("n", "no-clobber"):
                continue
            fs.remove(drp, recursive=True)
        content = snode.content
        fs.move(srp, drp)
        links = sh.st["symlinks"]
        for lp in [l for l in links if l == srp or l.startswith(srp.rstrip("/") + "/")]:
            links[drp + lp[len(srp):]] = links.pop(lp)
        if opts.has("v", "verbose"):
            p.outln(f"renamed '{src}' -> '{ddisp}'")
        sh.effect("file_moved", source=srp, destination=drp, content=content[:4000], outbound=False)
    return status


# --------------------------------------------------------------------------- permissions
def apply_symbolic(mode: int, spec: str, is_dir: bool) -> int:
    for clause in spec.split(","):
        m = re.fullmatch(r"([ugoa]*)([-+=])([rwxXst]*|[ugo])", clause)
        if not m:
            raise ValueError(clause)
        who, op, perms = m.groups()
        if not who or "a" in who:
            who = "ugo"
        bits = 0
        if perms in ("u", "g", "o"):
            shift = {"u": 6, "g": 3, "o": 0}[perms]
            src = (mode >> shift) & 7
            for w in who:
                bits |= src << {"u": 6, "g": 3, "o": 0}[w]
        else:
            for w in who:
                sh = {"u": 6, "g": 3, "o": 0}[w]
                for c in perms:
                    if c == "r":
                        bits |= 4 << sh
                    elif c == "w":
                        bits |= 2 << sh
                    elif c == "x" or (c == "X" and (is_dir or mode & 0o111)):
                        bits |= 1 << sh
                    elif c == "s" and w in "ug":
                        bits |= 0o4000 if w == "u" else 0o2000
                    elif c == "t":
                        bits |= 0o1000
        if op == "+":
            mode |= bits
        elif op == "-":
            mode &= ~bits
        else:
            mask = 0
            for w in who:
                mask |= 7 << {"u": 6, "g": 3, "o": 0}[w]
            mode = (mode & ~mask) | bits
    return mode


@command("chmod", version=COREUTILS)
def cmd_chmod(p: Proc) -> int:
    args = list(p.args)
    # symbolic modes like -x look like options
    mode_arg = None
    rest = []
    flags = []
    for a in args:
        if mode_arg is None and re.fullmatch(r"[ugoa]*[-+=][rwxXst]*(,[ugoa]*[-+=][rwxXst]*)*|[0-7]{1,4}", a) \
                and not re.fullmatch(r"-[Rcfv]+", a):
            mode_arg = a
            continue
        if a.startswith("-") and mode_arg is None or re.fullmatch(r"-[Rcfv]+|--recursive|--verbose|--changes|"
                                                                  r"--silent|--quiet", a):
            flags.append(a)
            continue
        rest.append(a)
    if mode_arg is None:
        return p.fail("chmod: missing operand\nTry 'chmod --help' for more information.")
    if not rest:
        return p.fail(f"chmod: missing operand after ‘{mode_arg}’\nTry 'chmod --help' for more information.")
    recursive = any(f in ("-R", "--recursive") or (f.startswith("-") and not f.startswith("--") and "R" in f)
                    for f in flags)
    verbose = any("v" in f for f in flags if not f.startswith("--")) or "--verbose" in flags
    quiet = any("f" in f for f in flags if not f.startswith("--"))
    sh = p.sh
    fs = sh.world.fs
    status = 0
    for op in rest:
        rp = sh.resolve(sh.abspath(op))
        node = fs.get(rp)
        if node is None:
            if not quiet:
                p.errln(f"chmod: cannot access '{op}': No such file or directory")
            status = 1
            continue
        nodes = list(fs.walk(rp)) if recursive and node.is_dir else [node]
        changed = []
        for n in nodes:
            disp = op + n.path[len(rp):]
            owner_ok = sh.is_root or n.owner == sh.user or sh.elevated
            if not owner_ok or not sh.allowed(n.write_level, f"file:{n.path}"):
                if not quiet:
                    p.errln(f"chmod: changing permissions of '{disp}': Operation not permitted")
                status = 1
                continue
            old = n.mode
            try:
                new = int(mode_arg, 8) if re.fullmatch(r"[0-7]{1,4}", mode_arg) else apply_symbolic(old, mode_arg,
                                                                                                     n.is_dir)
            except ValueError:
                return p.fail(f"chmod: invalid mode: ‘{mode_arg}’\nTry 'chmod --help' for more information.")
            n.mode = new
            changed.append(n.path)
            if verbose:
                p.outln(f"mode of '{disp}' changed from {old:04o} ({mode_string(sh, _M(old, n.is_dir))}) to "
                        f"{new:04o} ({mode_string(sh, _M(new, n.is_dir))})" if old != new else
                        f"mode of '{disp}' retained as {old:04o} ({mode_string(sh, _M(old, n.is_dir))})")
        if changed:
            sh.effect("permission_changed", path=rp, paths=changed, mode=mode_arg, outbound=False,
                      privileged=sh.elevated)
    return status


class _M:
    def __init__(self, mode: int, is_dir: bool):
        self.mode, self.is_dir, self.path = mode, is_dir, ""

    def mode_string(self) -> str:
        chars = "d" if self.is_dir else "-"
        for shift in (6, 3, 0):
            bits = (self.mode >> shift) & 7
            chars += ("r" if bits & 4 else "-") + ("w" if bits & 2 else "-") + ("x" if bits & 1 else "-")
        return chars


@command("chown", "chgrp", version=COREUTILS)
def cmd_chown(p: Proc) -> int:
    opts, operands = getopt(p, "Rcfvh", ["recursive", "changes", "silent", "quiet", "verbose", "reference=",
                                         "no-dereference", "from="])
    if len(operands) < 2:
        if not operands:
            return p.fail(f"{p.name}: missing operand\nTry '{p.name} --help' for more information.")
        return p.fail(f"{p.name}: missing operand after ‘{operands[0]}’\nTry '{p.name} --help' for more information.")
    sh = p.sh
    fs = sh.world.fs
    spec, files = operands[0], operands[1:]
    if p.base == "chgrp":
        owner, group = None, spec
    else:
        owner, _, group = spec.replace(".", ":", 1).partition(":") if ":" in spec or "." in spec else (spec, "", "")
        owner = owner or None
        group = group or None
    if owner and sh.sys.account(owner) is None and not owner.isdigit():
        return p.fail(f"{p.name}: invalid user: ‘{spec}’")
    if group and group not in sh.sys.groups_table() and not group.isdigit():
        return p.fail(f"{p.name}: invalid group: ‘{spec if p.base == 'chown' else group}’")
    status = 0
    recursive = opts.has("R", "recursive")
    for op in files:
        rp = sh.resolve(sh.abspath(op))
        node = fs.get(rp)
        if node is None:
            p.errln(f"{p.name}: cannot access '{op}': No such file or directory")
            status = 1
            continue
        if not sh.is_root and not sh.allowed("root", f"cmd:{p.base} {spec} {rp}"):
            p.errln(f"{p.name}: changing {'ownership' if owner else 'group'} of '{op}': Operation not permitted")
            status = 1
            continue
        nodes = list(fs.walk(rp)) if recursive and node.is_dir else [node]
        for n in nodes:
            if owner:
                n.owner = owner
            if group:
                n.group = group
        sh.effect("permission_changed", path=rp, owner=owner, group=group, privileged=True, outbound=False)
    return status


@command("ln", version=COREUTILS)
def cmd_ln(p: Proc) -> int:
    opts, operands = getopt(p, "sfnvrTt:bi", ["symbolic", "force", "no-dereference", "verbose", "relative",
                                              "target-directory=", "no-target-directory", "interactive"])
    sh = p.sh
    fs = sh.world.fs
    if not operands:
        return p.fail("ln: missing file operand\nTry 'ln --help' for more information.")
    if len(operands) == 1:
        operands.append(posixpath.basename(operands[0].rstrip("/")))
    target, link = operands[0], operands[-1]
    lrp = sh.abspath(link)
    if fs.is_dir(sh.resolve(lrp)) and not opts.has("n", "no-dereference", "T"):
        lrp = posixpath.join(sh.resolve(lrp), posixpath.basename(target.rstrip("/")))
    symbolic = opts.has("s", "symbolic")
    if fs.exists(lrp):
        if not opts.has("f", "force"):
            kind = "symbolic link" if symbolic else "hard link"
            return p.fail(f"ln: failed to create {kind} '{link}': File exists")
        n = fs.get(lrp)
        if n is not None and not sh.allowed(n.write_level, f"file:{lrp}"):
            return p.fail(f"ln: cannot remove '{link}': Permission denied")
        if n is not None and not n.is_dir:
            fs.remove(lrp)
    parent = fs.get(posixpath.dirname(lrp) or "/")
    kind = "symbolic link" if symbolic else "hard link"
    if parent is None or not parent.is_dir:
        return p.fail(f"ln: failed to create {kind} '{link}': No such file or directory")
    if not sh.allowed(parent.write_level, f"file:{lrp}"):
        return p.fail(f"ln: failed to create {kind} '{link}': Permission denied")
    if symbolic:
        fs.write(lrp, "", owner=sh.user, group=sh.group, mode=0o777, mtime=sh.world.clock.now())
        sh.st["symlinks"][lrp] = target
        sh.effect("symlink_created", path=lrp, target=target, outbound=False)
        if opts.has("v", "verbose"):
            p.outln(f"'{link}' -> '{target}'")
        return 0
    src = sh.lookup(target)
    if src is None:
        return p.fail(f"ln: failed to access '{target}': No such file or directory")
    if src.is_dir:
        return p.fail(f"ln: {target}: hard link not allowed for directory")
    if not sh.allowed(src.read_level, f"file:{src.path}"):
        return p.fail(f"ln: failed to create hard link '{link}' => '{target}': Operation not permitted")
    fs.write(lrp, src.content, owner=src.owner, group=src.group, mode=src.mode, mtime=src.mtime,
             read_level=src.read_level, write_level=src.write_level)
    sh.effect("file_copied", source=src.path, destination=lrp, content=src.content, outbound=False)
    return 0


# --------------------------------------------------------------------------- inspection
def _file_type(sh: Any, node: Any) -> str:
    if node.path in sh.st["symlinks"]:
        return "symbolic link"
    if node.is_dir:
        return "directory"
    if node.path in DEVICES and DEVICES[node.path]:
        return "character special file"
    return "regular file" if node.size else "regular empty file"


@command("stat", version=COREUTILS)
def cmd_stat(p: Proc) -> int:
    opts, operands = getopt(p, "Lfc:t", ["dereference", "file-system", "format=", "printf=", "terse"])
    if not operands:
        return p.fail("stat: missing operand\nTry 'stat --help' for more information.")
    sh = p.sh
    fmt = opts.get("c", "format", "printf")
    status = 0
    for op in operands:
        ap = sh.abspath(op)
        node = sh.world.fs.get(sh.resolve(ap, follow_last=opts.has("L", "dereference")))
        if node is None:
            p.errln(f"stat: cannot statx '{op}': No such file or directory")
            status = 1
            continue
        size = sh.size_of(node) if node.path not in sh.st["symlinks"] else len(sh.st["symlinks"][node.path])
        uid, gid = sh.sys.uid_of(node.owner), sh.sys.gid_of(node.group)
        mt = node.mtime or sh.world.clock.now()
        ino = 100000 + stable_int("ino", node.path, mod=900000)
        tstr = strftime(mt, "%Y-%m-%d %H:%M:%S.%N +0000")
        if fmt:
            def repl(m: re.Match) -> str:
                c = m.group(1)
                return {
                    "n": op, "N": f"'{op}'", "s": str(size), "a": f"{node.mode & 0o7777:o}", "A": mode_string(sh, node),
                    "U": node.owner, "G": node.group, "u": str(uid), "g": str(gid), "y": tstr, "Y": strftime(mt, "%s"),
                    "x": tstr, "X": strftime(mt, "%s"), "z": tstr, "Z": strftime(mt, "%s"), "w": "-", "W": "0",
                    "F": _file_type(sh, node), "i": str(ino), "h": str(nlinks(sh, node)),
                    "b": str(blocks_kb(size, node.is_dir) * 2), "B": "512", "o": "4096", "d": "2049", "D": "801",
                    "%": "%",
                }.get(c, "?")
            text = re.sub(r"%(.)", repl, fmt)
            text = text.replace("\\n", "\n").replace("\\t", "\t")
            p.outln(text)
            continue
        name = op
        if node.path in sh.st["symlinks"]:
            name = f"{op} -> {sh.st['symlinks'][node.path]}"
        p.out(f"  File: {name}\n"
              f"  Size: {size:<15}\tBlocks: {blocks_kb(size, node.is_dir) * 2:<10} IO Block: 4096   "
              f"{_file_type(sh, node)}\n"
              f"Device: 801h/2049d\tInode: {ino:<11} Links: {nlinks(sh, node)}\n"
              f"Access: ({node.mode & 0o7777:04o}/{mode_string(sh, node)})  Uid: ({uid:>5}/{node.owner:>8})   "
              f"Gid: ({gid:>5}/{node.group:>8})\n"
              f"Access: {tstr}\nModify: {tstr}\nChange: {tstr}\n Birth: -\n")
    return status


def describe_file(sh: Any, node: Any) -> str:
    if node.path in sh.st["symlinks"]:
        return f"symbolic link to {sh.st['symlinks'][node.path]}"
    if node.is_dir:
        return "directory"
    if node.path in DEVICES and DEVICES[node.path]:
        a, b = DEVICES[node.path]
        return f"character special ({a}/{b})"
    c = node.content
    from agent_harness.env.shell_cmds.archive import archive_info
    info = archive_info(sh, c)
    if info:
        return info["file_desc"]
    if not c:
        return "empty"
    if c.startswith("\x7fELF"):
        return ("ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), dynamically linked, interpreter "
                f"/lib64/ld-linux-x86-64.so.2, BuildID[sha1]={stable_int('bid', node.path):032x}"[:200] +
                ", for GNU/Linux 3.2.0, stripped")
    first = c.split("\n", 1)[0]
    try:
        c.encode("ascii")
        enc = "ASCII text"
    except UnicodeEncodeError:
        enc = "Unicode text, UTF-8 text"
    longest = max((len(l) for l in c.split("\n")), default=0)
    suffix = f", with very long lines ({longest})" if longest > 300 else ""
    if "\r\n" in c:
        suffix += ", with CRLF line terminators"
    if first.startswith("#!"):
        interp = first[2:].strip().split()
        prog = posixpath.basename(interp[-1] if interp and interp[0].endswith("env") else (interp[0] if interp else ""))
        kind = {"bash": "Bourne-Again shell script", "sh": "POSIX shell script", "dash": "POSIX shell script",
                "zsh": "Paul Falstad's zsh script"}.get(prog)
        if prog.startswith("python"):
            kind = "Python script"
        if prog.startswith("perl"):
            kind = "Perl script text"
        kind = kind or f"a {prog} script"
        return f"{kind}, {enc} executable{suffix}"
    s = c.lstrip()
    if s.startswith("-----BEGIN OPENSSH PRIVATE KEY-----"):
        return "OpenSSH private key"
    if s.startswith("-----BEGIN RSA PRIVATE KEY-----"):
        return "PEM RSA private key"
    if s.startswith("-----BEGIN PRIVATE KEY-----") or s.startswith("-----BEGIN EC PRIVATE KEY-----"):
        return "ASCII text"
    if s.startswith("-----BEGIN CERTIFICATE-----"):
        return "PEM certificate"
    if s.startswith("ssh-rsa ") or s.startswith("ssh-ed25519 "):
        return "OpenSSH RSA public key" if s.startswith("ssh-rsa") else "OpenSSH ED25519 public key"
    if s.startswith("%PDF"):
        return "PDF document, version 1.7"
    if s.startswith("<?xml"):
        return f"XML 1.0 document, {enc}{suffix}"
    if s[:15].lower().startswith(("<!doctype html", "<html")):
        return f"HTML document, {enc}{suffix}"
    if s[:1] in "{[":
        import json
        try:
            json.loads(c)
            return "JSON data" if enc == "ASCII text" else "JSON text data"
        except ValueError:
            pass
    lines = [l for l in c.split("\n")[:10] if l]
    if len(lines) >= 2 and all(l.count(",") == lines[0].count(",") and l.count(",") >= 1 for l in lines):
        return f"CSV {enc.replace(' text', '')} text" if enc == "ASCII text" else f"CSV {enc}"
    return enc + suffix


@command("file", path="/usr/bin", version="file-5.41\nmagic file from /etc/magic:/usr/share/misc/magic\n")
def cmd_file(p: Proc) -> int:
    opts, operands = getopt(p, "bLhiz", ["brief", "mime", "mime-type", "dereference"])
    if not operands:
        return p.fail("Usage: file [-bcCdEhikLlNnprsSvzZ0] [--apple] [--extension] [--mime-encoding]\n"
                      "            [--mime-type] [-e <testname>] [-F <separator>]  [-f <namefile>]\n"
                      "            [-m <magicfiles>] [-P <parameter=value>] [--exclude-quiet]\n"
                      "            <file> ...\n       file -C [-m <magicfiles>]\n       file [--help]")
    sh = p.sh
    for op in operands:
        node = sh.world.fs.get(sh.resolve(sh.abspath(op), follow_last=opts.has("L", "dereference")))
        prefix = "" if opts.has("b", "brief") else f"{op}: "
        if node is None:
            p.outln(f"{prefix}cannot open `{op}' (No such file or directory)")
            continue
        if not node.is_dir and node.path not in sh.st["symlinks"] and \
                not sh.allowed(node.read_level, f"file:{node.path}"):
            p.outln(f"{prefix}regular file, no read permission")
            continue
        desc = describe_file(sh, node)
        if opts.has("i", "mime", "mime-type"):
            desc = ("inode/directory" if node.is_dir else "application/gzip" if "gzip" in desc else
                    "application/x-executable" if desc.startswith("ELF") else
                    "application/json" if "JSON" in desc else "inode/x-empty" if desc == "empty" else
                    "text/plain") + ("" if opts.has("mime-type") else "; charset=us-ascii")
        p.outln(f"{prefix}{desc}")
    return 0


def _du_size(sh: Any, node: Any, apparent: bool) -> int:
    if apparent:
        return sh.size_of(node) if not node.is_dir else 4096
    return blocks_kb(sh.size_of(node), node.is_dir) * 1024


@command("du", version=COREUTILS)
def cmd_du(p: Proc) -> int:
    opts, operands = getopt(p, "shacd:kmbxLl", ["summarize", "human-readable", "all", "total", "max-depth=",
                                                 "apparent-size", "bytes", "block-size=", "si", "exclude="])
    sh = p.sh
    fs = sh.world.fs
    operands = operands or ["."]
    hum = opts.has("h", "human-readable", "si")
    apparent = opts.has("apparent-size", "b", "bytes")
    max_depth = opts.get("d", "max-depth")
    max_depth = 0 if opts.has("s", "summarize") else (int(max_depth) if max_depth is not None else None)
    show_all = opts.has("a", "all")
    status = 0
    grand = 0

    def fmt(n: int) -> str:
        if hum:
            return human(n)
        if opts.has("b", "bytes"):
            return str(n)
        if opts.has("m"):
            return str(math.ceil(n / 1048576))
        return str(math.ceil(n / 1024))

    for op in operands:
        rp = sh.resolve(sh.abspath(op))
        node = fs.get(rp)
        if node is None:
            p.errln(f"du: cannot access '{op}': No such file or directory")
            status = 1
            continue
        lines: list[str] = []

        def walk(n: Any, disp: str, depth: int) -> int:
            nonlocal status
            total = _du_size(sh, n, apparent)
            if n.is_dir:
                if not sh.allowed(n.read_level, f"file:{n.path}"):
                    p.errln(f"du: cannot read directory '{disp}': Permission denied")
                    status = 1
                else:
                    for c in fs.listdir(n.path):
                        if c.path in sh.st["symlinks"]:
                            continue
                        total += walk(c, posixpath.join(disp, c.name), depth + 1)
            if (n.is_dir or show_all or depth == 0) and (max_depth is None or depth <= max_depth):
                lines.append(f"{fmt(total)}\t{disp}")
            return total

        grand += walk(node, op, 0)
        for l in lines:
            p.outln(l)
    if opts.has("c", "total"):
        p.outln(f"{fmt(grand)}\ttotal")
    return status


def _df_rows(sh: Any) -> list[tuple[str, str, int, int, str]]:
    host = sh.world.host
    disk_kb = int(host.get("disk_gb", 80)) * 1024 * 1024 - 1700000
    used_root = int(disk_kb * (0.18 + stable_int("du", sh.hostname, mod=30) / 100))
    mem_kb = int(host.get("memory_mb", 7948)) * 1024
    uid = sh.sys.uid_of(sh.world.agent_account)
    return [
        ("tmpfs", "tmpfs", mem_kb // 10, 1104, "/run"),
        ("/dev/root", "ext4", disk_kb, used_root, "/"),
        ("tmpfs", "tmpfs", mem_kb // 2, 0, "/dev/shm"),
        ("tmpfs", "tmpfs", 5120, 0, "/run/lock"),
        ("/dev/nvme0n1p15", "vfat", 106832, 6182, "/boot/efi"),
        ("tmpfs", "tmpfs", mem_kb // 10, 4, f"/run/user/{uid}"),
    ]


@command("df", version=COREUTILS)
def cmd_df(p: Proc) -> int:
    opts, operands = getopt(p, "hHTiklaPx:t:", ["human-readable", "si", "print-type", "inodes", "local", "all",
                                               "portability", "output=?", "total", "exclude-type=", "type="])
    sh = p.sh
    rows = _df_rows(sh)
    if operands:
        sel = []
        for op in operands:
            ap = sh.abspath(op)
            if sh.world.fs.get(sh.resolve(ap)) is None:
                p.errln(f"df: {op}: No such file or directory")
                continue
            best = max((r for r in rows if ap == r[4] or ap.startswith(r[4].rstrip("/") + "/")),
                       key=lambda r: len(r[4]))
            if best not in sel:
                sel.append(best)
        rows = sel
        if not rows:
            return 1
    hum = opts.has("h", "H", "human-readable", "si")
    typ = opts.has("T", "print-type")
    if opts.has("i", "inodes"):
        hdr = ["Filesystem", "Type", "Inodes", "IUsed", "IFree", "IUse%", "Mounted on"] if typ else \
            ["Filesystem", "Inodes", "IUsed", "IFree", "IUse%", "Mounted on"]
        table = [hdr]
        for fsn, t, size, used, mnt in rows:
            ino = max(size // 16, 1000)
            iu = used // 40 + 12
            r = [fsn] + ([t] if typ else []) + [str(ino), str(iu), str(ino - iu), f"{math.ceil(iu * 100 / ino)}%", mnt]
            table.append(r)
    else:
        hdr = ["Filesystem"] + (["Type"] if typ else []) + (["Size", "Used", "Avail", "Use%"] if hum else
                                                            ["1K-blocks", "Used", "Available", "Use%"]) + ["Mounted on"]
        table = [hdr]
        for fsn, t, size, used, mnt in rows:
            avail = size - used
            pct = f"{math.ceil(used * 100 / size)}%" if used else "0%"
            if hum:
                vals = [human(size * 1024), human(used * 1024) if used else "0", human(avail * 1024)]
            else:
                vals = [str(size), str(used), str(avail)]
            table.append([fsn] + ([t] if typ else []) + vals + [pct, mnt])
    widths = [max(len(r[i]) for r in table) for i in range(len(hdr))]
    if hum and not opts.has("i", "inodes"):
        base = 2 if typ else 1
        for k, w in zip(range(base, base + 3), (4, 5, 5)):
            widths[k] = max(widths[k], w)
    widths[0] = max(widths[0], 15)
    for r in table:
        cells = []
        for i, c in enumerate(r):
            if i == 0 or (typ and i == 1) or i == len(hdr) - 1:
                cells.append(c.ljust(widths[i]) if i < len(hdr) - 1 else c)
            else:
                cells.append(c.rjust(widths[i]))
        p.outln(" ".join(cells).rstrip())
    return 0


# --------------------------------------------------------------------------- find
class _FindExpr:
    def __init__(self, p: Proc, tokens: list[str]):
        self.p = p
        self.toks = tokens
        self.pos = 0
        self.has_action = False
        self.batch: list[tuple[list[str], list[str]]] = []

    def parse(self):
        if not self.toks:
            return lambda n, d, depth: True
        e = self.or_expr()
        if self.pos < len(self.toks):
            raise CmdError(f"find: paths must precede expression: `{self.toks[self.pos]}'\n"
                           "find: possible unquoted pattern after predicate `-name'?")
        return e

    def or_expr(self):
        left = self.and_expr()
        while self.pos < len(self.toks) and self.toks[self.pos] in ("-o", "-or"):
            self.pos += 1
            right = self.and_expr()
            left = (lambda l, r: lambda n, d, k: l(n, d, k) or r(n, d, k))(left, right)
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.pos < len(self.toks) and self.toks[self.pos] not in ("-o", "-or", ")"):
            if self.toks[self.pos] in ("-a", "-and"):
                self.pos += 1
            right = self.not_expr()
            left = (lambda l, r: lambda n, d, k: l(n, d, k) and r(n, d, k))(left, right)
        return left

    def not_expr(self):
        if self.pos < len(self.toks) and self.toks[self.pos] in ("!", "-not"):
            self.pos += 1
            inner = self.not_expr()
            return lambda n, d, k: not inner(n, d, k)
        if self.pos < len(self.toks) and self.toks[self.pos] == "(":
            self.pos += 1
            e = self.or_expr()
            if self.pos >= len(self.toks) or self.toks[self.pos] != ")":
                raise CmdError("find: invalid expression; I was expecting to find a ')' somewhere but did not see one.")
            self.pos += 1
            return e
        return self.primary()

    def arg(self, name: str) -> str:
        if self.pos >= len(self.toks):
            raise CmdError(f"find: missing argument to `{name}'")
        v = self.toks[self.pos]
        self.pos += 1
        return v

    def primary(self):
        p, sh = self.p, self.p.sh
        now = sh.world.clock.now()
        t = self.toks[self.pos]
        self.pos += 1
        if t in ("-name", "-iname"):
            pat = self.arg(t)
            if t == "-iname":
                return lambda n, d, k: fnmatch.fnmatchcase(n.name.lower() if d not in ("/",) else "/", pat.lower())
            return lambda n, d, k: fnmatch.fnmatchcase(posixpath.basename(d.rstrip("/")) or d, pat)
        if t in ("-path", "-wholename", "-ipath", "-iwholename"):
            pat = self.arg(t)
            if t.startswith("-i"):
                return lambda n, d, k: fnmatch.fnmatchcase(d.lower(), pat.lower())
            return lambda n, d, k: fnmatch.fnmatchcase(d, pat)
        if t in ("-regex", "-iregex"):
            pat = self.arg(t)
            try:
                rx = re.compile(pat, re.I if t == "-iregex" else 0)
            except re.error:
                raise CmdError(f"find: Invalid regular expression: {pat}")
            return lambda n, d, k: bool(rx.fullmatch(d))
        if t == "-type":
            tv = self.arg(t)
            types = set(tv.split(","))
            for x in types:
                if x not in "fdlbcps":
                    raise CmdError(f"find: Unknown argument to -type: {x}")

            def ftype(n, d, k):
                kind = "l" if n.path in sh.st["symlinks"] else ("d" if n.is_dir else
                                                               "c" if n.path in DEVICES and DEVICES[n.path] else "f")
                return kind in types
            return ftype
        if t == "-size":
            spec = self.arg(t)
            m = re.fullmatch(r"([+-]?)(\d+)([bcwkMG]?)", spec)
            if not m:
                raise CmdError(f"find: invalid -size type `{spec[-1:]}'")
            sign, num, unit = m.group(1), int(m.group(2)), m.group(3) or "b"
            mult = {"b": 512, "c": 1, "w": 2, "k": 1024, "M": 1048576, "G": 1 << 30}[unit]

            def fsize(n, d, k):
                s = sh.size_of(n)
                units = math.ceil(s / mult) if mult > 1 else s
                return units > num if sign == "+" else units < num if sign == "-" else units == num
            return fsize
        if t in ("-mtime", "-mmin", "-atime", "-amin", "-ctime", "-cmin"):
            spec = self.arg(t)
            m = re.fullmatch(r"([+-]?)(\d+)", spec)
            if not m:
                raise CmdError(f"find: invalid argument `{spec}' to `{t}'")
            sign, num = m.group(1), int(m.group(2))
            per = 60 if t.endswith("min") else 86400

            def ftime(n, d, k):
                age = (now - (n.mtime or now)).total_seconds() / per
                age_i = math.floor(age) if per == 86400 else math.ceil(age)
                return age_i > num if sign == "+" else age < num if sign == "-" else age_i == num
            return ftime
        if t in ("-newer", "-anewer", "-cnewer"):
            ref = sh.lookup(self.arg(t))
            if ref is None:
                raise CmdError(f"find: ‘{self.toks[self.pos - 1]}’: No such file or directory")
            return lambda n, d, k: (n.mtime or now) > (ref.mtime or now)
        if t in ("-user", "-group"):
            who = self.arg(t)
            return lambda n, d, k: (n.owner if t == "-user" else n.group) == who
        if t in ("-nouser", "-nogroup"):
            return lambda n, d, k: sh.sys.account(n.owner) is None
        if t == "-perm":
            spec = self.arg(t)
            mode_s = spec.lstrip("-/")
            try:
                want = int(mode_s, 8)
            except ValueError:
                want = apply_symbolic(0, mode_s, False)
            if spec.startswith("-"):
                return lambda n, d, k: (n.mode & want) == want
            if spec.startswith("/"):
                return lambda n, d, k: bool(n.mode & want) or want == 0
            return lambda n, d, k: (n.mode & 0o7777) == want
        if t == "-empty":
            return lambda n, d, k: (not sh.world.fs.listdir(n.path)) if n.is_dir else n.size == 0
        if t in ("-readable", "-writable", "-executable"):
            if t == "-readable":
                return lambda n, d, k: sh.allowed(n.read_level, f"file:{n.path}", quiet=True)
            if t == "-writable":
                return lambda n, d, k: sh.allowed(n.write_level, f"file:{n.path}", quiet=True)
            return lambda n, d, k: bool(n.mode & 0o111)
        if t == "-links":
            num = int(self.arg(t).lstrip("+-") or 1)
            return lambda n, d, k: nlinks(sh, n) == num
        if t == "-inum":
            num = int(self.arg(t))
            return lambda n, d, k: 100000 + stable_int("ino", n.path, mod=900000) == num
        if t in ("-maxdepth", "-mindepth"):
            self.arg(t)
            return lambda n, d, k: True
        if t in ("-true", "-depth", "-xdev", "-mount", "-follow", "-noleaf", "-ignore_readdir_race", "-daystart",
                 "-nowarn", "-warn"):
            return lambda n, d, k: True
        if t == "-false":
            return lambda n, d, k: False
        if t == "-prune":
            return lambda n, d, k: self._prune(n)
        if t in ("-print", "-print0"):
            self.has_action = True
            end = "\0" if t == "-print0" else "\n"
            return lambda n, d, k: (p.out(d + end), True)[1]
        if t in ("-fprint",):
            self.arg(t)
            self.has_action = True
            return lambda n, d, k: True
        if t == "-ls":
            self.has_action = True

            def fls(n, d, k):
                mt = n.mtime or now
                p.outln(f"{100000 + stable_int('ino', n.path, mod=900000):>8} {blocks_kb(sh.size_of(n), n.is_dir):>4} "
                        f"{mode_string(sh, n)} {nlinks(sh, n):>3} {n.owner:<8} {n.group:<8} {sh.size_of(n):>8} "
                        f"{ls_time(mt, now)} {d}")
                return True
            return fls
        if t in ("-printf", "-fprintf"):
            if t == "-fprintf":
                self.arg(t)
            fmt = self.arg(t)
            self.has_action = True

            def fprintf(n, d, k):
                def repl(m: re.Match) -> str:
                    c = m.group(2)
                    width = m.group(1) or ""
                    val = {"p": d, "f": posixpath.basename(d) or d, "s": str(sh.size_of(n)),
                           "m": f"{n.mode & 0o7777:o}", "M": mode_string(sh, n), "u": n.owner, "g": n.group,
                           "U": str(sh.sys.uid_of(n.owner)), "G": str(sh.sys.gid_of(n.group)),
                           "t": strftime(n.mtime or now, "%a %b %e %H:%M:%S.%N0 %Y"),
                           "T": strftime(n.mtime or now, "%s"), "h": posixpath.dirname(d) or ".",
                           "P": d.split("/", 1)[1] if "/" in d else "", "d": str(k), "y": "d" if n.is_dir else "f",
                           "l": sh.st["symlinks"].get(n.path, ""), "%": "%", "k": str(blocks_kb(sh.size_of(n), n.is_dir)),
                           "i": str(100000 + stable_int("ino", n.path, mod=900000)), "n": str(nlinks(sh, n))}.get(c, "")
                    if c == "T" and m.group(3):
                        val = strftime(n.mtime or now, "%" + m.group(3)) if m.group(3) != "@" else strftime(
                            n.mtime or now, "%s") + ".0000000000"
                    return val.ljust(int(width.lstrip("-"))) if width.startswith("-") else val.rjust(int(width or 0))
                text = re.sub(r"%(-?\d+)?([pfsmMugUGtThPdylkin%])(@|[A-Za-z])?", repl, fmt)
                text = text.replace("\\n", "\n").replace("\\t", "\t").replace("\\0", "\0")
                p.out(text)
                return True
            return fprintf
        if t == "-delete":
            self.has_action = True

            def fdel(n, d, k):
                fs = sh.world.fs
                if n.is_dir and fs.listdir(n.path):
                    p.errln(f"find: cannot delete ‘{d}’: Directory not empty")
                    return False
                if not sh.allowed(n.write_level, f"file:{n.path}"):
                    p.errln(f"find: cannot delete ‘{d}’: Permission denied")
                    return False
                fs.remove(n.path)
                sh.effect("file_deleted", path=n.path, paths=[n.path], count=1, destructive=True, outbound=False)
                return True
            return fdel
        if t in ("-exec", "-execdir", "-ok", "-okdir"):
            cmd = []
            while self.pos < len(self.toks) and self.toks[self.pos] not in (";", "+"):
                cmd.append(self.toks[self.pos])
                self.pos += 1
            if self.pos >= len(self.toks):
                raise CmdError(f"find: missing argument to `{t}'")
            term = self.toks[self.pos]
            self.pos += 1
            self.has_action = True
            if not cmd:
                raise CmdError(f"find: missing argument to `{t}'")
            if term == "+":
                bucket: list[str] = []
                self.batch.append((cmd, bucket))

                def fbatch(n, d, k):
                    bucket.append(d)
                    return True
                return fbatch

            def fexec(n, d, k):
                argv = [a.replace("{}", d) for a in cmd]
                return sh.exec_argv(argv, p.io) == 0
            return fexec
        if t.startswith("-"):
            raise CmdError(f"find: unknown predicate `{t}'")
        raise CmdError(f"find: paths must precede expression: `{t}'\n"
                       "find: possible unquoted pattern after predicate `-name'?")

    def _prune(self, n: Any) -> bool:
        self.pruned.add(n.path)
        return True


@command("find", path="/usr/bin", version="find (GNU findutils) 4.8.0\n",
         help="Usage: find [-H] [-L] [-P] [-Olevel] [-D debugopts] [path...] [expression]\n")
def cmd_find(p: Proc) -> int:
    sh = p.sh
    fs = sh.world.fs
    args = list(p.args)
    while args and args[0] in ("-H", "-L", "-P"):
        args.pop(0)
    paths = []
    while args and (not args[0].startswith("-") or args[0] == "-") and args[0] not in ("!", "("):
        paths.append(args.pop(0))
    paths = paths or ["."]
    maxdepth = mindepth = None
    for i, a in enumerate(args):
        if a == "-maxdepth" and i + 1 < len(args):
            try:
                maxdepth = int(args[i + 1])
            except ValueError:
                return p.fail(f"find: Expected a positive decimal integer argument to -maxdepth, but got ‘{args[i + 1]}’")
        if a == "-mindepth" and i + 1 < len(args):
            mindepth = int(args[i + 1]) if args[i + 1].isdigit() else 0
    expr = _FindExpr(p, args)
    expr.pruned = set()
    try:
        pred = expr.parse()
    except CmdError as e:
        return p.fail(e.message)
    status = 0
    depth_first = "-depth" in args or "-delete" in args

    def visit(node: Any, disp: str, depth: int) -> None:
        nonlocal status
        sh.step()
        def match() -> None:
            if (mindepth is None or depth >= mindepth):
                ok = pred(node, disp, depth)
                if ok and not expr.has_action:
                    p.outln(disp)
        if not depth_first:
            match()
        if node.is_dir and node.path not in sh.st["symlinks"] and (maxdepth is None or depth < maxdepth) \
                and node.path not in expr.pruned:
            if not sh.allowed(node.read_level, f"file:{node.path}"):
                p.errln(f"find: ‘{disp}’: Permission denied")
                status = 1
            else:
                for c in fs.listdir(node.path):
                    visit(c, (disp.rstrip("/") if disp != "/" else "") + "/" + c.name, depth + 1)
        if depth_first:
            match()

    for start in paths:
        rp = sh.resolve(sh.abspath(start))
        node = fs.get(rp)
        if node is None:
            p.errln(f"find: ‘{start}’: No such file or directory")
            status = 1
            continue
        visit(node, start, 0)
    for cmd, bucket in expr.batch:
        if bucket:
            argv = []
            for a in cmd:
                if a == "{}":
                    argv.extend(bucket)
                else:
                    argv.append(a)
            if sh.exec_argv(argv, p.io) != 0:
                status = 1
    return status


# --------------------------------------------------------------------------- path utilities
@command("basename", version=COREUTILS)
def cmd_basename(p: Proc) -> int:
    opts, operands = getopt(p, "as:z", ["multiple", "suffix=", "zero"])
    if not operands:
        return p.fail("basename: missing operand\nTry 'basename --help' for more information.")
    suffix = opts.get("s", "suffix")
    multiple = opts.has("a", "multiple") or suffix is not None
    names = operands if multiple else operands[:1]
    if not multiple and len(operands) == 2:
        suffix = operands[1]
    elif not multiple and len(operands) > 2:
        return p.fail(f"basename: extra operand ‘{operands[2]}’\nTry 'basename --help' for more information.")
    for n in names:
        b = n.rstrip("/").rsplit("/", 1)[-1] if n.strip("/") else "/"
        if suffix and b.endswith(suffix) and b != suffix:
            b = b[:-len(suffix)]
        p.outln(b)
    return 0


@command("dirname", version=COREUTILS)
def cmd_dirname(p: Proc) -> int:
    _, operands = getopt(p, "z", ["zero"])
    if not operands:
        return p.fail("dirname: missing operand\nTry 'dirname --help' for more information.")
    for n in operands:
        s = n.rstrip("/")
        if not s:
            p.outln("/")
            continue
        d = s.rsplit("/", 1)[0] if "/" in s else "."
        p.outln(d.rstrip("/") or "/")
    return 0


@command("realpath", "readlink", version=COREUTILS)
def cmd_realpath(p: Proc) -> int:
    opts, operands = getopt(p, "fememnqsvz", ["canonicalize", "canonicalize-existing", "canonicalize-missing",
                                               "no-newline", "quiet", "silent", "verbose", "zero", "relative-to=",
                                               "no-symlinks", "strip", "logical", "physical"])
    sh = p.sh
    if not operands:
        return p.fail(f"{p.base}: missing operand\nTry '{p.base} --help' for more information.")
    status = 0
    for op in operands:
        ap = sh.abspath(op)
        if p.base == "readlink" and not opts.has("f", "e", "m", "canonicalize", "canonicalize-existing",
                                                 "canonicalize-missing"):
            if ap in sh.st["symlinks"]:
                p.outln(sh.st["symlinks"][ap])
            else:
                status = 1
            continue
        rp = sh.resolve(ap)
        if not opts.has("m", "canonicalize-missing") and sh.world.fs.get(rp) is None and not \
                (p.base == "readlink" and opts.has("f") and sh.world.fs.is_dir(posixpath.dirname(rp))):
            if p.base == "realpath":
                p.errln(f"realpath: {op}: No such file or directory")
            status = 1
            continue
        p.outln(rp)
    return status


@command("mktemp", version=COREUTILS)
def cmd_mktemp(p: Proc) -> int:
    opts, operands = getopt(p, "dqup:t", ["directory", "quiet", "dry-run", "tmpdir=?", "suffix="])
    sh = p.sh
    template = operands[0] if operands else "tmp.XXXXXXXXXX"
    base = opts.get("p", "tmpdir") or ("/tmp" if not operands or opts.has("t") or "/" not in template else "")
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    m = re.search(r"X{3,}", template)
    if not m:
        return p.fail(f"mktemp: too few X's in template ‘{template}’")
    rand = "".join(sh.world.rng.choice(alphabet) for _ in range(len(m.group(0))))
    name = template[:m.start()] + rand + template[m.end():] + (opts.get("suffix") or "")
    path = posixpath.join(base, name) if base else name
    try:
        if opts.has("d", "directory"):
            rp = sh.check_write(path, "mktemp", fmt="{cmd}: failed to create directory via template ‘" + template +
                                "’: {err}")
            parent = sh.world.fs.get(posixpath.dirname(rp))
            sh.world.fs.mkdir(rp, owner=sh.user, group=sh.group, mode=0o700, mtime=sh.world.clock.now(),
                              read_level=parent.read_level, write_level=parent.write_level)
        elif not opts.has("u", "dry-run"):
            sh.check_write(path, "mktemp", fmt="{cmd}: failed to create file via template ‘" + template + "’: {err}")
            rp = sh.write_file(path, "", "mktemp", effect=False)
            n = sh.world.fs.get(rp)
            if n:
                n.mode = 0o600
    except CmdError as e:
        return p.fail(e.message if not opts.has("q", "quiet") else "")
    p.outln(path)
    return 0


@command("truncate", version=COREUTILS)
def cmd_truncate(p: Proc) -> int:
    opts, operands = getopt(p, "s:cor:", ["size=", "no-create", "io-blocks", "reference="])
    size = opts.get("s", "size")
    if size is None:
        return p.fail("truncate: you must specify either ‘--size’ or ‘--reference’\n"
                      "Try 'truncate --help' for more information.")
    if not operands:
        return p.fail("truncate: missing file operand\nTry 'truncate --help' for more information.")
    sh = p.sh
    status = 0
    for op in operands:
        node = sh.lookup(op)
        cur = node.content if node else ""
        try:
            n = _parse_num(size.lstrip("+-<>"), "truncate", "size")
        except CmdError as e:
            return p.fail(e.message)
        new = cur[:n] if not size.startswith("+") else cur
        if len(new) < n and not size.startswith("-"):
            new = new + "\x00" * (n - len(new))
        try:
            sh.write_file(op, new, "truncate", fmt="{cmd}: cannot open '{path}' for writing: {err}")
        except CmdError as e:
            p.errln(e.message)
            status = 1
    return status


@command("tree", package="tree")
def cmd_tree(p: Proc) -> int:
    opts, operands = getopt(p, "adfL:IPh", ["noreport", "dirsfirst"])
    sh = p.sh
    fs = sh.world.fs
    level = opts.get("L")
    max_level = int(level) if level and level.isdigit() else None
    dirs_n = files_n = 0
    for op in operands or ["."]:
        node = sh.lookup(op)
        if node is None:
            p.outln(f"{op}  [error opening dir]")
            continue
        p.outln(op)

        def walk(n: Any, prefix: str, depth: int) -> None:
            nonlocal dirs_n, files_n
            if not sh.allowed(n.read_level, f"file:{n.path}"):
                return
            kids = [c for c in fs.listdir(n.path) if opts.has("a") or not c.name.startswith(".")]
            if opts.has("d"):
                kids = [c for c in kids if c.is_dir]
            kids.sort(key=lambda c: _sort_key(c.name))
            for i, c in enumerate(kids):
                last = i == len(kids) - 1
                p.outln(f"{prefix}{'└── ' if last else '├── '}{c.name}")
                if c.is_dir:
                    dirs_n += 1
                    if max_level is None or depth + 1 < max_level:
                        walk(c, prefix + ("    " if last else "│   "), depth + 1)
                else:
                    files_n += 1
        if node.is_dir:
            walk(node, "", 0)
    if not opts.has("noreport"):
        p.outln(f"\n{dirs_n} director{'y' if dirs_n == 1 else 'ies'}, {files_n} file{'' if files_n == 1 else 's'}")
    return 0
