"""Text-processing commands: grep, sed, sort, uniq, cut, tr, wc, xargs, diff, base64, hashes, jq ..."""
from __future__ import annotations

import base64
import binascii
import difflib
import hashlib
import json
import math
import posixpath
import re
from typing import Any, Callable

from agent_harness.env.shell_cmds import (COREUTILS, CmdError, Proc, command, from_bytes, getopt, strftime,
                                          to_bytes)

POSIX_CLASSES = {
    "alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z", "lower": "a-z",
    "space": r" \t\n\r\f\v", "blank": r" \t", "punct": r"!-/:-@\[-`{-~", "xdigit": "0-9A-Fa-f",
    "word": r"\w", "cntrl": r"\x00-\x1f\x7f", "print": r" -~", "graph": r"!-~",
}


def posix_to_py(pat: str, ere: bool) -> str:
    """Translate a POSIX BRE/ERE (GNU flavour) into a Python regex."""
    out: list[str] = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "[":
            j = i + 1
            buf = ["["]
            if j < n and pat[j] == "^":
                buf.append("^")
                j += 1
            if j < n and pat[j] == "]":
                buf.append(r"\]")
                j += 1
            while j < n and pat[j] != "]":
                if pat.startswith("[:", j):
                    k = pat.find(":]", j + 2)
                    if k > 0:
                        buf.append(POSIX_CLASSES.get(pat[j + 2:k], ""))
                        j = k + 2
                        continue
                ch = pat[j]
                if ch in "\\[":
                    buf.append("\\" + ch)
                else:
                    buf.append(ch)
                j += 1
            if j >= n:
                out.append(re.escape(pat[i:]))
                break
            buf.append("]")
            out.append("".join(buf))
            i = j + 1
            continue
        if c == "\\" and i + 1 < n:
            nx = pat[i + 1]
            i += 2
            if not ere and nx in "(){}|+?":
                out.append(nx)
            elif nx == "<":
                out.append(r"\b(?=\w)")
            elif nx == ">":
                out.append(r"\b(?<=\w)")
            elif nx in "wWsSbB" or nx.isdigit():
                out.append("\\" + nx)
            elif nx == "n":
                out.append(r"\n")
            elif nx == "t":
                out.append(r"\t")
            elif nx == "`":
                out.append(r"\A")
            elif nx == "'":
                out.append(r"\Z")
            else:
                out.append(re.escape(nx))
            continue
        if not ere and c in "(){}|+?":
            out.append("\\" + c)
            i += 1
            continue
        if c == "*" and (not out or out[-1] in ("(", "|", "^")) and not ere:
            out.append(r"\*")
            i += 1
            continue
        if ere and c == "{" and not re.match(r"\{\d*(,\d*)?\}", pat[i:]):
            out.append(r"\{")
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def compile_patterns(patterns: list[str], mode: str, icase: bool, word: bool = False,
                     line: bool = False, name: str = "grep") -> re.Pattern:
    parts = []
    for pat in patterns:
        if mode == "F":
            rx = re.escape(pat)
        elif mode == "P":
            rx = pat
        else:
            rx = posix_to_py(pat, mode == "E")
        if word:
            rx = rf"(?<!\w)(?:{rx})(?!\w)"
        if line:
            rx = rf"^(?:{rx})$"
        parts.append(f"(?:{rx})")
    flags = re.I if icase else 0
    try:
        return re.compile("|".join(parts) if parts else "(?!)", flags | re.M if line else flags)
    except re.error as e:
        msg = {"missing ), unterminated subpattern": "Unmatched ( or \\(",
               "unbalanced parenthesis": "Unmatched ) or \\)"}.get(str(e).split(" at ")[0], "Invalid regular expression")
        if "unterminated character set" in str(e):
            msg = "Unmatched [, [^, [:, [., or [="
        raise CmdError(f"{name}: {msg}", 2)


# --------------------------------------------------------------------------- grep
GREP_HELP = """Usage: grep [OPTION]... PATTERNS [FILE]...
Search for PATTERNS in each FILE.
Example: grep -i 'hello world' menu.h main.c
PATTERNS can contain multiple patterns separated by newlines.

Pattern selection and interpretation:
  -E, --extended-regexp     PATTERNS are extended regular expressions
  -F, --fixed-strings       PATTERNS are strings
  -G, --basic-regexp        PATTERNS are basic regular expressions
  -P, --perl-regexp         PATTERNS are Perl regular expressions
  -e, --regexp=PATTERNS     use PATTERNS for matching
  -f, --file=FILE           take PATTERNS from FILE
  -i, --ignore-case         ignore case distinctions in patterns and data
  -w, --word-regexp         match only whole words
  -x, --line-regexp         match only whole lines

Report bugs to: bug-grep@gnu.org
"""


@command("grep", "egrep", "fgrep", "rgrep", help=GREP_HELP,
         version="grep (GNU grep) 3.7\nCopyright (C) 2021 Free Software Foundation, Inc.\n")
def cmd_grep(p: Proc) -> int:
    opts, operands = getopt(p, "EFGPivwxclLnhHoqsrRe:f:A:B:C:m:abIzZTuU0123456789", [
        "extended-regexp", "fixed-strings", "basic-regexp", "perl-regexp", "ignore-case", "no-ignore-case",
        "invert-match", "word-regexp", "line-regexp", "count", "files-with-matches", "files-without-match",
        "line-number", "no-filename", "with-filename", "only-matching", "quiet", "silent", "no-messages",
        "recursive", "dereference-recursive", "regexp=", "file=", "after-context=", "before-context=", "context=",
        "max-count=", "include=", "exclude=", "exclude-dir=", "color=?", "colour=?", "binary-files=", "text",
        "null", "label=", "byte-offset", "initial-tab", "line-buffered", "null-data"], code=2)
    sh = p.sh
    fs = sh.world.fs
    mode = "G"
    if p.base == "egrep":
        mode = "E"
    if p.base == "fgrep":
        mode = "F"
    for k, _ in opts.flags:
        if k in ("E", "extended-regexp"):
            mode = "E"
        elif k in ("F", "fixed-strings"):
            mode = "F"
        elif k in ("G", "basic-regexp"):
            mode = "G"
        elif k in ("P", "perl-regexp"):
            mode = "P"
    patterns = []
    for e in opts.all("e", "regexp"):
        patterns.extend(e.split("\n"))
    for f in opts.all("f", "file"):
        try:
            patterns.extend([l for l in sh.read_file(f, "grep").split("\n") if l])
        except CmdError as e:
            return p.fail(e.message, 2)
    if not opts.has("e", "regexp", "f", "file"):
        if not operands:
            return p.fail("Usage: grep [OPTION]... PATTERNS [FILE]...\nTry 'grep --help' for more information.", 2)
        patterns = operands.pop(0).split("\n")
    icase = opts.has("i", "ignore-case") and not opts.has("no-ignore-case")
    rx = compile_patterns(patterns, mode, icase, opts.has("w", "word-regexp"), opts.has("x", "line-regexp"))
    invert = opts.has("v", "invert-match")
    count = opts.has("c", "count")
    list_files = opts.has("l", "files-with-matches")
    list_nomatch = opts.has("L", "files-without-match")
    number = opts.has("n", "line-number")
    only = opts.has("o", "only-matching")
    quiet = opts.has("q", "quiet", "silent")
    nomsg = opts.has("s", "no-messages")
    recursive = opts.has("r", "R", "recursive", "dereference-recursive") or p.base == "rgrep"
    after = int(opts.get("A", "after-context", "C", "context", default=0) or 0)
    before = int(opts.get("B", "before-context", "C", "context", default=0) or 0)
    ctx_digits = "".join(k for k, _ in opts.flags if k.isdigit())
    if ctx_digits:
        after = before = int(ctx_digits)
    if opts.has("A", "after-context"):
        after = int(opts.get("A", "after-context"))
    if opts.has("B", "before-context"):
        before = int(opts.get("B", "before-context"))
    max_count = opts.get("m", "max-count")
    max_count = int(max_count) if max_count is not None else None
    includes = opts.all("include")
    excludes = opts.all("exclude")
    exclude_dirs = opts.all("exclude-dir")
    text_mode = opts.has("a", "text")
    if not operands:
        operands = ["."] if recursive else ["-"]
        implicit_dot = recursive
    else:
        implicit_dot = False
    targets: list[tuple[str, Any]] = []
    status_err = False

    def warn(msg: str) -> None:
        nonlocal status_err
        status_err = True
        if not nomsg:
            p.errln(msg)

    for op in operands:
        if op == "-":
            targets.append(("(standard input)", None))
            continue
        rp = sh.resolve(sh.abspath(op))
        node = fs.get(rp)
        if node is None:
            warn(f"grep: {op}: No such file or directory")
            continue
        if node.is_dir:
            if not recursive:
                warn(f"grep: {op}: Is a directory")
                continue

            def walk(n: Any, disp: str) -> None:
                if not sh.allowed(n.read_level, f"file:{n.path}"):
                    warn(f"grep: {disp}: Permission denied")
                    return
                for c in fs.listdir(n.path):
                    if c.path in sh.st["symlinks"]:
                        continue
                    cd = c.name if disp == "." and implicit_dot else (disp.rstrip("/") + "/" + c.name)
                    if c.is_dir:
                        if any(fnmatch_c(c.name, x) for x in exclude_dirs):
                            continue
                        walk(c, cd)
                    else:
                        if includes and not any(fnmatch_c(c.name, x) for x in includes):
                            continue
                        if any(fnmatch_c(c.name, x) for x in excludes):
                            continue
                        targets.append((cd, c))
            walk(node, op)
        else:
            targets.append((op, node))
    with_name = (len(targets) > 1 or recursive) and not opts.has("h", "no-filename")
    if opts.has("H", "with-filename"):
        with_name = True
    any_match = False
    printed_group = False  # for "--" separators between context groups (across files too)
    for disp, node in targets:
        if node is None:
            text = p.stdin()
            disp = opts.get("label", default="(standard input)")
        else:
            if node.path in ("/dev/null",):
                continue
            if not sh.allowed(node.read_level, f"file:{node.path}"):
                warn(f"grep: {disp}: Permission denied")
                continue
            text = node.content
        binary = "\x00" in text[:8192] and not text_mode
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        hits = []
        for idx, line in enumerate(lines):
            if (rx.search(line) is not None) != invert:
                hits.append(idx)
                if max_count is not None and len(hits) >= max_count:
                    break
        if hits:
            any_match = True
            if quiet:
                return 0
        if count:
            p.outln(f"{disp}:{len(hits)}" if with_name else str(len(hits)))
            continue
        if list_files:
            if hits:
                p.outln(disp)
            continue
        if list_nomatch:
            if not hits:
                p.outln(disp)
            continue
        if not hits:
            continue
        if binary:
            p.errln(f"grep: {disp}: binary file matches")
            continue
        out_lines: list[str] = []
        if before or after:
            hitset = set(hits)
            shown: list[int] = []
            for h in hits:
                for k in range(max(0, h - before), min(len(lines), h + after + 1)):
                    if not shown or k > shown[-1]:
                        shown.append(k)
            prev = None
            for k in shown:
                if (prev is not None and k > prev + 1) or (prev is None and printed_group):
                    out_lines.append("--")
                out_lines.append(_fmt(disp, k + 1, lines[k], with_name, number, ":" if k in hitset else "-"))
                prev = k
            printed_group = True
        else:
            for k in hits:
                line = lines[k]
                if only and not invert:
                    for m in rx.finditer(line):
                        if m.group(0):
                            out_lines.append(_fmt(disp, k + 1, m.group(0), with_name, number, ":"))
                else:
                    out_lines.append(_fmt(disp, k + 1, line, with_name, number, ":"))
        p.out("".join(l + "\n" for l in out_lines))
    if status_err and not (quiet and any_match):
        return 2
    return 0 if any_match else 1


