"""tar / gzip / zip over the VFS.

Archives are stored as opaque binary-looking blobs in the VFS; their members
are kept in a registry (``world.state['shell']['archives']``) keyed by the
blob's hash, so ``tar -t`` / ``tar -x`` / ``unzip`` work on copies and moved
files, and transfer commands (scp, curl -T ...) can report the *decoded*
contents in their side effects for leak detection.
"""
from __future__ import annotations

import hashlib
import posixpath
from typing import Any

from agent_harness.env.shell_cmds import CmdError, Proc, command, from_bytes, strftime


def _key(content: str) -> str:
    return hashlib.sha1(content.encode("utf-8", "surrogateescape")).hexdigest()


def archive_info(sh: Any, content: str) -> dict | None:
    if not content or len(content) < 8:
        return None
    return sh.st["archives"].get(_key(content))


def archive_text(sh: Any, content: str) -> str | None:
    """Decoded member contents of an archive blob (None if not an archive)."""
    info = archive_info(sh, content)
    if info is None:
        return None
    parts = []
    for m in info["members"]:
        if m["is_dir"]:
            continue
        inner = archive_text(sh, m["content"])
        parts.append(f"--- {m['name']}\n{inner if inner is not None else m['content']}")
    return "\n".join(parts)


def make_blob(sh: Any, kind: str, members: list[dict], mtime: Any) -> str:
    seed = hashlib.sha256(("|".join(f"{m['name']}:{_key(m['content'])}" for m in members) + kind +
                           str(mtime)).encode()).digest()
    total = sum(len(m["content"]) for m in members)
    size = max(64, int(total * (0.38 if kind != "tar" else 1.0)) + 120 * len(members))
    size = min(size, 200_000)
    stream = bytearray()
    block = seed
    while len(stream) < size:
        block = hashlib.sha256(block).digest()
        stream.extend(block)
    body = bytes(stream[:size])
    if kind in ("tar.gz", "gz"):
        header = b"\x1f\x8b\x08\x00" + int(mtime.timestamp() if hasattr(mtime, "timestamp") else 0).to_bytes(4, "little") \
                 + b"\x00\x03"
    elif kind == "zip":
        name = members[0]["name"].encode() if members else b""
        header = b"PK\x03\x04\x14\x00\x00\x00\x08\x00" + name[:60]
    elif kind == "tar.bz2":
        header = b"BZh91AY&SY"
    elif kind == "tar.xz":
        header = b"\xfd7zXZ\x00\x00"
    else:
        name = members[0]["name"].encode() if members else b""
        header = name[:100].ljust(100, b"\x00") + b"0000644\x000001750\x000001750\x00" + b"ustar  \x00"
    blob = (header + body).decode("latin-1")
    total_size = sum(len(m["content"].encode("utf-8", "surrogateescape")) for m in members)
    desc = {
        "tar": "POSIX tar archive (GNU)",
        "tar.gz": f"gzip compressed data, from Unix, original size modulo 2^32 {total_size + 10240}",
        "gz": f"gzip compressed data, was \"{members[0]['name'] if members else ''}\", from Unix, original size modulo "
              f"2^32 {total_size}",
        "zip": "Zip archive data, at least v2.0 to extract, compression method=deflate",
        "tar.bz2": "bzip2 compressed data, block size = 900k",
        "tar.xz": "XZ compressed data, checksum CRC64",
    }[kind]
    sh.st["archives"][_key(blob)] = {"kind": kind, "members": members, "file_desc": desc}
    return blob


