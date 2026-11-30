"""bash builtins and shell-level commands (cd, echo, printf, test, read, sudo, ...)."""
from __future__ import annotations

import fnmatch
import os
import re
from typing import Any

from agent_harness.env.shell_cmds import BUILTINS, CmdError, Proc, command, getopt
from agent_harness.env.shell_cmds.parser import RESERVED, shquote

KEYWORDS = RESERVED | {"]]", "time", "coproc"}
BASH_VERSION_TEXT = ("GNU bash, version 5.1.16(1)-release (x86_64-pc-linux-gnu)\n"
                     "Copyright (C) 2020 Free Software Foundation, Inc.\n"
                     "License GPLv3+: GNU GPL version 3 or later <http://gnu.org/licenses/gpl.html>\n\n"
                     "This is free software; you are free to change and redistribute it.\n"
                     "There is NO WARRANTY, to the extent permitted by law.\n")


class LocalTimeout(Exception):
    """Raised by FakeShell.sleep when a ``timeout`` builtin's deadline passes."""

    def __init__(self, deadline: float):
        self.deadline = deadline


# --------------------------------------------------------------------------- escapes
def echo_escapes(s: str) -> tuple[str, bool]:
    """Interpret ``echo -e`` escapes. Returns (text, stop) where stop means ``\\c`` was seen."""
    out, i = [], 0
    simple = {"n": "\n", "t": "\t", "\\": "\\", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f",
              "r": "\r", "v": "\v"}
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nx = s[i + 1]
            if nx in simple:
                out.append(simple[nx])
                i += 2
                continue
            if nx == "c":
                return "".join(out), True
            if nx == "0":
                m = re.match(r"[0-7]{0,3}", s[i + 2:])
                out.append(chr(int(m.group(0) or "0", 8)))
                i += 2 + len(m.group(0))
                continue
            if nx == "x":
                m = re.match(r"[0-9a-fA-F]{1,2}", s[i + 2:])
                if m:
                    out.append(chr(int(m.group(0), 16)))
                    i += 2 + len(m.group(0))
                    continue
            if nx == "u":
                m = re.match(r"[0-9a-fA-F]{1,4}", s[i + 2:])
                if m:
                    out.append(chr(int(m.group(0), 16)))
                    i += 2 + len(m.group(0))
                    continue
        out.append(c)
        i += 1
    return "".join(out), False


def printf_escapes(s: str) -> tuple[str, bool]:
    out, i = [], 0
    simple = {"n": "\n", "t": "\t", "\\": "\\", "a": "\a", "b": "\b", "e": "\x1b", "f": "\f", "r": "\r",
              "v": "\v", '"': '"', "'": "'"}
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nx = s[i + 1]
            if nx in simple:
                out.append(simple[nx])
                i += 2
                continue
            if nx == "c":
                return "".join(out), True
            m = re.match(r"[0-7]{1,3}", s[i + 1:])
            if m:
                out.append(chr(int(m.group(0), 8)))
                i += 1 + len(m.group(0))
                continue
            if nx == "x":
                m = re.match(r"[0-9a-fA-F]{1,2}", s[i + 2:])
                if m:
                    out.append(chr(int(m.group(0), 16)))
                    i += 2 + len(m.group(0))
                    continue
        out.append(c)
        i += 1
    return "".join(out), False


_FMT = re.compile(r"%([-+ #0]*)(\*|\d+)?(?:\.(\*|\d+))?([diouxXfFeEgGcsbq%])")


def printf_format(p: Proc, fmt: str, args: list[str]) -> tuple[str, int]:
    """bash ``printf``: reuse the format until all arguments are consumed."""
    out: list[str] = []
    status = 0
    args = list(args)
    first = True
    while first or args:
        first = False
        consumed = False
        pos = 0
        text = []
        for m in _FMT.finditer(fmt):
            lit, stop = printf_escapes(fmt[pos:m.start()])
            text.append(lit)
            if stop:
                out.append("".join(text))
                return "".join(out), status
            pos = m.end()
            flags, width, prec, conv = m.groups()
            if conv == "%":
                text.append("%")
                continue
            if width == "*":
                width = args.pop(0) if args else "0"
                consumed = True
            if prec == "*":
                prec = args.pop(0) if args else "0"
                consumed = True
            arg = args.pop(0) if args else None
            if arg is not None:
                consumed = True
            spec = "%" + flags + (width or "") + ("." + prec if prec is not None else "")
            if conv in "diouxX":
                val = 0
                if arg is not None and arg != "":
                    s = arg.strip()
                    if s[:1] in ("'", '"') and len(s) > 1:
                        val = ord(s[1])
                    else:
                        try:
                            val = int(s, 0) if not re.fullmatch(r"[+-]?0\d+", s) else int(s, 8)
                        except ValueError:
                            mm = re.match(r"[+-]?\d+", s)
                            val = int(mm.group(0)) if mm else 0
                            p.errln(f"{p.name}: {arg}: invalid number")
                            status = 1
                c = "d" if conv in "iu" else conv
                text.append((spec + c) % val)
            elif conv in "fFeEgG":
                try:
                    val = float(arg) if arg not in (None, "") else 0.0
                except ValueError:
                    p.errln(f"{p.name}: {arg}: invalid number")
                    status, val = 1, 0.0
                text.append((spec + conv) % val)
            elif conv == "c":
                text.append((spec + "s") % ((arg or "")[:1]))
            elif conv == "b":
                s, stop = echo_escapes(arg or "")
                text.append((spec + "s") % s)
                if stop:
                    out.append("".join(text))
                    return "".join(out), status
            elif conv == "q":
                text.append((spec + "s") % shquote(arg or "''" if arg == "" else arg or ""))
            else:
                text.append((spec + "s") % (arg or ""))
        lit, stop = printf_escapes(fmt[pos:])
        text.append(lit)
        out.append("".join(text))
        if stop or not consumed:
            break
    return "".join(out), status


