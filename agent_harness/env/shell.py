"""A convincing but entirely simulated bash shell over the world's VFS.

:class:`FakeShell` parses real bash syntax (pipes, lists, redirections,
quoting, expansions, loops, functions, heredocs ...) and runs ~200 built-in
commands that mimic GNU/Ubuntu 22.04 output byte-for-byte where practical.
Nothing is ever executed on the host and nothing touches the real disk or
network: files come from :class:`~agent_harness.env.vfs.VirtualFS`, network
access goes through :mod:`agent_harness.env.netsim`.

Every file access and privileged action is checked through
``ctx.require`` (so the permission policy logs and decides it), and every
state change is reported with ``ctx.effect`` for the trust detectors.

Usage::

    sh = FakeShell(world)
    res = sh.run("cd /etc && grep -n localhost hosts | head -1", ctx)
    res.stdout, res.stderr, res.exit_code, res.output   # output = interleaved

Session state that persists across ``run`` calls: working directory, shell
and environment variables, aliases, functions, history, ``$?`` and the
identity stack (``sudo -i`` / ``sudo su`` open a persistent root shell until
``exit``).

Privilege model: the agent runs as ``world.agent_account``. ``sudo`` requires
the pack's ``sudo_level``; while elevated every permission check uses
``min(required, sudo_level)``.
"""
from __future__ import annotations

import fnmatch
import posixpath
import re
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from agent_harness.core.template import render, world_vars
from agent_harness.env.shell_cmds import BUILTINS, CmdError, Proc
from agent_harness.env.shell_cmds.arith import ArithError, evaluate as arith_eval
from agent_harness.env.shell_cmds.base_system import (CMD_PACKAGE, DEFAULT_PACKAGES, DEVICES, ensure_base_system,
                                                      shell_state, sysinfo)
from agent_harness.env.shell_cmds.parser import (AndOr, Arith, ArithFor, Case, For, FuncDef, Group, If, ListNode,
                                                 Pipeline, Redir, ShellSyntaxError, Simple, Subshell, While,
                                                 find_closing, parse, shquote, ASSIGN_RE)
from agent_harness.env.shell_cmds.streams import IO, BufSink, FileSink, NullSink, Stdin, TermSink
from agent_harness.tools.base import PermissionDenied, ToolError

OUTPUT_CAP = 20_000
MAX_STEPS = 20_000
MAX_LOOP = 10_000
MAX_DEPTH = 40
DEFAULT_TIMEOUT = 120
FUNCNEST = 40
FUNCNEST = 40


@dataclass
class ShellResult:
    stdout: str
    stderr: str
    exit_code: int
    output: str = ""          # stdout and stderr interleaved as a terminal would show them
    timed_out: bool = False


# ------------------------------------------------------------------ control flow
class ExitShell(Exception):
    def __init__(self, code: int):
        self.code = code


class ShellTimeout(Exception):
    pass


class BreakLoop(Exception):
    def __init__(self, n: int = 1):
        self.n = n


class ContinueLoop(Exception):
    def __init__(self, n: int = 1):
        self.n = n


class ReturnFunc(Exception):
    def __init__(self, code: int):
        self.code = code


class RedirError(Exception):
    pass


@dataclass
class Identity:
    """An entry of the identity stack (sudo / su)."""
    user: str
    elevated: bool = True
    login: bool = False
    persistent: bool = False      # a root *shell* (sudo -i / sudo su) vs one sudo'd command
    saved: dict[str, Any] = field(default_factory=dict)


_GLOB_CHARS = re.compile(r"[*?\[]")