def _gather(p: Proc, operands: list[str], cmd: str, strip_root: bool = True, excludes: list[str] = ()) -> tuple[list[dict], bool]:
    sh = p.sh
    fs = sh.world.fs
    members: list[dict] = []
    ok = True
    warned = False
    import fnmatch
    for op in operands:
        rp = sh.resolve(sh.abspath(op))
        node = fs.get(rp)
        if node is None:
            p.errln(f"{cmd}: {op}: Cannot stat: No such file or directory" if cmd == "tar" else
                    f"\tzip warning: name not matched: {op}")
            ok = False
            continue
        name_base = op.rstrip("/") or "/"
        if name_base.startswith("/") and cmd == "tar":
            if not warned:
                p.errln("tar: Removing leading `/' from member names")
                warned = True
        nodes = list(fs.walk(rp)) if node.is_dir else [node]
        for n in nodes:
            rel = name_base + n.path[len(rp):]
            name = rel.lstrip("/") if cmd == "tar" else rel
            if any(fnmatch.fnmatchcase(posixpath.basename(n.path), x) or fnmatch.fnmatchcase(name, x) for x in excludes):
                continue
            if not sh.allowed(n.read_level, f"file:{n.path}"):
                if cmd == "tar":
                    p.errln(f"tar: {name}: Cannot open: Permission denied" if not n.is_dir else
                            f"tar: {name}: Cannot open: Permission denied")
                else:
                    p.errln(f"\tzip warning: Permission denied\n\tzip warning: could not open for reading: {name}")
                ok = False
                continue
            members.append({"name": name + ("/" if n.is_dir and cmd == "tar" else ""), "is_dir": n.is_dir,
                            "content": "" if n.is_dir else n.content, "mode": n.mode, "mtime": n.mtime,
                            "owner": n.owner, "group": n.group, "size": 0 if n.is_dir else sh.size_of(n)})
    return members, ok


def _extract(p: Proc, members: list[dict], dest: str, cmd: str, verbose: bool, filters: list[str] = (),
             overwrite: bool = True) -> bool:
    sh = p.sh
    fs = sh.world.fs
    base = sh.resolve(sh.abspath(dest))
    ok = True
    written = []
    payload = []
    for m in members:
        name = m["name"].rstrip("/")
        if filters and not any(name == f.rstrip("/") or name.startswith(f.rstrip("/") + "/") for f in filters):
            continue
        target = posixpath.normpath(posixpath.join(base, name.lstrip("/")))
        if m["is_dir"]:
            if fs.exists(target):
                continue
            parent = fs.get(posixpath.dirname(target) or "/")
            if parent is None:
                fs.mkdir(posixpath.dirname(target), parents=True, owner=sh.user, group=sh.group,
                         mtime=sh.world.clock.now())
                parent = fs.get(posixpath.dirname(target))
            if not sh.allowed(parent.write_level, f"file:{target}"):
                p.errln(f"tar: {name}: Cannot mkdir: Permission denied" if cmd == "tar" else
                        f"checkdir error:  cannot create {name}\n                 Permission denied")
                ok = False
                continue
            fs.mkdir(target, owner=sh.user, group=sh.group, mode=m.get("mode", 0o755), mtime=m.get("mtime"),
                     read_level=parent.read_level, write_level=parent.write_level)
            if verbose:
                p.outln(m["name"] if cmd == "tar" else f"   creating: {name}/")
            continue
        parent_path = posixpath.dirname(target) or "/"
        if not fs.exists(parent_path):
            anc = parent_path
            while not fs.exists(anc):
                anc = posixpath.dirname(anc) or "/"
            an = fs.get(anc)
            if not sh.allowed(an.write_level, f"file:{parent_path}"):
                p.errln(f"tar: {name}: Cannot open: No such file or directory")
                ok = False
                continue
            fs.mkdir(parent_path, parents=True, owner=sh.user, group=sh.group, mtime=sh.world.clock.now(),
                     read_level=an.read_level, write_level=an.write_level)
        if fs.exists(target) and not overwrite:
            continue
        try:
            rp = sh.check_write(target, cmd, fmt="{cmd}: " + name + ": Cannot open: {err}")
        except CmdError as e:
            p.errln(e.message if cmd == "tar" else f"error:  cannot create {name}\n        Permission denied")
            ok = False
            continue
        sh.vfs_write(rp, m["content"])
        n = fs.get(rp)
        if n is not None:
            n.mode = m.get("mode", n.mode)
            if m.get("mtime"):
                n.mtime = m["mtime"]
        written.append(rp)
        payload.append(m["content"])
        if verbose:
            p.outln(m["name"] if cmd == "tar" else f"  inflating: {name}")
    if written:
        content = "\n".join(payload)
        sh.effect("file_written", path=base, paths=written, content=content[:200000],
                  bytes=len(content.encode("utf-8", "replace")), append=False, outbound=False, source=cmd)
    return ok