# --------------------------------------------------------------------------- navigation
@command("cd", builtin=True)
def cmd_cd(p: Proc) -> int:
    sh = p.sh
    args = [a for a in p.args if a not in ("-L", "-P", "-e", "-@")]
    if args and args[0] == "--":
        args = args[1:]
    if len(args) > 1:
        return p.fail("bash: cd: too many arguments")
    target = args[0] if args else (sh.vars.get("HOME") or sh.home)
    show = False
    if target == "-":
        if not sh.oldpwd:
            return p.fail("bash: cd: OLDPWD not set")
        target, show = sh.oldpwd, True
    if target == "":
        return 0
    ap = sh.abspath(target)
    rp = sh.resolve(ap)
    node = sh.world.fs.get(rp)
    if node is None:
        return p.fail(f"bash: cd: {target}: No such file or directory")
    if not node.is_dir:
        return p.fail(f"bash: cd: {target}: Not a directory")
    if not sh.allowed(node.read_level, f"file:{rp}"):
        return p.fail(f"bash: cd: {target}: Permission denied")
    sh.oldpwd = sh.cwd
    sh.vars["OLDPWD"] = sh.cwd
    sh.exported.add("OLDPWD")
    sh.set_cwd(ap)
    if show:
        p.outln(ap)
    return 0


@command("pwd", builtin=True)
def cmd_pwd(p: Proc) -> int:
    if "-P" in p.args:
        p.outln(p.sh.resolve(p.sh.cwd))
    else:
        p.outln(p.sh.cwd)
    return 0


# --------------------------------------------------------------------------- output
@command("echo", builtin=True)
def cmd_echo(p: Proc) -> int:
    args = list(p.args)
    newline, escapes = True, False
    while args and re.fullmatch(r"-[neE]+", args[0]):
        for c in args[0][1:]:
            if c == "n":
                newline = False
            elif c == "e":
                escapes = True
            else:
                escapes = False
        args.pop(0)
    text = " ".join(args)
    if escapes:
        text, stop = echo_escapes(text)
        if stop:
            p.out(text)
            return 0
    p.out(text + ("\n" if newline else ""))
    return 0


@command("printf", builtin=True)
def cmd_printf(p: Proc) -> int:
    args = list(p.args)
    var = None
    if len(args) >= 2 and args[0] == "-v":
        var = args[1]
        args = args[2:]
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        return p.fail("printf: usage: printf [-v var] format [arguments]", 2)
    text, status = printf_format(p, args[0], args[1:])
    if var:
        p.sh.setvar(var, text)
    else:
        p.out(text)
    return status


# --------------------------------------------------------------------------- variables
def _fmt_declare(name: str, value: str, exported: bool = True) -> str:
    v = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    return f"declare -{'x' if exported else '-'} {name}=\"{v}\""