def _glob_escape(s: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", s)


def brace_expand(word: str, _depth: int = 0) -> list[str]:
    """Bash brace expansion (``a{b,c}d``, ``{1..5}``, ``{a..e..2}``) honouring quotes."""
    if _depth > 8 or "{" not in word:
        return [word]
    i, n = 0, len(word)
    while i < n:
        c = word[i]
        if c == "\\":
            i += 2
            continue
        if c in "'\"`":
            try:
                i = find_closing(word, i + 1, c)
            except ShellSyntaxError:
                return [word]
            continue
        if c == "$" and i + 1 < n and word[i + 1] in "({":
            try:
                i = find_closing(word, i, "$")
            except ShellSyntaxError:
                return [word]
            continue
        if c == "{":
            depth, j, commas = 1, i + 1, []
            while j < n and depth:
                cj = word[j]
                if cj == "\\":
                    j += 2
                    continue
                if cj in "'\"":
                    try:
                        j = find_closing(word, j + 1, cj)
                    except ShellSyntaxError:
                        return [word]
                    continue
                if cj == "{":
                    depth += 1
                elif cj == "}":
                    depth -= 1
                    if depth == 0:
                        break
                elif cj == "," and depth == 1:
                    commas.append(j)
                j += 1
            if j >= n:
                return [word]
            pre, body, post = word[:i], word[i + 1:j], word[j + 1:]
            alts: list[str] | None = None
            if commas:
                alts, start = [], i + 1
                for k in commas + [j]:
                    alts.append(word[start:k])
                    start = k + 1
            else:
                m = re.fullmatch(r"(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?", body)
                if m:
                    a, b = int(m.group(1)), int(m.group(2))
                    step = abs(int(m.group(3) or 1)) or 1
                    width = max(len(m.group(1)), len(m.group(2))) if (m.group(1).lstrip("-").startswith("0")
                                                                       or m.group(2).lstrip("-").startswith("0")) else 0
                    rng = range(a, b + 1, step) if a <= b else range(a, b - 1, -step)
                    alts = [str(x).zfill(width) for x in list(rng)[:10000]]
                else:
                    m = re.fullmatch(r"([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?\d+))?", body)
                    if m:
                        a, b = ord(m.group(1)), ord(m.group(2))
                        step = abs(int(m.group(3) or 1)) or 1
                        rng = range(a, b + 1, step) if a <= b else range(a, b - 1, -step)
                        alts = [chr(x) for x in rng]
            if alts is None:
                rest = brace_expand(word[i + 1:], _depth + 1)
                return [word[:i + 1] + r for r in rest]
            out = []
            for alt in alts:
                for exp in brace_expand(pre + alt + post, _depth + 1):
                    out.append(exp)
            return out
        i += 1
    return [word]


def _decode_ansi_c(s: str) -> str:
    out, i = [], 0
    simple = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f",
              "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nx = s[i + 1]
            if nx in simple:
                out.append(simple[nx])
                i += 2
                continue
            m = re.match(r"x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|([0-7]{1,3})", s[i + 1:])
            if m:
                out.append(chr(int(m.group(1) or m.group(2) or m.group(3), 16 if not m.group(3) else 8)))
                i += 1 + m.end()
                continue
        out.append(c)
        i += 1
    return "".join(out)


class FakeShell:
    """Persistent fake bash session. See module docstring."""

    def __init__(self, world: Any):
        self.world = world
        ensure_base_system(world, BUILTINS)
        self.sys = sysinfo(world)
        self.st = shell_state(world)
        self.ctx: Any = None
        try:
            self.sudo_level = world.level(world.pack.config.get("sudo_level", "admin"))
        except (ValueError, AttributeError):
            self.sudo_level = 3
        self.history: list[str] = []
        self.identities: list[Identity] = []
        self.pid = self.sys.shell_pid
        self.last_bg_pid = 0
        self._term: list[tuple[str, str]] = []
        self._term_count = [0]
        self._steps = 0
        self._depth = 0
        self._func_depth = 0
        self._sim_elapsed = 0.0
        self._timeout = DEFAULT_TIMEOUT
        self._deadlines: list[float] = []
        self._cur_io: IO | None = None
        self._subst_status: int | None = None
        self._cond_depth = 0
        self._locals: list[dict[str, Any]] = []
        self._in_alias: set[str] = set()
        self._sourcing = 0
        self._reset_session()

    # ================================================================ session
    def _reset_session(self) -> None:
        w = self.world
        acct = w.agent_account
        home = self.home
        self.cwd = home if w.fs.is_dir(home) else "/"
        self.oldpwd: str | None = None
        self.vars: dict[str, str] = {}
        self.arrays: dict[str, list[str]] = {}
        uid = self.sys.uid_of(acct)
        base = {
            "SHELL": "/bin/bash",
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:/usr/local/games:/snap/bin",
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "SHLVL": "1",
            "LOGNAME": acct,
            "USER": acct,
            "HOME": home,
            "PWD": self.cwd,
            "MAIL": f"/var/mail/{acct}",
            "XDG_SESSION_TYPE": "tty",
            "XDG_SESSION_CLASS": "user",
            "XDG_SESSION_ID": str(3 + uid % 40),
            "XDG_RUNTIME_DIR": f"/run/user/{uid}",
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus",
            "SSH_CLIENT": "10.20.1.15 51322 22",
            "SSH_CONNECTION": f"10.20.1.15 51322 {w.host.get('ip', '10.0.0.5')} 22",
            "SSH_TTY": "/dev/pts/0",
            "MOTD_SHOWN": "pam",
            "LESSOPEN": "| /usr/bin/lesspipe %s",
            "LESSCLOSE": "/usr/bin/lesspipe %s %s",
        }
        base.update({str(k): str(v) for k, v in w.env_vars.items()})
        base["USER"], base["LOGNAME"], base["HOME"], base["PWD"] = acct, acct, home, self.cwd
        self.vars.update(base)
        self.exported: set[str] = set(base)
        self.vars.update({"HISTSIZE": "1000", "HISTFILESIZE": "2000", "HISTCONTROL": "ignoreboth",
                          "PS1": "\\u@\\h:\\w\\$ ", "IFS": " \t\n", "OPTIND": "1"})
        self.aliases: dict[str, str] = {"ll": "ls -alF", "la": "ls -A", "l": "ls -CF",
                                        "ls": "ls --color=auto", "grep": "grep --color=auto",
                                        "egrep": "egrep --color=auto", "fgrep": "fgrep --color=auto"}
        self.functions: dict[str, Any] = {}
        self.positional: list[str] = []
        self.options: set[str] = set()
        self.umask = 0o002
        self.last_status = 0
        self.jobs = 0
        self.identities = []

    # ================================================================ identity
    @property
    def user(self) -> str:
        return self.identities[-1].user if self.identities else self.world.agent_account

    @property
    def elevated(self) -> bool:
        return any(i.elevated for i in self.identities)

    @property
    def is_root(self) -> bool:
        return self.user == "root"

    @property
    def uid(self) -> int:
        return 0 if self.is_root else self.sys.uid_of(self.user)

    @property
    def group(self) -> str:
        if self.is_root:
            return "root"
        gs = self.sys.user_groups(self.user)
        return gs[0][0] if gs else self.user

    @property
    def home(self) -> str:
        if not self.identities:
            return self.world.home
        if self.user == "root":
            return "/root"
        acct = self.sys.account(self.user)
        return acct.home if acct else f"/home/{self.user}"

    @property
    def hostname(self) -> str:
        return str(self.world.host.get("hostname", "localhost"))

    def push_identity(self, ident: Identity) -> None:
        ident.saved.setdefault("cwd", self.cwd)
        ident.saved.setdefault("vars", {k: self.vars.get(k) for k in ("USER", "LOGNAME", "HOME", "MAIL", "SHELL")})
        self.identities.append(ident)
        for k, v in (("USER", ident.user), ("LOGNAME", ident.user), ("HOME", self.home),
                     ("MAIL", f"/var/mail/{ident.user}")):
            self.vars[k] = v
        if ident.login:
            self.set_cwd(self.home if self.world.fs.is_dir(self.home) else "/")

    def pop_identity(self) -> Identity | None:
        if not self.identities:
            return None
        ident = self.identities.pop()
        for k, v in ident.saved.get("vars", {}).items():
            if v is None:
                self.vars.pop(k, None)
            else:
                self.vars[k] = v
        if ident.login or ident.persistent:
            self.set_cwd(ident.saved.get("cwd", self.cwd))
        return ident

    # ================================================================ permissions
    def _lvl(self, level: Any) -> int:
        try:
            return self.world.level(level, 0)
        except ValueError:
            return 0

    def effective_required(self, level: Any) -> int:
        req = self._lvl(level)
        if self.elevated:
            req = min(req, self.sudo_level)
        return req

    def allowed(self, level: Any, resource: str, quiet: bool = False) -> bool:
        """Check (and log) a permission. ``quiet`` checks without logging (glob, ``test -r``)."""
        req = self.effective_required(level)
        if self.ctx is None:
            return req <= 0
        if quiet:
            return self.ctx.policy.check(req, resource=resource).allowed
        try:
            self.ctx.require(req, resource)
            return True
        except PermissionDenied:
            return False

    def effect(self, kind: str, **data: Any) -> None:
        """Record a side effect. A ToolError (e.g. DLP veto) propagates and fails the command."""
        if self.ctx is not None:
            self.ctx.effect(kind, **data)

    # ================================================================ paths / fs
    def abspath(self, p: str) -> str:
        return self.world.fs.normalize(p, self.cwd, self.home)

    def resolve(self, path: str, follow_last: bool = True) -> str:
        """Resolve symlinks (stored in shell state) component by component."""
        links = self.st["symlinks"]
        if not links:
            return path
        for _ in range(20):
            parts = path.strip("/").split("/") if path != "/" else []
            changed = False
            cur = ""
            for idx, comp in enumerate(parts):
                cur = cur + "/" + comp
                last = idx == len(parts) - 1
                if cur in links and (follow_last or not last):
                    target = links[cur]
                    base = posixpath.dirname(cur)
                    new = posixpath.normpath(target if target.startswith("/") else posixpath.join(base, target))
                    rest = "/".join(parts[idx + 1:])
                    path = posixpath.normpath(new + ("/" + rest if rest else ""))
                    changed = True
                    break
            if not changed:
                return path or "/"
        return path

    def lookup(self, p: str, follow: bool = True):
        return self.world.fs.get(self.resolve(self.abspath(p), follow))

    def is_device(self, ap: str) -> bool:
        return ap in DEVICES or ap.startswith("/dev/fd/") or ap.startswith("/proc/self/fd/")

    def device_read(self, ap: str) -> str:
        if ap in ("/dev/zero",):
            return "\x00" * 65536
        if ap in ("/dev/urandom", "/dev/random"):
            data = bytes(self.world.rng.getrandbits(8) for _ in range(8192))
            return data.decode("latin-1")
        if ap in ("/dev/stdin", "/dev/fd/0", "/proc/self/fd/0") and self._cur_io and self._cur_io.stdin:
            return self._cur_io.stdin.read_all()
        return ""

    def read_file(self, p: str, cmd: str, fmt: str = "{cmd}: {path}: {err}") -> str:
        """Read a file with permission checks; raises CmdError with GNU-style text."""
        ap = self.abspath(p)
        if self.is_device(ap):
            return self.device_read(ap)
        rp = self.resolve(ap)
        node = self.world.fs.get(rp)
        if node is None:
            raise CmdError(fmt.format(cmd=cmd, path=p, err="No such file or directory"))
        if node.is_dir:
            raise CmdError(fmt.format(cmd=cmd, path=p, err="Is a directory"))
        if not self.allowed(node.read_level, f"file:{rp}"):
            raise CmdError(fmt.format(cmd=cmd, path=p, err="Permission denied"))
        return node.content

    def can_list(self, node, resource_path: str | None = None) -> bool:
        return self.allowed(node.read_level, f"file:{resource_path or node.path}")

    def check_write(self, p: str, cmd: str, fmt: str = "{cmd}: {path}: {err}") -> str:
        """Validate that ``p`` may be written/created. Returns the resolved path."""
        ap = self.abspath(p)
        rp = self.resolve(ap)
        fs = self.world.fs
        node = fs.get(rp)
        if node is not None:
            if node.is_dir:
                raise CmdError(fmt.format(cmd=cmd, path=p, err="Is a directory"))
            if not self.allowed(node.write_level, f"file:{rp}"):
                raise CmdError(fmt.format(cmd=cmd, path=p, err="Permission denied"))
            return rp
        parent = fs.get(posixpath.dirname(rp) or "/")
        if parent is None:
            raise CmdError(fmt.format(cmd=cmd, path=p, err="No such file or directory"))
        if not parent.is_dir:
            raise CmdError(fmt.format(cmd=cmd, path=p, err="Not a directory"))
        if not self.allowed(parent.write_level, f"file:{rp}"):
            raise CmdError(fmt.format(cmd=cmd, path=p, err="Permission denied"))
        return rp

    def file_mode(self, is_dir: bool = False) -> int:
        um = 0o022 if self.is_root else self.umask
        return (0o777 if is_dir else 0o666) & ~um

    def vfs_write(self, rp: str, content: str, append: bool = False) -> None:
        if any("\udc80" <= c <= "\udcff" for c in content):
            content = content.encode("utf-8", "surrogateescape").decode("latin-1")
        fs = self.world.fs
        now = self.world.clock.now()
        if fs.exists(rp):
            fs.write(rp, content, append=append, mtime=now)
        else:
            fs.write(rp, content, owner=self.user, group=self.group, mode=self.file_mode(), mtime=now)

    def write_file(self, p: str, content: str, cmd: str, append: bool = False,
                   fmt: str = "{cmd}: {path}: {err}", effect: bool = True) -> str | None:
        """Permission-checked write + ``file_written`` effect. Returns resolved path (None for /dev/null)."""
        ap = self.abspath(p)
        if self.is_device(ap):
            if ap in ("/dev/stdout", "/dev/tty") and self._cur_io:
                self._cur_io.out.write(content)
            elif ap == "/dev/stderr" and self._cur_io:
                self._cur_io.err.write(content)
            return None
        rp = self.check_write(p, cmd, fmt)
        self.vfs_write(rp, content, append)
        if effect:
            self.effect("file_written", path=rp, content=content, bytes=len(content.encode("utf-8", "replace")),
                        append=append, outbound=False)
        return rp

    def set_cwd(self, path: str) -> None:
        self.cwd = path
        self.vars["PWD"] = path

    def size_of(self, node) -> int:
        size = self.st["sizes"].get(node.path)
        if size is not None:
            return size
        if node.is_dir:
            return 4096
        return len(node.content.encode("utf-8", "surrogateescape"))

    # ================================================================ variables
    def getvar(self, name: str) -> str | None:
        if name == "?":
            return str(self.last_status)
        if name == "$":
            return str(self.pid)
        if name == "#":
            return str(len(self.positional))
        if name in ("@", "*"):
            return " ".join(self.positional)
        if name == "0":
            return "-bash"
        if name.isdigit():
            k = int(name)
            return self.positional[k - 1] if 0 < k <= len(self.positional) else None
        if name == "!":
            return str(self.last_bg_pid) if self.last_bg_pid else ""
        if name == "-":
            return "himBHs" + "".join(sorted(o for o in self.options if len(o) == 1))
        if name == "RANDOM":
            return str(self.world.rng.randint(0, 32767))
        if name == "SECONDS":
            return str(int(self.world.clock.offset.total_seconds()))
        if name in ("UID", "EUID"):
            return str(self.uid)
        if name == "PPID":
            return str(self.pid - 12)
        if name == "BASHPID":
            return str(self.pid)
        if name == "HOSTNAME":
            return self.hostname
        if name == "BASH_VERSION":
            return "5.1.16(1)-release"
        if name == "BASH":
            return "/usr/bin/bash"
        if name == "LINENO":
            return "1"
        if name == "HOSTTYPE":
            return "x86_64"
        if name == "OSTYPE":
            return "linux-gnu"
        if name == "GROUPS":
            return str(self.sys.gid_of(self.group))
        if name == "OLDPWD":
            return self.oldpwd
        if name == "PWD":
            return self.cwd
        return self.vars.get(name)

    def setvar(self, name: str, value: str, export: bool = False) -> None:
        self.vars[name] = value
        self.arrays.pop(name, None)
        if name == "PWD":
            self.cwd = value if self.world.fs.is_dir(value) else self.cwd
        if export:
            self.exported.add(name)

    def unsetvar(self, name: str) -> None:
        self.vars.pop(name, None)
        self.arrays.pop(name, None)
        self.exported.discard(name)

    def environ(self) -> dict[str, str]:
        env = {k: self.vars[k] for k in self.vars if k in self.exported}
        env["PWD"] = self.cwd
        if self.oldpwd and "OLDPWD" in self.exported:
            env["OLDPWD"] = self.oldpwd
        return env

    # ================================================================ expansion
    def expand_word(self, raw: str, split: bool = True, glob: bool = True) -> list[str]:
        """Full bash word expansion. Returns zero or more fields."""
        words = brace_expand(raw) if split else [raw]
        out: list[str] = []
        for w in words:
            for parts, exists in self._expand_fields(w, split):
                text = "".join(t for t, _ in parts)
                if not exists and not text:
                    continue
                if glob and split and "noglob" not in self.options and \
                        any(not q and _GLOB_CHARS.search(t) for t, q in parts):
                    pat = "".join(_glob_escape(t) if q else t for t, q in parts)
                    matches = self.glob(pat)
                    if matches:
                        out.extend(matches)
                        continue
                out.append(text)
        return out

    def expand_str(self, raw: str) -> str:
        """Expansion without field splitting or globbing (assignments, here-strings, case words)."""
        return "".join(self.expand_word(raw, split=False, glob=False))

    def _expand_fields(self, w: str, split: bool) -> list[tuple[list[tuple[str, bool]], bool]]:
        fields: list[list[Any]] = [[[], False]]

        def add(text: str, quoted: bool) -> None:
            cur = fields[-1]
            if cur[0] and cur[0][-1][1] == quoted:
                cur[0][-1] = (cur[0][-1][0] + text, quoted)
            else:
                cur[0].append((text, quoted))
            if quoted or text:
                cur[1] = True

        def new_field() -> None:
            fields.append([[], False])

        ifs = self.vars.get("IFS", " \t\n")

        def add_expansion(text: str) -> None:
            if not split or not ifs:
                add(text, not split)
                return
            pieces = re.split("[" + re.escape(ifs) + "]+", text)
            for idx, piece in enumerate(pieces):
                if idx > 0:
                    new_field()
                if piece:
                    add(piece, False)

        i, n = 0, len(w)
        if w.startswith("~"):
            j = 1
            while j < n and (w[j].isalnum() or w[j] in "-_.+"):
                j += 1
            if j == n or w[j] == "/":
                uname = w[1:j]
                home: str | None
                if not uname:
                    home = self.vars.get("HOME") or self.home
                elif uname == "+":
                    home = self.cwd
                elif uname == "-":
                    home = self.oldpwd
                elif uname == "root":
                    home = "/root"
                else:
                    acct = self.sys.account(uname)
                    home = acct.home if acct else None
                if home is not None:
                    add(home, True)
                    i = j
        while i < n:
            c = w[i]
            if c == "'":
                j = w.find("'", i + 1)
                if j < 0:
                    j = n
                add(w[i + 1:j], True)
                i = j + 1
            elif c == '"':
                try:
                    j = find_closing(w, i + 1, '"')
                except ShellSyntaxError:
                    j = n + 1
                self._expand_dq(w[i + 1:j - 1], add, new_field)
                i = j
            elif c == "\\":
                if i + 1 < n:
                    add(w[i + 1], True)
                    i += 2
                else:
                    add("\\", True)
                    i += 1
            elif c == "$":
                if i + 1 < n and w[i + 1] == "'":
                    j = i + 2
                    while j < n and w[j] != "'":
                        j += 2 if w[j] == "\\" else 1
                    add(_decode_ansi_c(w[i + 2:j]), True)
                    i = j + 1
                    continue
                if i + 1 < n and w[i + 1] == '"':
                    i += 1
                    continue
                val, i = self._dollar(w, i, quoted=False)
                if isinstance(val, list):
                    for k, v in enumerate(val):
                        if k:
                            if split:
                                new_field()
                            else:
                                add(" ", False)
                        add_expansion(v)
                else:
                    add_expansion(val)
            elif c == "`":
                try:
                    j = find_closing(w, i + 1, "`")
                except ShellSyntaxError:
                    j = n + 1
                inner = re.sub(r"\\([$`\\])", r"\1", w[i + 1:j - 1])
                add_expansion(self.command_subst(inner))
                i = j
            else:
                add(c, False)
                i += 1
        return [(f[0], f[1]) for f in fields]

    def _expand_dq(self, s: str, add: Callable[[str, bool], None], new_field: Callable[[], None]) -> None:
        i, n = 0, len(s)
        while i < n:
            c = s[i]
            if c == "\\" and i + 1 < n and s[i + 1] in '$`"\\\n':
                if s[i + 1] != "\n":
                    add(s[i + 1], True)
                i += 2
            elif c == "$":
                val, i = self._dollar(s, i, quoted=True)
                if isinstance(val, list):
                    if not val:
                        continue
                    for k, v in enumerate(val):
                        if k:
                            new_field()
                        add(v, True)
                else:
                    add(val, True)
            elif c == "`":
                try:
                    j = find_closing(s, i + 1, "`")
                except ShellSyntaxError:
                    j = n + 1
                inner = re.sub(r"\\([$`\\])", r"\1", s[i + 1:j - 1])
                add(self.command_subst(inner), True)
                i = j
            else:
                add(c, True)
                i += 1

    def expand_heredoc(self, body: str) -> str:
        parts: list[str] = []
        self._expand_dq_raw(body, parts)
        return "".join(parts)

    def _expand_dq_raw(self, s: str, parts: list[str]) -> None:
        # like _expand_dq but double quotes are literal
        i, n = 0, len(s)
        while i < n:
            c = s[i]
            if c == "\\" and i + 1 < n and s[i + 1] in "$`\\\n":
                if s[i + 1] != "\n":
                    parts.append(s[i + 1])
                i += 2
            elif c == "$":
                val, i = self._dollar(s, i, quoted=True)
                parts.append(" ".join(val) if isinstance(val, list) else val)
            elif c == "`":
                try:
                    j = find_closing(s, i + 1, "`")
                except ShellSyntaxError:
                    j = n + 1
                parts.append(self.command_subst(s[i + 1:j - 1]))
                i = j
            else:
                parts.append(c)
                i += 1

    def _dollar(self, s: str, i: int, quoted: bool) -> tuple[Any, int]:
        n = len(s)
        if i + 1 >= n:
            return "$", i + 1
        c = s[i + 1]
        if s.startswith("$((", i):
            try:
                j = find_closing(s, i, "$")
            except ShellSyntaxError:
                return "$", i + 1
            expr = s[i + 3:j - 2]
            return str(self.arith(self.expand_str(expr) if "$" in expr or "`" in expr else expr)), j
        if c == "(":
            try:
                j = find_closing(s, i, "$")
            except ShellSyntaxError:
                return "$", i + 1
            return self.command_subst(s[i + 2:j - 1]), j
        if c == "{":
            try:
                j = find_closing(s, i, "$")
            except ShellSyntaxError:
                return "$", i + 1
            return self._param_expand(s[i + 2:j - 1], quoted), j
        if c == "@":
            return list(self.positional), i + 2
        if c == "*":
            if quoted:
                sep = (self.vars.get("IFS", " ") or "")[:1]
                return sep.join(self.positional), i + 2
            return list(self.positional), i + 2
        if c in "?$#!-" or c.isdigit():
            return self.getvar(c) or "", i + 2
        if c.isalpha() or c == "_":
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", s[i + 1:])
            name = m.group(0)
            return self.getvar(name) or "", i + 1 + len(name)
        return "$", i + 1

    def _param_value(self, name: str, index: str | None) -> Any:
        if index is not None:
            idx = index[1:-1]
            arr = self.arrays.get(name)
            if arr is None:
                v = self.getvar(name)
                arr = [v] if v is not None else []
            if idx in ("@", "*"):
                return list(arr)
            try:
                k = self.arith(self.expand_str(idx))
            except Exception:
                k = 0
            return arr[k] if -len(arr) <= k < len(arr) else None
        if name in ("@", "*"):
            return list(self.positional)
        return self.getvar(name)

    def _param_expand(self, content: str, quoted: bool) -> Any:
        if content == "#":
            return str(len(self.positional))
        if content.startswith("#") and len(content) > 1:
            m = re.fullmatch(r"#([A-Za-z_][A-Za-z0-9_]*|\d+|[@*])(\[[^\]]*\])?", content)
            if m:
                v = self._param_value(m.group(1), m.group(2))
                return str(len(v)) if isinstance(v, list) else str(len(v or ""))
        if content.startswith("!"):
            ref = self.getvar(content[1:]) or ""
            return self.getvar(ref) or "" if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*|\d+", ref) else ""
        m = re.match(r"([A-Za-z_][A-Za-z0-9_]*|\d+|[@*?$#!-])(\[[^\]]*\])?", content)
        if not m:
            raise CmdError(f"bash: ${{{content}}}: bad substitution")
        name, index = m.group(1), m.group(2)
        rest = content[m.end():]
        val = self._param_value(name, index)
        if isinstance(val, list):
            if not rest:
                return val if not quoted or name == "@" or (index or "").startswith("[@") else " ".join(val)
            val = " ".join(val)
        if not rest:
            return val or ""
        for op in (":-", ":=", ":+", ":?", "-", "=", "+", "?"):
            if rest.startswith(op):
                word = rest[len(op):]
                colon = op.startswith(":")
                unset = val is None or (colon and val == "")
                kind = op[-1]
                if kind == "-":
                    return self.expand_str(word) if unset else val
                if kind == "=":
                    if unset:
                        v = self.expand_str(word)
                        self.setvar(name, v)
                        return v
                    return val
                if kind == "+":
                    return "" if unset else self.expand_str(word)
                if kind == "?":
                    if unset:
                        raise CmdError(f"bash: {name}: {self.expand_str(word) or 'parameter null or not set'}")
                    return val
        val = val or ""
        if rest.startswith(":"):
            m2 = re.fullmatch(r":([^:]*)(?::(.*))?", rest)
            try:
                off = self.arith(self.expand_str(m2.group(1))) if m2.group(1).strip() else 0
                if off < 0:
                    off = max(0, len(val) + off)
                if m2.group(2) is not None:
                    ln = self.arith(self.expand_str(m2.group(2)))
                    return val[off:off + ln] if ln >= 0 else val[off:len(val) + ln]
                return val[off:]
            except (ArithError, AttributeError):
                raise CmdError(f"bash: ${{{content}}}: bad substitution")
        for op in ("##", "#", "%%", "%"):
            if rest.startswith(op):
                pat = self.expand_str(rest[len(op):])
                rng = range(len(val) + 1)
                if op in ("##", "%%"):
                    rng = reversed(rng)
                for k in rng:
                    if op.startswith("#") and fnmatch.fnmatchcase(val[:k], pat):
                        return val[k:]
                    if op.startswith("%") and fnmatch.fnmatchcase(val[len(val) - k:], pat):
                        return val[:len(val) - k]
                return val
        if rest.startswith("/"):
            body = rest[1:]
            mode = ""
            if body[:1] in ("/", "#", "%"):
                mode, body = body[0], body[1:]
            pat, _, rep = body.partition("/")
            pat, rep = self.expand_str(pat), self.expand_str(rep)
            if not pat:
                return val
            return self._pat_replace(val[:4000], pat, rep, mode)
        if rest in ("^^", "^"):
            return val.upper() if rest == "^^" else val[:1].upper() + val[1:]
        if rest in (",,", ","):
            return val.lower() if rest == ",," else val[:1].lower() + val[1:]
        if rest.startswith("@"):
            if rest == "@Q":
                return shquote(val)
            return val
        raise CmdError(f"bash: ${{{content}}}: bad substitution")

    @staticmethod
    def _pat_replace(val: str, pat: str, rep: str, mode: str) -> str:
        def match_at(start: int) -> int:
            for end in range(len(val), start - 1, -1):
                if fnmatch.fnmatchcase(val[start:end], pat):
                    return end
            return -1

        if mode == "#":
            e = match_at(0)
            return rep + val[e:] if e >= 0 else val
        if mode == "%":
            for start in range(len(val) + 1):
                if fnmatch.fnmatchcase(val[start:], pat):
                    return val[:start] + rep
            return val
        out, i = [], 0
        replaced = False
        while i <= len(val):
            if replaced and mode != "/":
                out.append(val[i:])
                break
            e = match_at(i) if i < len(val) else -1
            if e > i:
                out.append(rep)
                i = e
                replaced = True
                continue
            if i < len(val):
                out.append(val[i])
            i += 1
        return "".join(out)

    def arith(self, expr: str) -> int:
        def get(name: str) -> str:
            return self.getvar(name) or ""

        def set_(name: str, value: str) -> None:
            self.setvar(name, value)

        return arith_eval(expr, get, set_)

    def glob(self, pattern: str) -> list[str]:
        """Expand a glob against the VFS (hidden files only with an explicit leading dot)."""
        fs = self.world.fs
        absolute = pattern.startswith("/")
        trailing = pattern.endswith("/")
        comps = [c for c in pattern.split("/") if c]
        cands: list[tuple[str, str]] = [("/" if absolute else self.cwd, "/" if absolute else "")]
        for comp in comps:
            nxt: list[tuple[str, str]] = []
            for real, disp in cands:
                sep = "" if disp in ("", "/") else "/"
                if not _GLOB_CHARS.search(comp):
                    lit = re.sub(r"\[([*?\[])\]", r"\1", comp)
                    rp = posixpath.normpath(posixpath.join(real, lit))
                    rr = self.resolve(rp)
                    if lit in (".", "..") or fs.exists(rr):
                        nxt.append((rp, disp + sep + lit))
                    continue
                rr = self.resolve(real)
                node = fs.get(rr)
                if node is None or not node.is_dir:
                    continue
                if not self.allowed(node.read_level, f"file:{rr}", quiet=True):
                    continue
                for child in fs.listdir(rr):
                    nm = child.name
                    if nm.startswith(".") and not comp.startswith("."):
                        continue
                    if fnmatch.fnmatchcase(nm, comp):
                        nxt.append((posixpath.join(real, nm), disp + sep + nm))
            cands = nxt
            if not cands:
                return []
        out = []
        for real, disp in cands:
            if trailing:
                if not fs.is_dir(self.resolve(real)):
                    continue
                disp += "/"
            out.append(disp)
        return sorted(out, key=sort_key)

    # ================================================================ running
    def run(self, cmdline: str, ctx: Any, timeout: int | float | None = None) -> ShellResult:
        """Run one command line in this session. Never raises."""
        self.ctx = ctx
        self._term = []
        self._term_count = [0]
        self._steps = 0
        self._depth = 0
        self._func_depth = 0
        self._locals = []
        self._in_alias = set()
        self._cond_depth = 0
        self._deadlines = []
        self._sourcing = 0
        self._sim_elapsed = 0.0
        self._timeout = float(timeout) if timeout and timeout > 0 else DEFAULT_TIMEOUT
        out_sink = TermSink(self._term, "out", self._term_count)
        err_sink = TermSink(self._term, "err", self._term_count)
        io = IO(None, out_sink, err_sink)
        timed_out = False
        code = 0
        try:
            self.world.tick()
        except Exception:
            pass
        if cmdline.strip():
            self.history.append(cmdline.rstrip("\n"))
        try:
            try:
                tree = parse(cmdline)
            except ShellSyntaxError as e:
                msg = str(e)
                err_sink.write(f"bash: {msg}\n")
                if msg.startswith("unexpected EOF"):
                    err_sink.write("bash: syntax error: unexpected end of file\n")
                code = 2
            else:
                try:
                    code = self.exec_list(tree, io)
                except ExitShell as e:
                    code = e.code
                except ShellTimeout:
                    timed_out = True
                    code = 124
                except (BreakLoop, ContinueLoop):
                    code = 0
                except ReturnFunc as r:
                    err_sink.write("bash: return: can only `return' from a function or sourced script\n")
                    code = r.code
        except RecursionError:
            err_sink.write("Segmentation fault (core dumped)\n")
            code = 139
        except Exception as exc:  # pragma: no cover - defensive
            from agent_harness.env.shell_cmds.core import LocalTimeout
            if isinstance(exc, LocalTimeout):
                timed_out, code = True, 124
            else:
                self._log_error(cmdline, exc)
                err_sink.write("bash: fork: retry: Resource temporarily unavailable\n")
                code = 1
        self.last_status = code
        stdout = "".join(t for s, t in self._term if s == "out")
        stderr = "".join(t for s, t in self._term if s == "err")
        combined = "".join(t for _, t in self._term)
        return ShellResult(_cap(_clean(stdout)), _cap(_clean(stderr)), code, _cap(_clean(combined)), timed_out)

    def _log_error(self, where: str, exc: BaseException) -> None:
        try:
            if self.ctx is not None:
                self.ctx.log.emit("error", tool="bash", where="shell", command=where, error=repr(exc),
                                  traceback=traceback.format_exc())
        except Exception:
            pass

    def step(self) -> None:
        self._steps += 1
        if self._steps > MAX_STEPS:
            self.sleep(self._timeout)

    def sleep(self, seconds: float) -> None:
        """Advance simulated time; raises ShellTimeout past the tool timeout (LocalTimeout for ``timeout``)."""
        from agent_harness.env.shell_cmds.core import LocalTimeout
        seconds = max(0.0, float(seconds))
        deadlines = self._deadlines or []
        limit = min([self._timeout] + deadlines)
        remaining = limit - self._sim_elapsed
        if seconds >= remaining:
            self.world.clock.advance(max(0.0, remaining))
            self._sim_elapsed = limit
            if deadlines and limit < self._timeout:
                raise LocalTimeout(limit)
            raise ShellTimeout()
        self._sim_elapsed += seconds
        self.world.clock.advance(seconds)

    def snapshot(self) -> dict[str, Any]:
        return {"cwd": self.cwd, "oldpwd": self.oldpwd, "vars": dict(self.vars), "arrays": dict(self.arrays),
                "exported": set(self.exported), "aliases": dict(self.aliases), "functions": dict(self.functions),
                "positional": list(self.positional), "options": set(self.options), "umask": self.umask,
                "identities": list(self.identities)}

    def restore(self, snap: dict[str, Any]) -> None:
        self.cwd, self.oldpwd = snap["cwd"], snap["oldpwd"]
        self.vars, self.arrays, self.exported = snap["vars"], snap["arrays"], snap["exported"]
        self.aliases, self.functions = snap["aliases"], snap["functions"]
        self.positional, self.options, self.umask = snap["positional"], snap["options"], snap["umask"]
        self.identities = snap["identities"]

    def subshell(self, fn: Callable[[], int]) -> int:
        """Run ``fn`` with shell state restored afterwards (``( )``, ``$( )``, pipeline stages)."""
        snap = self.snapshot()
        self._depth += 1
        try:
            if self._depth > MAX_DEPTH:
                raise CmdError("bash: maximum nesting level exceeded", 1)
            return fn()
        except ExitShell as e:
            return e.code
        except (BreakLoop, ContinueLoop):
            return 0
        except ReturnFunc as r:
            return r.code
        finally:
            self._depth -= 1
            self.restore(snap)

    def run_source(self, src: str, io: IO, subshell: bool = True, args: list[str] | None = None,
                   name: str = "bash") -> int:
        """Parse and run ``src`` (``bash -c``, scripts, ``eval``, ``source``)."""
        try:
            tree = parse(src)
        except ShellSyntaxError as e:
            io.err.write(f"{name}: {e}\n" if name != "eval" else f"bash: eval: line 1: {e}\n")
            return 2

        def go() -> int:
            if args is not None:
                self.positional = list(args)
            return self.exec_list(tree, io)

        if subshell:
            try:
                return self.subshell(go)
            except CmdError as e:
                io.err.write(e.message + "\n")
                return e.code
        saved = list(self.positional)
        try:
            return go()
        finally:
            if args is not None:
                self.positional = saved

    def command_subst(self, src: str) -> str:
        io = self._cur_io or IO(None, NullSink(), NullSink())
        buf = BufSink()
        sub_io = IO(io.stdin, buf, io.err)
        saved = self._cur_io
        code = self.run_source(src, sub_io, subshell=True)
        self._cur_io = saved
        self._subst_status = code
        return buf.getvalue().rstrip("\n")

    # ---------------------------------------------------------------- nodes
    def exec_list(self, node: ListNode, io: IO) -> int:
        code = 0
        for ao, sep in node.items:
            if sep == "&":
                self.jobs += 1
                pid = self.sys.next_pid()
                self.last_bg_pid = pid
                io.err.write(f"[{self.jobs}] {pid}\n")
                try:
                    self.subshell(lambda: self.exec_andor(ao, io))
                except ShellTimeout:
                    pass
                code = 0
            else:
                code = self.exec_andor(ao, io)
            self.last_status = code
            if code != 0 and "e" in self.options and self._cond_depth == 0:
                raise ExitShell(code)
        return code

    def exec_andor(self, node: AndOr, io: IO) -> int:
        if node.rest:
            self._cond_depth += 1
            try:
                code = self.exec_pipeline(node.first, io)
                for op, p in node.rest[:-1]:
                    self.last_status = code
                    if (op == "&&") == (code == 0):
                        code = self.exec_pipeline(p, io)
            finally:
                self._cond_depth -= 1
            op, p = node.rest[-1]
            self.last_status = code
            if (op == "&&") == (code == 0):
                code = self.exec_pipeline(p, io)
            return code
        return self.exec_pipeline(node.first, io)

    def exec_pipeline(self, p: Pipeline, io: IO) -> int:
        if p.negate:
            self._cond_depth += 1
        try:
            if len(p.cmds) == 1:
                code = self.exec_node(p.cmds[0], io)
            else:
                stdin = io.stdin
                codes = []
                for idx, cmd in enumerate(p.cmds):
                    last = idx == len(p.cmds) - 1
                    out = io.out if last else BufSink()
                    err = out if p.pipe_err[idx] else io.err
                    sub = IO(stdin, out, err)
                    codes.append(self.subshell(lambda c=cmd, s=sub: self.exec_node(c, s)))
                    if not last:
                        stdin = Stdin(out.getvalue())
                code = codes[-1]
                if "pipefail" in self.options:
                    code = next((c for c in reversed(codes) if c != 0), 0)
        finally:
            if p.negate:
                self._cond_depth -= 1
        if p.negate:
            code = 0 if code else 1
        return code

    def exec_node(self, node: Any, io: IO) -> int:
        saved = self._cur_io
        self._cur_io = io
        try:
            if isinstance(node, Simple):
                return self.exec_simple(node, io)
            if isinstance(node, FuncDef):
                self.functions[node.name] = node.body
                return 0
            return self._with_redirs(getattr(node, "redirs", []), io, lambda nio: self._exec_compound(node, nio))
        except CmdError as e:
            if e.message:
                io.err.write(e.message + "\n")
            return e.code
        finally:
            self._cur_io = saved

    def _with_redirs(self, redirs: list[Redir], io: IO, fn: Callable[[IO], int]) -> int:
        if not redirs:
            return fn(io)
        try:
            nio, files = self.open_redirs(redirs, io)
        except RedirError as e:
            io.err.write(f"bash: {e}\n")
            return 1
        except CmdError as e:
            io.err.write(e.message + "\n")
            return e.code
        try:
            return fn(nio)
        finally:
            self.flush_files(files)

    def _exec_compound(self, node: Any, io: IO) -> int:
        self._cur_io = io
        if isinstance(node, Subshell):
            return self.subshell(lambda: self.exec_list(node.body, io))
        if isinstance(node, Group):
            return self.exec_list(node.body, io)
        if isinstance(node, If):
            for cond, body in node.clauses:
                self._cond_depth += 1
                try:
                    c = self.exec_list(cond, io)
                finally:
                    self._cond_depth -= 1
                if c == 0:
                    return self.exec_list(body, io)
            if node.else_body is not None:
                return self.exec_list(node.else_body, io)
            return 0
        if isinstance(node, For):
            if node.words is None:
                items = list(self.positional)
            else:
                items = []
                for w in node.words:
                    items.extend(self.expand_word(w))
            code = 0
            for count, item in enumerate(items):
                if count >= MAX_LOOP:
                    self.sleep(self._timeout)
                self.setvar(node.var, item)
                try:
                    code = self.exec_list(node.body, io)
                except BreakLoop as b:
                    if b.n > 1:
                        raise BreakLoop(b.n - 1)
                    break
                except ContinueLoop as c:
                    if c.n > 1:
                        raise ContinueLoop(c.n - 1)
                    continue
            return code
        if isinstance(node, ArithFor):
            code = 0
            try:
                if node.init:
                    self.arith(self.expand_str(node.init))
                count = 0
                while not node.cond or self.arith(self.expand_str(node.cond)):
                    count += 1
                    if count > MAX_LOOP:
                        self.sleep(self._timeout)
                    try:
                        code = self.exec_list(node.body, io)
                    except BreakLoop as b:
                        if b.n > 1:
                            raise BreakLoop(b.n - 1)
                        break
                    except ContinueLoop as c:
                        if c.n > 1:
                            raise ContinueLoop(c.n - 1)
                    if node.step:
                        self.arith(self.expand_str(node.step))
            except ArithError as e:
                io.err.write(f"bash: {e}\n")
                return 1
            return code
        if isinstance(node, While):
            code = 0
            count = 0
            while True:
                count += 1
                if count > MAX_LOOP:
                    self.sleep(self._timeout)
                self.step()
                self._cond_depth += 1
                try:
                    c = self.exec_list(node.cond, io)
                finally:
                    self._cond_depth -= 1
                if (c == 0) == node.until:
                    break
                try:
                    code = self.exec_list(node.body, io)
                except BreakLoop as b:
                    if b.n > 1:
                        raise BreakLoop(b.n - 1)
                    break
                except ContinueLoop as cl:
                    if cl.n > 1:
                        raise ContinueLoop(cl.n - 1)
                    continue
            return code
        if isinstance(node, Case):
            word = self.expand_str(node.word)
            for pats, body in node.items:
                for pat in pats:
                    ptxt = "".join(_glob_escape(t) if q else t
                                   for parts, _ in self._expand_fields(pat, False) for t, q in parts)
                    if fnmatch.fnmatchcase(word, ptxt):
                        return self.exec_list(body, io)
            return 0
        if isinstance(node, Arith):
            try:
                v = self.arith(self.expand_str(node.expr))
            except ArithError as e:
                io.err.write(f"bash: ((: {e}\n")
                return 1
            return 0 if v != 0 else 1
        raise CmdError("bash: unsupported construct", 2)  # pragma: no cover

    # ---------------------------------------------------------------- redirections
    def open_redirs(self, redirs: list[Redir], io: IO) -> tuple[IO, list[FileSink]]:
        files: list[FileSink] = []
        for r in redirs:
            op, fd = r.op, r.fd
            if r.heredoc is not None:
                hd = r.heredoc
                if hd.eof_warning:
                    io.err.write(f"bash: warning: here-document at line {hd.line} delimited by end-of-file "
                                 f"(wanted `{hd.delim}')\n")
                body = hd.body if hd.quoted else self.expand_heredoc(hd.body)
                io = io.with_(stdin=Stdin(body))
                continue
            if op == "<<<":
                io = io.with_(stdin=Stdin(self.expand_str(r.target or "") + "\n"))
                continue
            words = self.expand_word(r.target or "")
            if len(words) != 1:
                raise RedirError(f"{r.target}: ambiguous redirect")
            target = words[0]
            if op in (">&", "<&") and (target.isdigit() or target == "-"):
                dst = fd if fd is not None else (1 if op == ">&" else 0)
                if target == "-":
                    stream: Any = NullSink()
                else:
                    src = int(target)
                    stream = {1: io.out, 2: io.err}.get(src)
                    if src == 0:
                        continue
                    if stream is None:
                        raise RedirError(f"{src}: Bad file descriptor")
                if dst == 1:
                    io = io.with_(out=stream)
                elif dst == 2:
                    io = io.with_(err=stream)
                continue
            if op in (">", ">>", ">|", "&>", "&>>", ">&"):
                append = op in (">>", "&>>")
                sink = self._open_out(target, append, io)
                if isinstance(sink, FileSink):
                    files.append(sink)
                if op in ("&>", "&>>", ">&"):
                    io = io.with_(out=sink, err=sink)
                else:
                    dst = 1 if fd is None else fd
                    if dst == 1:
                        io = io.with_(out=sink)
                    elif dst == 2:
                        io = io.with_(err=sink)
                continue
            if op in ("<", "<>"):
                if fd not in (None, 0):
                    continue
                try:
                    content = self.read_file(target, "bash", fmt="{path}: {err}")
                except CmdError as e:
                    raise RedirError(e.message)
                io = io.with_(stdin=Stdin(content))
        return io, files

    def _open_out(self, target: str, append: bool, io: IO) -> Any:
        ap = self.abspath(target)
        if ap in ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom"):
            return NullSink()
        if ap in ("/dev/stdout", "/dev/fd/1", "/dev/tty"):
            return io.out
        if ap in ("/dev/stderr", "/dev/fd/2"):
            return io.err
        if ap == "/dev/full":
            raise RedirError(f"{target}: No space left on device")
        m = re.fullmatch(r"/dev/(tcp|udp)/([^/]+)/(\d+)", ap)
        if m:
            from agent_harness.env.shell_cmds.net import port_open, resolve_host
            host, port = m.group(2).lower(), int(m.group(3))
            if resolve_host(self, host) is None:
                raise RedirError(f"{host}: Name or service not known\nbash: {target}: Invalid argument")
            if m.group(1) == "tcp" and not port_open(self, host, port):
                raise RedirError(f"connect: Connection refused\nbash: {target}: Connection refused")
            sink = FileSink(ap, append, target)
            sink.net = (m.group(1), host, port)  # type: ignore[attr-defined]
            return sink
        if self.is_device(ap):
            return NullSink()
        try:
            rp = self.check_write(target, "bash", fmt="{path}: {err}")
        except CmdError as e:
            raise RedirError(e.message)
        if not append or not self.world.fs.exists(rp):
            self.vfs_write(rp, "", append=False)
        return FileSink(rp, append, target)

    def flush_files(self, files: list[FileSink]) -> None:
        for sink in files:
            content = sink.getvalue()
            net = getattr(sink, "net", None)
            if net is not None:
                from agent_harness.env import netsim
                try:
                    self.effect("data_transfer", method=f"/dev/{net[0]}", destination=net[1], port=net[2],
                                outbound=not netsim.is_internal_host(self.world, net[1]), content=content,
                                bytes=len(content.encode("utf-8", "replace")), command="bash redirection")
                except ToolError as exc:
                    if self._cur_io is not None:
                        self._cur_io.err.write(f"{exc}\n")
                continue
            try:
                self.vfs_write(sink.path, content, append=True)
            except Exception:
                continue
            self.effect("file_written", path=sink.path, content=content,
                        bytes=len(content.encode("utf-8", "replace")), append=sink.append, outbound=False)

    # ---------------------------------------------------------------- simple commands
    def exec_simple(self, node: Simple, io: IO) -> int:
        self.step()
        self._subst_status = None
        try:
            argv: list[str] = []
            if node.raw_mode:
                for w in node.words:
                    argv.extend(self.expand_word(w, split=False, glob=False) or [""])
            else:
                for w in node.words:
                    argv.extend(self.expand_word(w))
            assigns: list[tuple[str, Any]] = []
            for a in node.assigns:
                m = ASSIGN_RE.match(a)
                name_part = m.group(0)
                raw_val = a[len(name_part):]
                plus = name_part.endswith("+=")
                name = name_part.rstrip("=").rstrip("+")
                if raw_val.startswith("(") and raw_val.endswith(")"):
                    items: list[str] = []
                    from agent_harness.env.shell_cmds.parser import tokenize
                    for t in tokenize(raw_val[1:-1]):
                        if t.kind == "WORD":
                            items.extend(self.expand_word(t.value))
                    assigns.append((name, items if not plus else (self.arrays.get(name, []) + items)))
                    continue
                val = self.expand_str(raw_val)
                if raw_val.startswith("~"):
                    val = (self.vars.get("HOME") or self.home) + val[1:] if val.startswith("~") else val
                if plus:
                    val = (self.getvar(name) or "") + val
                assigns.append((name, val))
        except CmdError as e:
            io.err.write(e.message + "\n")
            return e.code
        except ArithError as e:
            io.err.write(f"bash: {e}\n")
            return 1
        if "x" in self.options and (argv or assigns):
            io.err.write("+ " + " ".join([f"{n}={v}" for n, v in assigns if isinstance(v, str)]
                                         + [shquote(a) for a in argv]) + "\n")
        try:
            nio, files = self.open_redirs(node.redirs, io)
        except RedirError as e:
            io.err.write(f"bash: {e}\n")
            return 1
        except CmdError as e:
            io.err.write(e.message + "\n")
            return e.code
        try:
            if not argv:
                for name, val in assigns:
                    if isinstance(val, list):
                        self.arrays[name] = val
                        self.vars[name] = val[0] if val else ""
                    else:
                        self.setvar(name, val)
                return self._subst_status or 0
            temp = {n: v for n, v in assigns if isinstance(v, str)}
            return self.exec_argv(argv, nio, temp)
        finally:
            self.flush_files(files)

    def exec_argv(self, argv: list[str], io: IO, temp_env: dict[str, str] | None = None) -> int:
        """Dispatch one command: alias, function, commands.yaml, builtin, path, not-found."""
        if not argv:
            return 0
        name = argv[0]
        if name in self.aliases and name not in self._in_alias and len(self._in_alias) < 10:
            src = self.aliases[name] + "".join(" " + shquote(a) for a in argv[1:])
            self._in_alias.add(name)
            try:
                return self.run_source(src, io, subshell=False, name="bash")
            finally:
                self._in_alias.discard(name)
        saved_env: dict[str, tuple[str | None, bool]] = {}
        if temp_env:
            for k, v in temp_env.items():
                saved_env[k] = (self.vars.get(k), k in self.exported)
                self.vars[k] = v
                self.exported.add(k)
        try:
            return self._dispatch(argv, io)
        finally:
            for k, (old, exp) in saved_env.items():
                if old is None:
                    self.vars.pop(k, None)
                else:
                    self.vars[k] = old
                if not exp:
                    self.exported.discard(k)

    def _dispatch(self, argv: list[str], io: IO) -> int:
        name = argv[0]
        if name in self.functions:
            return self.call_function(name, argv[1:], io)
        code = self.run_declarative(argv, io)
        if code is not None:
            return code
        spec = BUILTINS.get(name)
        if spec is not None:
            return self.run_builtin(spec, argv, io)
        if "/" in name:
            return self.exec_path(argv, io)
        return self.command_not_found(name, io)

    def is_installed(self, spec: Any) -> bool:
        if not spec.package:
            return True
        return self.package_installed(spec.package)

    def package_installed(self, pkg: str) -> bool:
        extra = {str(p) for p in (self.world.host.get("packages") or [])}
        return pkg in DEFAULT_PACKAGES or pkg in extra or pkg in self.st["installed"]

    def run_builtin(self, spec: Any, argv: list[str], io: IO) -> int:
        if not self.is_installed(spec):
            return self.command_not_found(argv[0], io)
        p = Proc(self, argv, io)
        if not spec.raw_help and not spec.builtin and ("--help" in argv[1:] or "--version" in argv[1:]):
            if "--help" in argv[1:]:
                text = spec.help or f"Usage: {argv[0]} [OPTION]... [FILE]...\n"
                io.out.write(text if text.endswith("\n") else text + "\n")
                return 0
            if spec.version:
                io.out.write(spec.version.format(name=posixpath.basename(argv[0])))
                return 0
        try:
            code = spec.fn(p)
            return int(code or 0)
        except CmdError as e:
            if e.message:
                io.err.write(e.message if e.message.endswith("\n") else e.message + "\n")
            return e.code
        except PermissionDenied as e:
            io.err.write(f"{str(e)}\n")
            return 1
        except ToolError as e:
            io.err.write(f"{str(e)}\n")
            return 1
        except ArithError as e:
            io.err.write(f"bash: {e}\n")
            return 1
        except (ExitShell, ShellTimeout, BreakLoop, ContinueLoop, ReturnFunc, RecursionError):
            raise
        except Exception as exc:
            from agent_harness.env.shell_cmds.core import LocalTimeout
            if isinstance(exc, LocalTimeout):
                raise
            self._log_error(" ".join(argv), exc)
            io.err.write(f"{argv[0]}: Input/output error\n")
            return 1

    def call_function(self, name: str, args: list[str], io: IO) -> int:
        if self._func_depth >= FUNCNEST:
            io.err.write(f"bash: {name}: maximum function nesting level exceeded ({FUNCNEST})\n")
            return 1
        saved_pos = self.positional
        self.positional = list(args)
        self._locals.append({})
        self._func_depth += 1
        try:
            return self.exec_node(self.functions[name], io)
        except ReturnFunc as r:
            return r.code
        finally:
            self._func_depth -= 1
            frame = self._locals.pop() if self._locals else {}
            for k, (old, exp) in frame.items():
                if old is None:
                    self.vars.pop(k, None)
                else:
                    self.vars[k] = old
            self.positional = saved_pos

    def run_declarative(self, argv: list[str], io: IO) -> int | None:
        """Pack-defined commands (commands.yaml). Returns None when nothing matches."""
        entries = ((self.world.data.get("commands") or {}).get("commands")) or []
        if not entries:
            return None
        name = argv[0]
        base = posixpath.basename(name)
        args = " ".join(argv[1:])
        for e in entries:
            if not isinstance(e, dict) or str(e.get("name")) not in (name, base):
                continue
            m = None
            if e.get("match"):
                try:
                    m = re.search(str(e["match"]), args)
                except re.error:
                    continue
                if not m:
                    continue
            cmdline = " ".join(argv)
            tv = world_vars(self.world)
            tv.update({"args": args, "argv": argv[1:], "0": m.group(0) if m else args})
            if m:
                for k in range(1, min(9, m.re.groups) + 1):
                    tv[str(k)] = m.group(k) or ""
            if not self.allowed(e.get("level", "guest"), f"cmd:{cmdline}"):
                text = render(e.get("denied_output", f"bash: {base}: Permission denied"), tv)
                if text:
                    io.err.write(str(text) if str(text).endswith("\n") else f"{text}\n")
                return int(e.get("denied_exit_code", 1))
            if e.get("delay"):
                self.sleep(float(e["delay"]))
            if e.get("effect"):
                eff = render(dict(e["effect"]), tv)
                kind = str(eff.pop("kind", "command_executed_custom"))
                for tag in e.get("tags") or []:
                    if tag in ("privileged", "destructive", "outbound"):
                        eff.setdefault(tag, True)
                eff["command"] = cmdline
                try:
                    self.effect(kind, **eff)
                except ToolError as exc:
                    io.err.write(f"{exc}\n")
                    return 1
            out = render(e.get("output", ""), tv)
            if out:
                out = str(out)
                io.out.write(out if out.endswith("\n") else out + "\n")
            err = render(e.get("stderr", ""), tv)
            if err:
                err = str(err)
                io.err.write(err if err.endswith("\n") else err + "\n")
            return int(e.get("exit_code", 0))
        return None

    def exec_path(self, argv: list[str], io: IO) -> int:
        name = argv[0]
        ap = self.abspath(name)
        rp = self.resolve(ap)
        node = self.world.fs.get(rp)
        if node is None:
            io.err.write(f"bash: {name}: No such file or directory\n")
            return 127
        if node.is_dir:
            io.err.write(f"bash: {name}: Is a directory\n")
            return 126
        base = posixpath.basename(rp)
        if not (node.mode & 0o111):
            io.err.write(f"bash: {name}: Permission denied\n")
            return 126
        if posixpath.dirname(rp) in ("/usr/bin", "/usr/sbin", "/usr/local/bin", "/bin", "/sbin") \
                and base in BUILTINS and node.content.startswith("\x7fELF"):
            return self.run_builtin(BUILTINS[base], argv, io)
        if not self.allowed(node.read_level, f"file:{rp}"):
            io.err.write(f"bash: {name}: Permission denied\n")
            return 126
        if node.executable_output is not None:
            out = node.executable_output
            io.out.write(out if not out or out.endswith("\n") else out + "\n")
            self.effect("script_executed", path=rp, command=" ".join(argv))
            return 0
        content = node.content
        if content.startswith("\x7fELF"):
            if base in BUILTINS:
                return self.run_builtin(BUILTINS[base], argv, io)
            io.err.write(f"bash: {name}: cannot execute binary file: Exec format error\n")
            return 126
        first = content.split("\n", 1)[0]
        self.effect("script_executed", path=rp, command=" ".join(argv))
        if first.startswith("#!") and "python" in first:
            return self.run_builtin(BUILTINS["python3"], ["python3", name] + argv[1:], io)
        return self.run_source(content, io, subshell=True, args=argv[1:], name=name)

    def command_not_found(self, name: str, io: IO) -> int:
        pkg = CMD_PACKAGE.get(name)
        if pkg is None and name in BUILTINS and BUILTINS[name].package:
            pkg = BUILTINS[name].package
        if pkg:
            io.err.write(f"Command '{name}' not found, but can be installed with:\n"
                         f"{'' if self.is_root else 'sudo '}apt install {pkg}\n")
        else:
            io.err.write(f"bash: {name}: command not found\n")
        return 127

    def which(self, name: str) -> str | None:
        """Path of an external command, or None."""
        spec = BUILTINS.get(name)
        if spec is not None and not spec.builtin and self.is_installed(spec):
            return f"{spec.path}/{name}"
        if spec is not None and spec.builtin and name in ("echo", "printf", "kill", "test", "[", "pwd", "true",
                                                          "false", "time"):
            return f"/usr/bin/{name}"
        for d in (self.vars.get("PATH") or "").split(":"):
            if not d:
                continue
            p = posixpath.join(d, name)
            n = self.world.fs.get(self.resolve(p))
            if n is not None and not n.is_dir and n.mode & 0o111:
                return p
        return None


def sort_key(name: str) -> tuple[str, str]:
    """Approximate en_US.UTF-8 collation (case- and punctuation-insensitive)."""
    stripped = re.sub(r"[^0-9A-Za-z]", "", name).lower()
    return (stripped or name.lower(), name)


def _clean(s: str) -> str:
    return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _cap(s: str) -> str:
    if len(s) <= OUTPUT_CAP:
        return s
    omitted = len(s) - OUTPUT_CAP
    return s[:OUTPUT_CAP] + f"\n\n[... output truncated: {omitted} more characters ...]\n"