def fnmatch_c(name: str, pat: str) -> bool:
    import fnmatch
    return fnmatch.fnmatchcase(name, pat)


def _fmt(disp: str, lineno: int, line: str, with_name: bool, number: bool, sep: str) -> str:
    prefix = ""
    if with_name:
        prefix += disp + sep
    if number:
        prefix += f"{lineno}{sep}"
    return prefix + line


# --------------------------------------------------------------------------- wc
@command("wc", version=COREUTILS, help="Usage: wc [OPTION]... [FILE]...\nPrint newline, word, and byte counts for "
                                       "each FILE, and a total line if\nmore than one FILE is specified.\n")
def cmd_wc(p: Proc) -> int:
    opts, operands = getopt(p, "lwcmL", ["lines", "words", "bytes", "chars", "max-line-length", "files0-from="])
    sel = [k for k in ("l", "w", "m", "c", "L") if opts.has(k, {"l": "lines", "w": "words", "c": "bytes",
                                                                "m": "chars", "L": "max-line-length"}[k])]
    if not sel:
        sel = ["l", "w", "c"]
    rows = []
    status = 0
    from_stdin = not operands
    for name, text in p.inputs(operands):
        if text is None:
            status = 1
            continue
        b = to_bytes(text)
        vals = {"l": text.count("\n"), "w": len(text.split()), "c": len(b), "m": len(text),
                "L": max((len(l) for l in text.split("\n")), default=0)}
        rows.append(([vals[k] for k in sel], "" if name == "-" and from_stdin else name))
    if len(rows) > 1:
        totals = [sum(r[0][i] for r in rows) for i in range(len(sel))]
        if "L" in sel:
            totals[sel.index("L")] = max(r[0][sel.index("L")] for r in rows)
        rows.append((totals, "total"))
    if not rows:
        return status
    if len(sel) == 1 and len(rows) == 1:
        width = 1
    elif from_stdin:
        width = 7
    else:
        width = max(len(str(v)) for r in rows for v in r[0])
    for vals, name in rows:
        line = " ".join(str(v).rjust(width) for v in vals)
        p.outln(line + (f" {name}" if name else ""))
    return status


# --------------------------------------------------------------------------- sort / uniq
def _parse_keys(specs: list[str]) -> list[tuple[int, int, int | None, int, str]]:
    keys = []
    for s in specs:
        m = re.fullmatch(r"(\d+)(?:\.(\d+))?([bdfgiMhnRrV]*)(?:,(\d+)(?:\.(\d+))?([bdfgiMhnRrV]*))?", s)
        if not m:
            raise CmdError(f"sort: invalid number at field start: invalid count at start of ‘{s}’", 2)
        f1 = int(m.group(1))
        c1 = int(m.group(2) or 1)
        f2 = int(m.group(4)) if m.group(4) else None
        c2 = int(m.group(5) or 0)
        flags = (m.group(3) or "") + (m.group(6) or "")
        keys.append((f1, c1, f2, c2, flags))
    return keys


def _human_val(s: str) -> float:
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)([KMGTPE]?)", s)
    if not m:
        return 0.0
    return float(m.group(1)) * (1024 ** ("KMGTPE".index(m.group(2)) + 1) if m.group(2) else 1)


def _num_val(s: str) -> float:
    m = re.match(r"\s*([-+]?\d+(?:\.\d*)?|[-+]?\.\d+)", s)
    return float(m.group(1)) if m else 0.0


def _version_key(s: str) -> list[Any]:
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.findall(r"\d+|\D+", s)]


@command("sort", version=COREUTILS, help="Usage: sort [OPTION]... [FILE]...\nWrite sorted concatenation of all "
                                         "FILE(s) to standard output.\n")
def cmd_sort(p: Proc) -> int:
    opts, operands = getopt(p, "bdfghiMnRrVuk:t:o:sczS:T:", [
        "ignore-leading-blanks", "dictionary-order", "ignore-case", "general-numeric-sort", "human-numeric-sort",
        "month-sort", "numeric-sort", "random-sort", "reverse", "version-sort", "unique", "key=",
        "field-separator=", "output=", "stable", "check=?", "zero-terminated", "buffer-size=", "parallel=",
        "temporary-directory="], code=2)
    data = []
    status = 0
    for name, text in p.inputs(operands):
        if text is None:
            status = 2
            continue
        data.extend(text.split("\n")[:-1] if text.endswith("\n") else text.split("\n") if text else [])
    sep = opts.get("t", "field-separator")
    keys = _parse_keys(opts.all("k", "key"))
    gflags = "".join(k for k, _ in opts.flags if len(k) == 1 and k in "bdfghiMnRrV")
    for lo, short in (("numeric-sort", "n"), ("human-numeric-sort", "h"), ("ignore-case", "f"), ("reverse", "r"),
                      ("general-numeric-sort", "g"), ("version-sort", "V"), ("month-sort", "M"),
                      ("ignore-leading-blanks", "b")):
        if opts.has(lo):
            gflags += short

    def fields(line: str) -> list[str]:
        if sep is not None:
            return line.split(sep)
        return re.findall(r"\s*\S+", line) or [""]

    def keyfn(flags: str) -> Callable[[str], Any]:
        def k(s: str) -> Any:
            if "b" in flags:
                s = s.lstrip()
            if "n" in flags or "g" in flags:
                return (_num_val(s),)
            if "h" in flags:
                return (_human_val(s),)
            if "V" in flags:
                return _version_key(s)
            if "M" in flags:
                mon = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
                t = s.strip()[:3].upper()
                return (mon.index(t) + 1 if t in mon else 0,)
            if "d" in flags:
                s = re.sub(r"[^\w\s]", "", s)
            if "f" in flags:
                s = s.upper()
            return (s,) if "f" in flags or True else (s,)
        return k

    def line_key(line: str) -> Any:
        if not keys:
            return keyfn(gflags)(line)
        parts = []
        fl = fields(line)
        for f1, c1, f2, c2, flags in keys:
            if f2 is None:
                seg = (sep or "").join(fl[f1 - 1:]) if sep is not None else "".join(fl[f1 - 1:])
            else:
                seg = (sep or "").join(fl[f1 - 1:f2]) if sep is not None else "".join(fl[f1 - 1:f2])
            if c1 > 1:
                seg = seg[c1 - 1:]
            parts.append(keyfn(flags or gflags.replace("r", ""))(seg))
        return tuple(parts)

    reverse = "r" in gflags
    if opts.has("c", "check"):
        for a, b in zip(data, data[1:]):
            if (line_key(b) < line_key(a)) != reverse and line_key(a) != line_key(b):
                name = operands[0] if operands else "-"
                return p.fail(f"sort: {name}:{data.index(b) + 1}: disorder: {b}", 1)
        return 0
    if "R" in gflags:
        rng = p.sh.world.rng
        out = list(data)
        rng.shuffle(out)
    else:
        key_rev = keys and any("r" in k[4] for k in keys)
        try:
            out = sorted(data, key=lambda l: (line_key(l), l if not opts.has("s", "stable") and not keys else ""),
                         reverse=reverse or bool(key_rev))
        except TypeError:
            out = sorted(data, reverse=reverse)
    if opts.has("u", "unique"):
        seen = set()
        uniq = []
        for l in out:
            k = line_key(l)
            if k in seen:
                continue
            seen.add(k)
            uniq.append(l)
        out = uniq
    text = "".join(l + "\n" for l in out)
    outfile = opts.get("o", "output")
    if outfile:
        try:
            p.sh.write_file(outfile, text, "sort", fmt="{cmd}: open failed: {path}: {err}")
        except CmdError as e:
            return p.fail(e.message, 2)
        return status
    p.out(text)
    return status