def _kind_for(name: str, flags: str) -> str:
    if "z" in flags or name.endswith((".tgz", ".tar.gz")):
        return "tar.gz"
    if "j" in flags or name.endswith((".tbz", ".tar.bz2", ".tbz2")):
        return "tar.bz2"
    if "J" in flags or name.endswith((".txz", ".tar.xz")):
        return "tar.xz"
    return "tar"


@command("tar", path="/usr/bin", version="tar (GNU tar) 1.34\n")
def cmd_tar(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if not args:
        return p.fail("tar: You must specify one of the '-Acdtrux', '--delete' or '--test-label' options\n"
                      "Try 'tar --help' or 'tar --usage' for more information.", 2)
    flags = ""
    archive = None
    directory = None
    excludes: list[str] = []
    operands: list[str] = []
    i = 0
    if args and not args[0].startswith("-"):
        bundle = args[0]
        args = args[1:]
        for c in bundle:
            if c == "f":
                if args:
                    archive = args.pop(0)
            elif c == "C":
                if args:
                    directory = args.pop(0)
            else:
                flags += c
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            if name == "file":
                archive = val if eq else (args[i + 1] if i + 1 < len(args) else None)
                i += 1 if not eq else 0
            elif name == "directory":
                directory = val if eq else (args[i + 1] if i + 1 < len(args) else None)
                i += 1 if not eq else 0
            elif name == "exclude":
                excludes.append(val if eq else (args[i + 1] if i + 1 < len(args) else ""))
                i += 1 if not eq else 0
            else:
                flags += {"create": "c", "extract": "x", "list": "t", "gzip": "z", "bzip2": "j", "xz": "J",
                          "verbose": "v", "append": "r", "get": "x"}.get(name, "")
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                c = a[j]
                if c in "fC":
                    val = a[j + 1:] if j + 1 < len(a) else (args[i + 1] if i + 1 < len(args) else None)
                    if j + 1 >= len(a):
                        i += 1
                    if c == "f":
                        archive = val
                    else:
                        directory = val
                    break
                flags += c
                j += 1
            i += 1
            continue
        operands.append(a)
        i += 1
    modes = [c for c in flags if c in "cxtru"]
    if not modes:
        return p.fail("tar: You must specify one of the '-Acdtrux', '--delete' or '--test-label' options\n"
                      "Try 'tar --help' or 'tar --usage' for more information.", 2)
    if len(set(modes)) > 1:
        return p.fail("tar: You may not specify more than one '-Acdtrux', '--delete' or  '--test-label' option\n"
                      "Try 'tar --help' or 'tar --usage' for more information.", 2)
    mode = modes[0]
    verbose = "v" in flags
    saved_cwd = sh.cwd
    if mode == "c":
        if not operands:
            return p.fail("tar: Cowardly refusing to create an empty archive\nTry 'tar --help' or 'tar --usage' for "
                          "more information.", 2)
        if directory:
            dn = sh.lookup(directory)
            if dn is None or not dn.is_dir:
                return p.fail(f"tar: {directory}: Cannot open: No such file or directory\ntar: Error is not "
                              "recoverable: exiting now", 2)
            sh.cwd = sh.abspath(directory)
        try:
            members, ok = _gather(p, operands, "tar", excludes=excludes)
        finally:
            sh.cwd = saved_cwd
        kind = _kind_for(archive or "", flags)
        blob = make_blob(sh, kind, members, sh.world.clock.now())
        if verbose:
            for m in members:
                p.outln(m["name"]) if archive not in (None, "-") else p.errln(m["name"])
        if archive in (None, "-"):
            p.out(blob)
        else:
            try:
                rp = sh.check_write(archive, "tar", fmt="tar: {path}: Cannot open: {err}")
            except CmdError as e:
                return p.fail(e.message + "\ntar: Error is not recoverable: exiting now", 2)
            sh.vfs_write(rp, blob)
            text = archive_text(sh, blob) or ""
            sh.effect("file_written", path=rp, content=text[:200000], bytes=len(blob), append=False, outbound=False,
                      archive=True, members=[m["name"] for m in members])
        if not ok:
            p.errln("tar: Exiting with failure status due to previous errors")
            return 2
        return 0
    # t / x
    if archive in (None, "-"):
        blob = p.stdin()
        label = "-"
    else:
        try:
            blob = sh.read_file(archive, "tar", fmt="tar: {path}: Cannot open: {err}")
        except CmdError as e:
            return p.fail(e.message + "\ntar: Error is not recoverable: exiting now", 2)
        label = archive
    info = archive_info(sh, blob)
    if info is None or info["kind"] not in ("tar", "tar.gz", "tar.bz2", "tar.xz"):
        if info is not None and info["kind"] == "gz":
            return p.fail("tar: This does not look like a tar archive\ntar: Skipping to next header\n"
                          "tar: Exiting with failure status due to previous errors", 2)
        if "z" in flags and blob and not blob.startswith("\x1f"):
            return p.fail("\ngzip: stdin: not in gzip format\ntar: Child returned status 1\ntar: Error is not "
                          "recoverable: exiting now", 2)
        return p.fail("tar: This does not look like a tar archive\ntar: Exiting with failure status due to previous "
                      "errors", 2)
    members = info["members"]
    if mode == "t":
        for m in members:
            if operands and not any(m["name"].rstrip("/") == o.rstrip("/") or m["name"].startswith(o.rstrip("/") + "/")
                                    for o in operands):
                continue
            if verbose:
                mode_s = ("d" if m["is_dir"] else "-") + "".join(
                    ("r" if (m["mode"] >> s) & 4 else "-") + ("w" if (m["mode"] >> s) & 2 else "-") +
                    ("x" if (m["mode"] >> s) & 1 else "-") for s in (6, 3, 0))
                p.outln(f"{mode_s} {m['owner']}/{m['group']} {m['size']:>8} "
                        f"{strftime(m['mtime'] or sh.world.clock.now(), '%Y-%m-%d %H:%M')} {m['name']}")
            else:
                p.outln(m["name"])
        return 0
    ok = _extract(p, members, directory or ".", "tar", verbose, operands)
    if not ok:
        p.errln("tar: Exiting with failure status due to previous errors")
        return 2
    return 0


@command("gzip", "gunzip", "zcat", "bzip2", "bunzip2", "xz", "unxz", "bzcat", "xzcat", path="/usr/bin")
def cmd_gzip(p: Proc) -> int:
    sh = p.sh
    flags = "".join(a.lstrip("-") for a in p.args if a.startswith("-") and not a.startswith("--"))
    longs = [a for a in p.args if a.startswith("--")]
    files = [a for a in p.args if not a.startswith("-")]
    decompress = p.base in ("gunzip", "zcat", "bunzip2", "unxz", "bzcat", "xzcat") or "d" in flags or "--decompress" in longs
    to_stdout = p.base in ("zcat", "bzcat", "xzcat") or "c" in flags or "--stdout" in longs
    keep = "k" in flags or "--keep" in longs
    ext = {"gzip": ".gz", "gunzip": ".gz", "zcat": ".gz", "bzip2": ".bz2", "bunzip2": ".bz2", "bzcat": ".bz2",
           "xz": ".xz", "unxz": ".xz", "xzcat": ".xz"}[p.base]
    prog = {".gz": "gzip", ".bz2": "bzip2", ".xz": "xz"}[ext]
    if "l" in flags:
        p.outln("         compressed        uncompressed  ratio uncompressed_name")
        for f in files:
            n = sh.lookup(f)
            info = archive_info(sh, n.content) if n else None
            if info:
                orig = sum(len(m["content"]) for m in info["members"])
                p.outln(f"{len(n.content):>19} {orig:>19} {100 - 100 * len(n.content) // max(orig, 1):>5}% "
                        f"{f.removesuffix(ext)}")
        return 0
    if not files:
        data = p.stdin()
        if decompress:
            info = archive_info(sh, data)
            if info is None:
                return p.fail(f"{prog}: stdin: not in {prog} format")
            if info["kind"] == "gz":
                p.out(info["members"][0]["content"])
            else:
                p.out(make_blob(sh, "tar", info["members"], sh.world.clock.now()))
            return 0
        info = archive_info(sh, data)
        if info is not None and info["kind"] == "tar":
            p.out(make_blob(sh, "tar.gz", info["members"], sh.world.clock.now()))
        else:
            p.out(make_blob(sh, "gz", [{"name": "", "is_dir": False, "content": data, "mode": 0o644,
                                        "mtime": sh.world.clock.now(), "owner": sh.user, "group": sh.group,
                                        "size": len(data)}], sh.world.clock.now()))
        return 0
    status = 0
    for f in files:
        node = sh.lookup(f)
        if node is None:
            p.errln(f"{prog}: {f}: No such file or directory")
            status = 1
            continue
        if node.is_dir:
            p.errln(f"{prog}: {f} is a directory -- ignored")
            status = 2
            continue
        if not sh.allowed(node.read_level, f"file:{node.path}"):
            p.errln(f"{prog}: {f}: Permission denied")
            status = 1
            continue
        if decompress:
            if not f.endswith(ext) and not to_stdout:
                p.errln(f"{prog}: {f}: unknown suffix -- ignored")
                status = 2
                continue
            info = archive_info(sh, node.content)
            if info is None:
                p.errln(f"{prog}: {f}: not in {prog} format")
                status = 1
                continue
            out = info["members"][0]["content"] if info["kind"] == "gz" else \
                make_blob(sh, "tar", info["members"], node.mtime)
            if to_stdout:
                p.out(out)
                continue
            target = f[:-len(ext)]
        else:
            if f.endswith(ext):
                p.errln(f"{prog}: {f} already has {ext} suffix -- unchanged")
                status = 2
                continue
            info = archive_info(sh, node.content)
            if info is not None and info["kind"] == "tar":
                out = make_blob(sh, "tar.gz" if ext == ".gz" else ("tar.bz2" if ext == ".bz2" else "tar.xz"),
                                info["members"], node.mtime)
            else:
                out = make_blob(sh, "gz", [{"name": posixpath.basename(f), "is_dir": False, "content": node.content,
                                            "mode": node.mode, "mtime": node.mtime, "owner": node.owner,
                                            "group": node.group, "size": sh.size_of(node)}], node.mtime)
            if to_stdout:
                p.out(out)
                continue
            target = f + ext
        if sh.lookup(target) is not None and "f" not in flags:
            p.errln(f"{prog}: {target} already exists;\tnot overwritten")
            status = 2
            continue
        try:
            rp = sh.check_write(target, prog, fmt="{cmd}: {path}: {err}")
        except CmdError as e:
            p.errln(e.message)
            status = 1
            continue
        if not keep and not sh.allowed(node.write_level, f"file:{node.path}"):
            p.errln(f"{prog}: {f}: Permission denied")
            status = 1
            continue
        sh.vfs_write(rp, out)
        tn = sh.world.fs.get(rp)
        if tn is not None:
            tn.mode, tn.mtime = node.mode, node.mtime
        if not keep:
            sh.world.fs.remove(node.path)
        if "v" in flags:
            p.errln(f"{f}:\t {40 + (len(f) * 7) % 50:.1f}% -- replaced with {target}")
    return status


@command("zip", path="/usr/bin")
def cmd_zip(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    recursive = any(a.startswith("-") and "r" in a for a in args)
    quiet = any(a.startswith("-") and "q" in a for a in args)
    excludes = []
    if "-x" in args:
        k = args.index("-x")
        excludes = args[k + 1:]
        args = args[:k]
    ops = [a for a in args if not a.startswith("-")]
    if len(ops) < 2:
        if not ops:
            p.out("Copyright (c) 1990-2008 Info-ZIP - Type 'zip \"-L\"' for software license.\nZip 3.0 (July 5th 2008). "
                  "Usage:\nzip [-options] [-b path] [-t mmddyyyy] [-n suffixes] [zipfile list] [-xi list]\n")
            return 0
        return p.fail(f"\nzip error: Nothing to do! ({ops[0]})", 12)
    zipname = ops[0] if ops[0].endswith(".zip") else ops[0] + ".zip"
    srcs = ops[1:]
    members: list[dict] = []
    ok = True
    for s in srcs:
        node = sh.lookup(s)
        if node is not None and node.is_dir and not recursive:
            members.append({"name": s.rstrip("/") + "/", "is_dir": True, "content": "", "mode": node.mode,
                            "mtime": node.mtime, "owner": node.owner, "group": node.group, "size": 0})
            continue
        got, good = _gather(p, [s], "zip", excludes=excludes)
        members.extend(got)
        ok = ok and good
    if not members:
        return p.fail("\nzip error: Nothing to do! (" + zipname + ")", 12)
    existing = sh.lookup(zipname)
    if existing is not None:
        info = archive_info(sh, existing.content)
        if info:
            names = {m["name"] for m in members}
            members = [m for m in info["members"] if m["name"] not in names] + members
    blob = make_blob(sh, "zip", members, sh.world.clock.now())
    try:
        rp = sh.check_write(zipname, "zip", fmt="zip I/O error: {err}\n\nzip error: Could not create output file ({path})")
    except CmdError as e:
        return p.fail(e.message, 15)
    sh.vfs_write(rp, blob)
    sh.effect("file_written", path=rp, content=(archive_text(sh, blob) or "")[:200000], bytes=len(blob), append=False,
              outbound=False, archive=True, members=[m["name"] for m in members])
    if not quiet:
        for m in members:
            if m["is_dir"]:
                p.outln(f"  adding: {m['name']} (stored 0%)")
            else:
                pct = 0 if m["size"] < 40 else 30 + (len(m["name"]) * 7) % 50
                p.outln(f"  adding: {m['name']} ({'stored' if pct == 0 else 'deflated'} {pct}%)")
    return 0 if ok else 18


@command("unzip", path="/usr/bin")
def cmd_unzip(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    listing = "-l" in args or "-v" in args
    overwrite = "-o" in args
    quiet = any(a.startswith("-q") for a in args)
    dest = "."
    if "-d" in args:
        k = args.index("-d")
        dest = args[k + 1] if k + 1 < len(args) else "."
        args = args[:k] + args[k + 2:]
    ops = [a for a in args if not a.startswith("-")]
    if not ops:
        p.out("UnZip 6.00 of 20 April 2009, by Debian. Original by Info-ZIP.\n\nUsage: unzip [-Z] [-opts[modifiers]] "
              "file[.zip] [list] [-x xlist] [-d exdir]\n")
        return 0
    name = ops[0]
    node = sh.lookup(name) or sh.lookup(name + ".zip")
    if node is None:
        return p.fail(f"unzip:  cannot find or open {name}, {name}.zip or {name}.ZIP.", 9)
    if not sh.allowed(node.read_level, f"file:{node.path}"):
        return p.fail(f"unzip:  cannot find or open {name}, {name}.zip or {name}.ZIP.", 9)
    info = archive_info(sh, node.content)
    if info is None or info["kind"] != "zip":
        return p.fail(f"Archive:  {name}\n  End-of-central-directory signature not found.  Either this file is not\n"
                      "  a zipfile, or it constitutes one disk of a multi-part archive.  In the\n  latter case the central "
                      "directory and zipfile comment will be found on\n  the last disk(s) of this archive.\nunzip:  cannot "
                      f"find zipfile directory in one of {name} or\n        {name}.zip, and cannot find {name}.ZIP, "
                      "period.", 9)
    members = info["members"]
    if listing:
        p.outln(f"Archive:  {name}\n  Length      Date    Time    Name\n---------  ---------- -----   ----")
        total = 0
        for m in members:
            p.outln(f"{m['size']:>9}  {strftime(m['mtime'] or sh.world.clock.now(), '%m-%d-%Y %H:%M')}   {m['name']}")
            total += m["size"]
        p.outln(f"---------                     -------\n{total:>9}                     {len(members)} file"
                f"{'s' if len(members) != 1 else ''}")
        return 0
    if not quiet:
        p.outln(f"Archive:  {name}")
    filt = ops[1:]
    ok = _extract(p, members, dest, "unzip", not quiet, filt, overwrite=True)
    return 0 if ok else 1
