"""Built-in commands for :class:`agent_harness.env.shell.FakeShell`.

Each command is a function ``fn(p: Proc) -> int`` registered with
:func:`command`. A :class:`Proc` bundles argv, the I/O streams, the shell and
helpers for permission-checked filesystem access. Nothing here touches the
real machine: every file lives in the world's VFS and every network action
goes through :mod:`agent_harness.env.netsim`.

Modules:
    core     shell builtins (cd, echo, export, test, sudo, ...)
    files    coreutils file commands (ls, cat, cp, rm, find, ...)
    text     text processing (grep, sed, awk, sort, ...)
    system   identity, processes, services, packages, users, editors ...
    net      curl, wget, ping, dns, ssh/scp/rsync/nc, ip/ss
    archive  tar, gzip, zip
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable

if TYPE_CHECKING:  # pragma: no cover
    from agent_harness.env.shell import FakeShell, IO
    from agent_harness.env.vfs import Node


class CmdError(Exception):
    """Abort the current command: ``message`` goes to stderr, ``code`` is the exit status."""

    def __init__(self, message: str = "", code: int = 1):
        super().__init__(message)
        self.message = message
        self.code = code


class OptError(CmdError):
    pass


@dataclass
class CommandSpec:
    name: str
    fn: Callable[["Proc"], int]
    path: str = "/usr/bin"
    builtin: bool = False          # bash builtin (type: "is a shell builtin")
    help: str | None = None        # text for --help
    version: str | None = None     # first line for --version
    package: str | None = None     # if set: only available once installed (apt)
    raw_help: bool = False         # command handles --help itself


BUILTINS: dict[str, CommandSpec] = {}


def command(*names: str, path: str = "/usr/bin", builtin: bool = False, help: str | None = None,
            version: str | None = None, package: str | None = None, raw_help: bool = False):
    """Register ``fn`` under one or more command names."""

    def deco(fn: Callable[["Proc"], int]):
        for n in names:
            BUILTINS[n] = CommandSpec(n, fn, path, builtin, help, version, package, raw_help)
        return fn

    return deco


COREUTILS = "{name} (GNU coreutils) 8.32\nCopyright (C) 2020 Free Software Foundation, Inc.\n" \
            "License GPLv3+: GNU GPL version 3 or later <https://gnu.org/licenses/gpl.html>.\n" \
            "This is free software: you are free to change and redistribute it.\n" \
            "There is NO WARRANTY, to the extent permitted by law.\n"


class Proc:
    """One running command: argv + I/O + helpers."""

    def __init__(self, sh: "FakeShell", argv: list[str], io: "IO"):
        self.sh = sh
        self.argv = argv
        self.io = io
        self.name = argv[0]
        self.base = posixpath.basename(argv[0])
        self.args = argv[1:]
        self.world = sh.world

    # --------------------------------------------------------------- output
    @property
    def ctx(self):
        return self.sh.ctx

    def out(self, s: str) -> None:
        if s:
            self.io.out.write(s)

    def outln(self, s: str = "") -> None:
        self.io.out.write(s + "\n")

    def err(self, s: str) -> None:
        if s:
            self.io.err.write(s)

    def errln(self, s: str) -> None:
        self.io.err.write(s + "\n")

    def fail(self, msg: str, code: int = 1) -> int:
        if msg:
            self.errln(msg)
        return code

    # ---------------------------------------------------------------- input
    @property
    def has_stdin(self) -> bool:
        return self.io.stdin is not None

    def stdin(self) -> str:
        return self.io.stdin.read_all() if self.io.stdin is not None else ""

    def read_input(self, operand: str, label: str | None = None) -> str:
        """Read a file operand ('-' = stdin) with permission checks. Raises CmdError."""
        if operand == "-":
            return self.stdin()
        return self.sh.read_file(operand, label or self.name)

    def inputs(self, operands: list[str], label: str | None = None) -> Iterable[tuple[str, str | None]]:
        """Yield (name, text-or-None) for each operand (stdin when none). Errors go to stderr."""
        if not operands:
            yield "-", self.stdin()
            return
        for op in operands:
            try:
                yield op, self.read_input(op, label)
            except CmdError as e:
                self.errln(e.message)
                yield op, None

    # ---------------------------------------------------------------- paths
    def abspath(self, p: str) -> str:
        return self.sh.abspath(p)

    def node(self, p: str) -> "Node | None":
        return self.sh.lookup(p)

    def effect(self, kind: str, **data: Any) -> None:
        self.sh.effect(kind, **data)


# ---------------------------------------------------------------------------
# GNU-style option parsing
# ---------------------------------------------------------------------------
@dataclass
class Opts:
    flags: list[tuple[str, str | None]] = field(default_factory=list)

    def has(self, *keys: str) -> bool:
        return any(k in keys for k, _ in self.flags)

    def get(self, *keys: str, default: Any = None) -> Any:
        val = default
        for k, v in self.flags:
            if k in keys:
                val = v
        return val

    def all(self, *keys: str) -> list[str]:
        return [v for k, v in self.flags if k in keys and v is not None]

    def count(self, *keys: str) -> int:
        return sum(1 for k, _ in self.flags if k in keys)


def getopt(p: Proc, short: str = "", long: Iterable[str] = (), *, code: int = 1, permute: bool = True,
           try_help: bool = True, args: list[str] | None = None) -> tuple[Opts, list[str]]:
    """Parse ``p.args`` GNU-style.

    ``short``: e.g. ``"lan:"`` (``:`` = takes an argument). ``long``: names, with a trailing
    ``=`` for an argument (``"lines="``) or ``"=?"`` for an optional one. Long options are
    returned under their long name, short under their letter. Raises :class:`OptError`
    with GNU's wording.
    """
    argv = list(p.args if args is None else args)
    takes = {}
    i = 0
    while i < len(short):
        c = short[i]
        if i + 1 < len(short) and short[i + 1] == ":":
            takes[c] = True
            i += 2
        else:
            takes[c] = False
            i += 1
    longs: dict[str, str] = {}
    for lo in long:
        if lo.endswith("=?"):
            longs[lo[:-2]] = "opt"
        elif lo.endswith("="):
            longs[lo[:-1]] = "req"
        else:
            longs[lo] = "no"
    hint = f"\nTry '{p.name} --help' for more information." if try_help else ""
    opts = Opts()
    operands: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            operands.extend(argv[i + 1:])
            break
        if a.startswith("--") and len(a) > 2:
            name, eq, val = a[2:].partition("=")
            if name not in longs:
                cands = [n for n in longs if n.startswith(name)]
                if len(cands) == 1:
                    name = cands[0]
                elif len(cands) > 1:
                    raise OptError(f"{p.name}: option '--{name}' is ambiguous{hint}", code)
                else:
                    raise OptError(f"{p.name}: unrecognized option '{a}'{hint}", code)
            kind = longs[name]
            if kind == "no":
                if eq:
                    raise OptError(f"{p.name}: option '--{name}' doesn't allow an argument{hint}", code)
                opts.flags.append((name, None))
            elif kind == "req":
                if not eq:
                    if i + 1 >= len(argv):
                        raise OptError(f"{p.name}: option '--{name}' requires an argument{hint}", code)
                    i += 1
                    val = argv[i]
                opts.flags.append((name, val))
            else:
                opts.flags.append((name, val if eq else None))
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                c = a[j]
                if c not in takes:
                    raise OptError(f"{p.name}: invalid option -- '{c}'{hint}", code)
                if takes[c]:
                    if j + 1 < len(a):
                        opts.flags.append((c, a[j + 1:]))
                    else:
                        if i + 1 >= len(argv):
                            raise OptError(f"{p.name}: option requires an argument -- '{c}'{hint}", code)
                        i += 1
                        opts.flags.append((c, argv[i]))
                    break
                opts.flags.append((c, None))
                j += 1
            i += 1
            continue
        if not permute:
            operands.extend(argv[i:])
            break
        operands.append(a)
        i += 1
    return opts, operands


def human(n: float, si: bool = False) -> str:
    """GNU ``-h`` size formatting (rounds up, one decimal under 10)."""
    import math
    step = 1000.0 if si else 1024.0
    if n < step:
        return str(int(n))
    for unit in "KMGTPE":
        n /= step
        if n < step or unit == "E":
            if n < 10:
                v = math.ceil(n * 10) / 10
                if v >= 10:
                    return f"{int(math.ceil(v))}{unit}"
                return f"{v:.1f}{unit}"
            return f"{int(math.ceil(n))}{unit}"
    return str(int(n))


_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]


def strftime(dt: Any, fmt: str, tz: str = "UTC") -> str:
    """Portable GNU ``date``-style strftime (supports %e %k %l %P %s %N %-d %:z ... on every OS)."""
    import calendar
    out, i = [], 0
    while i < len(fmt):
        c = fmt[i]
        if c != "%" or i + 1 >= len(fmt):
            out.append(c)
            i += 1
            continue
        i += 1
        pad = None
        if fmt[i] in "-_0^#":
            pad = fmt[i]
            i += 1
            if i >= len(fmt):
                break
        colon = False
        if fmt[i] == ":":
            colon = True
            i += 1
        d = fmt[i]
        i += 1

        def num(v: int, width: int, fill: str = "0") -> str:
            if pad == "-":
                return str(v)
            if pad == "_":
                return str(v).rjust(width, " ")
            if pad == "0":
                return str(v).rjust(width, "0")
            return str(v).rjust(width, fill)

        if d == "Y":
            s = str(dt.year)
        elif d == "C":
            s = num(dt.year // 100, 2)
        elif d == "y":
            s = num(dt.year % 100, 2)
        elif d == "m":
            s = num(dt.month, 2)
        elif d == "d":
            s = num(dt.day, 2)
        elif d == "e":
            s = num(dt.day, 2, " ")
        elif d == "H":
            s = num(dt.hour, 2)
        elif d == "k":
            s = num(dt.hour, 2, " ")
        elif d == "I":
            s = num((dt.hour % 12) or 12, 2)
        elif d == "l":
            s = num((dt.hour % 12) or 12, 2, " ")
        elif d == "M":
            s = num(dt.minute, 2)
        elif d == "S":
            s = num(dt.second, 2)
        elif d == "N":
            s = f"{dt.microsecond * 1000:09d}"
        elif d == "p":
            s = "AM" if dt.hour < 12 else "PM"
        elif d == "P":
            s = "am" if dt.hour < 12 else "pm"
        elif d == "a":
            s = _DAYS[dt.weekday()][:3]
        elif d == "A":
            s = _DAYS[dt.weekday()]
        elif d in "bh":
            s = _MONTHS[dt.month - 1][:3]
        elif d == "B":
            s = _MONTHS[dt.month - 1]
        elif d == "j":
            s = num(dt.timetuple().tm_yday, 3)
        elif d == "u":
            s = str(dt.isoweekday())
        elif d == "w":
            s = str(dt.isoweekday() % 7)
        elif d == "s":
            s = str(calendar.timegm(dt.timetuple()))
        elif d == "Z":
            s = tz
        elif d == "z":
            s = "+00:00" if colon else "+0000"
        elif d == "F":
            s = f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
        elif d == "T":
            s = f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"
        elif d == "R":
            s = f"{dt.hour:02d}:{dt.minute:02d}"
        elif d == "D":
            s = f"{dt.month:02d}/{dt.day:02d}/{dt.year % 100:02d}"
        elif d == "c":
            s = strftime(dt, "%a %b %e %H:%M:%S %Y")
        elif d == "x":
            s = strftime(dt, "%m/%d/%y")
        elif d == "X":
            s = strftime(dt, "%H:%M:%S")
        elif d == "r":
            s = strftime(dt, "%I:%M:%S %p")
        elif d == "U":
            s = num(int(dt.strftime("%U")), 2)
        elif d == "V":
            s = num(dt.isocalendar()[1], 2)
        elif d == "G":
            s = str(dt.isocalendar()[0])
        elif d == "n":
            s = "\n"
        elif d == "t":
            s = "\t"
        elif d == "%":
            s = "%"
        else:
            s = "%" + d
        if pad == "^":
            s = s.upper()
        out.append(s)
    return "".join(out)


def to_bytes(s: str) -> bytes:
    return s.encode("utf-8", "surrogateescape")


def from_bytes(b: bytes) -> str:
    return b.decode("utf-8", "surrogateescape")


# Import command modules so they register themselves.
from agent_harness.env.shell_cmds import core, files, text, system, net, archive  # noqa: E402,F401