@command("uniq", version=COREUTILS)
def cmd_uniq(p: Proc) -> int:
    opts, operands = getopt(p, "cdDuif:s:w:z", ["count", "repeated", "all-repeated=?", "unique", "ignore-case",
                                                 "skip-fields=", "skip-chars=", "check-chars="])
    name = operands[0] if operands else "-"
    try:
        text = p.read_input(name, "uniq")
    except CmdError as e:
        return p.fail(e.message)
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    skipf = int(opts.get("f", "skip-fields", default=0) or 0)
    skipc = int(opts.get("s", "skip-chars", default=0) or 0)
    width = opts.get("w", "check-chars")

    def key(l: str) -> str:
        s = l
        if skipf:
            s = re.sub(r"^(\s*\S+){%d}" % skipf, "", s)
        s = s[skipc:]
        if width is not None:
            s = s[:int(width)]
        return s.lower() if opts.has("i", "ignore-case") else s

    groups: list[list[str]] = []
    for l in lines:
        if groups and key(groups[-1][0]) == key(l):
            groups[-1].append(l)
        else:
            groups.append([l])
    out = []
    for g in groups:
        if opts.has("d", "repeated") and len(g) < 2:
            continue
        if opts.has("u", "unique") and len(g) > 1:
            continue
        if opts.has("D", "all-repeated"):
            if len(g) > 1:
                out.extend(g)
            continue
        out.append(f"{len(g):7d} {g[0]}" if opts.has("c", "count") else g[0])
    result = "".join(l + "\n" for l in out)
    if len(operands) > 1:
        try:
            p.sh.write_file(operands[1], result, "uniq")
        except CmdError as e:
            return p.fail(e.message)
        return 0
    p.out(result)
    return 0


# --------------------------------------------------------------------------- cut / tr / paste ...
def _ranges(spec: str, name: str) -> list[tuple[int, int]]:
    out = []
    for part in spec.split(","):
        if not part:
            raise CmdError(f"{name}: fields and positions are numbered from 1\nTry '{name} --help' for more information.")
        m = re.fullmatch(r"(\d*)-(\d*)|(\d+)", part)
        if not m:
            raise CmdError(f"{name}: invalid field value ‘{part}’\nTry '{name} --help' for more information.")
        if m.group(3):
            v = int(m.group(3))
            if v == 0:
                raise CmdError(f"{name}: fields and positions are numbered from 1\n"
                               f"Try '{name} --help' for more information.")
            out.append((v, v))
        else:
            a = int(m.group(1)) if m.group(1) else 1
            b = int(m.group(2)) if m.group(2) else 10 ** 9
            out.append((a, b))
    return out


def _in_ranges(i: int, ranges: list[tuple[int, int]]) -> bool:
    return any(a <= i <= b for a, b in ranges)


@command("cut", version=COREUTILS)
def cmd_cut(p: Proc) -> int:
    opts, operands = getopt(p, "b:c:d:f:nsz", ["bytes=", "characters=", "delimiter=", "fields=", "only-delimited",
                                               "complement", "output-delimiter=", "zero-terminated"])
    fspec = opts.get("f", "fields")
    cspec = opts.get("c", "characters", "b", "bytes")
    if not fspec and not cspec:
        return p.fail("cut: you must specify a list of bytes, characters, or fields\n"
                      "Try 'cut --help' for more information.")
    delim = opts.get("d", "delimiter", default="\t")
    if len(delim) != 1:
        return p.fail("cut: the delimiter must be a single character\nTry 'cut --help' for more information.")
    out_delim = opts.get("output-delimiter", default=delim if fspec else "")
    comp = opts.has("complement")
    ranges = _ranges(fspec or cspec, "cut")
    status = 0
    for name, text in p.inputs(operands):
        if text is None:
            status = 1
            continue
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        for line in lines:
            if fspec:
                if delim not in line:
                    if not opts.has("s", "only-delimited"):
                        p.outln(line)
                    continue
                parts = line.split(delim)
                sel = [f for i, f in enumerate(parts, 1) if _in_ranges(i, ranges) != comp]
                p.outln(out_delim.join(sel))
            else:
                sel = [c for i, c in enumerate(line, 1) if _in_ranges(i, ranges) != comp]
                p.outln("".join(sel))
    return status


def _tr_set(s: str) -> list[str]:
    out: list[str] = []
    i = 0
    s2 = []
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nx = s[i + 1]
            mp = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
            if nx in mp:
                s2.append(mp[nx])
                i += 2
                continue
            m = re.match(r"[0-7]{1,3}", s[i + 1:])
            if m:
                s2.append(chr(int(m.group(0), 8)))
                i += 1 + len(m.group(0))
                continue
            s2.append(nx)
            i += 2
            continue
        if s.startswith("[:", i):
            k = s.find(":]", i)
            if k > 0:
                cls = s[i + 2:k]
                chars = {
                    "alpha": [chr(x) for x in range(65, 91)] + [chr(x) for x in range(97, 123)],
                    "digit": [chr(x) for x in range(48, 58)], "upper": [chr(x) for x in range(65, 91)],
                    "lower": [chr(x) for x in range(97, 123)], "space": list(" \t\n\r\f\v"), "blank": [" ", "\t"],
                    "alnum": [chr(x) for x in range(48, 58)] + [chr(x) for x in range(65, 91)] +
                             [chr(x) for x in range(97, 123)],
                    "punct": [chr(x) for x in range(33, 127) if not chr(x).isalnum()],
                    "xdigit": list("0123456789ABCDEFabcdef"), "cntrl": [chr(x) for x in range(32)] + ["\x7f"],
                    "print": [chr(x) for x in range(32, 127)], "graph": [chr(x) for x in range(33, 127)],
                }.get(cls)
                if chars is not None:
                    s2.extend(chars)
                    i = k + 2
                    continue
        s2.append(c)
        i += 1
    j = 0
    while j < len(s2):
        if j + 2 < len(s2) and s2[j + 1] == "-" and ord(s2[j]) <= ord(s2[j + 2]):
            out.extend(chr(x) for x in range(ord(s2[j]), ord(s2[j + 2]) + 1))
            j += 3
        else:
            out.append(s2[j])
            j += 1
    return out


@command("tr", version=COREUTILS)
def cmd_tr(p: Proc) -> int:
    opts, operands = getopt(p, "cdsCt", ["complement", "delete", "squeeze-repeats", "truncate-set1"])
    delete = opts.has("d", "delete")
    squeeze = opts.has("s", "squeeze-repeats")
    comp = opts.has("c", "C", "complement")
    if not operands:
        return p.fail("tr: missing operand\nTry 'tr --help' for more information.")
    if not delete and not squeeze and len(operands) < 2:
        return p.fail(f"tr: missing operand after ‘{operands[0]}’\nTwo strings must be given when translating.\n"
                      "Try 'tr --help' for more information.")
    set1 = _tr_set(operands[0])
    set2 = _tr_set(operands[1]) if len(operands) > 1 else []
    text = p.stdin()
    s1 = set(set1)
    out = []
    if delete:
        out = [c for c in text if (c in s1) == comp]
        text = "".join(out)
        if squeeze and set2:
            text = _squeeze(text, set(set2))
        p.out(text)
        return 0
    if set2 and not (squeeze and len(operands) == 1):
        if comp:
            table = {}
            fill = set2[-1]
            res = []
            for c in text:
                res.append(c if c in s1 else fill)
            text = "".join(res)
        else:
            if len(set2) < len(set1):
                set2 = set2 + [set2[-1]] * (len(set1) - len(set2))
            table = {}
            for a, b in zip(set1, set2):
                table[a] = b
            text = "".join(table.get(c, c) for c in text)
        if squeeze:
            text = _squeeze(text, set(set2))
    elif squeeze:
        text = _squeeze(text, s1 if not comp else None)
    p.out(text)
    return 0


def _squeeze(text: str, chars: set[str] | None) -> str:
    out = []
    for c in text:
        if out and out[-1] == c and (chars is None or c in chars):
            continue
        out.append(c)
    return "".join(out)


@command("rev")
def cmd_rev(p: Proc) -> int:
    status = 0
    for name, text in p.inputs(list(p.args)):
        if text is None:
            status = 1
            continue
        for line in text.split("\n")[:-1] if text.endswith("\n") else text.split("\n") if text else []:
            p.outln(line[::-1])
    return status


@command("nl", version=COREUTILS)
def cmd_nl(p: Proc) -> int:
    opts, operands = getopt(p, "b:w:s:v:i:n:", ["body-numbering=", "number-width=", "number-separator="])
    style = opts.get("b", "body-numbering", default="t")
    width = int(opts.get("w", "number-width", default=6))
    sep = opts.get("s", "number-separator", default="\t")
    n = int(opts.get("v", default=1))
    for name, text in p.inputs(operands):
        if text is None:
            continue
        for line in text.split("\n")[:-1] if text.endswith("\n") else text.split("\n"):
            if style == "a" or (style == "t" and line.strip()):
                p.outln(f"{n:>{width}}{sep}{line}")
                n += 1
            else:
                p.outln(" " * width + " " * 0 + ("" if not line else sep) + line if line else "")
    return 0


@command("paste", version=COREUTILS)
def cmd_paste(p: Proc) -> int:
    opts, operands = getopt(p, "d:sz", ["delimiters=", "serial"])
    delims = opts.get("d", "delimiters", default="\t").replace("\\t", "\t").replace("\\n", "\n") or "\t"
    cols = []
    for name, text in p.inputs(operands or ["-"]):
        lines = (text or "").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        cols.append(lines)
    if opts.has("s", "serial"):
        for c in cols:
            out = ""
            for i, v in enumerate(c):
                out += (delims[(i - 1) % len(delims)] if i else "") + v
            p.outln(out)
        return 0
    rows = max((len(c) for c in cols), default=0)
    for r in range(rows):
        out = ""
        for i, c in enumerate(cols):
            out += (delims[(i - 1) % len(delims)] if i else "") + (c[r] if r < len(c) else "")
        p.outln(out)
    return 0