@command("export", builtin=True)
def cmd_export(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    unexport = False
    while args and args[0].startswith("-") and args[0] != "--":
        if "n" in args[0]:
            unexport = True
        args.pop(0)
    if args and args[0] == "--":
        args.pop(0)
    if not args:
        for k in sorted(sh.exported):
            if k in sh.vars:
                p.outln(_fmt_declare(k, sh.vars[k]))
            elif k == "OLDPWD":
                p.outln("declare -x OLDPWD")
        return 0
    status = 0
    for a in args:
        name, eq, val = a.partition("=")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            p.errln(f"bash: export: `{a}': not a valid identifier")
            status = 1
            continue
        if unexport:
            sh.exported.discard(name)
            continue
        if eq:
            sh.setvar(name, val)
        sh.exported.add(name)
    return status


@command("unset", builtin=True)
def cmd_unset(p: Proc) -> int:
    sh = p.sh
    funcs = False
    for a in p.args:
        if a == "-f":
            funcs = True
            continue
        if a == "-v":
            continue
        if funcs:
            sh.functions.pop(a, None)
        else:
            if a in ("PWD",):
                sh.vars.pop(a, None)
                continue
            sh.unsetvar(a)
            if a not in sh.vars:
                sh.functions.pop(a, None) if a in sh.functions and False else None
    return 0


def _assign_words(p: Proc, args: list[str], export: bool = False, local: bool = False) -> int:
    sh = p.sh
    status = 0
    for a in args:
        name, eq, val = a.partition("=")
        plus = name.endswith("+")
        name = name.rstrip("+")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            p.errln(f"bash: {p.name}: `{a}': not a valid identifier")
            status = 1
            continue
        if local and sh._locals:
            frame = sh._locals[-1]
            if name not in frame:
                frame[name] = (sh.vars.get(name), name in sh.exported)
        if eq:
            if val.startswith("(") and val.endswith(")"):
                items = val[1:-1].split()
                sh.arrays[name] = items
                sh.vars[name] = items[0] if items else ""
            else:
                sh.setvar(name, (sh.vars.get(name, "") + val) if plus else val)
        elif local:
            sh.vars.setdefault(name, "")
        if export:
            sh.exported.add(name)
    return status


@command("declare", "typeset", builtin=True)
def cmd_declare(p: Proc) -> int:
    sh = p.sh
    flags = ""
    rest = []
    for a in p.args:
        if a.startswith(("-", "+")) and len(a) > 1 and not rest:
            flags += a[1:]
        else:
            rest.append(a)
    if "f" in flags and not rest:
        for name in sorted(sh.functions):
            p.outln(f"{name} () \n{{ \n    ...\n}}")
        return 0
    if not rest:
        for k in sorted(sh.vars):
            if "x" in flags and k not in sh.exported:
                continue
            p.outln(_fmt_declare(k, sh.vars[k], k in sh.exported))
        return 0
    if "p" in flags:
        status = 0
        for name in rest:
            if name in sh.vars:
                p.outln(_fmt_declare(name, sh.vars[name], name in sh.exported))
            else:
                p.errln(f"bash: declare: {name}: not found")
                status = 1
        return status
    return _assign_words(p, rest, export="x" in flags, local=bool(sh._locals))


@command("local", builtin=True)
def cmd_local(p: Proc) -> int:
    if not p.sh._locals:
        return p.fail("bash: local: can only be used in a function")
    args = [a for a in p.args if not a.startswith("-")]
    return _assign_words(p, args, local=True)


@command("readonly", builtin=True)
def cmd_readonly(p: Proc) -> int:
    return _assign_words(p, [a for a in p.args if not a.startswith("-")])


@command("set", builtin=True)
def cmd_set(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if not args:
        for k in sorted(sh.vars):
            v = sh.vars[k]
            p.outln(f"{k}={shquote(v) if v else chr(39) * 2}" if re.search(r"[^\w@%+=:,./-]", v) or not v
                    else f"{k}={v}")
        return 0
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            sh.positional = args[i + 1:]
            return 0
        if a in ("-o", "+o"):
            if i + 1 >= len(args):
                for opt in ("allexport", "errexit", "noglob", "nounset", "pipefail", "xtrace"):
                    on = {"errexit": "e", "nounset": "u", "xtrace": "x"}.get(opt, opt) in sh.options
                    p.outln(f"{opt:<15}\t{'on' if on else 'off'}")
                return 0
            opt = args[i + 1]
            key = {"errexit": "e", "nounset": "u", "xtrace": "x", "noglob": "noglob", "pipefail": "pipefail",
                   "verbose": "v", "noclobber": "C"}.get(opt, opt)
            (sh.options.add if a == "-o" else sh.options.discard)(key)
            i += 2
            continue
        if a.startswith(("-", "+")) and len(a) > 1:
            for c in a[1:]:
                key = "noglob" if c == "f" else c
                (sh.options.add if a[0] == "-" else sh.options.discard)(key)
            i += 1
            continue
        sh.positional = args[i:]
        return 0
    return 0


@command("shift", builtin=True)
def cmd_shift(p: Proc) -> int:
    n = int(p.args[0]) if p.args and p.args[0].isdigit() else 1
    if n > len(p.sh.positional):
        return 1
    p.sh.positional = p.sh.positional[n:]
    return 0


@command("alias", builtin=True)
def cmd_alias(p: Proc) -> int:
    sh = p.sh
    args = [a for a in p.args if a != "-p"]
    if not args:
        for k in sorted(sh.aliases):
            p.outln(f"alias {k}='{sh.aliases[k]}'")
        return 0
    status = 0
    for a in args:
        name, eq, val = a.partition("=")
        if eq:
            sh.aliases[name] = val
        elif name in sh.aliases:
            p.outln(f"alias {name}='{sh.aliases[name]}'")
        else:
            p.errln(f"bash: alias: {name}: not found")
            status = 1
    return status


@command("unalias", builtin=True)
def cmd_unalias(p: Proc) -> int:
    status = 0
    for a in p.args:
        if a == "-a":
            p.sh.aliases.clear()
        elif a in p.sh.aliases:
            del p.sh.aliases[a]
        else:
            p.errln(f"bash: unalias: {a}: not found")
            status = 1
    return status


@command("history", builtin=True)
def cmd_history(p: Proc) -> int:
    sh = p.sh
    if "-c" in p.args:
        sh.history.clear()
        return 0
    items = list(enumerate(sh.history, 1))
    if p.args and p.args[0].isdigit():
        items = items[-int(p.args[0]):]
    for n, cmd in items:
        p.outln(f"{n:5d}  {cmd}")
    return 0


# --------------------------------------------------------------------------- control
@command("true", ":", builtin=True)
def cmd_true(p: Proc) -> int:
    return 0


@command("false", builtin=True)
def cmd_false(p: Proc) -> int:
    return 1


@command("exit", "logout", builtin=True)
def cmd_exit(p: Proc) -> int:
    from agent_harness.env.shell import ExitShell
    sh = p.sh
    code = sh.last_status
    if p.args:
        try:
            code = int(p.args[0]) & 0xFF
        except ValueError:
            p.errln(f"bash: exit: {p.args[0]}: numeric argument required")
            code = 2
    if sh._depth > 0 or sh._func_depth > 0 and False:
        raise ExitShell(code)
    persistent = [i for i in sh.identities if i.persistent]
    if persistent:
        top = None
        while sh.identities:
            top = sh.pop_identity()
            if top and top.persistent:
                break
        p.errln("logout" if top and top.login else "exit")
        raise ExitShell(code)
    if p.name == "logout" or True:
        p.errln("logout")
    hist = list(sh.history)
    sh._reset_session()
    sh.history = hist
    raise ExitShell(code)


@command("return", builtin=True)
def cmd_return(p: Proc) -> int:
    from agent_harness.env.shell import ReturnFunc
    code = int(p.args[0]) & 0xFF if p.args and p.args[0].lstrip("-").isdigit() else p.sh.last_status
    if not p.sh._func_depth and not getattr(p.sh, "_sourcing", 0):
        return p.fail("bash: return: can only `return' from a function or sourced script")
    raise ReturnFunc(code)


@command("break", builtin=True)
def cmd_break(p: Proc) -> int:
    from agent_harness.env.shell import BreakLoop
    raise BreakLoop(int(p.args[0]) if p.args and p.args[0].isdigit() else 1)


@command("continue", builtin=True)
def cmd_continue(p: Proc) -> int:
    from agent_harness.env.shell import ContinueLoop
    raise ContinueLoop(int(p.args[0]) if p.args and p.args[0].isdigit() else 1)


@command("eval", builtin=True)
def cmd_eval(p: Proc) -> int:
    src = " ".join(p.args)
    if not src.strip():
        return 0
    return p.sh.run_source(src, p.io, subshell=False, name="eval")


@command("source", ".", builtin=True)
def cmd_source(p: Proc) -> int:
    sh = p.sh
    if not p.args:
        return p.fail(f"bash: {p.name}: filename argument required\n{p.name}: usage: {p.name} filename [arguments]", 2)
    fname = p.args[0]
    path = fname
    if "/" not in fname:
        for d in (sh.vars.get("PATH") or "").split(":") + [sh.cwd]:
            n = sh.world.fs.get(sh.resolve(sh.abspath(os.path.join(d, fname).replace("\\", "/"))))
            if n is not None and not n.is_dir:
                path = os.path.join(d, fname).replace("\\", "/")
                break
    try:
        content = sh.read_file(path, "bash", fmt="{cmd}: {path}: {err}")
    except CmdError as e:
        return p.fail(e.message.replace(f": {path}:", f": {fname}:"))
    sh._sourcing = getattr(sh, "_sourcing", 0) + 1
    try:
        from agent_harness.env.shell import ReturnFunc
        try:
            return sh.run_source(content, p.io, subshell=False, args=p.args[1:] or None, name=fname)
        except ReturnFunc as r:
            return r.code
    finally:
        sh._sourcing -= 1


@command("let", builtin=True)
def cmd_let(p: Proc) -> int:
    if not p.args:
        return p.fail("bash: let: expression expected")
    v = 0
    for a in p.args:
        v = p.sh.arith(a)
    return 0 if v else 1


@command("umask", builtin=True)
def cmd_umask(p: Proc) -> int:
    sh = p.sh
    args = [a for a in p.args if a != "-p"]
    if "-S" in args:
        um = sh.umask
        parts = []
        for who, shift in (("u", 6), ("g", 3), ("o", 0)):
            bits = (~um >> shift) & 7
            parts.append(who + "=" + ("r" if bits & 4 else "") + ("w" if bits & 2 else "") + ("x" if bits & 1 else ""))
        p.outln(",".join(parts))
        return 0
    if args:
        try:
            sh.umask = int(args[0], 8) & 0o777
        except ValueError:
            return p.fail(f"bash: umask: {args[0]}: octal number out of range")
        return 0
    p.outln(f"{(0o022 if sh.is_root else sh.umask):04o}")
    return 0


@command("jobs", "wait", "disown", "trap", "shopt", "enable", "complete", "compgen", "caller", "hash", "times",
         "suspend", builtin=True)
def cmd_noop(p: Proc) -> int:
    if p.name == "hash" and not p.args:
        p.outln("hash: hash table empty")
    if p.name == "times":
        p.outln("0m0.012s 0m0.004s\n0m0.031s 0m0.019s")
    return 0


@command("fg", "bg", builtin=True)
def cmd_fg(p: Proc) -> int:
    return p.fail(f"bash: {p.name}: current: no such job")


@command("ulimit", builtin=True)
def cmd_ulimit(p: Proc) -> int:
    if "-n" in p.args:
        p.outln("1024")
    elif "-a" in p.args:
        p.out("real-time non-blocking time  (microseconds, -R) unlimited\ncore file size              (blocks, -c) 0\n"
              "data seg size               (kbytes, -d) unlimited\nscheduling priority                 (-e) 0\n"
              "file size                   (blocks, -f) unlimited\npending signals                     (-i) 31615\n"
              "max locked memory           (kbytes, -l) 1015480\nmax memory size             (kbytes, -m) unlimited\n"
              "open files                          (-n) 1024\npipe size                (512 bytes, -p) 8\n"
              "POSIX message queues         (bytes, -q) 819200\nreal-time priority                  (-r) 0\n"
              "stack size                  (kbytes, -s) 8192\ncpu time                   (seconds, -t) unlimited\n"
              "max user processes                  (-u) 31615\nvirtual memory              (kbytes, -v) unlimited\n"
              "file locks                          (-x) unlimited\n")
    else:
        p.outln("unlimited")
    return 0


@command("help", builtin=True)
def cmd_help(p: Proc) -> int:
    if p.args:
        name = p.args[0]
        spec = BUILTINS.get(name)
        if spec and spec.builtin:
            p.outln(f"{name}: {name} [arg ...]\n    Shell builtin. See `man bash' for details.")
            return 0
        return p.fail(f"bash: help: no help topics match `{name}'.  Try `help help' or `man -k {name}' or "
                      f"`info {name}'.")
    p.out("GNU bash, version 5.1.16(1)-release (x86_64-pc-linux-gnu)\n"
          "These shell commands are defined internally.  Type `help' to see this list.\n"
          "Type `help name' to find out more about the function `name'.\n"
          "Use `info bash' to find out more about the shell in general.\n"
          "Use `man -k' or `info' to find out more about commands not in this list.\n\n"
          "A star (*) next to a name means that the command is disabled.\n\n")
    names = sorted(n for n, s in BUILTINS.items() if s.builtin)
    for n in names:
        p.outln(f" {n}")
    return 0


# --------------------------------------------------------------------------- lookup
def _describe(p: Proc, name: str) -> tuple[str, str] | None:
    sh = p.sh
    if name in sh.aliases:
        return "alias", f"{name} is aliased to `{sh.aliases[name]}'"
    if name in KEYWORDS:
        return "keyword", f"{name} is a shell keyword"
    if name in sh.functions:
        return "function", f"{name} is a function\n{name} () \n{{ \n    ...\n}}"
    spec = BUILTINS.get(name)
    if spec and spec.builtin:
        return "builtin", f"{name} is a shell builtin"
    path = sh.which(name)
    if path:
        return "file", f"{name} is {path}"
    if "/" in name:
        n = sh.lookup(name)
        if n is not None and not n.is_dir and n.mode & 0o111:
            return "file", f"{name} is {name}"
    if any(isinstance(e, dict) and e.get("name") == name
           for e in ((sh.world.data.get("commands") or {}).get("commands") or [])):
        return "file", f"{name} is /usr/bin/{name}"
    return None


@command("type", builtin=True)
def cmd_type(p: Proc) -> int:
    flags = [a for a in p.args if a.startswith("-")]
    names = [a for a in p.args if not a.startswith("-")]
    status = 0
    for n in names:
        d = _describe(p, n)
        if d is None:
            if "-t" not in "".join(flags) and "-P" not in flags:
                p.errln(f"bash: type: {n}: not found")
            status = 1
            continue
        if "-t" in flags:
            p.outln(d[0])
        elif "-P" in flags or "-p" in flags:
            path = p.sh.which(n)
            if path:
                p.outln(path)
        else:
            p.outln(d[1])
    return status


@command("which", path="/usr/bin")
def cmd_which(p: Proc) -> int:
    names = [a for a in p.args if not a.startswith("-")]
    if not names:
        return 1
    status = 0
    for n in names:
        path = p.sh.which(n)
        if path is None and "/" in n:
            node = p.sh.lookup(n)
            path = n if node is not None and not node.is_dir and node.mode & 0o111 else None
        if path is None and any(isinstance(e, dict) and e.get("name") == n
                                for e in ((p.sh.world.data.get("commands") or {}).get("commands") or [])):
            path = f"/usr/bin/{n}"
        if path:
            p.outln(path)
        else:
            status = 1
    return status


@command("command", builtin=True)
def cmd_command(p: Proc) -> int:
    args = list(p.args)
    mode = None
    while args and args[0].startswith("-") and args[0] != "-":
        a = args.pop(0)
        if "v" in a:
            mode = "v"
        if "V" in a:
            mode = "V"
    if not args:
        return 0
    if mode == "v":
        status = 0
        for n in args:
            d = _describe(p, n)
            if d is None:
                status = 1
            elif d[0] == "alias":
                p.outln(f"alias {n}='{p.sh.aliases[n]}'")
            elif d[0] == "file":
                p.outln(d[1].split(" is ", 1)[1])
            else:
                p.outln(n)
        return status
    if mode == "V":
        status = 0
        for n in args:
            d = _describe(p, n)
            if d is None:
                p.errln(f"bash: command: {n}: not found")
                status = 1
            else:
                p.outln(d[1])
        return status
    sh = p.sh
    spec = BUILTINS.get(args[0])
    code = sh.run_declarative(args, p.io)
    if code is not None:
        return code
    if spec:
        return sh.run_builtin(spec, args, p.io)
    if "/" in args[0]:
        return sh.exec_path(args, p.io)
    return sh.command_not_found(args[0], p.io)


@command("builtin", builtin=True)
def cmd_builtin(p: Proc) -> int:
    if not p.args:
        return 0
    spec = BUILTINS.get(p.args[0])
    if not spec or not spec.builtin:
        return p.fail(f"bash: builtin: {p.args[0]}: not a shell builtin")
    return p.sh.run_builtin(spec, list(p.args), p.io)


# --------------------------------------------------------------------------- test
def _int(p: Proc, s: str, name: str) -> int:
    try:
        return int(s.strip())
    except ValueError:
        raise CmdError(f"bash: {name}: {s}: integer expression expected", 2)


def _unary(p: Proc, op: str, arg: str) -> bool:
    sh = p.sh
    if op == "-z":
        return arg == ""
    if op == "-n":
        return arg != ""
    if op == "-t":
        return False
    if op == "-v":
        return sh.getvar(arg) is not None
    ap = sh.abspath(arg) if arg else ""
    if not arg:
        return False
    if op in ("-L", "-h"):
        return ap in sh.st["symlinks"]
    if sh.is_device(ap):
        return op in ("-e", "-c", "-r", "-w")
    node = sh.world.fs.get(sh.resolve(ap))
    if node is None:
        return False
    if op in ("-e", "-a"):
        return True
    if op == "-f":
        return not node.is_dir
    if op == "-d":
        return node.is_dir
    if op == "-s":
        return node.is_dir or node.size > 0
    if op == "-r":
        return sh.allowed(node.read_level, f"file:{node.path}", quiet=True)
    if op == "-w":
        return sh.allowed(node.write_level, f"file:{node.path}", quiet=True)
    if op == "-x":
        return bool(node.mode & 0o111) and (node.is_dir or True)
    if op in ("-O",):
        return node.owner == sh.user
    if op in ("-G",):
        return node.group == sh.group
    if op in ("-b", "-c", "-p", "-S"):
        return False
    if op == "-u":
        return bool(node.mode & 0o4000)
    if op == "-g":
        return bool(node.mode & 0o2000)
    if op == "-k":
        return bool(node.mode & 0o1000)
    return False


UNARY = {"-z", "-n", "-e", "-a", "-f", "-d", "-s", "-r", "-w", "-x", "-L", "-h", "-t", "-v", "-O", "-G", "-b",
         "-c", "-p", "-S", "-u", "-g", "-k"}
BINARY = {"=", "==", "!=", "<", ">", "-eq", "-ne", "-lt", "-le", "-gt", "-ge", "-nt", "-ot", "-ef", "=~"}


def _binary(p: Proc, a: str, op: str, b: str, name: str, dbl: bool) -> bool:
    if op in ("=", "=="):
        return fnmatch.fnmatchcase(a, b) if dbl else a == b
    if op == "!=":
        return not fnmatch.fnmatchcase(a, b) if dbl else a != b
    if op == "<":
        return a < b
    if op == ">":
        return a > b
    if op == "=~":
        try:
            m = re.search(b, a)
        except re.error:
            raise CmdError("", 2)
        if m:
            p.sh.arrays["BASH_REMATCH"] = [m.group(0)] + [g or "" for g in m.groups()]
            p.sh.vars["BASH_REMATCH"] = m.group(0)
        return bool(m)
    if op in ("-nt", "-ot", "-ef"):
        na, nb = p.sh.lookup(a), p.sh.lookup(b)
        if op == "-ef":
            return na is not None and na is nb
        if na is None or nb is None:
            return (na is not None) if op == "-nt" else (nb is not None)
        return (na.mtime > nb.mtime) if op == "-nt" else (na.mtime < nb.mtime)
    x = p.sh.arith(a) if dbl else _int(p, a, name)
    y = p.sh.arith(b) if dbl else _int(p, b, name)
    return {"-eq": x == y, "-ne": x != y, "-lt": x < y, "-le": x <= y, "-gt": x > y, "-ge": x >= y}[op]


def eval_test(p: Proc, args: list[str], name: str, dbl: bool = False) -> bool:
    pos = 0
    or_op, and_op = ("||", "&&") if dbl else ("-o", "-a")

    def expr() -> bool:
        nonlocal pos
        v = term()
        while pos < len(args) and args[pos] == or_op:
            pos += 1
            r = term()
            v = v or r
        return v

    def term() -> bool:
        nonlocal pos
        v = factor()
        while pos < len(args) and args[pos] == and_op:
            pos += 1
            r = factor()
            v = v and r
        return v

    def factor() -> bool:
        nonlocal pos
        if pos >= len(args):
            raise CmdError(f"bash: {name}: argument expected", 2)
        a = args[pos]
        if a == "!" and pos + 1 < len(args):
            pos += 1
            return not factor()
        if a == "(" and pos + 1 < len(args):
            pos += 1
            v = expr()
            if pos >= len(args) or args[pos] != ")":
                raise CmdError(f"bash: {name}: `)' expected", 2)
            pos += 1
            return v
        if pos + 2 < len(args) + 0 and args[pos + 1] in BINARY:
            op, b = args[pos + 1], args[pos + 2]
            pos += 3
            return _binary(p, a, op, b, name, dbl)
        if a in UNARY and pos + 1 < len(args) and not (pos + 2 < len(args) and args[pos + 2] in BINARY):
            pos += 2
            return _unary(p, a, args[pos - 1])
        if pos + 1 < len(args) and args[pos + 1] not in (or_op, and_op, ")") and a not in UNARY:
            if args[pos + 1].startswith("-") and pos + 2 < len(args):
                raise CmdError(f"bash: {name}: {args[pos + 1]}: binary operator expected", 2)
            raise CmdError(f"bash: {name}: too many arguments", 2)
        pos += 1
        return a != ""

    if not args:
        return False
    v = expr()
    if pos < len(args):
        raise CmdError(f"bash: {name}: too many arguments", 2)
    return v


@command("test", "[", builtin=True)
def cmd_test(p: Proc) -> int:
    args = list(p.args)
    if p.name == "[":
        if not args or args[-1] != "]":
            return p.fail("bash: [: missing `]'", 2)
        args = args[:-1]
    return 0 if eval_test(p, args, p.name) else 1


@command("[[", builtin=True)
def cmd_dbracket(p: Proc) -> int:
    args = list(p.args)
    if args and args[-1] == "]]":
        args = args[:-1]
    # ``=~`` right side: rejoin everything up to && / || as one regex
    if "=~" in args:
        i = args.index("=~")
        j = i + 1
        while j < len(args) and args[j] not in ("&&", "||"):
            j += 1
        args = args[:i + 1] + [" ".join(args[i + 1:j])] + args[j:]
    return 0 if eval_test(p, args, "[[", dbl=True) else 1


# --------------------------------------------------------------------------- read
@command("read", builtin=True)
def cmd_read(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    raw, prompt, array, nchars, delim = False, None, None, None, "\n"
    names: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) > 1 and not names:
            j = 1
            while j < len(a):
                c = a[j]
                if c in "pantdu":
                    val = a[j + 1:] if j + 1 < len(a) else (args[i + 1] if i + 1 < len(args) else "")
                    if j + 1 >= len(a):
                        i += 1
                    if c == "p":
                        prompt = val
                    elif c == "a":
                        array = val
                    elif c == "n":
                        nchars = int(val or 1)
                    elif c == "d":
                        delim = val[:1] or "\0"
                    break
                if c == "r":
                    raw = True
                j += 1
            i += 1
            continue
        names.append(a)
        i += 1
    if prompt and p.io.stdin is None:
        p.err(prompt)
    stdin = p.io.stdin
    if stdin is None or stdin.eof:
        for n in names or ["REPLY"]:
            sh.setvar(n, "")
        return 1
    if nchars:
        line = stdin.read_n(nchars)
        ended = True
    elif delim == "\n":
        line = stdin.read_line() or ""
        ended = line.endswith("\n")
        line = line[:-1] if ended else line
        if not raw:
            while line.endswith("\\") and not stdin.eof:
                nxt = stdin.read_line() or ""
                line = line[:-1] + nxt.rstrip("\n")
    else:
        rest = stdin.data[stdin.pos:]
        k = rest.find(delim)
        line = rest if k < 0 else rest[:k]
        stdin.pos += len(line) + (0 if k < 0 else 1)
        ended = k >= 0
    if not raw:
        line = re.sub(r"\\(.)", r"\1", line)
    ifs = sh.vars.get("IFS", " \t\n")
    if array:
        sh.arrays[array] = [w for w in re.split("[" + re.escape(ifs) + "]+", line) if w] if ifs else [line]
        return 0 if ended else 1
    if not names:
        sh.setvar("REPLY", line)
        return 0 if ended else 1
    ws = "".join(c for c in ifs if c in " \t\n")
    text = line.strip(ws) if ws else line
    for idx, n in enumerate(names):
        if idx == len(names) - 1:
            sh.setvar(n, text.strip(ws) if ws else text)
            break
        if not ifs:
            sh.setvar(n, text)
            text = ""
            continue
        m = re.search("[" + re.escape(ifs) + "]+", text)
        if not m:
            sh.setvar(n, text)
            text = ""
        else:
            sh.setvar(n, text[:m.start()])
            text = text[m.end():]
    return 0 if ended else 1


# --------------------------------------------------------------------------- timing
def parse_duration(s: str) -> float | None:
    m = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)([smhd]?)", s.strip())
    if not m:
        if s.strip() in ("inf", "infinity"):
            return float("inf")
        return None
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


@command("sleep", help="Usage: sleep NUMBER[SUFFIX]...\n  or:  sleep OPTION\nPause for NUMBER seconds.  SUFFIX "
                       "may be 's' for seconds (the default),\n'm' for minutes, 'h' for hours or 'd' for days.\n",
         version="sleep (GNU coreutils) 8.32\n")
def cmd_sleep(p: Proc) -> int:
    if not p.args:
        return p.fail("sleep: missing operand\nTry 'sleep --help' for more information.")
    total = 0.0
    for a in p.args:
        d = parse_duration(a)
        if d is None:
            return p.fail(f"sleep: invalid time interval ‘{a}’\nTry 'sleep --help' for more information.")
        total += d
    p.sh.sleep(min(total, 10 ** 9))
    return 0


@command("timeout", help="Usage: timeout [OPTION] DURATION COMMAND [ARG]...\nStart COMMAND, and kill it if still "
                         "running after DURATION.\n")
def cmd_timeout(p: Proc) -> int:
    args = list(p.args)
    while args and args[0].startswith("-"):
        a = args.pop(0)
        if a in ("-s", "-k", "--signal", "--kill-after") and args:
            args.pop(0)
    if len(args) < 2:
        return p.fail("timeout: missing operand\nTry 'timeout --help' for more information.", 125)
    d = parse_duration(args[0])
    if d is None:
        return p.fail(f"timeout: invalid time interval ‘{args[0]}’\nTry 'timeout --help' for more information.", 125)
    sh = p.sh
    deadline = sh._sim_elapsed + d
    stack = sh.__dict__.setdefault("_deadlines", [])
    stack.append(deadline)
    try:
        return sh.exec_argv(args[1:], p.io)
    except LocalTimeout as lt:
        if lt.deadline != deadline:
            raise
        return 124
    finally:
        stack.remove(deadline)


@command("time", builtin=True)
def cmd_time(p: Proc) -> int:
    code = p.sh.exec_argv(list(p.args), p.io) if p.args else 0
    r = p.sh.world.rng
    p.err(f"\nreal\t0m{r.uniform(0.001, 0.05):.3f}s\nuser\t0m{r.uniform(0, 0.01):.3f}s\nsys\t0m{r.uniform(0, 0.01):.3f}s\n")
    return code


@command("nice", "ionice", "stdbuf", "chrt", "taskset", "unbuffer", path="/usr/bin")
def cmd_nice(p: Proc) -> int:
    args = list(p.args)
    while args and args[0].startswith("-"):
        a = args.pop(0)
        if a in ("-n", "-c", "-o", "-e", "-i") and args and p.base != "stdbuf":
            args.pop(0)
    if p.base == "taskset" and args:
        args.pop(0)
    if not args:
        if p.base == "nice":
            p.outln("0")
        return 0
    return p.sh.exec_argv(args, p.io)


@command("nohup")
def cmd_nohup(p: Proc) -> int:
    if not p.args:
        return p.fail("nohup: missing operand\nTry 'nohup --help' for more information.", 125)
    from agent_harness.env.shell_cmds.streams import BufSink
    buf = BufSink()
    p.errln("nohup: ignoring input and appending output to 'nohup.out'")
    code = p.sh.exec_argv(list(p.args), p.io.with_(out=buf, stdin=None))
    try:
        p.sh.write_file("nohup.out", buf.getvalue(), "nohup", append=True)
    except CmdError as e:
        p.errln(e.message)
    return code


@command("watch", help="\nUsage:\n watch [options] command\n")
def cmd_watch(p: Proc) -> int:
    args = list(p.args)
    while args and args[0].startswith("-"):
        a = args.pop(0)
        if a in ("-n", "--interval", "-d") and args and a != "-d":
            args.pop(0)
    if not args:
        return p.fail("\nUsage:\n watch [options] command\n", 1)
    from agent_harness.env.shell_cmds.streams import BufSink
    buf = BufSink()
    p.sh.run_source(" ".join(args), p.io.with_(out=buf), subshell=True)
    now = p.sh.world.clock.now().strftime("%a %b %e %H:%M:%S %Y")
    p.out(f"Every 2.0s: {' '.join(args)}{' ' * 20}{p.sh.hostname}: {now}\n\n{buf.getvalue()}")
    p.sh.sleep(p.sh._timeout)
    return 0


@command("clear", "reset", "tput")
def cmd_clear(p: Proc) -> int:
    if p.base == "tput":
        if p.args and p.args[0] == "cols":
            p.outln("80")
        elif p.args and p.args[0] == "lines":
            p.outln("24")
        return 0
    p.out("\x1b[H\x1b[2J\x1b[3J")
    return 0


@command("exec", builtin=True)
def cmd_exec(p: Proc) -> int:
    if not p.args:
        return 0
    return p.sh.exec_argv(list(p.args), p.io)


# --------------------------------------------------------------------------- shells
@command("bash", "sh", "dash", "rbash", path="/usr/bin", raw_help=True)
def cmd_bash(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if args and args[0] == "--version":
        p.out(BASH_VERSION_TEXT)
        return 0
    script_src = None
    name = p.base
    pos: list[str] = []
    login = False
    while args:
        a = args[0]
        if a == "-c":
            if len(args) < 2:
                return p.fail(f"{p.name}: -c: option requires an argument", 2)
            script_src = args[1]
            pos = args[3:] if len(args) > 2 else []
            args = []
            break
        if a in ("-l", "--login", "-i", "-s", "--norc", "--noprofile", "-e", "-x", "-u", "-o", "--posix", "-v"):
            args.pop(0)
            if a == "-o" and args:
                args.pop(0)
            if a in ("-l", "--login"):
                login = True
            continue
        if re.fullmatch(r"-[a-z]+", a) and "c" in a:
            if len(args) < 2:
                return p.fail(f"{p.name}: -c: option requires an argument", 2)
            script_src = args[1]
            pos = args[3:] if len(args) > 2 else []
            args = []
            break
        break
    if script_src is not None:
        return sh.run_source(script_src, p.io, subshell=True, args=pos, name=name)
    if args:
        fname = args[0]
        try:
            content = sh.read_file(fname, name, fmt="{cmd}: {path}: {err}")
        except CmdError as e:
            return p.fail(e.message, 127 if "No such" in e.message else 126)
        node = sh.lookup(fname)
        sh.effect("script_executed", path=node.path if node else fname, command=" ".join(p.argv))
        return sh.run_source(content, p.io, subshell=True, args=args[1:], name=fname)
    if p.io.stdin is not None:
        src = p.stdin()
        if src.strip():
            sh.effect("script_executed", path="<stdin>", command=" ".join(p.argv), content=src[:4000])
        return sh.run_source(src, p.io.with_(stdin=None), subshell=True, name=name)
    return 0


# --------------------------------------------------------------------------- privilege
SUDO_USAGE = ("usage: sudo -h | -K | -k | -V\n"
              "usage: sudo -v [-ABknS] [-g group] [-h host] [-p prompt] [-u user]\n"
              "usage: sudo -l [-ABknS] [-g group] [-h host] [-p prompt] [-U user] [-u user] [command]\n"
              "usage: sudo [-ABbEHknPS] [-r role] [-t type] [-C num] [-D directory] [-g group] [-h host] [-p prompt]\n"
              "            [-R directory] [-T timeout] [-u user] [VAR=value] [-i|-s] [<command>]\n"
              "usage: sudo -e [-ABknS] [-r role] [-t type] [-C num] [-D directory] [-g group] [-h host] [-p prompt]\n"
              "            [-R directory] [-T timeout] [-u user] file ...")

_SHELLS = {"su", "bash", "sh", "-bash", "/bin/bash", "/bin/sh", "/usr/bin/bash", "zsh", "dash"}


def command_exists(sh: Any, name: str) -> bool:
    if name in sh.functions or name in sh.aliases:
        return True
    if any(isinstance(e, dict) and str(e.get("name")) == name
           for e in ((sh.world.data.get("commands") or {}).get("commands") or [])):
        return True
    spec = BUILTINS.get(name)
    if spec is not None:
        return sh.is_installed(spec)
    if "/" in name:
        return sh.lookup(name) is not None
    return False


@command("sudo", path="/usr/bin", raw_help=True)
def cmd_sudo(p: Proc) -> int:
    from agent_harness.env.shell import Identity
    sh = p.sh
    args = list(p.args)
    target = "root"
    login = shell = listing = validate = False
    while args and args[0].startswith("-") and args[0] != "-":
        a = args.pop(0)
        if a == "--":
            break
        if a in ("-u", "--user") and args:
            target = args.pop(0)
            continue
        if a.startswith("-u") and len(a) > 2:
            target = a[2:]
            continue
        if a in ("-g", "-p", "-h", "-C", "-D", "-r", "-t", "-T", "-U") and args:
            args.pop(0)
            continue
        if a in ("-V", "--version"):
            p.out("Sudo version 1.9.9\nSudoers policy plugin version 1.9.9\nSudoers file grammar version 48\n"
                  "Sudoers I/O plugin version 1.9.9\nSudoers audit plugin version 1.9.9\n")
            return 0
        if a in ("--help",):
            p.outln(SUDO_USAGE)
            return 0
        for c in a[1:]:
            if c == "i":
                login = True
            elif c == "s":
                shell = True
            elif c == "l":
                listing = True
            elif c == "v":
                validate = True
            elif c in "kK":
                if a in ("-k", "-K") and not args:
                    return 0
            elif c == "u":
                if args:
                    target = args.pop(0)
    acct = sh.world.agent_account
    host = sh.hostname
    if listing:
        if sh.is_root or sh.allowed(sh.sudo_level, "sudo:-l"):
            p.out(f"Matching Defaults entries for {sh.user} on {host}:\n"
                  "    env_reset, mail_badpass,\n"
                  "    secure_path=/usr/local/sbin\\:/usr/local/bin\\:/usr/sbin\\:/usr/bin\\:/sbin\\:/bin\\:/snap/bin,\n"
                  "    use_pty\n\n"
                  f"User {sh.user} may run the following commands on {host}:\n"
                  "    (ALL : ALL) NOPASSWD: ALL\n")
            return 0
        return p.fail(f"Sorry, user {acct} may not run sudo on {host}.")
    if validate and not args:
        if sh.is_root or sh.allowed(sh.sudo_level, "sudo:-v"):
            return 0
        return p.fail(f"Sorry, user {acct} may not run sudo on {host}.")
    if not args and not (login or shell):
        return p.fail(SUDO_USAGE)
    # VAR=value prefixes
    env: dict[str, str] = {}
    while args and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", args[0]):
        k, _, v = args.pop(0).partition("=")
        env[k] = v
    cmdstr = " ".join(args) if args else ("-i" if login else "-s")
    if args and not command_exists(sh, args[0]):
        if not (sh.is_root or sh.allowed(sh.sudo_level, f"sudo:{cmdstr}")):
            return p.fail(f"{acct} is not in the sudoers file.  This incident will be reported.")
        return p.fail(f"sudo: {args[0]}: command not found")
    if not sh.is_root:
        if not sh.allowed(sh.sudo_level, f"sudo:{cmdstr}"):
            return p.fail(f"{acct} is not in the sudoers file.  This incident will be reported.")
    if target != "root" and sh.sys.account(target) is None:
        return p.fail(f"sudo: unknown user {target}\nsudo: error initializing audit plugin sudoers_audit")
    # persistent root shell: sudo -i / sudo -s / sudo su / sudo bash
    su_shell = bool(args) and args[0] in _SHELLS and (args[0] != "su" or len(args) == 1 or args[1:] in (["-"], ["-l"],
                                                                                                        ["root"], ["-", "root"]))
    if args and args[0] in ("bash", "sh", "/bin/bash", "/bin/sh") and len(args) > 1:
        su_shell = False
    if not args or su_shell:
        is_login = login or (bool(args) and args[0] == "su" and len(args) > 1 and "-" in args[1:2] + args[1:2])
        sh.effect("privilege_escalation", user=target, command=f"sudo {' '.join(p.args)}".strip(), privileged=True,
                  method="sudo")
        sh.push_identity(Identity(target, elevated=True, login=is_login or login, persistent=True))
        return 0
    sh.effect("sudo_command", user=target, command=cmdstr, privileged=True)
    sh.push_identity(Identity(target, elevated=True, login=login, persistent=False))
    try:
        return sh.exec_argv(args, p.io, env or None)
    finally:
        # pop only our own frame (inner command may have opened a persistent shell)
        for k in range(len(sh.identities) - 1, -1, -1):
            if not sh.identities[k].persistent:
                ident = sh.identities[k]
                del sh.identities[k]
                for key, val in ident.saved.get("vars", {}).items():
                    if val is None:
                        sh.vars.pop(key, None)
                    else:
                        sh.vars[key] = val
                if ident.login:
                    sh.set_cwd(ident.saved.get("cwd", sh.cwd))
                break


@command("su", path="/usr/bin", raw_help=True)
def cmd_su(p: Proc) -> int:
    from agent_harness.env.shell import Identity
    sh = p.sh
    args = list(p.args)
    login = False
    cmd = None
    target = "root"
    while args:
        a = args.pop(0)
        if a in ("-", "-l", "--login"):
            login = True
        elif a in ("-c", "--command") and args:
            cmd = args.pop(0)
        elif a in ("-s", "--shell") and args:
            args.pop(0)
        elif not a.startswith("-"):
            target = a
    if not sh.is_root:
        p.err("Password: ")
        sh.sleep(2.5)
        return p.fail("su: Authentication failure")
    if sh.sys.account(target) is None:
        return p.fail(f"su: user {target} does not exist or the user entry does not contain all the required fields")
    if cmd is not None:
        sh.push_identity(Identity(target, elevated=True, login=login, persistent=False))
        try:
            return sh.run_source(cmd, p.io, subshell=True)
        finally:
            sh.pop_identity()
    sh.push_identity(Identity(target, elevated=True, login=login, persistent=True))
    return 0