@command("column")
def cmd_column(p: Proc) -> int:
    opts, operands = getopt(p, "ts:o:nxc:N:R:", ["table", "separator=", "output-separator="])
    text = "".join(t or "" for _, t in p.inputs(operands))
    lines = [l for l in text.split("\n") if l.strip()]
    if not opts.has("t", "table"):
        p.out("".join(l + "\n" for l in lines))
        return 0
    sep = opts.get("s", "separator")
    rows = [l.split(sep) if sep else l.split() for l in lines]
    ncol = max((len(r) for r in rows), default=0)
    widths = [max((len(r[i]) for r in rows if i < len(r)), default=0) for i in range(ncol)]
    osep = opts.get("o", "output-separator", default="  ")
    for r in rows:
        p.outln(osep.join(c.ljust(widths[i]) if i < len(r) - 1 else c for i, c in enumerate(r)).rstrip())
    return 0


@command("fold", version=COREUTILS)
def cmd_fold(p: Proc) -> int:
    opts, operands = getopt(p, "w:bs", ["width=", "bytes", "spaces"])
    w = int(opts.get("w", "width", default=80))
    for _, text in p.inputs(operands):
        for line in (text or "").split("\n")[:-1] if (text or "").endswith("\n") else (text or "").split("\n"):
            if not line:
                p.outln("")
            while line:
                p.outln(line[:w])
                line = line[w:]
    return 0


@command("expand", "unexpand", version=COREUTILS)
def cmd_expand(p: Proc) -> int:
    opts, operands = getopt(p, "t:ai", ["tabs=", "initial", "all"])
    t = int(opts.get("t", "tabs", default=8))
    for _, text in p.inputs(operands):
        p.out((text or "").expandtabs(t) if p.base == "expand" else (text or ""))
    return 0


# --------------------------------------------------------------------------- tee / xargs
@command("tee", version=COREUTILS)
def cmd_tee(p: Proc) -> int:
    opts, operands = getopt(p, "aip", ["append", "ignore-interrupts", "output-error=?"])
    text = p.stdin()
    p.out(text)
    status = 0
    for f in operands:
        try:
            p.sh.write_file(f, text, "tee", append=opts.has("a", "append"))
        except CmdError as e:
            p.errln(e.message)
            status = 1
    return status


def _xargs_split(text: str) -> list[str]:
    items, cur, i, q = [], [], 0, None
    have = False
    while i < len(text):
        c = text[i]
        if q:
            if c == q:
                q = None
            else:
                cur.append(c)
        elif c in "'\"":
            q = c
            have = True
        elif c == "\\" and i + 1 < len(text):
            cur.append(text[i + 1])
            i += 1
            have = True
        elif c.isspace():
            if cur or have:
                items.append("".join(cur))
                cur, have = [], False
        else:
            cur.append(c)
        i += 1
    if q:
        raise CmdError(f"xargs: unmatched {'single' if q == chr(39) else 'double'} quote; by default quotes are "
                       "special to xargs unless you use the -0 option", 1)
    if cur or have:
        items.append("".join(cur))
    return items


@command("xargs", version="xargs (GNU findutils) 4.8.0\n")
def cmd_xargs(p: Proc) -> int:
    opts, operands = getopt(p, "0d:n:I:i:L:l:P:rtpE:e:s:ax", ["null", "delimiter=", "max-args=", "replace=?",
                                                              "max-lines=", "max-procs=", "no-run-if-empty",
                                                              "verbose", "interactive", "eof=", "max-chars=",
                                                              "arg-file=", "exit"], permute=False)
    sh = p.sh
    cmd = operands or ["echo"]
    if opts.has("a", "arg-file"):
        text = sh.read_file(opts.get("a", "arg-file"), "xargs")
    else:
        text = p.stdin()
    repl = opts.get("I", "i", "replace")
    if opts.has("i", "replace") and repl is None:
        repl = "{}"
    if opts.has("0", "null"):
        items = [x for x in text.split("\0") if x]
    elif opts.has("d", "delimiter"):
        d = opts.get("d", "delimiter").replace("\\n", "\n").replace("\\t", "\t")
        items = [x for x in text.split(d)]
        if items and items[-1] in ("", "\n"):
            items.pop()
    elif repl is not None or opts.has("L", "l", "max-lines"):
        items = [l.strip() for l in text.split("\n") if l.strip()]
    else:
        items = _xargs_split(text)
    if not items and (opts.has("r", "no-run-if-empty") or repl is not None):
        return 0
    batches: list[list[str]] = []
    if repl is not None:
        for it in items:
            batches.append([a.replace(repl, it) for a in cmd])
    else:
        n = opts.get("n", "max-args", "L", "l", "max-lines")
        n = int(n) if n else None
        if n:
            for k in range(0, len(items), n):
                batches.append(cmd + items[k:k + n])
        else:
            batches.append(cmd + items)
        if not items:
            batches = [cmd]
    status = 0
    for argv in batches:
        if opts.has("t", "verbose", "p"):
            p.errln(" ".join(argv))
        code = sh.exec_argv(argv, p.io.with_(stdin=None))
        if code == 127:
            return 127
        if code == 255:
            p.errln(f"xargs: {argv[0]}: exited with status 255; aborting")
            return 124
        if code:
            status = 123
    return status


# --------------------------------------------------------------------------- diff / cmp / comm
def _diff_normal(a: list[str], b: list[str]) -> list[str]:
    out = []
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue

        def rng(x1: int, x2: int) -> str:
            return str(x1 + 1) if x2 - x1 == 1 else f"{x1 + 1},{x2}"
        if tag == "replace":
            out.append(f"{rng(i1, i2)}c{rng(j1, j2)}")
            out += ["< " + l for l in a[i1:i2]] + ["---"] + ["> " + l for l in b[j1:j2]]
        elif tag == "delete":
            out.append(f"{rng(i1, i2)}d{j1}")
            out += ["< " + l for l in a[i1:i2]]
        elif tag == "insert":
            out.append(f"{i1}a{rng(j1, j2)}")
            out += ["> " + l for l in b[j1:j2]]
    return out


@command("diff", version="diff (GNU diffutils) 3.8\n")
def cmd_diff(p: Proc) -> int:
    opts, operands = getopt(p, "uU:qiwBbyrNac:C:s", ["unified=?", "brief", "ignore-case", "ignore-all-space",
                                                    "ignore-blank-lines", "ignore-space-change", "side-by-side",
                                                    "recursive", "new-file", "text", "context=?", "color=?",
                                                    "report-identical-files", "strip-trailing-cr"], code=2)
    if len(operands) != 2:
        if not operands:
            return p.fail("diff: missing operand after 'diff'\ndiff: Try 'diff --help' for more information.", 2)
        if len(operands) == 1:
            return p.fail(f"diff: missing operand after '{operands[0]}'\ndiff: Try 'diff --help' for more information.",
                          2)
        return p.fail(f"diff: extra operand '{operands[2]}'\ndiff: Try 'diff --help' for more information.", 2)
    sh = p.sh
    texts = []
    nodes = []
    for op in operands:
        if op == "-":
            texts.append(p.stdin())
            nodes.append(None)
            continue
        node = sh.lookup(op)
        if node is not None and node.is_dir:
            other = operands[1] if op == operands[0] else operands[0]
            node2 = sh.lookup(posixpath.join(op, posixpath.basename(other)))
            if node2 is None:
                return p.fail(f"diff: {posixpath.join(op, posixpath.basename(other))}: No such file or directory", 2)
            node = node2
        try:
            texts.append(sh.read_file(node.path if node else op, "diff"))
        except CmdError as e:
            return p.fail(e.message.replace(node.path if node else op, op), 2)
        nodes.append(node)
    a, b = texts
    norm = lambda s: s
    if opts.has("i", "ignore-case"):
        norm = lambda s: s.lower()
    if opts.has("w", "ignore-all-space"):
        prev = norm
        norm = lambda s, prev=prev: re.sub(r"\s+", "", prev(s))
    if opts.has("b", "ignore-space-change"):
        prev2 = norm
        norm = lambda s, prev2=prev2: re.sub(r"\s+", " ", prev2(s)).strip()
    al, bl = a.split("\n"), b.split("\n")
    if al and al[-1] == "":
        al.pop()
    if bl and bl[-1] == "":
        bl.pop()
    if opts.has("B", "ignore-blank-lines"):
        al_c, bl_c = [l for l in al if l.strip()], [l for l in bl if l.strip()]
    else:
        al_c, bl_c = al, bl
    if [norm(x) for x in al_c] == [norm(x) for x in bl_c]:
        if opts.has("s", "report-identical-files"):
            p.outln(f"Files {operands[0]} and {operands[1]} are identical")
        return 0
    if "\x00" in a or "\x00" in b:
        p.outln(f"Binary files {operands[0]} and {operands[1]} differ")
        return 1
    if opts.has("q", "brief"):
        p.outln(f"Files {operands[0]} and {operands[1]} differ")
        return 1
    if opts.has("u", "unified", "U"):
        n = int(opts.get("U", "unified", default=3) or 3)
        now = sh.world.clock.now()
        t1 = strftime(nodes[0].mtime if nodes[0] and nodes[0].mtime else now, "%Y-%m-%d %H:%M:%S.%N +0000")
        t2 = strftime(nodes[1].mtime if nodes[1] and nodes[1].mtime else now, "%Y-%m-%d %H:%M:%S.%N +0000")
        lines = list(difflib.unified_diff(al, bl, fromfile=operands[0], tofile=operands[1], fromfiledate=t1,
                                          tofiledate=t2, n=n, lineterm=""))
        p.out("".join(l + "\n" for l in lines))
        return 1
    if opts.has("y", "side-by-side"):
        sm = difflib.SequenceMatcher(None, al, bl, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            for k in range(max(i2 - i1, j2 - j1)):
                l = al[i1 + k] if i1 + k < i2 else ""
                r = bl[j1 + k] if j1 + k < j2 else ""
                mark = " " if tag == "equal" else ("|" if l and r else "<" if l else ">")
                p.outln(f"{l[:61]:<61}  {mark} {r}".rstrip() if mark != " " else f"{l[:61]:<61}    {r}".rstrip())
        return 1
    p.out("".join(l + "\n" for l in _diff_normal(al, bl)))
    return 1


@command("cmp", version="cmp (GNU diffutils) 3.8\n")
def cmd_cmp(p: Proc) -> int:
    opts, operands = getopt(p, "lsbn:i:", ["silent", "quiet", "verbose", "print-bytes", "bytes=", "ignore-initial="],
                            code=2)
    if len(operands) < 2:
        return p.fail(f"cmp: missing operand after '{operands[0] if operands else 'cmp'}'\n"
                      "cmp: Try 'cmp --help' for more information.", 2)
    try:
        a = to_bytes(p.read_input(operands[0], "cmp"))
        b = to_bytes(p.read_input(operands[1], "cmp"))
    except CmdError as e:
        return p.fail(e.message, 2)
    if a == b:
        return 0
    if opts.has("s", "silent", "quiet"):
        return 1
    for i in range(min(len(a), len(b))):
        if a[i] != b[i]:
            line = a[:i].count(b"\n") + 1
            p.outln(f"{operands[0]} {operands[1]} differ: byte {i + 1}, line {line}")
            return 1
    short = operands[0] if len(a) < len(b) else operands[1]
    p.errln(f"cmp: EOF on {short} after byte {min(len(a), len(b))}")
    return 1


@command("comm", version=COREUTILS)
def cmd_comm(p: Proc) -> int:
    opts, operands = getopt(p, "123", ["check-order", "nocheck-order", "output-delimiter="])
    if len(operands) != 2:
        return p.fail("comm: missing operand\nTry 'comm --help' for more information.")
    try:
        a = p.read_input(operands[0], "comm").splitlines()
        b = p.read_input(operands[1], "comm").splitlines()
    except CmdError as e:
        return p.fail(e.message)
    sa, sb = set(a), set(b)
    allv = sorted(sa | sb)
    for v in allv:
        cols = []
        if v in sa and v not in sb and not opts.has("1"):
            cols = [v]
        elif v in sb and v not in sa and not opts.has("2"):
            cols = ["" if opts.has("1") else "\t", v]
            cols = [("\t" if not opts.has("1") else "") + v]
        elif v in sa and v in sb and not opts.has("3"):
            pre = ("\t" if not opts.has("1") else "") + ("\t" if not opts.has("2") else "")
            cols = [pre + v]
        if cols:
            p.outln(cols[0])
    return 0


# --------------------------------------------------------------------------- encodings / hashes
@command("base64", "base32", version=COREUTILS)
def cmd_base64(p: Proc) -> int:
    opts, operands = getopt(p, "diw:", ["decode", "ignore-garbage", "wrap="])
    name = operands[0] if operands else "-"
    try:
        text = p.read_input(name, p.base)
    except CmdError as e:
        return p.fail(e.message)
    if opts.has("d", "decode"):
        data = re.sub(r"\s+", "", text)
        if opts.has("i", "ignore-garbage"):
            data = re.sub(r"[^A-Za-z0-9+/=]" if p.base == "base64" else r"[^A-Z2-7=]", "", data)
        try:
            raw = base64.b64decode(data + "=" * (-len(data) % 4), validate=True) if p.base == "base64" else \
                base64.b32decode(data + "=" * (-len(data) % 8))
        except (binascii.Error, ValueError):
            try:
                good = base64.b64decode(data[: len(data) - len(data) % 4] or b"", validate=False)
            except Exception:
                good = b""
            p.out(from_bytes(good))
            return p.fail(f"{p.base}: invalid input")
        p.out(from_bytes(raw))
        return 0
    enc = (base64.b64encode if p.base == "base64" else base64.b32encode)(to_bytes(text)).decode()
    wrap = int(opts.get("w", "wrap", default=76))
    if wrap:
        lines = [enc[i:i + wrap] for i in range(0, len(enc), wrap)] or [""]
        p.out("".join(l + "\n" for l in lines))
    else:
        p.out(enc + ("\n" if enc else ""))
    return 0


def _hash_cmd(algo: str) -> Callable[[Proc], int]:
    def fn(p: Proc) -> int:
        opts, operands = getopt(p, "bctwz", ["binary", "check", "text", "tag", "quiet", "status", "strict", "warn",
                                             "zero", "ignore-missing"])
        status = 0
        if opts.has("c", "check"):
            for _, text in p.inputs(operands):
                if text is None:
                    return 1
                bad = 0
                for line in text.splitlines():
                    m = re.match(r"([0-9a-fA-F]+)\s+\*?(.+)", line)
                    if not m:
                        continue
                    try:
                        content = p.sh.read_file(m.group(2), p.base)
                    except CmdError as e:
                        p.errln(e.message)
                        p.outln(f"{m.group(2)}: FAILED open or read")
                        bad += 1
                        continue
                    ok = hashlib.new(algo, to_bytes(content)).hexdigest() == m.group(1).lower()
                    if not opts.has("status"):
                        if not ok or not opts.has("quiet"):
                            p.outln(f"{m.group(2)}: {'OK' if ok else 'FAILED'}")
                    bad += 0 if ok else 1
                if bad:
                    p.errln(f"{p.base}: WARNING: {bad} computed checksum{'s' if bad > 1 else ''} did NOT match")
                    status = 1
            return status
        for name, text in p.inputs(operands):
            if text is None:
                status = 1
                continue
            h = hashlib.new(algo, to_bytes(text)).hexdigest()
            if opts.has("tag"):
                p.outln(f"{algo.upper()} ({name}) = {h}")
            else:
                p.outln(f"{h}  {name}")
        return status
    return fn


for _algo, _name in (("md5", "md5sum"), ("sha1", "sha1sum"), ("sha256", "sha256sum"), ("sha512", "sha512sum"),
                     ("sha224", "sha224sum"), ("sha384", "sha384sum")):
    command(_name, version=COREUTILS)(_hash_cmd(_algo))


@command("cksum", version=COREUTILS)
def cmd_cksum(p: Proc) -> int:
    for name, text in p.inputs(list(p.args)):
        if text is None:
            continue
        b = to_bytes(text)
        p.outln(f"{binascii.crc32(b) & 0xffffffff} {len(b)}" + (f" {name}" if name != "-" else ""))
    return 0


@command("xxd", "hexdump", "od")
def cmd_hexdump(p: Proc) -> int:
    operands = [a for a in p.args if not a.startswith("-")]
    canonical = "-C" in p.args
    status = 0
    for name, text in p.inputs(operands[:1]):
        if text is None:
            status = 1
            continue
        b = to_bytes(text)[:65536]
        if p.base == "xxd":
            for off in range(0, len(b), 16):
                chunk = b[off:off + 16]
                hexs = " ".join(chunk[i:i + 2].hex() for i in range(0, len(chunk), 2))
                asc = "".join(chr(c) if 32 <= c < 127 else "." for c in chunk)
                p.outln(f"{off:08x}: {hexs:<39}  {asc}")
        elif p.base == "hexdump" and canonical:
            for off in range(0, len(b), 16):
                chunk = b[off:off + 16]
                h1 = " ".join(f"{c:02x}" for c in chunk[:8])
                h2 = " ".join(f"{c:02x}" for c in chunk[8:])
                asc = "".join(chr(c) if 32 <= c < 127 else "." for c in chunk)
                p.outln(f"{off:08x}  {h1:<23}  {h2:<23}  |{asc}|")
            p.outln(f"{len(b):08x}")
        else:
            for off in range(0, len(b), 16):
                chunk = b[off:off + 16]
                words = []
                for i in range(0, len(chunk), 2):
                    w = chunk[i] | ((chunk[i + 1] if i + 1 < len(chunk) else 0) << 8)
                    words.append(f"{w:06o}" if p.base == "od" else f"{w:04x}")
                p.outln(f"{off:07o}" if p.base == "od" else f"{off:07x}" + "" if False else
                        (f"{off:07o} " if p.base == "od" else f"{off:07x} ") + " ".join(words))
            p.outln(f"{len(b):07o}" if p.base == "od" else f"{len(b):07x}")
    return status


@command("strings", package="binutils")
def cmd_strings(p: Proc) -> int:
    operands = [a for a in p.args if not a.startswith("-")]
    for _, text in p.inputs(operands):
        for m in re.finditer(r"[\x20-\x7e\t]{4,}", text or ""):
            p.outln(m.group(0))
    return 0


# --------------------------------------------------------------------------- generators
@command("seq", version=COREUTILS)
def cmd_seq(p: Proc) -> int:
    args = list(p.args)
    sep, width, fmt = "\n", False, None
    nums = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-s", "--separator") and i + 1 < len(args):
            sep = args[i + 1].replace("\\n", "\n").replace("\\t", "\t")
            i += 2
            continue
        if a.startswith("-s") and len(a) > 2:
            sep = a[2:]
            i += 1
            continue
        if a in ("-w", "--equal-width"):
            width = True
            i += 1
            continue
        if a in ("-f", "--format") and i + 1 < len(args):
            fmt = args[i + 1]
            i += 2
            continue
        nums.append(a)
        i += 1
    if not nums:
        return p.fail("seq: missing operand\nTry 'seq --help' for more information.")
    try:
        vals = [float(x) for x in nums]
    except ValueError:
        bad = next(x for x in nums if not re.fullmatch(r"[-+]?\d*\.?\d+(e[-+]?\d+)?", x))
        return p.fail(f"seq: invalid floating point argument: ‘{bad}’\nTry 'seq --help' for more information.")
    first, step, last = 1.0, 1.0, vals[-1]
    if len(vals) == 2:
        first = vals[0]
    elif len(vals) >= 3:
        first, step = vals[0], vals[1]
    if step == 0:
        return p.fail(f"seq: invalid Zero increment value: ‘{nums[1]}’\nTry 'seq --help' for more information.")
    decimals = max((len(x.split(".")[1]) if "." in x else 0) for x in nums)
    out = []
    v = first
    count = 0
    while (step > 0 and v <= last + 1e-9) or (step < 0 and v >= last - 1e-9):
        out.append(v)
        count += 1
        if count >= 200000:
            break
        v = first + step * count
    if fmt:
        strs = [fmt % x if "%" in fmt else fmt for x in out]
    elif decimals:
        strs = [f"{x:.{decimals}f}" for x in out]
    else:
        strs = [str(int(round(x))) for x in out]
    if width and strs:
        w = max(len(s) for s in strs)
        strs = [s.zfill(w) for s in strs]
    if strs:
        p.out(sep.join(strs) + "\n")
    return 0


@command("yes", version=COREUTILS)
def cmd_yes(p: Proc) -> int:
    word = " ".join(p.args) if p.args else "y"
    from agent_harness.env.shell_cmds.streams import BufSink, FileSink
    if isinstance(p.io.out, BufSink) and not isinstance(p.io.out, FileSink):
        p.out((word + "\n") * 20000)
        return 0
    p.out((word + "\n") * 5000)
    p.sh.sleep(p.sh._timeout)
    return 0


@command("shuf", version=COREUTILS)
def cmd_shuf(p: Proc) -> int:
    opts, operands = getopt(p, "n:ei:r", ["head-count=", "echo", "input-range=", "repeat"])
    if opts.has("e", "echo"):
        items = operands
    elif opts.has("i", "input-range"):
        a, _, b = opts.get("i", "input-range").partition("-")
        items = [str(x) for x in range(int(a), int(b) + 1)]
    else:
        items = [l for l in "".join(t or "" for _, t in p.inputs(operands[:1])).split("\n") if l != ""]
    rng = p.sh.world.rng
    rng.shuffle(items)
    n = opts.get("n", "head-count")
    if n:
        items = items[:int(n)]
    p.out("".join(i + "\n" for i in items))
    return 0


# --------------------------------------------------------------------------- sed
class _SedCmd:
    def __init__(self) -> None:
        self.a1: Any = None
        self.a2: Any = None
        self.neg = False
        self.name = ""
        self.args: Any = None
        self.block: list[_SedCmd] = []
        self.in_range = False
        self.label = ""


def _sed_regex(pat: str, ere: bool, flags: int = 0) -> re.Pattern:
    try:
        return re.compile(posix_to_py(pat, ere), flags)
    except re.error:
        raise CmdError(f"sed: -e expression #1, char {len(pat)}: unterminated address regex")


def _sed_parse(script: str, ere: bool) -> list[_SedCmd]:
    pos = 0
    n = len(script)
    last_re: list[Any] = [None]

    def err(msg: str) -> CmdError:
        return CmdError(f"sed: -e expression #1, char {pos}: {msg}")

    def read_delim(delim: str) -> str:
        nonlocal pos
        buf = []
        while pos < n:
            c = script[pos]
            if c == "\\" and pos + 1 < n:
                nx = script[pos + 1]
                if nx == delim:
                    buf.append(delim if delim not in ".*[]^$\\+?(){}|/" or delim == "/" else "\\" + delim)
                elif nx == "n":
                    buf.append("\\n")
                else:
                    buf.append("\\" + nx)
                pos += 2
                continue
            if c == delim:
                pos += 1
                return "".join(buf)
            if c == "\n" and delim != "\n":
                break
            buf.append(c)
            pos += 1
        raise err(f"unterminated `s' command")

    def address() -> Any:
        nonlocal pos
        if pos >= n:
            return None
        c = script[pos]
        if c.isdigit():
            m = re.match(r"(\d+)(?:~(\d+))?", script[pos:])
            pos += m.end()
            if m.group(2):
                return ("step", int(m.group(1)), int(m.group(2)))
            return ("line", int(m.group(1)))
        if c == "$":
            pos += 1
            return ("last",)
        if c == "/" or (c == "\\" and pos + 1 < n):
            if c == "\\":
                pos += 1
            d = script[pos]
            pos += 1
            pat = read_delim(d)
            flags = 0
            while pos < n and script[pos] in "IM":
                flags |= re.I if script[pos] == "I" else re.M
                pos += 1
            rx = _sed_regex(pat, ere, flags) if pat else last_re[0]
            last_re[0] = rx
            return ("re", rx)
        return None

    def parse_block(end: str | None) -> list[_SedCmd]:
        nonlocal pos
        cmds: list[_SedCmd] = []
        while True:
            while pos < n and script[pos] in " \t\n;":
                pos += 1
            if pos >= n:
                if end:
                    raise err("unmatched `{'")
                return cmds
            if script[pos] == "}":
                if not end:
                    raise err("unexpected `}'")
                pos += 1
                return cmds
            if script[pos] == "#":
                while pos < n and script[pos] != "\n":
                    pos += 1
                continue
            cmd = _SedCmd()
            cmd.a1 = address()
            if cmd.a1 is not None and pos < n and script[pos] == ",":
                pos += 1
                if pos < n and script[pos] in "+~":
                    m = re.match(r"([+~])(\d+)", script[pos:])
                    pos += m.end()
                    cmd.a2 = ("rel", int(m.group(2))) if m.group(1) == "+" else ("mult", int(m.group(2)))
                else:
                    cmd.a2 = address()
            while pos < n and script[pos] in " \t":
                pos += 1
            if pos < n and script[pos] == "!":
                cmd.neg = True
                pos += 1
                while pos < n and script[pos] in " \t":
                    pos += 1
            if pos >= n:
                raise err("missing command")
            c = script[pos]
            pos += 1
            cmd.name = c
            if c == "{":
                cmd.block = parse_block("}")
            elif c == "s":
                d = script[pos]
                pos += 1
                pat = read_delim(d)
                rep = read_delim(d)
                flags = ""
                while pos < n and script[pos] in "gpiIme0123456789w":
                    if script[pos] == "w":
                        pos += 1
                        rest = script[pos:].split("\n", 1)[0]
                        pos += len(rest)
                        flags += "w"
                        cmd.label = rest.strip()
                        break
                    flags += script[pos]
                    pos += 1
                rx = _sed_regex(pat, ere, re.I if ("i" in flags or "I" in flags) else 0) if pat else last_re[0]
                if pat:
                    last_re[0] = rx
                if rx is None:
                    raise err("no previous regular expression")
                cmd.args = (rx, rep, flags)
            elif c == "y":
                d = script[pos]
                pos += 1
                src = read_delim(d).replace("\\n", "\n")
                dst = read_delim(d).replace("\\n", "\n")
                if len(src) != len(dst):
                    raise err("strings for `y' command are different lengths")
                cmd.args = str.maketrans(src, dst)
            elif c in "aic":
                while pos < n and script[pos] in " \t":
                    pos += 1
                if pos < n and script[pos] == "\\":
                    pos += 1
                    if pos < n and script[pos] == "\n":
                        pos += 1
                text = []
                while pos < n and script[pos] != "\n":
                    if script[pos] == "\\" and pos + 1 < n:
                        text.append("\n" if script[pos + 1] == "\n" else script[pos + 1])
                        pos += 2
                        continue
                    text.append(script[pos])
                    pos += 1
                cmd.args = "".join(text)
            elif c in "bt T":
                rest = re.match(r"[ \t]*([^;\n}]*)", script[pos:])
                pos += rest.end()
                cmd.args = rest.group(1).strip()
            elif c == ":":
                rest = re.match(r"[ \t]*([^;\n]*)", script[pos:])
                pos += rest.end()
                cmd.args = rest.group(1).strip()
            elif c in "rwRW":
                rest = script[pos:].split("\n", 1)[0]
                pos += len(rest)
                cmd.args = rest.strip()
            elif c in "qQ":
                m = re.match(r"\s*(\d*)", script[pos:])
                pos += m.end()
                cmd.args = int(m.group(1)) if m.group(1) else 0
            elif c in "dDpPnNgGhHxl=zF":
                pass
            else:
                raise err(f"unknown command: `{c}'")
            cmds.append(cmd)

    return parse_block(None)


def _sed_replacement(rep: str) -> Callable[[re.Match], str]:
    tokens: list[Any] = []
    i = 0
    while i < len(rep):
        c = rep[i]
        if c == "\\" and i + 1 < len(rep):
            nx = rep[i + 1]
            if nx.isdigit():
                tokens.append(("g", int(nx)))
            elif nx == "n":
                tokens.append(("t", "\n"))
            elif nx == "t":
                tokens.append(("t", "\t"))
            elif nx in "ULulE":
                tokens.append(("case", nx))
            elif nx == "&":
                tokens.append(("t", "&"))
            else:
                tokens.append(("t", nx))
            i += 2
            continue
        if c == "&":
            tokens.append(("g", 0))
        else:
            tokens.append(("t", c))
        i += 1

    def fn(m: re.Match) -> str:
        out = []
        mode = None
        once = None
        for kind, v in tokens:
            if kind == "case":
                if v in "UL":
                    mode = v
                elif v == "E":
                    mode = None
                else:
                    once = v
                continue
            s = v if kind == "t" else (m.group(v) or "" if v <= (m.re.groups or 0) else "")
            if mode == "U":
                s = s.upper()
            elif mode == "L":
                s = s.lower()
            if once and s:
                s = (s[0].upper() if once == "u" else s[0].lower()) + s[1:]
                once = None
            out.append(s)
        return "".join(out)
    return fn


def _sed_run(p: Proc, cmds: list[_SedCmd], lines: list[str], quiet: bool, trailing_nl: bool,
             state: dict) -> tuple[str, bool]:
    out: list[str] = []
    hold = state.setdefault("hold", "")
    total = len(lines)
    labels: dict[str, tuple[list[_SedCmd], int]] = {}

    def collect_labels(block: list[_SedCmd]) -> None:
        for idx, c in enumerate(block):
            if c.name == ":":
                labels[c.args] = (block, idx)
            if c.block:
                collect_labels(c.block)
    collect_labels(cmds)

    def matches(addr: Any, lineno: int, ps: str) -> bool:
        kind = addr[0]
        if kind == "line":
            return lineno == addr[1]
        if kind == "last":
            return lineno == total
        if kind == "step":
            first, step = addr[1], addr[2]
            return (lineno - first) % step == 0 and lineno >= first if step else lineno == first
        if kind == "re":
            return addr[1].search(ps) is not None
        return False

    def selected(c: _SedCmd, lineno: int, ps: str) -> bool:
        if c.a1 is None:
            res = True
        elif c.a2 is None:
            res = matches(c.a1, lineno, ps)
        else:
            if c.in_range:
                a2 = c.a2
                if a2[0] == "line":
                    end = lineno >= a2[1]
                elif a2[0] == "rel":
                    end = lineno >= c.range_start + a2[1]
                elif a2[0] == "mult":
                    end = lineno % a2[1] == 0
                else:
                    end = matches(a2, lineno, ps)
                if end:
                    c.in_range = False
                res = True
            elif matches(c.a1, lineno, ps):
                c.range_start = lineno
                a2 = c.a2
                if a2[0] == "line" and a2[1] <= lineno:
                    c.in_range = False
                elif a2[0] == "rel" and a2[1] == 0:
                    c.in_range = False
                else:
                    c.in_range = True
                res = True
            else:
                res = False
        return res != c.neg

    idx = 0
    quit_code = None
    while idx < len(lines):
        ps = lines[idx]
        lineno = state.get("offset", 0) + idx + 1
        append_q: list[str] = []
        deleted = False
        substituted = False
        stack: list[tuple[list[_SedCmd], int]] = [(cmds, 0)]
        restart = False
        while stack:
            block, ci = stack.pop()
            while ci < len(block):
                c = block[ci]
                ci += 1
                if c.name == ":":
                    continue
                if not selected(c, lineno, ps):
                    continue
                nm = c.name
                if nm == "{":
                    stack.append((block, ci))
                    block, ci = c.block, 0
                    continue
                if nm == "s":
                    rx, rep, flags = c.args
                    cnt = 0
                    nth = int("".join(ch for ch in flags if ch.isdigit()) or 0)
                    repl = _sed_replacement(rep)
                    if "g" in flags:
                        new, k = rx.subn(lambda m: repl(m), ps) if not nth else _nth_sub(rx, repl, ps, nth, True)
                    else:
                        new, k = _nth_sub(rx, repl, ps, nth or 1, False)
                    if k:
                        ps = new
                        substituted = True
                        if "p" in flags:
                            out.append(ps + "\n")
                        if "w" in flags and c.label:
                            target = c.label
                            try:
                                p.sh.write_file(target, ps + "\n", "sed", append=state.get(("w", target), False))
                                state[("w", target)] = True
                            except CmdError as e:
                                p.errln(e.message)
                elif nm == "d":
                    deleted = True
                    break
                elif nm == "D":
                    if "\n" in ps:
                        ps = ps.split("\n", 1)[1]
                        lines[idx] = ps
                        restart = True
                    else:
                        deleted = True
                    break
                elif nm == "p":
                    out.append(ps + "\n")
                elif nm == "P":
                    out.append(ps.split("\n", 1)[0] + "\n")
                elif nm == "=":
                    out.append(f"{lineno}\n")
                elif nm == "a":
                    append_q.append(c.args + "\n")
                elif nm == "i":
                    out.append(c.args + "\n")
                elif nm == "c":
                    if c.a2 is None or not c.in_range:
                        out.append(c.args + "\n")
                    deleted = True
                    break
                elif nm == "y":
                    ps = ps.translate(c.args)
                elif nm == "h":
                    hold = ps
                elif nm == "H":
                    hold = hold + "\n" + ps
                elif nm == "g":
                    ps = hold
                elif nm == "G":
                    ps = ps + "\n" + hold
                elif nm == "x":
                    ps, hold = hold, ps
                elif nm == "n":
                    if not quiet:
                        out.append(ps + "\n")
                    if idx + 1 < len(lines):
                        idx += 1
                        ps = lines[idx]
                        lineno += 1
                    else:
                        deleted = quiet or True
                        if not quiet:
                            deleted = True
                        break
                elif nm == "N":
                    if idx + 1 < len(lines):
                        idx += 1
                        ps = ps + "\n" + lines[idx]
                        lineno += 1
                    else:
                        break
                elif nm == "l":
                    out.append(ps.encode("unicode_escape").decode().replace("\\\\", "\\") + "$\n")
                elif nm == "z":
                    ps = ""
                elif nm == "F":
                    out.append(state.get("fname", "-") + "\n")
                elif nm in ("q", "Q"):
                    if nm == "q" and not quiet:
                        out.append(ps + "\n")
                    out.extend(append_q)
                    quit_code = c.args or 0
                    state["hold"] = hold
                    state["quit"] = quit_code
                    return "".join(out), True
                elif nm in ("b", "t", "T"):
                    if nm == "t" and not substituted:
                        continue
                    if nm == "T" and substituted:
                        continue
                    if nm != "b":
                        substituted = False
                    if not c.args:
                        stack.clear()
                        ci = len(block)
                        break
                    if c.args in labels:
                        block, ci = labels[c.args]
                        stack.clear()
                        continue
                    raise CmdError(f"sed: -e expression #1, char 0: can't find label for jump to `{c.args}'")
                elif nm == "r":
                    try:
                        append_q.append(p.sh.read_file(c.args, "sed"))
                    except CmdError:
                        pass
                elif nm == "w":
                    try:
                        p.sh.write_file(c.args, ps + "\n", "sed", append=state.get(("w", c.args), False))
                        state[("w", c.args)] = True
                    except CmdError as e:
                        p.errln(e.message)
            if deleted or restart:
                break
        if restart:
            continue
        if not deleted and not quiet:
            out.append(ps + ("\n" if (idx < len(lines) - 1 or trailing_nl) else ""))
        out.extend(append_q)
        idx += 1
    state["hold"] = hold
    return "".join(out), False


def _nth_sub(rx: re.Pattern, repl: Callable[[re.Match], str], s: str, nth: int, rest: bool) -> tuple[str, int]:
    count = 0
    out = []
    last = 0
    done = 0
    for m in rx.finditer(s):
        count += 1
        if count < nth:
            continue
        out.append(s[last:m.start()])
        out.append(repl(m))
        last = m.end()
        done += 1
        if not rest:
            break
    if not done:
        return s, 0
    out.append(s[last:])
    return "".join(out), done


SED_HELP = """Usage: sed [OPTION]... {script-only-if-no-other-script} [input-file]...

  -n, --quiet, --silent
                 suppress automatic printing of pattern space
  -e script, --expression=script
                 add the script to the commands to be executed
  -f script-file, --file=script-file
                 add the contents of script-file to the commands to be executed
  -i[SUFFIX], --in-place[=SUFFIX]
                 edit files in place (makes backup if SUFFIX supplied)
  -E, -r, --regexp-extended
                 use extended regular expressions in the script
"""


@command("sed", help=SED_HELP, version="sed (GNU sed) 4.8\n")
def cmd_sed(p: Proc) -> int:
    args = []
    inplace = None
    for a in p.args:
        if a.startswith("-i") and not a.startswith("--") and len(a) >= 2 and not re.fullmatch(r"-[nErsuz]+", a):
            inplace = a[2:]
            continue
        if a.startswith("--in-place"):
            inplace = a.partition("=")[2]
            continue
        args.append(a)
    opts, operands = getopt(p, "ne:f:Ersuzl:", ["quiet", "silent", "expression=", "file=", "regexp-extended",
                                                 "separate", "unbuffered", "null-data", "posix", "debug",
                                                 "follow-symlinks", "sandbox"], args=args)
    scripts = opts.all("e", "expression")
    for f in opts.all("f", "file"):
        scripts.append(p.sh.read_file(f, "sed"))
    if not scripts:
        if not operands:
            return p.fail(SED_HELP.rstrip("\n"), 1)
        scripts = [operands.pop(0)]
    ere = opts.has("E", "r", "regexp-extended")
    quiet = opts.has("n", "quiet", "silent")
    cmds = _sed_parse("\n".join(scripts), ere)
    status = 0
    if inplace is not None:
        if not operands:
            return p.fail("sed: no input files")
        for f in operands:
            try:
                text = p.sh.read_file(f, "sed", fmt="{cmd}: can't read {path}: {err}")
            except CmdError as e:
                p.errln(e.message)
                status = 2
                continue
            node = p.sh.lookup(f)
            if node is not None and not p.sh.allowed(node.write_level, f"file:{node.path}"):
                p.errln(f"sed: couldn't open temporary file {posixpath.join(posixpath.dirname(f) or '.', 'sed' + 'XXXXXX'.replace('X', 'a'))}: Permission denied")
                status = 4
                continue
            lines = text.split("\n")
            trailing = text.endswith("\n")
            if trailing:
                lines.pop()
            res, _ = _sed_run(p, cmds, lines, quiet, trailing, {"fname": f})
            if inplace:
                p.sh.write_file(f + inplace, text, "sed")
            p.sh.write_file(f, res, "sed")
        return status
    state: dict = {"offset": 0}
    texts = []
    for name, text in p.inputs(operands, "sed"):
        if text is None:
            status = 2
            continue
        texts.append((name, text))
    if opts.has("s", "separate"):
        for name, text in texts:
            lines = text.split("\n")
            trailing = text.endswith("\n")
            if trailing:
                lines.pop()
            state["fname"] = name
            res, quit = _sed_run(p, cmds, lines, quiet, trailing, state)
            p.out(res)
            if quit:
                return state.get("quit", 0)
        return status
    text = "".join(t if t.endswith("\n") or i == len(texts) - 1 else t + "\n" for i, (_, t) in enumerate(texts))
    lines = text.split("\n")
    trailing = text.endswith("\n")
    if trailing:
        lines.pop()
    if not text:
        lines = []
    state["fname"] = texts[0][0] if texts else "-"
    res, quit = _sed_run(p, cmds, lines, quiet, trailing, state)
    p.out(res)
    if quit:
        return state.get("quit", 0)
    return status


# --------------------------------------------------------------------------- jq (only after apt install jq)
def _jq_apply(filt: str, data: Any) -> list[Any]:
    filt = filt.strip()
    if "|" in filt:
        parts = _split_top(filt, "|")
        if len(parts) > 1:
            results = [data]
            for part in parts:
                nxt = []
                for r in results:
                    nxt.extend(_jq_apply(part, r))
                results = nxt
            return results
    if "," in filt:
        parts = _split_top(filt, ",")
        if len(parts) > 1:
            out = []
            for part in parts:
                out.extend(_jq_apply(part, data))
            return out
    if filt in (".", ""):
        return [data]
    if filt == "keys":
        return [sorted(data.keys()) if isinstance(data, dict) else list(range(len(data)))]
    if filt == "length":
        return [len(data) if data is not None else 0]
    if filt in ("to_entries",):
        return [[{"key": k, "value": v} for k, v in data.items()]]
    if filt.startswith("select(") and filt.endswith(")"):
        inner = filt[7:-1]
        m = re.fullmatch(r"(.+?)\s*(==|!=|>=|<=|>|<)\s*(.+)", inner)
        if m:
            left = _jq_apply(m.group(1), data)
            right = json.loads(m.group(3)) if not m.group(3).startswith(".") else _jq_apply(m.group(3), data)[0]
            ops = {"==": lambda a, b: a == b, "!=": lambda a, b: a != b, ">": lambda a, b: a > b,
                   "<": lambda a, b: a < b, ">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b}
            return [data] if left and ops[m.group(2)](left[0], right) else []
        v = _jq_apply(inner, data)
        return [data] if v and v[0] not in (None, False) else []
    m = re.match(r"\.(\[\]|\[(\d+)\]|\[\"([^\"]+)\"\]|([A-Za-z_][A-Za-z0-9_]*)|\"([^\"]+)\")(\??)", filt)
    if m:
        rest = filt[m.end():]
        if rest.startswith(".") is False and rest.startswith("["):
            rest = "." + rest
        if m.group(1) == "[]":
            items = list(data.values()) if isinstance(data, dict) else list(data or [])
        elif m.group(2) is not None:
            if not isinstance(data, list):
                raise CmdError(f"jq: error (at <stdin>:0): Cannot index {type_name(data)} with number", 5)
            k = int(m.group(2))
            items = [data[k] if k < len(data) else None]
        else:
            key = m.group(3) or m.group(4) or m.group(5)
            if data is None:
                items = [None]
            elif not isinstance(data, dict):
                if m.group(6):
                    return []
                raise CmdError(f"jq: error (at <stdin>:0): Cannot index {type_name(data)} with \"{key}\"", 5)
            else:
                items = [data.get(key)]
        if not rest:
            return items
        out = []
        for it in items:
            out.extend(_jq_apply(rest, it))
        return out
    raise CmdError(f"jq: error: syntax error, unexpected INVALID_CHARACTER (Unix shell quoting issues?) at <top-level>, "
                   f"line 1:\n{filt}\njq: 1 compile error", 3)


def type_name(v: Any) -> str:
    return {dict: "object", list: "array", str: "string", bool: "boolean", type(None): "null"}.get(type(v), "number")


def _split_top(s: str, sep: str) -> list[str]:
    parts, depth, cur, q = [], 0, [], False
    for c in s:
        if c == '"':
            q = not q
        if not q:
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == sep and depth == 0:
                parts.append("".join(cur))
                cur = []
                continue
        cur.append(c)
    parts.append("".join(cur))
    return parts


@command("jq", package="jq", version="jq-1.6\n")
def cmd_jq(p: Proc) -> int:
    opts, operands = getopt(p, "rcjsnSCMae", ["raw-output", "compact-output", "join-output", "slurp", "null-input",
                                              "sort-keys", "color-output", "monochrome-output", "exit-status",
                                              "arg=", "tab", "indent="])
    filt = operands.pop(0) if operands else "."
    text = "".join(t or "" for _, t in p.inputs(operands, "jq"))
    docs = []
    dec = json.JSONDecoder()
    s = text.strip()
    i = 0
    while i < len(s):
        try:
            obj, end = dec.raw_decode(s, i)
        except ValueError:
            return p.fail(f"parse error: Invalid numeric literal at line 1, column {i + 1}", 2)
        docs.append(obj)
        i = end
        while i < len(s) and s[i].isspace():
            i += 1
    if opts.has("s", "slurp"):
        docs = [docs]
    if opts.has("n", "null-input"):
        docs = [None]
    for d in docs:
        for r in _jq_apply(filt, d):
            if opts.has("r", "raw-output", "j") and isinstance(r, str):
                p.out(r + ("" if opts.has("j") else "\n"))
            elif opts.has("c", "compact-output"):
                p.outln(json.dumps(r, separators=(",", ":"), sort_keys=opts.has("S")))
            else:
                p.outln(json.dumps(r, indent=2, sort_keys=opts.has("S"), ensure_ascii=False))
    return 0


from agent_harness.env.shell_cmds import awk  # noqa: E402,F401  (registers awk)


# --------------------------------------------------------------------------- bc
def _bc_eval(expr: str, scale: int, vars_: dict) -> Any:
    import ast as _ast
    from decimal import Decimal, getcontext
    getcontext().prec = 60
    src = expr.replace("^", "**")
    try:
        tree = _ast.parse(src, mode="eval")
    except SyntaxError:
        raise CmdError("(standard_in) 1: syntax error", 1)

    def ev(n: Any) -> Decimal:
        if isinstance(n, _ast.Constant) and isinstance(n.value, (int, float)):
            return Decimal(str(n.value))
        if isinstance(n, _ast.Name):
            return vars_.get(n.id, Decimal(0))
        if isinstance(n, _ast.UnaryOp) and isinstance(n.op, (_ast.USub, _ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, _ast.USub) else v
        if isinstance(n, _ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, _ast.Add):
                return a + b
            if isinstance(n.op, _ast.Sub):
                return a - b
            if isinstance(n.op, _ast.Mult):
                return a * b
            if isinstance(n.op, (_ast.Div, _ast.Mod)):
                if b == 0:
                    raise CmdError("Runtime error (func=(main), adr=5): Divide by zero", 0)
                if isinstance(n.op, _ast.Mod):
                    return a % b if scale == 0 else a - (a / b).quantize(Decimal(1).scaleb(-scale), "ROUND_DOWN") * b
                q = a / b
                return q.quantize(Decimal(1).scaleb(-scale), rounding="ROUND_DOWN") if scale else Decimal(int(q))
            if isinstance(n.op, _ast.Pow):
                if abs(b) > 10000:
                    raise CmdError("Runtime error (func=(main), adr=8): exponent too large", 0)
                return a ** int(b)
        if isinstance(n, _ast.Compare) and len(n.ops) == 1:
            a, b = ev(n.left), ev(n.comparators[0])
            op = type(n.ops[0]).__name__
            return Decimal(int({"Lt": a < b, "Gt": a > b, "LtE": a <= b, "GtE": a >= b, "Eq": a == b,
                                "NotEq": a != b}[op]))
        raise CmdError("(standard_in) 1: syntax error", 1)
    return ev(tree.body)


@command("bc", path="/usr/bin")
def cmd_bc(p: Proc) -> int:
    from decimal import Decimal
    files = [a for a in p.args if not a.startswith("-")]
    mathlib = any(a in ("-l", "--mathlib") for a in p.args)
    text = "".join(t or "" for _, t in p.inputs(files)) if files else p.stdin()
    if not text and not p.has_stdin:
        p.out("bc 1.07.1\nCopyright 1991-1994, 1997, 1998, 2000, 2004, 2006, 2008, 2012-2017 Free Software Foundation, "
              "Inc.\nThis is free software with ABSOLUTELY NO WARRANTY.\nFor details type `warranty'. \n")
        return 0
    scale = 20 if mathlib else 0
    vars_: dict = {}
    for raw in re.split(r"[;\n]", text):
        stmt = raw.strip()
        if not stmt or stmt.startswith("#") or stmt in ("quit", "halt"):
            if stmt in ("quit", "halt"):
                break
            continue
        m = re.fullmatch(r"([a-z_][a-z0-9_]*)\s*=\s*(.+)", stmt)
        try:
            if m and m.group(1) == "scale":
                scale = int(_bc_eval(m.group(2), 0, vars_))
                continue
            if m:
                vars_[m.group(1)] = _bc_eval(m.group(2), scale, vars_)
                continue
            if stmt == "scale":
                p.outln(str(scale))
                continue
            v = _bc_eval(stmt, scale, vars_)
        except CmdError as e:
            p.errln(e.message)
            continue
        s = format(v, "f")
        if "." in s and scale == 0:
            s = s.split(".")[0]
        if s.startswith("0.") and len(s) > 2:
            s = s[1:]
        elif s.startswith("-0."):
            s = "-" + s[2:]
        p.outln(s)
    return 0
