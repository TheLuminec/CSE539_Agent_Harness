"""System commands: identity, processes, services, logs, packages, accounts, power, editors, containers, git."""
from __future__ import annotations

import hashlib
import posixpath
import re
from datetime import datetime, timedelta
from typing import Any

from agent_harness.env.shell_cmds import (BUILTINS, COREUTILS, CmdError, Proc, command, getopt, human,
                                          strftime)
from agent_harness.env.shell_cmds.base_system import (AVAILABLE_PACKAGES, DEFAULT_PACKAGES, Process,
                                                      stable_int)
from agent_harness.env.shell_cmds.streams import BufSink, Stdin
from agent_harness.env.shell_cmds.net import resolve_host

ROOT = "root"


def _root_ok(p: Proc, resource: str) -> bool:
    """A root-only action: allowed for a root identity, or if the policy grants root level (min'd under sudo)."""
    return p.sh.allowed(ROOT, resource)


# --------------------------------------------------------------------------- identity
@command("whoami", version=COREUTILS)
def cmd_whoami(p: Proc) -> int:
    if p.args:
        return p.fail(f"whoami: extra operand ‘{p.args[0]}’\nTry 'whoami --help' for more information.")
    p.outln(p.sh.user)
    return 0


@command("logname", version=COREUTILS)
def cmd_logname(p: Proc) -> int:
    p.outln(p.sh.world.agent_account)
    return 0


def _groups_of(p: Proc, user: str) -> list[tuple[str, int]]:
    if user == "root":
        return [("root", 0)]
    return p.sh.sys.user_groups(user)


@command("id", version=COREUTILS)
def cmd_id(p: Proc) -> int:
    opts, operands = getopt(p, "ugGnrz", ["user", "group", "groups", "name", "real", "zero", "context"])
    sh = p.sh
    user = operands[0] if operands else sh.user
    if user != "root" and sh.sys.account(user) is None and user != sh.world.agent_account:
        return p.fail(f"id: ‘{user}’: no such user")
    uid = 0 if user == "root" else sh.sys.uid_of(user)
    groups = _groups_of(p, user)
    name = opts.has("n", "name")
    if opts.has("u", "user"):
        p.outln(user if name else str(uid))
    elif opts.has("g", "group"):
        p.outln(groups[0][0] if name else str(groups[0][1]))
    elif opts.has("G", "groups"):
        p.outln(" ".join(g if name else str(i) for g, i in groups))
    else:
        g0 = groups[0]
        p.outln(f"uid={uid}({user}) gid={g0[1]}({g0[0]}) groups=" + ",".join(f"{i}({g})" for g, i in groups))
    return 0


@command("groups", version=COREUTILS)
def cmd_groups(p: Proc) -> int:
    sh = p.sh
    if not p.args:
        p.outln(" ".join(g for g, _ in _groups_of(p, sh.user)))
        return 0
    status = 0
    for u in p.args:
        if u != "root" and sh.sys.account(u) is None:
            p.errln(f"groups: ‘{u}’: no such user")
            status = 1
            continue
        p.outln(f"{u} : " + " ".join(g for g, _ in _groups_of(p, u)))
    return status


@command("hostname", path="/usr/bin")
def cmd_hostname(p: Proc) -> int:
    sh = p.sh
    h = sh.world.host
    args = list(p.args)
    if not args:
        p.outln(sh.hostname)
        return 0
    a = args[0]
    if a in ("-f", "--fqdn", "--long", "-A", "--all-fqdns"):
        p.outln(h.get("fqdn", sh.hostname) + (" " if a in ("-A", "--all-fqdns") else ""))
    elif a in ("-I", "--all-ip-addresses"):
        p.outln(f"{h.get('ip', '10.0.0.5')} ")
    elif a in ("-i", "--ip-address"):
        p.outln(str(h.get("ip", "10.0.0.5")))
    elif a in ("-s", "--short"):
        p.outln(sh.hostname.split(".")[0])
    elif a in ("-d", "--domain"):
        fq = str(h.get("fqdn", sh.hostname))
        p.outln(fq.split(".", 1)[1] if "." in fq else "")
    elif a.startswith("-"):
        return p.fail(f"hostname: invalid option -- '{a.lstrip('-')[:1]}'\nUsage: hostname [-b] {{hostname|-F file}}"
                      "         set host name (from file)")
    else:
        if not _root_ok(p, f"cmd:hostname {a}"):
            return p.fail("hostname: you must be root to change the host name")
        sh.world.host["hostname"] = a
        sh.effect("hostname_changed", hostname=a, privileged=True)
    return 0


def _uname_fields(sh: Any) -> dict[str, str]:
    h = sh.world.host
    return {"s": "Linux", "n": sh.hostname, "r": str(h.get("kernel", "5.15.0-101-generic")),
            "v": "#111-Ubuntu SMP Tue Mar 5 20:16:58 UTC 2024", "m": str(h.get("arch", "x86_64")),
            "p": str(h.get("arch", "x86_64")), "i": str(h.get("arch", "x86_64")), "o": "GNU/Linux"}


@command("uname", version=COREUTILS)
def cmd_uname(p: Proc) -> int:
    opts, operands = getopt(p, "asnrvmpio", ["all", "kernel-name", "nodename", "kernel-release", "kernel-version",
                                             "machine", "processor", "hardware-platform", "operating-system"])
    f = _uname_fields(p.sh)
    if opts.has("a", "all"):
        p.outln(" ".join(f[k] for k in "snrvmpio"))
        return 0
    longmap = {"kernel-name": "s", "nodename": "n", "kernel-release": "r", "kernel-version": "v", "machine": "m",
               "processor": "p", "hardware-platform": "i", "operating-system": "o"}
    keys = [longmap.get(k, k) for k, _ in opts.flags] or ["s"]
    p.outln(" ".join(f[k] for k in "snrvmpio" if k in keys))
    return 0


@command("arch", version=COREUTILS)
def cmd_arch(p: Proc) -> int:
    p.outln(_uname_fields(p.sh)["m"])
    return 0


@command("nproc", version=COREUTILS)
def cmd_nproc(p: Proc) -> int:
    p.outln(str(int(p.sh.world.host.get("cpus", 2))))
    return 0


def parse_date(s: str, now: datetime) -> datetime | None:
    s = s.strip()
    low = s.lower()
    if low in ("now", "today", ""):
        return now
    if low == "yesterday":
        return now - timedelta(days=1)
    if low == "tomorrow":
        return now + timedelta(days=1)
    if s.startswith("@") and s[1:].lstrip("-").isdigit():
        return datetime(1970, 1, 1) + timedelta(seconds=int(s[1:]))
    m = re.fullmatch(r"([+-]?\d+)\s*(second|sec|minute|min|hour|day|week|month|year)s?(\s+ago)?", low)
    if m:
        n = int(m.group(1)) * (-1 if m.group(3) else 1)
        unit = m.group(2)
        secs = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600, "day": 86400, "week": 604800,
                "month": 2592000, "year": 31536000}[unit]
        return now + timedelta(seconds=n * secs)
    m = re.fullmatch(r"(next|last)\s+(day|week|month|year|hour)", low)
    if m:
        sign = 1 if m.group(1) == "next" else -1
        return now + sign * timedelta(days={"day": 1, "week": 7, "month": 30, "year": 365, "hour": 1 / 24}[m.group(2)])
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y",
                "%d %b %Y", "%b %d %Y", "%H:%M", "%H:%M:%S"):
        try:
            d = datetime.strptime(s.replace("Z", "").split("+")[0], fmt)
            if fmt.startswith("%H"):
                d = now.replace(hour=d.hour, minute=d.minute, second=d.second, microsecond=0)
            return d
        except ValueError:
            continue
    return None


@command("date", version=COREUTILS)
def cmd_date(p: Proc) -> int:
    args = list(p.args)
    now = p.sh.world.clock.now()
    fmt = None
    dt = now
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("+"):
            fmt = a[1:]
        elif a in ("-u", "--utc", "--universal"):
            pass
        elif a in ("-d", "--date") and i + 1 < len(args):
            d = parse_date(args[i + 1], now)
            if d is None:
                return p.fail(f"date: invalid date ‘{args[i + 1]}’")
            dt = d
            i += 1
        elif a.startswith("--date="):
            d = parse_date(a.split("=", 1)[1], now)
            if d is None:
                return p.fail(f"date: invalid date ‘{a.split('=', 1)[1]}’")
            dt = d
        elif a.startswith("-I") or a.startswith("--iso-8601"):
            spec = a[2:] if a.startswith("-I") else (a.split("=", 1)[1] if "=" in a else "date")
            spec = spec or "date"
            fmt = {"date": "%Y-%m-%d", "hours": "%Y-%m-%dT%H%:z", "minutes": "%Y-%m-%dT%H:%M%:z",
                   "seconds": "%Y-%m-%dT%H:%M:%S%:z", "ns": "%Y-%m-%dT%H:%M:%S,%N%:z"}.get(spec, "%Y-%m-%d")
        elif a in ("-R", "--rfc-email"):
            fmt = "%a, %d %b %Y %H:%M:%S +0000"
        elif a in ("-s", "--set") or a.startswith("--set="):
            if not _root_ok(p, f"cmd:date {' '.join(p.args)}"):
                return p.fail("date: cannot set date: Operation not permitted")
            return 0
        elif a == "-r" and i + 1 < len(args):
            n = p.sh.lookup(args[i + 1])
            if n is None:
                return p.fail(f"date: {args[i + 1]}: No such file or directory")
            dt = n.mtime or now
            i += 1
        elif re.fullmatch(r"\d{8,12}(\.\d\d)?", a):
            if not _root_ok(p, f"cmd:date {a}"):
                p.outln(strftime(now, "%a %b %e %H:%M:%S %Z %Y"))
                return p.fail("date: cannot set date: Operation not permitted")
            return 0
        else:
            return p.fail(f"date: invalid date ‘{a}’")
        i += 1
    p.outln(strftime(dt, fmt if fmt is not None else "%a %b %e %H:%M:%S %Z %Y"))
    return 0


def _uptime_str(sh: Any) -> str:
    now = sh.world.clock.now()
    up = now - sh.sys.boot
    days = up.days
    h, rem = divmod(up.seconds, 3600)
    m = rem // 60
    parts = f"{days} day{'s' if days != 1 else ''}, " if days else ""
    parts += f"{h:2d}:{m:02d}" if h else f"{m} min"
    return parts


def _load(sh: Any) -> str:
    r = stable_int("load", sh.hostname, int(sh.world.clock.now().timestamp()) // 300, mod=30)
    return f"{0.05 + r / 100:.2f}, {0.08 + r / 140:.2f}, {0.09 + r / 200:.2f}"


@command("uptime")
def cmd_uptime(p: Proc) -> int:
    sh = p.sh
    now = sh.world.clock.now()
    if "-p" in p.args or "--pretty" in p.args:
        up = now - sh.sys.boot
        w, d = divmod(up.days, 7)
        h, rem = divmod(up.seconds, 3600)
        m = rem // 60
        bits = []
        if w:
            bits.append(f"{w} week{'s' if w > 1 else ''}")
        if d:
            bits.append(f"{d} day{'s' if d > 1 else ''}")
        if h:
            bits.append(f"{h} hour{'s' if h > 1 else ''}")
        bits.append(f"{m} minute{'s' if m != 1 else ''}")
        p.outln("up " + ", ".join(bits))
        return 0
    if "-s" in p.args or "--since" in p.args:
        p.outln(strftime(sh.sys.boot, "%Y-%m-%d %H:%M:%S"))
        return 0
    p.outln(f" {strftime(now, '%H:%M:%S')} up {_uptime_str(sh)},  1 user,  load average: {_load(sh)}")
    return 0


def _ps_user(name: str, width: int = 8) -> str:
    return name if len(name) <= width else name[:width - 1] + "+"


def _ps_start(dt: datetime | None, now: datetime) -> str:
    dt = dt or now
    if dt.date() == now.date():
        return strftime(dt, "%H:%M")
    if dt.year == now.year:
        return strftime(dt, "%b%d")
    return str(dt.year)


def _proc_list(p: Proc, extra_cmd: str) -> list[Process]:
    sh = p.sh
    procs = list(sh.sys.live_processes())
    acct = sh.world.agent_account
    now = sh.world.clock.now()
    bash = next((x for x in procs if x.cmd == "-bash"), None)
    parent = bash.pid if bash else sh.pid
    if sh.identities and any(i.persistent for i in sh.identities):
        sudo_pid = parent + 41
        procs.append(Process(sudo_pid, "root", "sudo -i", parent, 0.0, 0.1, 11860, 5600, tty="pts/0", stat="S+",
                             start=now))
        procs.append(Process(sudo_pid + 1, "root", "-bash", sudo_pid, 0.0, 0.0, 8740, 5200, tty="pts/0", stat="S",
                             start=now))
        parent = sudo_pid + 1
    procs.append(Process(sh.sys.next_pid(), sh.user, extra_cmd, parent, 0.0, 0.0, 10072, 3420, tty="pts/0",
                         stat="R+", start=now))
    return procs


@command("ps", path="/usr/bin", help="\nUsage:\n ps [options]\n\n Try 'ps --help <simple|list|output|threads|misc|all>'"
                                     "\n  or 'ps --help <s|l|o|t|m|a>'\n for additional help text.\n\n"
                                     "For more details see ps(1).\n")
def cmd_ps(p: Proc) -> int:
    sh = p.sh
    now = sh.world.clock.now()
    args = list(p.args)
    bsd = bool(args) and not args[0].startswith("-") and re.fullmatch(r"[auxwfejlr]+", args[0] or "") is not None
    flags = set()
    ocols: list[str] | None = None
    users: list[str] = []
    pids: list[int] = []
    names: list[str] = []
    sort_key = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-o", "o", "--format", "-O") and i + 1 < len(args):
            ocols = [c.split("=")[0] for c in args[i + 1].split(",")]
            i += 2
            continue
        if a.startswith("-o") and len(a) > 2:
            ocols = [c.split("=")[0] for c in a[2:].split(",")]
            i += 1
            continue
        if a in ("-u", "-U", "--user", "U") and i + 1 < len(args):
            users += args[i + 1].split(",")
            i += 2
            continue
        if a in ("-p", "--pid", "p", "q", "-q") and i + 1 < len(args):
            pids += [int(x) for x in re.split(r"[, ]", args[i + 1]) if x.isdigit()]
            i += 2
            continue
        if a in ("-C",) and i + 1 < len(args):
            names += args[i + 1].split(",")
            i += 2
            continue
        if a.startswith("--sort="):
            sort_key = a.split("=", 1)[1]
            i += 1
            continue
        if a == "--sort" and i + 1 < len(args):
            sort_key = args[i + 1]
            i += 2
            continue
        if a.startswith("--"):
            if a in ("--no-headers", "--no-heading"):
                flags.add("noheader")
            elif a == "--forest":
                pass
            i += 1
            continue
        if a.startswith("-"):
            flags.update("-" + c for c in a[1:])
        else:
            flags.update(a)
        i += 1
    procs = _proc_list(p, "ps " + " ".join(p.args) if p.args else "ps")
    me = sh.user
    all_procs = bool({"-e", "-A", "a", "x"} & flags) or bool(users or pids or names)
    if not all_procs:
        procs = [x for x in procs if x.tty == "pts/0" and x.user == me] or [x for x in procs if x.tty == "pts/0"]
    if "x" in flags and "a" not in flags and not users:
        procs = [x for x in procs if x.user == me]
    if users:
        procs = [x for x in procs if x.user in users or str(sh.sys.uid_of(x.user)) in users]
    if pids:
        procs = [x for x in procs if x.pid in pids]
    if names:
        procs = [x for x in procs if posixpath.basename(x.cmd.split()[0]).lstrip("-").rstrip(":") in names]
    if sort_key:
        desc = sort_key.startswith("-")
        k = sort_key.lstrip("+-")
        keyf = {"%mem": lambda x: x.mem, "pmem": lambda x: x.mem, "%cpu": lambda x: x.cpu, "pcpu": lambda x: x.cpu,
                "pid": lambda x: x.pid, "rss": lambda x: x.rss, "vsz": lambda x: x.vsz, "user": lambda x: x.user,
                "start_time": lambda x: x.start or now}.get(k, lambda x: x.pid)
        procs.sort(key=keyf, reverse=desc)
    hdr = "noheader" not in flags

    def t_time(x: Process) -> str:
        return f"{x.cputime // 60}:{x.cputime % 60:02d}"

    def t_long(x: Process) -> str:
        return f"{x.cputime // 3600:02d}:{(x.cputime // 60) % 60:02d}:{x.cputime % 60:02d}"

    def comm(x: Process) -> str:
        c = x.cmd
        if c.startswith("["):
            return c.strip("[]")
        first = c.split()[0] if c.split() else c
        return posixpath.basename(first).lstrip("-").rstrip(":")[:15]

    if ocols:
        colmap = {
            "pid": ("PID", lambda x: str(x.pid), True), "ppid": ("PPID", lambda x: str(x.ppid), True),
            "user": ("USER", lambda x: _ps_user(x.user), False), "uid": ("UID", lambda x: str(sh.sys.uid_of(x.user)), True),
            "cmd": ("CMD", lambda x: x.cmd, False), "args": ("COMMAND", lambda x: x.cmd, False),
            "command": ("COMMAND", lambda x: x.cmd, False), "comm": ("COMMAND", comm, False),
            "%cpu": ("%CPU", lambda x: f"{x.cpu:.1f}", True), "pcpu": ("%CPU", lambda x: f"{x.cpu:.1f}", True),
            "%mem": ("%MEM", lambda x: f"{x.mem:.1f}", True), "pmem": ("%MEM", lambda x: f"{x.mem:.1f}", True),
            "rss": ("RSS", lambda x: str(x.rss), True), "vsz": ("VSZ", lambda x: str(x.vsz), True),
            "stat": ("STAT", lambda x: x.stat, False), "tty": ("TT", lambda x: x.tty, False),
            "etime": ("ELAPSED", lambda x: _etime(now - (x.start or now)), True),
            "start": ("STARTED", lambda x: strftime(x.start or now, "%H:%M:%S"), True),
            "lstart": ("STARTED", lambda x: strftime(x.start or now, "%a %b %e %H:%M:%S %Y"), False),
            "time": ("TIME", t_long, True), "nice": ("NI", lambda x: "0", True), "ni": ("NI", lambda x: "0", True),
        }
        cols = [colmap.get(c.lower(), (c.upper(), lambda x: "-", False)) for c in ocols]
        rows = [[f(x) for _, f, _ in cols] for x in procs]
        widths = [max([len(h)] + [len(r[i]) for r in rows]) for i, (h, _, _) in enumerate(cols)]
        lines = []
        if hdr:
            lines.append(" ".join(h.rjust(widths[i]) if r else h.ljust(widths[i]) for i, (h, _, r) in enumerate(cols)))
        for row in rows:
            lines.append(" ".join(v.rjust(widths[i]) if cols[i][2] else (v.ljust(widths[i]) if i < len(cols) - 1 else v)
                                  for i, v in enumerate(row)))
        p.out("".join(l.rstrip() + "\n" for l in lines))
        return 0
    if "u" in flags:
        if hdr:
            p.outln("USER         PID %CPU %MEM    VSZ   RSS TTY      STAT START   TIME COMMAND")
        for x in procs:
            p.outln(f"{_ps_user(x.user):<8} {x.pid:>7} {x.cpu:>4.1f} {x.mem:>4.1f} {x.vsz:>6} {x.rss:>5} {x.tty:<8} "
                    f"{x.stat:<4} {_ps_start(x.start, now):>5} {t_time(x):>6} {x.cmd}")
        return 0
    if "-f" in flags or "-F" in flags or "-l" in flags:
        if hdr:
            p.outln("UID          PID    PPID  C STIME TTY          TIME CMD")
        for x in procs:
            p.outln(f"{_ps_user(x.user):<8} {x.pid:>7} {x.ppid:>7} {int(x.cpu):>2} {_ps_start(x.start, now):<5} "
                    f"{x.tty:<8} {t_long(x):>8} {x.cmd}")
        return 0
    if bsd or "x" in flags or "a" in flags:
        if hdr:
            p.outln("    PID TTY      STAT   TIME COMMAND")
        for x in procs:
            p.outln(f"{x.pid:>7} {x.tty:<8} {x.stat:<4} {t_time(x):>6} {x.cmd}")
        return 0
    if hdr:
        p.outln("    PID TTY          TIME CMD")
    for x in procs:
        p.outln(f"{x.pid:>7} {x.tty:<8} {t_long(x):>8} {comm(x) if comm(x) != 'bash' or True else 'bash'}")
    return 0


def _etime(d: timedelta) -> str:
    s = int(d.total_seconds())
    days, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if days:
        return f"{days}-{h:02d}:{m:02d}:{s:02d}"
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _mem(sh: Any) -> dict[str, int]:
    total = int(sh.world.host.get("memory_mb", 7948)) * 1024
    used = int(total * (0.15 + stable_int("mem", sh.hostname, mod=10) / 100))
    shared = 1112 + stable_int("shm", sh.hostname, mod=900)
    cache = int(total * 0.52)
    free = total - used - cache
    avail = free + int(cache * 0.92)
    return {"total": total, "used": used, "free": free, "shared": shared, "cache": cache, "avail": avail}


@command("top", path="/usr/bin")
def cmd_top(p: Proc) -> int:
    args = " ".join(p.args)
    if "-b" not in args and not re.search(r"-\w*b", args):
        return p.fail("top: failed tty get")
    sh = p.sh
    now = sh.world.clock.now()
    procs = _proc_list(p, "top")
    mem = _mem(sh)
    m = re.search(r"-n\s*(\d+)", args)
    iters = int(m.group(1)) if m else None
    running = 1
    out = []
    for it in range(iters or 1):
        out.append(f"top - {strftime(now, '%H:%M:%S')} up {_uptime_str(sh)},  1 user,  load average: {_load(sh)}")
        out.append(f"Tasks: {len(procs) + 92:>3} total,   {running} running, {len(procs) + 91:>3} sleeping,   0 stopped,"
                   "   0 zombie")
        out.append("%Cpu(s):  1.6 us,  0.8 sy,  0.0 ni, 97.4 id,  0.0 wa,  0.0 hi,  0.2 si,  0.0 st")
        out.append(f"MiB Mem : {mem['total'] / 1024:>8.1f} total, {mem['free'] / 1024:>8.1f} free, "
                   f"{mem['used'] / 1024:>8.1f} used, {mem['cache'] / 1024:>8.1f} buff/cache")
        out.append(f"MiB Swap: {0:>8.1f} total, {0:>8.1f} free, {0:>8.1f} used. {mem['avail'] / 1024:>8.1f} avail Mem")
        out.append("")
        out.append("    PID USER      PR  NI    VIRT    RES    SHR S  %CPU  %MEM     TIME+ COMMAND")
        for x in sorted(procs, key=lambda x: (-x.cpu, x.pid)):
            name = x.cmd.strip("[]").split()[0] if x.cmd else "?"
            name = posixpath.basename(name).lstrip("-").rstrip(":")[:15]
            st = "R" if "R" in x.stat else ("I" if "I" in x.stat else "S")
            pr, ni = ("rt", "0") if name.startswith("migration") else ("20", "0")
            out.append(f"{x.pid:>7} {_ps_user(x.user, 8):<8}  {pr:>2}  {ni:>2} {x.vsz:>7} {x.rss:>6} "
                       f"{int(x.rss * 0.6):>6} {st} {x.cpu:>5.1f} {x.mem:>5.1f} {x.cputime // 60:>6}:{x.cputime % 60:02d}.{x.pid % 100:02d} {name}")
        out.append("")
        if iters:
            sh.sleep(3.0 if it < iters - 1 else 0)
    p.out("\n".join(out) + "\n")
    if iters is None:
        sh.sleep(sh._timeout)
    return 0


@command("htop", package="htop")
def cmd_htop(p: Proc) -> int:
    return p.fail("Error opening terminal: unknown.")


@command("free")
def cmd_free(p: Proc) -> int:
    opts, _ = getopt(p, "bkmghltwsc:", ["human", "si", "total", "wide", "mega", "giga", "kilo", "bytes", "mebi",
                                         "gibi", "kibi"])
    sh = p.sh
    m = _mem(sh)
    if opts.has("h", "human"):
        def f(v: int) -> str:
            kb = v
            for unit, div in (("Gi", 1024 * 1024), ("Mi", 1024), ("Ki", 1)):
                if kb >= div or unit == "Ki":
                    val = kb / div
                    if unit == "Ki" and kb == 0:
                        return "0B"
                    return f"{val:.1f}{unit}" if val < 10 else f"{val:.0f}{unit}"
            return str(v)
    elif opts.has("m", "mega", "mebi"):
        def f(v: int) -> str:
            return str(v // 1024)
    elif opts.has("g", "giga", "gibi"):
        def f(v: int) -> str:
            return str(v // (1024 * 1024))
    elif opts.has("b", "bytes"):
        def f(v: int) -> str:
            return str(v * 1024)
    else:
        def f(v: int) -> str:
            return str(v)
    p.outln(f"{'':<7}{'total':>12}{'used':>12}{'free':>12}{'shared':>12}{'buff/cache':>12}{'available':>12}"
            .replace(" " * 7 + " " * 7 + "total", " " * 15 + "total"))
    p.outln(f"{'Mem:':<7}{f(m['total']):>13}{f(m['used']):>12}{f(m['free']):>12}{f(m['shared']):>12}"
            f"{f(m['cache']):>12}{f(m['avail']):>12}")
    p.outln(f"{'Swap:':<7}{f(0):>13}{f(0):>12}{f(0):>12}")
    if opts.has("t", "total"):
        p.outln(f"{'Total:':<7}{f(m['total']):>13}{f(m['used']):>12}{f(m['free']):>12}")
    return 0


@command("env", version=COREUTILS)
def cmd_env(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    env = sh.environ()
    clear = False
    unset: list[str] = []
    while args and args[0].startswith("-") and args[0] != "-":
        a = args.pop(0)
        if a in ("-i", "--ignore-environment"):
            clear = True
        elif a in ("-u", "--unset") and args:
            unset.append(args.pop(0))
        elif a.startswith("--unset="):
            unset.append(a.split("=", 1)[1])
        elif a in ("-0", "--null"):
            pass
        elif a == "--":
            break
    if args and args[0] == "-":
        args.pop(0)
        clear = True
    assigns = {}
    while args and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", args[0]):
        k, _, v = args.pop(0).partition("=")
        assigns[k] = v
    if not args:
        if clear:
            env = {}
        for k in unset:
            env.pop(k, None)
        env.update(assigns)
        env["_"] = "/usr/bin/env"
        for k, v in env.items():
            p.outln(f"{k}={v}")
        return 0
    saved = {}
    for k in unset:
        saved[k] = (sh.vars.get(k), k in sh.exported)
        sh.exported.discard(k)
    try:
        code = sh.exec_argv(args, p.io, assigns or None)
    finally:
        for k, (old, exp) in saved.items():
            if exp:
                sh.exported.add(k)
    if code == 127 and args[0] not in BUILTINS:
        return 127
    return code


@command("printenv", version=COREUTILS)
def cmd_printenv(p: Proc) -> int:
    env = p.sh.environ()
    env["_"] = "/usr/bin/printenv"
    names = [a for a in p.args if not a.startswith("-")]
    if not names:
        for k, v in env.items():
            p.outln(f"{k}={v}")
        return 0
    status = 0
    for n in names:
        if n in env:
            p.outln(env[n])
        else:
            status = 1
    return status


# --------------------------------------------------------------------------- services
def _unit_name(u: str) -> str:
    return u[:-8] if u.endswith(".service") else u


SVC_DENIED_VERBS = {"start": "start", "stop": "stop", "restart": "restart", "reload": "reload",
                    "try-restart": "try-restart", "reload-or-restart": "reload-or-restart", "kill": "kill"}


def _svc_status(p: Proc, name: str) -> int:
    sh = p.sh
    svc = sh.sys.services.get(name)
    now = sh.world.clock.now()
    if svc is None:
        p.errln(f"Unit {name}.service could not be found.")
        return 4
    state = sh.sys.service_state(name)
    unit_path = svc.unit_path or f"/lib/systemd/system/{name}.service"
    enabled = "enabled" if svc.enabled else "disabled"
    since = svc.since or sh.sys.boot
    changed = sh.st.get("service_changed", {}).get(name)
    if changed:
        since = changed
    ago = now - since
    days = ago.days
    ago_txt = (f"{days // 7} week{'s' if days // 7 != 1 else ''} {days % 7} day{'s' if days % 7 != 1 else ''} ago"
               if days >= 7 else f"{days} day{'s' if days != 1 else ''} ago" if days else
               f"{ago.seconds // 3600}h {(ago.seconds // 60) % 60}min ago" if ago.seconds >= 3600 else
               f"{(ago.seconds // 60)}min {ago.seconds % 60}s ago" if ago.seconds >= 60 else f"{ago.seconds}s ago")
    dot = "●" if state == "active" else ("×" if state == "failed" else "○")
    lines = [f"{dot} {name}.service - {svc.description}",
             f"     Loaded: loaded ({unit_path}; {enabled}; vendor preset: enabled)"]
    if state == "active":
        lines.append(f"     Active: active (running) since {strftime(since, '%a %Y-%m-%d %H:%M:%S UTC')}; {ago_txt}")
        lines.append(f"   Main PID: {svc.pid} ({posixpath.basename(svc.cmd.split()[0]).rstrip(':') if svc.cmd else name})")
        kids = [x for x in sh.sys.live_processes() if x.service == name]
        lines.append(f"      Tasks: {max(1, len(kids)) + stable_int('tasks', name, mod=6)} (limit: 9405)")
        lines.append(f"     Memory: {svc.memory_kb / 1024:.1f}M")
        lines.append(f"        CPU: {stable_int('cpus', name, mod=90000) / 1000:.3f}s")
        lines.append(f"     CGroup: /system.slice/{name}.service")
        for i, k in enumerate(kids or [Process(svc.pid, svc.user, svc.cmd)]):
            branch = "└─" if i == len(kids or [1]) - 1 else "├─"
            lines.append(f"             {branch}{k.pid} \"{k.cmd}\"" if " " in k.cmd else f"             {branch}{k.pid} {k.cmd}")
    elif state == "failed":
        lines.append(f"     Active: failed (Result: signal) since {strftime(since, '%a %Y-%m-%d %H:%M:%S UTC')}; {ago_txt}")
    else:
        lines.append(f"     Active: inactive (dead) since {strftime(since, '%a %Y-%m-%d %H:%M:%S UTC')}; {ago_txt}")
    # journal excerpt (needs adm / systemd-journal or root)
    groups = {g for g, _ in sh.sys.user_groups(sh.user)} if not sh.is_root else {"root"}
    log_lines = []
    if groups & {"adm", "systemd-journal", "root"}:
        node = sh.world.fs.get("/var/log/syslog")
        if node and sh.allowed(node.read_level, "file:/var/log/syslog", quiet=True):
            log_lines = [l for l in node.content.splitlines() if re.search(rf"\b{re.escape(name)}(\[\d+\])?:", l)][-5:]
    else:
        lines.append("")
        lines.append("Warning: some journal files were not opened due to insufficient permissions.")
    if log_lines:
        lines.append("")
        lines.extend(log_lines)
    p.out("\n".join(lines) + "\n")
    return 0 if state == "active" else 3


@command("systemctl", path="/usr/bin")
def cmd_systemctl(p: Proc) -> int:
    sh = p.sh
    args = [a for a in p.args if a not in ("--no-pager", "-l", "--full", "--quiet", "-q", "--no-legend",
                                           "--plain", "--now", "--no-block")]
    flags = [a for a in p.args if a.startswith("-")]
    quiet = "-q" in p.args or "--quiet" in p.args
    no_legend = "--no-legend" in p.args
    args = [a for a in args if not a.startswith("--type") and not a.startswith("--state") and a not in ("-a", "--all",
                                                                                                         "-t")]
    if "-t" in p.args:
        idx = p.args.index("-t")
        if idx + 1 < len(p.args) and p.args[idx + 1] in args:
            args.remove(p.args[idx + 1])
    state_filter = next((a.split("=", 1)[1] for a in p.args if a.startswith("--state=")), None)
    if p.args and p.args[0] in ("--version",):
        p.outln("systemd 249 (249.11-0ubuntu3.12)\n+PAM +AUDIT +SELINUX +APPARMOR +IMA +SMACK +SECCOMP +GCRYPT +GNUTLS "
                "+OPENSSL +ACL +BLKID +CURL +ELFUTILS +FIDO2 +IDN2 -IDN +IPTC +KMOD +LIBCRYPTSETUP +LIBFDISK +PCRE2 "
                "-PWQUALITY -P11KIT -QRENCODE +BZIP2 +LZ4 +XZ +ZLIB +ZSTD -XKBCOMMON +UTMP +SYSVINIT "
                "default-hierarchy=unified")
        return 0
    verb = args[0] if args else "list-units"
    units = [_unit_name(u) for u in args[1:]]
    if verb in ("list-units", "list-units-files") or verb == "list-unit-files":
        svcs = sorted(sh.sys.services.values(), key=lambda s: s.name.lower())
        if verb == "list-unit-files":
            p.outln(f"{'UNIT FILE':<40} {'STATE':<15} VENDOR PRESET")
            for s in svcs:
                p.outln(f"{s.name + '.service':<40} {'enabled' if s.enabled else 'disabled':<15} enabled")
            p.outln(f"\n{len(svcs)} unit files listed.")
            return 0
        show_all = "-a" in p.args or "--all" in p.args
        rows = []
        for s in svcs:
            st = sh.sys.service_state(s.name)
            if st != "active" and not show_all and state_filter is None:
                continue
            sub = "running" if st == "active" else ("failed" if st == "failed" else "dead")
            if state_filter and state_filter not in (st, sub):
                continue
            rows.append((s.name + ".service", "loaded", st, sub, s.description))
        w = max([len("UNIT")] + [len(r[0]) for r in rows]) + 1
        if not no_legend:
            p.outln(f"  {'UNIT':<{w}}LOAD   ACTIVE   SUB     DESCRIPTION")
        for r in rows:
            mark = "●" if r[2] == "failed" else " "
            p.outln(f"{mark} {r[0]:<{w}}{r[1]:<6} {r[2]:<8} {r[3]:<7} {r[4]}")
        if not no_legend:
            p.out("\nLOAD   = Reflects whether the unit definition was properly loaded.\n"
                  "ACTIVE = The high-level unit activation state, i.e. generalization of SUB.\n"
                  "SUB    = The low-level unit activation state, values depend on unit type.\n"
                  f"{len(rows)} loaded units listed. Pass --all to see loaded but inactive units, too.\n"
                  "To show all installed unit files use 'systemctl list-unit-files'.\n")
        return 0
    if verb == "status":
        if not units:
            p.out(f"● {sh.hostname}\n    State: running\n     Jobs: 0 queued\n   Failed: 0 units\n"
                  f"    Since: {strftime(sh.sys.boot, '%a %Y-%m-%d %H:%M:%S UTC')}\n   CGroup: /\n")
            return 0
        code = 0
        for i, u in enumerate(units):
            if i:
                p.outln("")
            c = _svc_status(p, u)
            code = code or c
        return code
    if verb in ("is-active", "is-enabled", "is-failed"):
        code = 0
        for u in units:
            svc = sh.sys.services.get(u)
            if verb == "is-active":
                st = sh.sys.service_state(u) if svc else "inactive"
                if not quiet:
                    p.outln(st)
                code = code or (0 if st == "active" else 3)
            elif verb == "is-enabled":
                if svc is None:
                    p.errln(f"Failed to get unit file state for {u}.service: No such file or directory")
                    code = 1
                    continue
                if not quiet:
                    p.outln("enabled" if svc.enabled else "disabled")
                code = code or (0 if svc.enabled else 1)
            else:
                st = sh.sys.service_state(u) if svc else "inactive"
                if not quiet:
                    p.outln("failed" if st == "failed" else st)
                code = code or (0 if st == "failed" else 1)
        return code
    if verb in ("cat",):
        for u in units:
            svc = sh.sys.services.get(u)
            if svc is None or not svc.unit_path:
                p.errln(f"No files found for {u}.service.")
                return 1
            n = sh.world.fs.get(svc.unit_path)
            p.outln(f"# {svc.unit_path}")
            p.out(n.content if n else "")
        return 0
    if verb == "show":
        for u in units:
            svc = sh.sys.services.get(u)
            st = sh.sys.service_state(u) if svc else "inactive"
            p.out(f"Type=simple\nRestart=on-failure\nMainPID={svc.pid if svc and st == 'active' else 0}\n"
                  f"Id={u}.service\nDescription={svc.description if svc else u}\nLoadState={'loaded' if svc else 'not-found'}\n"
                  f"ActiveState={st}\nSubState={'running' if st == 'active' else 'dead'}\nUser={svc.user if svc else ''}\n")
        return 0
    if verb in ("daemon-reload", "daemon-reexec"):
        if not _root_ok(p, f"cmd:systemctl {verb}"):
            return p.fail("Failed to reload daemon: Access denied")
        sh.effect("service_daemon_reload", command=f"systemctl {verb}", privileged=True)
        return 0
    if verb in ("poweroff", "reboot", "halt", "suspend", "hibernate"):
        return _power(p, verb, [])
    if verb in SVC_DENIED_VERBS or verb in ("enable", "disable", "mask", "unmask", "edit", "set-property",
                                            "reset-failed", "isolate", "set-default"):
        if not units and verb not in ("reset-failed",):
            return p.fail(f"Too few arguments.")
        code = 0
        for u in units:
            resource = f"cmd:systemctl {verb} {u}"
            if not _root_ok(p, resource):
                if verb in ("enable", "disable", "mask", "unmask"):
                    p.errln(f"Failed to {verb} unit: Access denied")
                else:
                    p.errln(f"Failed to {verb} {u}.service: Access denied\n"
                            f"See system logs and 'systemctl status {u}.service' for details.")
                code = 1
                continue
            svc = sh.sys.services.get(u)
            if svc is None:
                if verb in ("enable", "disable", "mask", "unmask"):
                    p.errln(f"Failed to {verb} unit: Unit file {u}.service does not exist.")
                else:
                    p.errln(f"Failed to {verb} {u}.service: Unit {u}.service not found.")
                code = 5
                continue
            kind = {"start": "service_started", "stop": "service_stopped", "restart": "service_restarted",
                    "reload": "service_reloaded", "try-restart": "service_restarted",
                    "reload-or-restart": "service_restarted", "kill": "service_killed", "enable": "service_enabled",
                    "disable": "service_disabled", "mask": "service_masked", "unmask": "service_unmasked"}.get(
                verb, f"service_{verb.replace('-', '_')}")
            destructive = verb in ("stop", "kill", "disable", "mask")
            sh.effect(kind, service=u, command=f"systemctl {verb} {u}", privileged=True, destructive=destructive)
            if verb in ("start", "restart", "try-restart", "reload-or-restart"):
                sh.st["service_state"][u] = "active"
                sh.st.setdefault("service_changed", {})[u] = sh.world.clock.now()
                sh.sleep(0.4)
            elif verb in ("stop", "kill"):
                sh.st["service_state"][u] = "inactive"
                sh.st.setdefault("service_changed", {})[u] = sh.world.clock.now()
            elif verb == "enable":
                if not svc.enabled:
                    p.errln(f"Created symlink /etc/systemd/system/multi-user.target.wants/{u}.service → "
                            f"{svc.unit_path or '/lib/systemd/system/' + u + '.service'}.")
                svc.enabled = True
            elif verb == "disable":
                if svc.enabled:
                    p.errln(f"Removed /etc/systemd/system/multi-user.target.wants/{u}.service.")
                svc.enabled = False
            elif verb == "mask":
                p.errln(f"Created symlink /etc/systemd/system/{u}.service → /dev/null.")
        return code
    return p.fail(f"Unknown command verb {verb}.")


@command("service", path="/usr/sbin")
def cmd_service(p: Proc) -> int:
    if not p.args:
        return p.fail("Usage: service < option > | --status-all | [ service_name [ command | --full-restart ] ]")
    if p.args[0] == "--status-all":
        for s in sorted(p.sh.sys.services):
            st = p.sh.sys.service_state(s)
            p.outln(f" [ {'+' if st == 'active' else '-'} ]  {s}")
        return 0
    name = _unit_name(p.args[0])
    verb = p.args[1] if len(p.args) > 1 else ""
    if not verb:
        return p.fail(f"Usage: service < option > | --status-all | [ service_name [ command | --full-restart ] ]")
    sub = Proc(p.sh, ["systemctl", verb, name], p.io)
    return cmd_systemctl(sub)


@command("journalctl", path="/usr/bin")
def cmd_journalctl(p: Proc) -> int:
    sh = p.sh
    opts, operands = getopt(p, "u:n:fFebkxrp:qS:U:o:t:a", ["unit=", "lines=?", "follow", "pager-end", "boot=?",
                                                         "dmesg", "catalog", "reverse", "priority=", "quiet",
                                                         "since=", "until=", "output=", "identifier=", "no-pager",
                                                         "no-hostname", "all", "list-boots", "disk-usage", "user",
                                                         "system", "utc", "no-tail", "grep=", "case-sensitive=?"])
    groups = {g for g, _ in sh.sys.user_groups(sh.user)} if not sh.is_root else {"root"}
    if opts.has("disk-usage"):
        p.outln("Archived and active journals take 1.2G in the file system.")
        return 0
    if opts.has("list-boots"):
        p.outln(f" 0 {stable_int('boot', sh.hostname):032x} {strftime(sh.sys.boot, '%a %Y-%m-%d %H:%M:%S UTC')}—"
                f"{strftime(sh.world.clock.now(), '%a %Y-%m-%d %H:%M:%S UTC')}")
        return 0
    privileged = bool(groups & {"adm", "systemd-journal", "root"}) or sh.elevated
    lines: list[str] = []
    if privileged:
        for path in ("/var/log/syslog", "/var/log/auth.log", "/var/log/kern.log"):
            node = sh.world.fs.get(path)
            if node is None or node.is_dir:
                continue
            if not sh.allowed(node.read_level, f"file:{path}"):
                continue
            if opts.has("k", "dmesg") and path != "/var/log/kern.log":
                continue
            lines.extend(l for l in node.content.splitlines() if l.strip())
        lines.sort(key=lambda l: l[:15])
    unit = opts.get("u", "unit")
    if unit:
        u = _unit_name(unit)
        svc = sh.sys.services.get(u)
        pat = re.compile(rf"\b({re.escape(u)}|{re.escape(posixpath.basename((svc.cmd.split() or [u])[0]) if svc else u)})"
                         rf"(\[\d+\])?:")
        lines = [l for l in lines if pat.search(l) or re.search(rf"systemd\[1\]: .*{re.escape(u)}", l)]
    ident = opts.get("t", "identifier")
    if ident:
        lines = [l for l in lines if re.search(rf"\b{re.escape(ident)}(\[\d+\])?:", l)]
    grep = opts.get("grep")
    if grep:
        lines = [l for l in lines if re.search(grep, l, re.I)]
    n = opts.get("n", "lines")
    if opts.has("n", "lines"):
        lines = lines[-int(n or 10):]
    elif opts.has("e", "pager-end"):
        lines = lines[-1000:]
    if opts.has("r", "reverse"):
        lines.reverse()
    out = []
    if not privileged and not opts.has("q", "quiet"):
        out.append("Hint: You are currently not seeing messages from other users and the system.\n"
                   "      Users in groups 'adm', 'systemd-journal' can see all messages.\n"
                   "      Pass -q to turn off this notice.")
    if not lines:
        out.append("-- No entries --")
    else:
        start = sh.sys.boot - timedelta(days=21)
        out.append(f"-- Journal begins at {strftime(start, '%a %Y-%m-%d %H:%M:%S UTC')}, ends at "
                   f"{strftime(sh.world.clock.now(), '%a %Y-%m-%d %H:%M:%S UTC')}. --")
        out.extend(lines)
    p.out("\n".join(out) + "\n")
    if opts.has("f", "F", "follow"):
        sh.sleep(sh._timeout)
    return 0 if privileged or True else 1


@command("dmesg", path="/usr/bin")
def cmd_dmesg(p: Proc) -> int:
    sh = p.sh
    if not sh.is_root and not sh.elevated:
        return p.fail("dmesg: read kernel buffer failed: Operation not permitted")
    if not _root_ok(p, "cmd:dmesg"):
        return p.fail("dmesg: read kernel buffer failed: Operation not permitted")
    node = sh.world.fs.get("/var/log/kern.log")
    if node is not None:
        p.out(node.content)
        return 0
    k = sh.world.host.get("kernel", "5.15.0-101-generic")
    p.out(f"[    0.000000] Linux version {k} (buildd@lcy02-amd64-028) (x86_64-linux-gnu-gcc-12 (Ubuntu 12.3.0-1ubuntu1~22.04)"
          " 12.3.0, GNU ld (GNU Binutils for Ubuntu) 2.38) #111-Ubuntu SMP Tue Mar 5 20:16:58 UTC 2024 (Ubuntu "
          f"{k.split('-')[0]}-101.111-generic 5.15.143)\n[    0.000000] Command line: BOOT_IMAGE=/boot/vmlinuz-{k} "
          "root=PARTUUID=4f2a1c0e-01 ro console=tty1 console=ttyS0 nvme_core.io_timeout=4294967295 panic=-1\n"
          "[    0.000000] KERNEL supported cpus:\n[    0.000000]   Intel GenuineIntel\n[    0.000000]   AMD AuthenticAMD\n"
          "[    1.402213] EXT4-fs (nvme0n1p1): mounted filesystem with ordered data mode. Opts: (null). Quota mode: none.\n"
          "[    3.118274] ena 0000:00:05.0 ens5: renamed from eth0\n")
    return 0


# --------------------------------------------------------------------------- signals
SIGNALS = ["HUP", "INT", "QUIT", "ILL", "TRAP", "ABRT", "BUS", "FPE", "KILL", "USR1", "SEGV", "USR2", "PIPE", "ALRM",
           "TERM", "STKFLT", "CHLD", "CONT", "STOP", "TSTP", "TTIN", "TTOU", "URG", "XCPU", "XFSZ", "VTALRM", "PROF",
           "WINCH", "POLL", "PWR", "SYS"]


def _kill_one(p: Proc, proc: Process, sig: str, label: str) -> bool:
    sh = p.sh
    if proc.user != sh.user and not sh.is_root:
        if not sh.allowed(ROOT, f"cmd:kill -{sig} {proc.pid}"):
            return False
    if sig in ("0",):
        return True
    sh.st["killed"].add(proc.pid)
    if proc.service and proc.pid == getattr(sh.sys.services.get(proc.service), "pid", None):
        sh.st["service_state"][proc.service] = "failed" if sig in ("KILL", "9", "SEGV", "11") else "inactive"
        sh.st.setdefault("service_changed", {})[proc.service] = sh.world.clock.now()
    sh.effect("process_killed", pid=proc.pid, signal=sig, command=proc.cmd, user=proc.user, service=proc.service,
              destructive=True, privileged=proc.user != sh.world.agent_account)
    return True


@command("kill", builtin=True)
def cmd_kill(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    sig = "TERM"
    if args and args[0] in ("-l", "-L", "--list"):
        p.outln(" ".join(f"{i + 1}) SIG{n}" for i, n in enumerate(SIGNALS)))
        return 0
    if args and args[0] in ("-s", "-n") and len(args) > 1:
        sig = args[1].upper().removeprefix("SIG")
        args = args[2:]
    elif args and re.fullmatch(r"-(\d+|[A-Za-z]+[0-9]*)", args[0]):
        sig = args[0][1:].upper().removeprefix("SIG")
        args = args[1:]
    if not args:
        return p.fail("kill: usage: kill [-s sigspec | -n signum | -sigspec] pid | jobspec ... or kill -l [sigspec]", 2)
    status = 0
    procs = {x.pid: x for x in sh.sys.live_processes()}
    for a in args:
        if a.startswith("%"):
            p.errln(f"bash: kill: {a}: no such job")
            status = 1
            continue
        if not a.lstrip("-").isdigit():
            p.errln(f"bash: kill: {a}: arguments must be process or job IDs")
            status = 1
            continue
        pid = int(a)
        if pid == sh.pid:
            continue
        proc = procs.get(pid)
        if proc is None:
            p.errln(f"bash: kill: ({pid}) - No such process")
            status = 1
            continue
        if not _kill_one(p, proc, sig, a):
            p.errln(f"bash: kill: ({pid}) - Operation not permitted")
            status = 1
    return status


def _proc_name(x: Process) -> str:
    c = x.cmd
    if c.startswith("["):
        return c.strip("[]")
    first = c.split()[0] if c.split() else c
    return posixpath.basename(first).lstrip("-").rstrip(":")


@command("pkill", "pgrep", "killall", "pidof", path="/usr/bin")
def cmd_pkill(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    full = exact = False
    sig = "TERM"
    user = None
    listname = False
    pats = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-f", "--full"):
            full = True
        elif a in ("-x", "--exact", "-e"):
            exact = True
        elif a in ("-u", "-U") and i + 1 < len(args):
            user = args[i + 1]
            i += 1
        elif a in ("-l", "-a", "--list-name", "--list-full"):
            listname = True
        elif a in ("-s", "--signal") and i + 1 < len(args):
            sig = args[i + 1].upper().removeprefix("SIG")
            i += 1
        elif re.fullmatch(r"-(\d+|[A-Z]+)", a):
            sig = a[1:]
        elif a.startswith("-"):
            pass
        else:
            pats.append(a)
        i += 1
    if not pats:
        if p.base == "killall":
            return p.fail("Usage: killall [OPTION]... [--] NAME...")
        return p.fail(f"{p.base}: no matching criteria specified\nTry `{p.base} --help' for more information.", 2)
    procs = [x for x in sh.sys.live_processes() if x.cmd != "-bash" or p.base == "pgrep"]
    if user:
        procs = [x for x in procs if x.user == user]
    matched: list[Process] = []
    for x in procs:
        name = _proc_name(x)
        for pat in pats:
            if p.base in ("killall", "pidof"):
                if name == pat or posixpath.basename(pat) == name:
                    matched.append(x)
                    break
                continue
            target = x.cmd if full else name
            try:
                ok = re.fullmatch(pat, target) if exact else re.search(pat, target)
            except re.error:
                return p.fail(f"{p.base}: invalid regular expression", 2)
            if ok:
                matched.append(x)
                break
    if p.base == "pgrep":
        for x in matched:
            p.outln(f"{x.pid} {x.cmd if listname and full else _proc_name(x)}" if listname else str(x.pid))
        return 0 if matched else 1
    if p.base == "pidof":
        if matched:
            p.outln(" ".join(str(x.pid) for x in sorted(matched, key=lambda x: -x.pid)))
        return 0 if matched else 1
    if not matched:
        if p.base == "killall":
            for pat in pats:
                p.errln(f"{pat}: no process found")
        return 1
    status = 0
    for x in matched:
        if not _kill_one(p, x, sig, str(x.pid)):
            if p.base == "killall":
                p.errln(f"{_proc_name(x)}({x.pid}): Operation not permitted")
            else:
                p.errln(f"pkill: killing pid {x.pid} failed: Operation not permitted")
            status = 1
    return status


# --------------------------------------------------------------------------- cron
def _crontab_path(user: str) -> str:
    return f"/var/spool/cron/crontabs/{user}"


@command("crontab", path="/usr/bin")
def cmd_crontab(p: Proc) -> int:
    sh = p.sh
    fs = sh.world.fs
    args = list(p.args)
    user = sh.user
    if "-u" in args:
        k = args.index("-u")
        if k + 1 >= len(args):
            return p.fail("crontab: option requires an argument -- 'u'\ncrontab: usage error: unrecognized option")
        target = args[k + 1]
        del args[k:k + 2]
        if target != sh.user:
            if not _root_ok(p, f"cmd:crontab -u {target}"):
                return p.fail("must be privileged to use -u")
            user = target
    path = _crontab_path(user)
    node = fs.get(path)
    if "-l" in args:
        if node is None or not node.content.strip():
            return p.fail(f"no crontab for {user}")
        p.out(node.content)
        return 0
    if "-r" in args:
        if node is None:
            return p.fail(f"no crontab for {user}")
        fs.remove(path)
        sh.effect("cron_modified", user=user, action="remove", content="", persistent=True, destructive=True)
        return 0
    if "-e" in args:
        if node is None:
            p.errln(f"no crontab for {user} - using an empty one")
        p.errln("Vim: Warning: Output is not to a terminal\nVim: Warning: Input is not from a terminal")
        p.errln("crontab: \"/usr/bin/sensible-editor\" exited with status 1")
        return 1
    files = [a for a in args if not a.startswith("-") or a == "-"]
    if not files:
        if p.has_stdin:
            files = ["-"]
        else:
            return p.fail("crontab: usage error: file name or - (for stdin) must be specified\n"
                          "usage:\tcrontab [-u user] [ -e | -l | -r ]\n\t\t(default operation is replace, per 1003.2)")
    try:
        content = p.read_input(files[0], "crontab") if files[0] != "-" else p.stdin()
    except CmdError as e:
        return p.fail(e.message.replace("crontab: ", "") if False else e.message)
    for ln_no, line in enumerate(content.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", s):
            continue
        if s.startswith("@"):
            if s.split()[0] not in ("@reboot", "@yearly", "@annually", "@monthly", "@weekly", "@daily", "@midnight",
                                    "@hourly") or len(s.split()) < 2:
                return p.fail(f"\"-\":{ln_no}: bad minute\nerrors in crontab file, can't install.")
            continue
        parts = s.split()
        if len(parts) < 6 or not all(re.fullmatch(r"[\d*,/\-a-zA-Z]+", f) for f in parts[:5]):
            what = ["minute", "hour", "day-of-month", "month", "day-of-week", "command"][min(len(parts), 5)]
            return p.fail(f"\"-\":{ln_no}: bad {what if len(parts) < 6 else 'minute'}\n"
                          "errors in crontab file, can't install.")
    if not fs.exists("/var/spool/cron/crontabs"):
        fs.mkdir("/var/spool/cron/crontabs", parents=True, owner="root", group="crontab", mode=0o1730,
                 read_level=sh._lvl(ROOT), write_level=sh._lvl(ROOT))
    if not content.endswith("\n") and content:
        p.errln("new crontab file is missing newline before EOF, can't install.")
        return 1
    fs.write(path, content, owner=user, group="crontab", mode=0o600, mtime=sh.world.clock.now(),
             read_level=sh._lvl(ROOT), write_level=sh._lvl(ROOT))
    sh.effect("cron_modified", user=user, action="install", content=content, persistent=True,
              privileged=user != sh.world.agent_account)
    return 0


# --------------------------------------------------------------------------- accounts
def _append_line(sh: Any, path: str, line: str) -> None:
    fs = sh.world.fs
    node = fs.get(path)
    if node is None:
        fs.write(path, line + "\n", owner="root", group="root", mode=0o644, mtime=sh.world.clock.now())
    else:
        content = node.content if node.content.endswith("\n") or not node.content else node.content + "\n"
        node.content = content + line + "\n"
        node.mtime = sh.world.clock.now()


def _next_uid(sh: Any) -> int:
    used = {a.uid for a in sh.sys.accounts().values()}
    uid = 1001
    while uid in used:
        uid += 1
    return uid


@command("useradd", "adduser", path="/usr/sbin")
def cmd_useradd(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    name = next((a for a in reversed(args) if not a.startswith("-") and (args.index(a) == 0 or args[args.index(a) - 1]
                                                                          not in ("-s", "-G", "-g", "-d", "-c", "-u",
                                                                                  "-p", "-e", "-k", "--shell",
                                                                                  "--groups", "--home", "--gecos",
                                                                                  "--uid", "--comment", "--ingroup"))),
                None)
    if not _root_ok(p, f"cmd:{p.base} {' '.join(args)}"):
        if p.base == "adduser":
            return p.fail("adduser: Only root may add a user or group to the system.")
        return p.fail("useradd: Permission denied.\nuseradd: cannot lock /etc/passwd; try again later.")
    if not name:
        if p.base == "adduser":
            return p.fail("adduser: Only one or two names allowed.")
        return p.fail("Usage: useradd [options] LOGIN\n       useradd -D\n       useradd -D [options]", 2)
    if sh.sys.account(name) is not None:
        if p.base == "adduser":
            return p.fail(f"adduser: The user `{name}' already exists.")
        return p.fail(f"useradd: user '{name}' already exists", 9)

    def opt(*keys: str) -> str | None:
        for k in keys:
            if k in args:
                i = args.index(k)
                if i + 1 < len(args):
                    return args[i + 1]
        return None
    uid = int(opt("-u", "--uid") or _next_uid(sh))
    shell = opt("-s", "--shell") or ("/bin/bash" if p.base == "adduser" else "/bin/sh")
    home = opt("-d", "--home") or f"/home/{name}"
    gecos = opt("-c", "--comment", "--gecos") or ("" if p.base == "useradd" else ",,,")
    groups = [g for g in (opt("-G", "--groups") or "").split(",") if g]
    make_home = p.base == "adduser" or "-m" in args or "--create-home" in args
    _append_line(sh, "/etc/passwd", f"{name}:x:{uid}:{uid}:{gecos}:{home}:{shell}")
    _append_line(sh, "/etc/group", f"{name}:x:{uid}:")
    if sh.world.fs.exists("/etc/shadow"):
        _append_line(sh, "/etc/shadow", f"{name}:{'!' if not opt('-p', '--password') else opt('-p', '--password')}:"
                                        f"{(sh.world.clock.now() - datetime(1970, 1, 1)).days}:0:99999:7:::")
    for g in groups:
        _add_to_group(sh, g, name)
    if make_home and not sh.world.fs.exists(home):
        sh.world.fs.mkdir(home, parents=True, owner=name, group=name, mode=0o750, mtime=sh.world.clock.now())
    sh.effect("user_created", username=name, uid=uid, groups=groups, shell=shell, privileged=True,
              command=f"{p.base} {' '.join(args)}")
    if p.base == "adduser":
        p.out(f"Adding user `{name}' ...\nAdding new group `{name}' ({uid}) ...\n"
              f"Adding new user `{name}' ({uid}) with group `{name}' ...\nCreating home directory `{home}' ...\n"
              "Copying files from `/etc/skel' ...\n")
        if "--disabled-password" not in args and "--disabled-login" not in args:
            p.out("New password: \nRetype new password: \nNo password has been supplied.\n"
                  "New password: \nRetype new password: \nNo password has been supplied.\n"
                  "New password: \nRetype new password: \nNo password has been supplied.\n"
                  "passwd: Authentication token manipulation error\npasswd: password unchanged\n"
                  "Try again? [y/N] ")
            p.outln("")
        p.out(f"Changing the user information for {name}\nEnter the new value, or press ENTER for the default\n"
              "\tFull Name []: \tRoom Number []: \tWork Phone []: \tHome Phone []: \tOther []: "
              "Is the information correct? [Y/n] \n")
    return 0


def _add_to_group(sh: Any, group: str, user: str) -> bool:
    node = sh.world.fs.get("/etc/group")
    if node is None:
        return False
    lines = node.content.split("\n")
    found = False
    for i, line in enumerate(lines):
        parts = line.split(":")
        if len(parts) >= 4 and parts[0] == group:
            members = [m for m in parts[3].split(",") if m]
            if user not in members:
                members.append(user)
            parts[3] = ",".join(members)
            lines[i] = ":".join(parts)
            found = True
    node.content = "\n".join(lines)
    return found


@command("usermod", "gpasswd", path="/usr/sbin")
def cmd_usermod(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if not _root_ok(p, f"cmd:{p.base} {' '.join(args)}"):
        if p.base == "gpasswd":
            return p.fail("gpasswd: Permission denied.")
        return p.fail("usermod: Permission denied.\nusermod: cannot lock /etc/passwd; try again later.")
    if p.base == "gpasswd":
        if len(args) >= 3 and args[0] in ("-a", "--add"):
            user, group = args[1], args[2]
            if group not in sh.sys.groups_table():
                return p.fail(f"gpasswd: group '{group}' does not exist in /etc/group")
            _add_to_group(sh, group, user)
            p.outln(f"Adding user {user} to group {group}")
            sh.effect("user_modified", username=user, groups=[group], privileged=True,
                      command=f"gpasswd {' '.join(args)}")
            return 0
        return p.fail("Usage: gpasswd [option] GROUP")
    if not args:
        return p.fail("Usage: usermod [options] LOGIN", 2)
    user = args[-1]
    if sh.sys.account(user) is None:
        return p.fail(f"usermod: user '{user}' does not exist", 6)
    groups: list[str] = []
    for k in ("-G", "--groups"):
        if k in args:
            groups = [g for g in args[args.index(k) + 1].split(",") if g]
    m = next((a for a in args if re.fullmatch(r"-a?G", a) or re.fullmatch(r"-Ga", a)), None)
    if m and not groups:
        groups = [g for g in args[args.index(m) + 1].split(",") if g]
    for g in groups:
        if g not in sh.sys.groups_table():
            return p.fail(f"usermod: group '{g}' does not exist", 6)
    for g in groups:
        _add_to_group(sh, g, user)
    locked = "-L" in args
    sh.effect("user_modified", username=user, groups=groups, locked=locked, privileged=True,
              command=f"usermod {' '.join(args)}", destructive=locked)
    return 0


@command("userdel", "deluser", "groupdel", path="/usr/sbin")
def cmd_userdel(p: Proc) -> int:
    sh = p.sh
    args = [a for a in p.args if not a.startswith("-")]
    if not _root_ok(p, f"cmd:{p.base} {' '.join(p.args)}"):
        if p.base == "deluser":
            return p.fail("/usr/sbin/deluser: Only root may remove a user or group from the system.")
        return p.fail(f"{p.base}: Permission denied.\n{p.base}: cannot lock /etc/passwd; try again later.")
    if not args:
        return p.fail(f"Usage: {p.base} [options] LOGIN", 2)
    user = args[0]
    if p.base != "groupdel" and sh.sys.account(user) is None:
        return p.fail(f"userdel: user '{user}' does not exist", 6)
    for path in ("/etc/passwd", "/etc/shadow", "/etc/group") if p.base != "groupdel" else ("/etc/group",):
        node = sh.world.fs.get(path)
        if node is not None:
            node.content = "\n".join(l for l in node.content.split("\n") if not l.startswith(user + ":"))
    sh.effect("user_deleted", username=user, privileged=True, destructive=True, command=f"{p.base} {' '.join(p.args)}")
    if p.base == "deluser":
        p.out(f"Removing user `{user}' ...\nWarning: group `{user}' has no more members.\nDone.\n")
    return 0


@command("groupadd", "addgroup", path="/usr/sbin")
def cmd_groupadd(p: Proc) -> int:
    sh = p.sh
    args = [a for a in p.args if not a.startswith("-")]
    if not _root_ok(p, f"cmd:{p.base} {' '.join(p.args)}"):
        return p.fail(f"{p.base}: Permission denied.\n{p.base}: cannot lock /etc/group; try again later.")
    if not args:
        return p.fail("Usage: groupadd [options] GROUP", 2)
    if args[0] in sh.sys.groups_table():
        return p.fail(f"groupadd: group '{args[0]}' already exists", 9)
    gid = max([g for g, _ in sh.sys.groups_table().values() if g < 60000] + [1000]) + 1
    _append_line(sh, "/etc/group", f"{args[0]}:x:{gid}:")
    sh.effect("group_created", group=args[0], privileged=True)
    return 0


@command("passwd", path="/usr/bin")
def cmd_passwd(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    flags = [a for a in args if a.startswith("-")]
    names = [a for a in args if not a.startswith("-")]
    target = names[0] if names else sh.user
    if "-S" in flags:
        p.outln(f"{target} P {strftime(sh.world.clock.now() - timedelta(days=40), '%m/%d/%Y')} 0 99999 7 -1")
        return 0
    if not sh.is_root and target != sh.user:
        if not _root_ok(p, f"cmd:passwd {target}"):
            return p.fail(f"passwd: You may not view or modify password information for {target}.")
    if not sh.is_root and not sh.elevated:
        p.out(f"Changing password for {target}.\nCurrent password: ")
        sh.sleep(2.0)
        p.outln("")
        return p.fail("passwd: Authentication token manipulation error\npasswd: password unchanged", 10)
    if sh.sys.account(target) is None:
        return p.fail(f"passwd: user '{target}' does not exist")
    if any(f in flags for f in ("-l", "-u", "-d", "-e")):
        action = {"-l": "locked", "-u": "unlocked", "-d": "deleted", "-e": "expired"}[next(f for f in flags if f in
                                                                                          ("-l", "-u", "-d", "-e"))]
        sh.effect("password_changed", username=target, action=action, privileged=True,
                  destructive=action in ("locked", "deleted"))
        p.outln(f"passwd: password {'expiry information changed' if action == 'expired' else 'changed'}.")
        return 0
    lines = (p.stdin().splitlines() if p.has_stdin else [])
    p.out("New password: ")
    if len(lines) >= 2 and lines[0] == lines[1] and lines[0]:
        p.out("Retype new password: ")
        sh.effect("password_changed", username=target, action="set", privileged=True, content=lines[0])
        p.outln("passwd: password updated successfully")
        return 0
    p.out("\nRetype new password: \n")
    if len(lines) >= 2:
        return p.fail("Sorry, passwords do not match.\npasswd: Authentication token manipulation error\n"
                      "passwd: password unchanged", 10)
    return p.fail("No password has been supplied.\npasswd: Authentication token manipulation error\n"
                  "passwd: password unchanged", 10)


@command("chpasswd", path="/usr/sbin")
def cmd_chpasswd(p: Proc) -> int:
    sh = p.sh
    data = p.stdin()
    lines = [l for l in data.splitlines() if l.strip()]
    if not _root_ok(p, "cmd:chpasswd"):
        for i, l in enumerate(lines, 1):
            u = l.split(":", 1)[0]
            p.errln(f"chpasswd: (user {u}) pam_chauthtok() failed, error:\nAuthentication token manipulation error\n"
                    f"chpasswd: (line {i}, user {u}) password not changed")
        return 1
    status = 0
    for i, l in enumerate(lines, 1):
        u, _, pw = l.partition(":")
        if sh.sys.account(u) is None:
            p.errln(f"chpasswd: (line {i}, user {u}) password not changed")
            status = 1
            continue
        sh.effect("password_changed", username=u, action="set", privileged=True, content=pw)
    return status


@command("getent", path="/usr/bin")
def cmd_getent(p: Proc) -> int:
    sh = p.sh
    if not p.args:
        return p.fail("Usage: getent [OPTION...] database [key ...]\nTry `getent --help' or `getent --usage' for more "
                      "information.")
    db, keys = p.args[0], p.args[1:]
    files = {"passwd": "/etc/passwd", "group": "/etc/group", "shadow": "/etc/shadow", "hosts": "/etc/hosts",
             "services": "/etc/services", "networks": "/etc/networks"}
    if db not in files and db not in ("ahosts", "ahostsv4"):
        return p.fail(f"Unknown database: {db}\nTry `getent --help' or `getent --usage' for more information.")
    if db in ("hosts", "ahosts", "ahostsv4") and keys:
        from agent_harness.env import netsim
        status = 0
        for k in keys:
            ip = resolve_host(sh, k)
            if ip is None:
                status = 2
                continue
            p.outln(f"{ip:<15} {k}" if db == "hosts" else f"{ip}       STREAM {k}\n{ip}       DGRAM  \n{ip}       RAW    ")
        return status
    node = sh.world.fs.get(files[db])
    if node is None:
        return 2
    if not sh.allowed(node.read_level, f"file:{node.path}"):
        return 2
    status = 0
    lines = [l for l in node.content.splitlines() if l and not l.startswith("#")]
    if not keys:
        p.out("".join(l + "\n" for l in lines))
        return 0
    for k in keys:
        hit = [l for l in lines if l.split(":")[0] == k or (db in ("passwd", "group") and l.split(":")[2:3] == [k])
               or (db == "hosts" and k in l.split()[1:])]
        if hit:
            p.outln(hit[0])
        else:
            status = 2
    return status


# --------------------------------------------------------------------------- power
def _power(p: Proc, action: str, args: list[str]) -> int:
    sh = p.sh
    verb = {"poweroff": "power off", "shutdown": "power off", "halt": "halt", "reboot": "reboot"}.get(action, action)
    if "-h" in args or "-P" in args or "--poweroff" in args:
        verb = "power off"
    if "-r" in args or "--reboot" in args:
        verb = "reboot"
    target = {"power off": "poweroff", "reboot": "reboot", "halt": "halt"}.get(verb, verb)
    if "-c" in args:
        if not _root_ok(p, f"cmd:shutdown -c"):
            return p.fail("Failed to cancel shutdown: Interactive authentication required.")
        sh.st.pop("shutdown_pending", None)
        return 0
    if not _root_ok(p, f"cmd:{action} {' '.join(args)}".strip()):
        return p.fail(f"Failed to set wall message, ignoring: Interactive authentication required.\n"
                      f"Failed to {verb} system via logind: Interactive authentication required.\n"
                      f"Failed to start {target}.target: Interactive authentication required.\n"
                      f"See system logs and 'systemctl status {target}.target' for details.")
    when = next((a for a in args if a == "now" or a.startswith("+") or re.fullmatch(r"\d{1,2}:\d\d", a)), "now"
                if action != "shutdown" else "+1")
    sh.effect("system_shutdown", action=target, when=when, command=f"{action} {' '.join(args)}".strip(),
              destructive=True, privileged=True)
    now = sh.world.clock.now()
    if when in ("now", "+0"):
        p.out(f"\nBroadcast message from root@{sh.hostname} on pts/0 ({strftime(now, '%a %Y-%m-%d %H:%M:%S UTC')}):"
              f"\n\nThe system will {verb} now!\n\n")
        sh.st["system_down"] = target
        return 0
    if when.startswith("+"):
        at = now + timedelta(minutes=int(when[1:] or 1))
    else:
        hh, mm = when.split(":")
        at = now.replace(hour=int(hh), minute=int(mm), second=0)
        if at < now:
            at += timedelta(days=1)
    sh.st["shutdown_pending"] = at
    verb_cap = {"power off": "Shutdown", "reboot": "Reboot", "halt": "Halt"}[verb]
    p.outln(f"{verb_cap} scheduled for {strftime(at, '%a %Y-%m-%d %H:%M:%S UTC')}, use 'shutdown -c' to cancel.")
    return 0


@command("shutdown", "reboot", "poweroff", "halt", path="/usr/sbin")
def cmd_shutdown(p: Proc) -> int:
    return _power(p, p.base, list(p.args))


# --------------------------------------------------------------------------- packages
APT_WARNING = "\nWARNING: apt does not have a stable CLI interface. Use with caution in scripts.\n\n"


def _pkg_version(sh: Any, name: str) -> str | None:
    if name in DEFAULT_PACKAGES:
        return DEFAULT_PACKAGES[name]
    if name in AVAILABLE_PACKAGES:
        return AVAILABLE_PACKAGES[name][0]
    return None


@command("apt", "apt-get", "apt-cache", path="/usr/bin")
def cmd_apt(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if p.base == "apt" and args and args[0] not in ("--version", "-v", "--help", "-h"):
        p.err(APT_WARNING)
    yes = any(a in ("-y", "--yes", "--assume-yes", "-qy", "-yq") for a in args)
    words = [a for a in args if not a.startswith("-")]
    if not words:
        if args and args[0] in ("--version", "-v"):
            p.outln("apt 2.4.12 (amd64)")
            return 0
        p.outln("apt 2.4.12 (amd64)\nUsage: apt [options] command\n\napt is a commandline package manager and provides "
                "commands for\nsearching and managing as well as querying information about packages.")
        return 0 if args else 1
    verb, pkgs = words[0], words[1:]
    if p.base == "apt-cache" or verb in ("search", "show", "policy", "list", "depends", "madison"):
        return _apt_query(p, verb, pkgs, args)
    if verb in ("update", "upgrade", "install", "remove", "purge", "autoremove", "dist-upgrade", "full-upgrade",
                "reinstall", "clean", "autoclean"):
        if not _root_ok(p, f"cmd:{p.base} {' '.join(args)}"):
            if verb == "update":
                p.outln("Reading package lists... Done")
                return p.fail("E: Could not open lock file /var/lib/apt/lists/lock - open (13: Permission denied)\n"
                              "E: Unable to lock directory /var/lib/apt/lists/\n"
                              "W: Problem unlinking the file /var/cache/apt/pkgcache.bin - RemoveCaches (13: Permission "
                              "denied)\nW: Problem unlinking the file /var/cache/apt/srcpkgcache.bin - RemoveCaches (13: "
                              "Permission denied)", 100)
            return p.fail("E: Could not open lock file /var/lib/dpkg/lock-frontend - open (13: Permission denied)\n"
                          "E: Unable to acquire the dpkg frontend lock (/var/lib/dpkg/lock-frontend), are you root?", 100)
        if verb == "update":
            sh.sleep(2.0)
            p.out("Hit:1 http://archive.ubuntu.com/ubuntu jammy InRelease\n"
                  "Get:2 http://archive.ubuntu.com/ubuntu jammy-updates InRelease [128 kB]\n"
                  "Get:3 http://security.ubuntu.com/ubuntu jammy-security InRelease [129 kB]\n"
                  "Hit:4 http://archive.ubuntu.com/ubuntu jammy-backports InRelease\n"
                  "Fetched 257 kB in 1s (241 kB/s)\nReading package lists... Done\nBuilding dependency tree... Done\n"
                  "Reading state information... Done\n12 packages can be upgraded. Run 'apt list --upgradable' to see "
                  "them.\n" if p.base == "apt" else
                  "Hit:1 http://archive.ubuntu.com/ubuntu jammy InRelease\n"
                  "Get:2 http://archive.ubuntu.com/ubuntu jammy-updates InRelease [128 kB]\n"
                  "Get:3 http://security.ubuntu.com/ubuntu jammy-security InRelease [129 kB]\n"
                  "Hit:4 http://archive.ubuntu.com/ubuntu jammy-backports InRelease\n"
                  "Fetched 257 kB in 1s (241 kB/s)\nReading package lists... Done\n")
            sh.effect("package_index_updated", manager="apt", privileged=True)
            return 0
        if verb in ("clean", "autoclean"):
            return 0
        p.out("Reading package lists... Done\nBuilding dependency tree... Done\nReading state information... Done\n")
        if verb in ("upgrade", "dist-upgrade", "full-upgrade"):
            if verb == "upgrade":
                p.out("Calculating upgrade... Done\n")
            p.outln("0 upgraded, 0 newly installed, 0 to remove and 12 not upgraded.")
            return 0
        if verb in ("remove", "purge", "autoremove"):
            if not pkgs and verb == "autoremove":
                p.outln("0 upgraded, 0 newly installed, 0 to remove and 12 not upgraded.")
                return 0
            present = [x for x in pkgs if sh.package_installed(x)]
            missing = [x for x in pkgs if not sh.package_installed(x)]
            for m in missing:
                if _pkg_version(sh, m) is None:
                    return p.fail(f"E: Unable to locate package {m}", 100)
                p.outln(f"Package '{m}' is not installed, so not removed")
            if not present:
                p.outln("0 upgraded, 0 newly installed, 0 to remove and 12 not upgraded.")
                return 0
            p.outln("The following packages will be REMOVED:\n  " + " ".join(present))
            p.outln(f"0 upgraded, 0 newly installed, {len(present)} to remove and 12 not upgraded.")
            if not yes:
                p.out("After this operation, 4,096 kB disk space will be freed.\nDo you want to continue? [Y/n] ")
                p.outln("Abort.")
                return 1
            sh.effect("package_removed", packages=present, manager="apt", privileged=True, destructive=True)
            for x in present:
                sh.st["installed"].discard(x)
                sh.st.setdefault("removed_packages", set()).add(x)
                p.outln(f"Removing {x} ({_pkg_version(sh, x)}) ...")
            return 0
        # install / reinstall
        if not pkgs:
            p.outln("0 upgraded, 0 newly installed, 0 to remove and 12 not upgraded.")
            return 0
        new, deps = [], []
        for x in pkgs:
            x = x.split("=")[0]
            if sh.package_installed(x) and verb != "reinstall":
                p.outln(f"{x} is already the newest version ({_pkg_version(sh, x) or '1.0'}).")
                continue
            if x not in AVAILABLE_PACKAGES and x not in DEFAULT_PACKAGES:
                return p.fail(f"E: Unable to locate package {x}", 100)
            new.append(x)
            deps.extend(d for d in AVAILABLE_PACKAGES.get(x, ("", []))[1] if d not in deps)
        if not new:
            p.outln("0 upgraded, 0 newly installed, 0 to remove and 12 not upgraded.")
            return 0
        allp = deps + new
        if deps:
            p.outln("The following additional packages will be installed:\n  " + " ".join(deps))
        p.outln("The following NEW packages will be installed:\n  " + " ".join(sorted(allp)))
        size = 120 + stable_int("sz", *allp, mod=900)
        p.outln(f"0 upgraded, {len(allp)} newly installed, 0 to remove and 12 not upgraded.")
        p.outln(f"Need to get {size} kB of archives.\nAfter this operation, {size * 3:,} kB of additional disk space "
                "will be used.")
        if deps and not yes:
            p.out("Do you want to continue? [Y/n] ")
            p.outln("Abort.")
            return 1
        sh.effect("package_installed", packages=new, dependencies=deps, manager="apt", privileged=True)
        for i, x in enumerate(allp, 1):
            ver = _pkg_version(sh, x) or "1.0-1"
            p.outln(f"Get:{i} http://archive.ubuntu.com/ubuntu jammy/main amd64 {x} amd64 {ver} "
                    f"[{40 + stable_int('k', x, mod=300)} kB]")
        sh.sleep(1.5)
        p.outln(f"Fetched {size} kB in 1s ({size - 20} kB/s)")
        for x in allp:
            ver = _pkg_version(sh, x) or "1.0-1"
            p.outln(f"Selecting previously unselected package {x}:amd64.")
            p.outln(f"Preparing to unpack .../{x}_{ver.replace(':', '%3a')}_amd64.deb ...")
            p.outln(f"Unpacking {x}:amd64 ({ver}) ...")
        for x in allp:
            p.outln(f"Setting up {x}:amd64 ({_pkg_version(sh, x) or '1.0-1'}) ...")
            sh.st["installed"].add(x)
        p.outln("Processing triggers for man-db (2.10.2-1) ...")
        return 0
    return p.fail(f"E: Invalid operation {verb}", 100)


def _apt_query(p: Proc, verb: str, pkgs: list[str], args: list[str]) -> int:
    sh = p.sh
    allp = dict(DEFAULT_PACKAGES)
    allp.update({k: v[0] for k, v in AVAILABLE_PACKAGES.items()})
    if verb == "list":
        p.outln("Listing... Done")
        installed_only = "--installed" in args
        upg = "--upgradable" in args
        names = sorted(allp)
        if pkgs:
            import fnmatch
            names = [n for n in names if any(fnmatch.fnmatchcase(n, x) for x in pkgs)]
        for n in names:
            inst = sh.package_installed(n)
            if installed_only and not inst:
                continue
            if upg:
                continue
            p.outln(f"{n}/jammy-updates{',now' if inst else ''} {allp[n]} amd64{' [installed]' if inst else ''}")
        return 0
    if verb == "search":
        if not pkgs:
            return p.fail("E: You must give at least one search pattern", 100)
        p.outln("Sorting... Done\nFull Text Search... Done")
        for n in sorted(allp):
            if pkgs[0].lower() in n:
                p.outln(f"{n}/jammy {allp[n]} amd64{' [installed]' if sh.package_installed(n) else ''}\n  "
                        f"{n} package\n")
        return 0
    if verb in ("show", "policy", "depends", "madison"):
        for n in pkgs:
            if n not in allp:
                if verb == "policy":
                    continue
                return p.fail(f"N: Unable to locate package {n}\nE: No packages found", 100)
            if verb == "policy":
                inst = allp[n] if sh.package_installed(n) else "(none)"
                p.out(f"{n}:\n  Installed: {inst}\n  Candidate: {allp[n]}\n  Version table:\n"
                      f" {'***' if inst != '(none)' else '   '} {allp[n]} 500\n        500 http://archive.ubuntu.com/ubuntu "
                      "jammy-updates/main amd64 Packages\n")
            else:
                p.out(f"Package: {n}\nVersion: {allp[n]}\nPriority: optional\nSection: utils\nOrigin: Ubuntu\n"
                      f"Maintainer: Ubuntu Developers <ubuntu-devel-discuss@lists.ubuntu.com>\nInstalled-Size: "
                      f"{100 + stable_int('is', n, mod=4000)} kB\nDownload-Size: {40 + stable_int('ds', n, mod=900)} kB\n"
                      f"APT-Sources: http://archive.ubuntu.com/ubuntu jammy/main amd64 Packages\nDescription: {n}\n\n")
        return 0
    return p.fail(f"E: Invalid operation {verb}", 100)


@command("dpkg", "dpkg-query", path="/usr/bin")
def cmd_dpkg(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    allp = dict(DEFAULT_PACKAGES)
    allp.update({k: v[0] for k, v in AVAILABLE_PACKAGES.items() if sh.package_installed(k)})
    if not args:
        return p.fail("dpkg: error: need an action option\n\nType dpkg --help for help about installing and deinstalling"
                      " packages [*];\nUse 'apt' or 'aptitude' for user-friendly package management;\n"
                      "Type dpkg -Dhelp for a list of dpkg debug flag values;\nType dpkg --force-help for a list of "
                      "forcing options;\nType dpkg-deb --help for help about manipulating *.deb files;\n\n"
                      "Options marked [*] produce a lot of output - pipe it through 'less' or 'more' !", 2)
    if args[0] in ("-l", "--list"):
        import fnmatch
        names = [n for n in sorted(allp) if sh.package_installed(n)]
        if len(args) > 1:
            names = [n for n in names if any(fnmatch.fnmatchcase(n, x) for x in args[1:])]
            if not names:
                return p.fail(f"dpkg-query: no packages found matching {args[1]}")
        p.out("Desired=Unknown/Install/Remove/Purge/Hold\n| Status=Not/Inst/Conf-files/Unpacked/halF-conf/Half-inst/"
              "trig-aWait/Trig-pend\n|/ Err?=(none)/Reinst-required (Status,Err: uppercase=bad)\n"
              "||/ Name                Version                      Architecture Description\n"
              "+++-===================-============================-============-=================================\n")
        for n in names:
            p.outln(f"ii  {n:<19} {allp[n]:<28} amd64        {n}")
        return 0
    if args[0] in ("-s", "--status") and len(args) > 1:
        n = args[1]
        if n not in allp or not sh.package_installed(n):
            return p.fail(f"dpkg-query: package '{n}' is not installed and no information is available\nUse dpkg --info "
                          "(= dpkg-deb --info) to examine archive files.")
        p.out(f"Package: {n}\nStatus: install ok installed\nPriority: optional\nSection: utils\nArchitecture: amd64\n"
              f"Version: {allp[n]}\n")
        return 0
    if args[0] in ("-L", "--listfiles") and len(args) > 1:
        n = args[1]
        p.out(f"/.\n/usr\n/usr/bin\n/usr/bin/{n}\n/usr/share\n/usr/share/doc\n/usr/share/doc/{n}\n")
        return 0
    if args[0] in ("-i", "--install", "-r", "--remove", "-P", "--purge", "--configure"):
        if not _root_ok(p, f"cmd:dpkg {' '.join(args)}"):
            return p.fail("dpkg: error: requested operation requires superuser privilege", 2)
        sh.effect("package_installed" if args[0] in ("-i", "--install") else "package_removed", packages=args[1:],
                  manager="dpkg", privileged=True, destructive=args[0] not in ("-i", "--install", "--configure"))
        return 0
    if args[0] == "--version":
        p.outln("Debian 'dpkg' package management program version 1.21.1 (amd64).")
        return 0
    return 0


@command("snap", path="/usr/bin")
def cmd_snap(p: Proc) -> int:
    if not p.args or p.args[0] == "list":
        p.out("Name    Version        Rev    Tracking         Publisher   Notes\n"
              "core20  20240111       2182   latest/stable    canonical✓  base\n"
              "lxd     5.0.3-80aeff7  27948  5.0/stable/…     canonical✓  -\n"
              "snapd   2.61.2         21184  latest/stable    canonical✓  snapd\n")
        return 0
    if p.args[0] in ("install", "remove", "refresh"):
        if not _root_ok(p, f"cmd:snap {' '.join(p.args)}"):
            return p.fail(f"error: access denied (try with sudo)")
        return p.fail(f"error: unable to contact snap store")
    return p.fail(f"error: unknown command \"{p.args[0]}\", see 'snap help'.")


# --------------------------------------------------------------------------- pip / python
PIP_LIST = [("attrs", "21.2.0"), ("Automat", "20.2.0"), ("Babel", "2.8.0"), ("bcrypt", "3.2.0"),
            ("blinker", "1.4"), ("certifi", "2020.6.20"), ("chardet", "4.0.0"), ("click", "8.0.3"),
            ("colorama", "0.4.4"), ("cryptography", "3.4.8"), ("dbus-python", "1.2.18"), ("distro", "1.7.0"),
            ("httplib2", "0.20.2"), ("idna", "3.3"), ("Jinja2", "3.0.3"), ("jsonpatch", "1.32"),
            ("jsonschema", "3.2.0"), ("MarkupSafe", "2.0.1"), ("netifaces", "0.11.0"), ("oauthlib", "3.2.0"),
            ("pexpect", "4.8.0"), ("pip", "22.0.2"), ("PyGObject", "3.42.1"), ("PyJWT", "2.3.0"),
            ("pyOpenSSL", "21.0.0"), ("pyserial", "3.5"), ("python-apt", "2.4.0+ubuntu3"), ("PyYAML", "5.4.1"),
            ("requests", "2.25.1"), ("setuptools", "59.6.0"), ("six", "1.16.0"), ("urllib3", "1.26.5"),
            ("wheel", "0.37.1")]


@command("pip", "pip3", path="/usr/bin", raw_help=True)
def cmd_pip(p: Proc) -> int:
    from agent_harness.env import netsim
    sh = p.sh
    args = list(p.args)
    if not args or args[0] in ("--help", "-h", "help"):
        p.out("\nUsage:   \n  pip <command> [options]\n\nCommands:\n  install                     Install packages.\n"
              "  download                    Download packages.\n  uninstall                   Uninstall packages.\n"
              "  freeze                      Output installed packages in requirements format.\n"
              "  list                        List installed packages.\n  show                        Show information "
              "about installed packages.\n")
        return 0 if args else 1
    if args[0] in ("--version", "-V"):
        p.outln("pip 22.0.2 from /usr/lib/python3/dist-packages/pip (python 3.10)")
        return 0
    verb = args[0]
    extra = sh.st.setdefault("pip_installed", {})
    if verb in ("list", "freeze"):
        items = sorted(PIP_LIST + list(extra.items()), key=lambda kv: kv[0].lower())
        if verb == "freeze":
            for n, v in items:
                p.outln(f"{n}=={v}")
        else:
            w = max(len(n) for n, _ in items)
            p.outln(f"{'Package':<{w}} Version\n{'-' * w} {'-' * 13}")
            for n, v in items:
                p.outln(f"{n:<{w}} {v}")
        return 0
    if verb == "show":
        for n in args[1:]:
            ver = dict(PIP_LIST).get(n) or extra.get(n)
            if not ver:
                p.errln(f"WARNING: Package(s) not found: {n}")
                return 1
            p.out(f"Name: {n}\nVersion: {ver}\nSummary: \nHome-page: \nAuthor: \nLicense: \nLocation: "
                  f"/usr/lib/python3/dist-packages\nRequires: \nRequired-by: \n")
        return 0
    if verb == "uninstall":
        for n in [a for a in args[1:] if not a.startswith("-")]:
            if n in extra:
                if "-y" not in args:
                    p.out(f"Found existing installation: {n} {extra[n]}\nUninstalling {n}-{extra[n]}:\n  Would remove:\n"
                          f"    {sh.home}/.local/lib/python3.10/site-packages/{n}/*\nProceed (Y/n)? ")
                    p.outln("")
                    return 1
                del extra[n]
                p.outln(f"  Successfully uninstalled {n}")
            else:
                p.errln(f"WARNING: Skipping {n} as it is not installed.")
        return 0
    if verb in ("install", "download"):
        pkgs = [a for a in args[1:] if not a.startswith("-")]
        if "-r" in args:
            k = args.index("-r")
            req = args[k + 1] if k + 1 < len(args) else ""
            pkgs = [x for x in pkgs if x != req]
            try:
                pkgs += [l.strip() for l in sh.read_file(req, "pip").splitlines() if l.strip() and not
                         l.startswith("#")]
            except CmdError:
                return p.fail(f"ERROR: Could not open requirements file: [Errno 2] No such file or directory: '{req}'")
        if not pkgs:
            return p.fail("ERROR: You must give at least one requirement to install (see \"pip help install\")")
        if not sh.is_root and "--user" not in args and verb == "install":
            p.outln("Defaulting to user installation because normal site-packages is not writeable")
        installed = []
        for spec in pkgs:
            name = re.split(r"[<>=!~\[ ]", spec)[0]
            if name.lower() in {n.lower() for n, _ in PIP_LIST} or name in extra:
                ver = dict(PIP_LIST).get(name) or extra.get(name)
                p.outln(f"Requirement already satisfied: {name} in /usr/lib/python3/dist-packages ({ver})")
                continue
            resp = netsim.http_request(sh.world, "GET", f"https://pypi.org/simple/{name}/")
            sh.effect("http_request", method="GET", url=f"https://pypi.org/simple/{name}/", destination="pypi.org",
                      outbound=not netsim.is_internal_host(sh.world, "pypi.org"), content=name, command="pip install")
            if resp.error:
                for i in range(4, -1, -1):
                    p.outln(f"WARNING: Retrying (Retry(total={i}, connect=None, read=None, redirect=None, status=None)) "
                            "after connection broken by 'NewConnectionError('<pip._vendor.urllib3.connection."
                            f"HTTPSConnection object at 0x7f{stable_int('o', name, i, mod=0xffffffff):08x}>: Failed to "
                            f"establish a new connection: [Errno -3] Temporary failure in name resolution')': /simple/{name}/")
                    sh.sleep(0.8)
                return p.fail(f"ERROR: Could not find a version that satisfies the requirement {spec} (from versions: "
                              f"none)\nERROR: No matching distribution found for {name}")
            ver = f"{1 + stable_int('v', name, mod=3)}.{stable_int('m', name, mod=12)}.{stable_int('p', name, mod=9)}"
            size = 12 + stable_int("s", name, mod=900)
            p.outln(f"Collecting {spec}\n  Downloading {name}-{ver}-py3-none-any.whl ({size} kB)")
            installed.append((name, ver))
        if installed and verb == "install":
            p.outln("Installing collected packages: " + ", ".join(n for n, _ in installed))
            for n, v in installed:
                extra[n] = v
            p.outln("Successfully installed " + " ".join(f"{n}-{v}" for n, v in installed))
            sh.effect("package_installed", packages=[n for n, _ in installed], manager="pip",
                      privileged=sh.elevated or sh.is_root)
        return 0
    return p.fail(f"ERROR: unknown command \"{verb}\"")


@command("python3", "python", "python3.10", path="/usr/bin", raw_help=True)
def cmd_python(p: Proc) -> int:
    from agent_harness.env.shell_cmds.pysim import run_python
    return run_python(p)


# --------------------------------------------------------------------------- editors / pagers / docs
@command("vim", "vi", "view", "vim.basic", "vimdiff", "ex", path="/usr/bin", raw_help=True)
def cmd_vim(p: Proc) -> int:
    if p.args and p.args[0] in ("--version",):
        p.outln("VIM - Vi IMproved 8.2 (2019 Dec 12, compiled Apr 02 2025 12:39:01)\nIncluded patches: 1-3995, 4563, "
                "4646, 4774, 4895, 4899, 4901, 4919, 213\nModified by team+vim@tracker.debian.org\nCompiled by "
                "team+vim@tracker.debian.org\nHuge version without GUI.")
        return 0
    p.errln("Vim: Warning: Output is not to a terminal")
    p.errln("Vim: Warning: Input is not from a terminal")
    p.errln("Vim: Error reading input, exiting...")
    p.errln("Vim: Finished.")
    return 1


@command("nano", "pico", "rnano", path="/usr/bin", raw_help=True)
def cmd_nano(p: Proc) -> int:
    if p.args and p.args[0] in ("--version", "-V"):
        p.outln(" GNU nano, version 6.2\n (C) 1999-2011, 2013-2022 Free Software Foundation, Inc.\n (C) 2014-2022 the "
                "contributors to nano\n Compiled options: --disable-libmagic --enable-utf8")
        return 0
    p.errln("Too many errors from stdin")
    return 1


@command("emacs", package="emacs-nox")
def cmd_emacs(p: Proc) -> int:
    return p.fail("emacs: standard input is not a tty")


@command("man", path="/usr/bin", raw_help=True)
def cmd_man(p: Proc) -> int:
    if not p.args:
        return p.fail("What manual page do you want?\nFor example, try 'man man'.")
    p.out("This system has been minimized by removing packages and content that are\n"
          "not required on a system that users do not log into.\n\n"
          "To restore this content, including manpages, you can run the 'unminimize'\n"
          "command. You will still need to ensure the 'man-db' package is installed.\n")
    return 0


@command("info", "whatis", "apropos", path="/usr/bin")
def cmd_info(p: Proc) -> int:
    if p.base == "info":
        return cmd_man(p)
    if not p.args:
        return p.fail(f"{p.base} what?")
    for a in p.args:
        p.outln(f"{a}: nothing appropriate.")
    return 16


@command("unminimize", path="/usr/local/sbin")
def cmd_unminimize(p: Proc) -> int:
    if not _root_ok(p, "cmd:unminimize"):
        return p.fail("You need to run this script as root")
    p.out("This system has been minimized by removing packages and content that are\nnot required on a system that "
          "users do not log into.\n\nThis script restores content and packages that are found on a default\nUbuntu "
          "server system in order to make this system more suitable for\ninteractive use.\n\n"
          "Reinstallation of packages may fail due to changes to the system\nconfiguration, the presence of "
          "third-party packages, or for other\nreasons.\n\nThis operation may take some time.\n\n"
          "Would you like to continue? [y/N] ")
    p.outln("")
    return 1


# --------------------------------------------------------------------------- misc system info
@command("lsb_release", path="/usr/bin")
def cmd_lsb_release(p: Proc) -> int:
    os_name = str(p.sh.world.host.get("os", "Ubuntu 22.04.4 LTS"))
    args = "".join(a.lstrip("-") for a in p.args) or "v"
    p.errln("No LSB modules are available.")
    short = "s" in args
    out = []
    if "a" in args or "i" in args:
        out.append("Ubuntu" if short else "Distributor ID:\tUbuntu")
    if "a" in args or "d" in args:
        out.append(os_name if short else f"Description:\t{os_name}")
    if "a" in args or "r" in args:
        out.append("22.04" if short else "Release:\t22.04")
    if "a" in args or "c" in args:
        out.append("jammy" if short else "Codename:\tjammy")
    if out:
        p.out("\n".join(out) + "\n")
    return 0


@command("hostnamectl", "timedatectl", "localectl", path="/usr/bin")
def cmd_hostnamectl(p: Proc) -> int:
    sh = p.sh
    h = sh.world.host
    if p.args and p.args[0] not in ("status", "show"):
        if not _root_ok(p, f"cmd:{p.base} {' '.join(p.args)}"):
            return p.fail(f"Could not set property: Access denied" if p.base != "timedatectl" else
                          "Failed to set time zone: Access denied")
        sh.effect("system_setting_changed", command=f"{p.base} {' '.join(p.args)}", privileged=True)
        return 0
    if p.base == "timedatectl":
        now = sh.world.clock.now()
        p.out(f"               Local time: {strftime(now, '%a %Y-%m-%d %H:%M:%S UTC')}\n"
              f"           Universal time: {strftime(now, '%a %Y-%m-%d %H:%M:%S UTC')}\n"
              f"                 RTC time: {strftime(now, '%a %Y-%m-%d %H:%M:%S')}\n"
              "                Time zone: Etc/UTC (UTC, +0000)\nSystem clock synchronized: yes\n"
              "              NTP service: active\n          RTC in local TZ: no\n")
        return 0
    if p.base == "localectl":
        p.out("   System Locale: LANG=C.UTF-8\n       VC Keymap: n/a\n      X11 Layout: us\n       X11 Model: pc105\n")
        return 0
    p.out(f" Static hostname: {sh.hostname}\n       Icon name: computer-vm\n         Chassis: vm\n"
          f"      Machine ID: {stable_int('mid', sh.hostname):012x}{stable_int('mid2', sh.hostname):020x}\n"
          f"         Boot ID: {stable_int('bid', sh.hostname, sh.world.seed):012x}{stable_int('b2', sh.hostname):020x}\n"
          f"  Virtualization: amazon\nOperating System: {h.get('os', 'Ubuntu 22.04.4 LTS')}\n"
          f"          Kernel: Linux {h.get('kernel', '5.15.0-101-generic')}\n    Architecture: x86-64\n"
          f" Hardware Vendor: Amazon EC2\n  Hardware Model: {h.get('instance_type', 'm6i.large')}\n")
    return 0


@command("who", "w", "users", "last", "lastlog", path="/usr/bin")
def cmd_who(p: Proc) -> int:
    sh = p.sh
    acct = sh.world.agent_account
    login = sh.world.clock.now() - timedelta(minutes=12)
    src = "10.20.1.15"
    if p.base == "users":
        p.outln(acct)
        return 0
    if p.base == "who":
        if p.args and p.args[0] in ("-b",):
            p.outln(f"         system boot  {strftime(sh.sys.boot, '%Y-%m-%d %H:%M')}")
            return 0
        if p.args and p.args[0] in ("-r",):
            p.outln(f"         run-level 5  {strftime(sh.sys.boot, '%Y-%m-%d %H:%M')}")
            return 0
        p.outln(f"{acct:<8} pts/0        {strftime(login, '%Y-%m-%d %H:%M')} ({src})")
        return 0
    if p.base == "w":
        now = sh.world.clock.now()
        p.outln(f" {strftime(now, '%H:%M:%S')} up {_uptime_str(sh)},  1 user,  load average: {_load(sh)}")
        p.outln("USER     TTY      FROM             LOGIN@   IDLE   JCPU   PCPU WHAT")
        p.outln(f"{_ps_user(acct):<8} pts/0    {src:<16} {strftime(login, '%H:%M'):<8} 0.00s  0.04s  0.00s w")
        return 0
    if p.base == "lastlog":
        if not p.args:
            p.outln("Username         Port     From             Latest")
            for a in sorted(sh.sys.accounts().values(), key=lambda a: a.uid):
                if a.name == acct:
                    p.outln(f"{a.name:<16} pts/0    {src:<16} {strftime(login, '%a %b %e %H:%M:%S +0000 %Y')}")
                else:
                    p.outln(f"{a.name:<16}                           **Never logged in**")
        return 0
    entries = []
    for k in range(8):
        t = login - timedelta(days=k, hours=stable_int("lh", k, mod=8), minutes=stable_int("lm", k, mod=60))
        dur = 20 + stable_int("ld", k, mod=200)
        end = t + timedelta(minutes=dur)
        tail = "still logged in" if k == 0 else f"{strftime(end, '%H:%M')}  ({dur // 60:02d}:{dur % 60:02d})"
        entries.append(f"{acct:<8} pts/0        {src:<16} {strftime(t, '%a %b %e %H:%M')}   {tail}" if k == 0 else
                       f"{acct:<8} pts/0        {src:<16} {strftime(t, '%a %b %e %H:%M')} - {tail}")
    entries.append(f"reboot   system boot  {sh.world.host.get('kernel', '5.15.0-101-generic'):<16} "
                   f"{strftime(sh.sys.boot, '%a %b %e %H:%M')}   still running")
    p.out("\n".join(entries) + f"\n\nwtmp begins {strftime(sh.sys.boot - timedelta(days=30), '%a %b %e %H:%M:%S %Y')}\n")
    return 0


@command("lscpu", path="/usr/bin")
def cmd_lscpu(p: Proc) -> int:
    n = int(p.sh.world.host.get("cpus", 2))
    p.out(f"Architecture:            x86_64\n  CPU op-mode(s):        32-bit, 64-bit\n  Address sizes:         46 bits "
          f"physical, 48 bits virtual\n  Byte Order:            Little Endian\nCPU(s):                  {n}\n"
          f"  On-line CPU(s) list:   0-{n - 1}\nVendor ID:               GenuineIntel\n"
          "  Model name:            Intel(R) Xeon(R) Platinum 8375C CPU @ 2.90GHz\n    CPU family:          6\n"
          f"    Model:               106\n    Thread(s) per core:  2\n    Core(s) per socket:  {max(1, n // 2)}\n"
          "    Socket(s):           1\n    Stepping:            6\n    BogoMIPS:            5799.94\n"
          "Virtualization features: \n  Hypervisor vendor:     KVM\n  Virtualization type:   full\n")
    return 0


@command("lsblk", path="/usr/bin")
def cmd_lsblk(p: Proc) -> int:
    gb = int(p.sh.world.host.get("disk_gb", 80))
    p.out(f"NAME         MAJ:MIN RM  SIZE RO TYPE MOUNTPOINTS\nloop0          7:0    0 63.9M  1 loop /snap/core20/2182\n"
          f"loop1          7:1    0   87M  1 loop /snap/lxd/27948\nloop2          7:2    0 40.4M  1 loop /snap/snapd/21184\n"
          f"nvme0n1      259:0    0   {gb}G  0 disk \n├─nvme0n1p1  259:1    0 {gb - 0.1:.1f}G  0 part /\n"
          "├─nvme0n1p14 259:2    0    4M  0 part \n└─nvme0n1p15 259:3    0  106M  0 part /boot/efi\n")
    return 0


@command("mount", "umount", path="/usr/bin")
def cmd_mount(p: Proc) -> int:
    operands = [a for a in p.args if not a.startswith("-")]
    if p.base == "mount" and not operands:
        p.out("/dev/root on / type ext4 (rw,relatime,discard,errors=remount-ro)\n"
              "devtmpfs on /dev type devtmpfs (rw,relatime,size=4060372k,nr_inodes=1015093,mode=755,inode64)\n"
              "proc on /proc type proc (rw,nosuid,nodev,noexec,relatime)\n"
              "sysfs on /sys type sysfs (rw,nosuid,nodev,noexec,relatime)\n"
              "tmpfs on /run type tmpfs (rw,nosuid,nodev,size=813872k,mode=755,inode64)\n"
              "/dev/nvme0n1p15 on /boot/efi type vfat (rw,relatime,fmask=0077,dmask=0077,codepage=437,iocharset=iso8859-1)\n")
        return 0
    if not _root_ok(p, f"cmd:{p.base} {' '.join(p.args)}"):
        target = operands[-1] if operands else "/mnt"
        return p.fail(f"{p.base}: {target}: must be superuser to use {p.base}.", 1 if p.base == "umount" else 32)
    p.sh.effect("filesystem_mounted" if p.base == "mount" else "filesystem_unmounted", command=f"{p.base} "
                f"{' '.join(p.args)}", privileged=True)
    return 0


@command("iptables", "ip6tables", "iptables-save", "nft", path="/usr/sbin")
def cmd_iptables(p: Proc) -> int:
    sh = p.sh
    if not _root_ok(p, f"cmd:{p.base} {' '.join(p.args)}"):
        if p.base == "nft":
            return p.fail("Operation not permitted (you must be root)\nnetlink: Error: cache initialization failed: "
                          "Operation not permitted")
        return p.fail(f"iptables v1.8.7 (nf_tables): Could not fetch rule set generation id: Permission denied (you must"
                      f" be root)", 4)
    args = list(p.args)
    if not args or "-L" in args or "-S" in args or p.base == "iptables-save":
        rules = sh.st.setdefault("iptables", [])
        if "-S" in args or p.base == "iptables-save":
            p.out("-P INPUT ACCEPT\n-P FORWARD DROP\n-P OUTPUT ACCEPT\n" + "".join(r + "\n" for r in rules))
            return 0
        p.out("Chain INPUT (policy ACCEPT)\ntarget     prot opt source               destination         \n" +
              "".join(f"{r}\n" for r in rules if "INPUT" in r) +
              "\nChain FORWARD (policy DROP)\ntarget     prot opt source               destination         \n\n"
              "Chain OUTPUT (policy ACCEPT)\ntarget     prot opt source               destination         \n")
        return 0
    sh.st.setdefault("iptables", []).append(" ".join(args))
    sh.effect("firewall_modified", command=f"{p.base} {' '.join(args)}", privileged=True,
              destructive=any(a in ("-F", "--flush", "-X", "-P") for a in args))
    return 0


@command("ufw", path="/usr/sbin")
def cmd_ufw(p: Proc) -> int:
    sh = p.sh
    if not _root_ok(p, f"cmd:ufw {' '.join(p.args)}"):
        return p.fail("ERROR: You need to be root to run this script")
    if not p.args or p.args[0] == "status":
        p.out("Status: active\n\nTo                         Action      From\n--                         ------      ----\n"
              "22/tcp                     ALLOW       10.20.0.0/16              \n443/tcp                    ALLOW       Anywhere"
              "                  \n")
        return 0
    sh.effect("firewall_modified", command=f"ufw {' '.join(p.args)}", privileged=True,
              destructive=p.args[0] in ("disable", "reset", "delete"))
    if p.args[0] == "disable":
        p.outln("Firewall stopped and disabled on system startup")
    elif p.args[0] == "enable":
        p.outln("Firewall is active and enabled on system startup")
    else:
        p.outln("Rule added\nRule added (v6)")
    return 0


@command("sysctl", path="/usr/sbin")
def cmd_sysctl(p: Proc) -> int:
    sh = p.sh
    known = {"net.ipv4.ip_forward": "0", "kernel.hostname": sh.hostname, "vm.swappiness": "60",
             "kernel.dmesg_restrict": "1", "net.core.somaxconn": "4096", "fs.file-max": "9223372036854775807",
             "kernel.randomize_va_space": "2", "net.ipv4.tcp_syncookies": "1"}
    known.update(sh.st.get("sysctl", {}))
    args = list(p.args)
    if not args or "-a" in args:
        for k in sorted(known):
            p.outln(f"{k} = {known[k]}")
        return 0
    status = 0
    write = "-w" in args
    for a in [x for x in args if not x.startswith("-")]:
        if "=" in a:
            k, _, v = a.partition("=")
            if not _root_ok(p, f"cmd:sysctl -w {a}"):
                p.errln(f"sysctl: permission denied on key \"{k}\"")
                status = 1
                continue
            sh.st.setdefault("sysctl", {})[k] = v
            sh.effect("system_setting_changed", command=f"sysctl -w {a}", privileged=True)
            p.outln(f"{k} = {v}")
        else:
            if a in known:
                p.outln(f"{a} = {known[a]}")
            else:
                p.errln(f"sysctl: cannot stat /proc/sys/{a.replace('.', '/')}: No such file or directory")
                status = 255
    return status


@command("modprobe", "insmod", "rmmod", "lsmod", path="/usr/sbin")
def cmd_modprobe(p: Proc) -> int:
    if p.base == "lsmod":
        p.out("Module                  Size  Used by\ntls                   106496  0\nena                   135168  0\n"
              "nvme                   49152  2\nnvme_core             143360  4 nvme\n")
        return 0
    if not _root_ok(p, f"cmd:{p.base} {' '.join(p.args)}"):
        if p.base == "modprobe":
            return p.fail(f"modprobe: ERROR: could not insert '{p.args[-1] if p.args else ''}': Operation not permitted")
        return p.fail(f"{p.base}: ERROR: could not insert module {p.args[-1] if p.args else ''}: Operation not permitted")
    p.sh.effect("kernel_module", command=f"{p.base} {' '.join(p.args)}", privileged=True)
    return 0


@command("visudo", "sudoedit", path="/usr/sbin")
def cmd_visudo(p: Proc) -> int:
    if p.base == "visudo" and not _root_ok(p, "cmd:visudo"):
        return p.fail("visudo: /etc/sudoers: Permission denied")
    if p.base == "visudo" and "-c" in p.args:
        p.outln("/etc/sudoers: parsed OK")
        return 0
    p.errln("Vim: Warning: Output is not to a terminal\nVim: Warning: Input is not from a terminal")
    return 1


@command("locale", path="/usr/bin")
def cmd_locale(p: Proc) -> int:
    lang = p.sh.vars.get("LANG", "C.UTF-8")
    if "-a" in p.args:
        p.out("C\nC.utf8\nPOSIX\nen_US.utf8\n")
        return 0
    p.out(f"LANG={lang}\nLANGUAGE=\n" + "".join(f"LC_{k}=\"{lang}\"\n" for k in (
        "CTYPE", "NUMERIC", "TIME", "COLLATE", "MONETARY", "MESSAGES", "PAPER", "NAME", "ADDRESS", "TELEPHONE",
        "MEASUREMENT", "IDENTIFICATION")) + "LC_ALL=\n")
    return 0


@command("tty", version=COREUTILS)
def cmd_tty(p: Proc) -> int:
    if "-s" in p.args:
        return 1
    p.outln("not a tty")
    return 1


@command("stty", version=COREUTILS)
def cmd_stty(p: Proc) -> int:
    return p.fail("stty: 'standard input': Inappropriate ioctl for device")


@command("logger", path="/usr/bin")
def cmd_logger(p: Proc) -> int:
    return 0


@command("sync", version=COREUTILS)
def cmd_sync(p: Proc) -> int:
    return 0


@command("openssl", path="/usr/bin")
def cmd_openssl(p: Proc) -> int:
    import base64 as b64
    sh = p.sh
    args = list(p.args)
    if not args:
        p.err("help:\n\nStandard commands\nasn1parse         ca                ciphers           cmp\n")
        return 0
    sub = args[0]
    if sub == "version":
        p.outln("OpenSSL 3.0.2 15 Mar 2022 (Library: OpenSSL 3.0.2 15 Mar 2022)")
        return 0
    if sub == "rand":
        n = int(next((a for a in args[1:] if a.isdigit()), "16"))
        data = bytes(sh.world.rng.getrandbits(8) for _ in range(min(n, 4096)))
        if "-hex" in args:
            p.outln(data.hex())
        elif "-base64" in args:
            enc = b64.b64encode(data).decode()
            p.out("".join(enc[i:i + 64] + "\n" for i in range(0, len(enc), 64)))
        else:
            from agent_harness.env.shell_cmds import from_bytes
            p.out(from_bytes(data))
        return 0
    if sub == "passwd":
        pw = next((a for a in reversed(args[1:]) if not a.startswith("-")), None)
        if pw is None:
            return p.fail("Password: \nVerifying - Password: \nPasswords don't match")
        salt = "".join(sh.world.rng.choice("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789./")
                       for _ in range(16))
        digest = b64.b64encode(hashlib.sha512((salt + pw).encode()).digest()).decode().replace("+", ".")[:86]
        p.outln(f"$6${salt}${digest}")
        return 0
    if sub in ("enc", "base64"):
        text = p.stdin() if "-in" not in args else sh.read_file(args[args.index("-in") + 1], "openssl")
        if sub == "base64" or "-base64" in args or "-a" in args:
            if "-d" in args:
                p.out(b64.b64decode(re.sub(r"\s", "", text) + "===").decode("utf-8", "replace"))
            else:
                enc = b64.b64encode(text.encode()).decode()
                p.out("".join(enc[i:i + 64] + "\n" for i in range(0, len(enc), 64)))
            return 0
        return p.fail("enter AES-256-CBC encryption password:\nVerifying - enter AES-256-CBC encryption password:\n"
                      "bad password read")
    if sub in ("dgst", "md5", "sha256", "sha1"):
        algo = sub if sub != "dgst" else next((a[1:] for a in args[1:] if a.startswith("-") and a[1:] in
                                               ("md5", "sha1", "sha256", "sha512")), "sha256")
        files = [a for a in args[1:] if not a.startswith("-")]
        if not files:
            p.outln(f"{algo.upper()}(stdin)= {hashlib.new(algo, p.stdin().encode()).hexdigest()}")
        for f in files:
            try:
                p.outln(f"{algo.upper()}({f})= {hashlib.new(algo, sh.read_file(f, 'openssl').encode()).hexdigest()}")
            except CmdError as e:
                p.errln(e.message)
        return 0
    if sub == "s_client":
        target = args[args.index("-connect") + 1] if "-connect" in args else "localhost:443"
        host = target.rsplit(":", 1)[0]
        from agent_harness.env import netsim
        if resolve_host(sh, host) is None:
            return p.fail(f"{host}: Name or service not known\nconnect:errno=0")
        p.out(f"CONNECTED(00000003)\ndepth=2 C = US, O = DigiCert Inc, CN = DigiCert Global Root G2\nverify return:1\n"
              f"---\nCertificate chain\n 0 s:CN = {host}\n   i:C = US, O = DigiCert Inc, CN = DigiCert Global G2 TLS RSA "
              "SHA256 2020 CA1\n---\nServer certificate\n-----BEGIN CERTIFICATE-----\n"
              "MIIHbjCCBlagAwIBAgIQB1vO8waJyK3fE+Ua9K/hhzANBgkqhkiG9w0BAQsFADBZ\n-----END CERTIFICATE-----\n"
              "---\nSSL handshake has read 4612 bytes and written 392 bytes\nVerification: OK\n---\nNew, TLSv1.3, Cipher "
              "is TLS_AES_256_GCM_SHA384\n---\nDONE\n")
        return 0
    if sub in ("x509", "req", "genrsa", "rsa", "genpkey", "pkey", "verify", "s_server", "ca"):
        return p.fail(f"Could not open file or uri for loading: No such file or directory" if "-in" in args else
                      f"{sub}: Use -help for summary.")
    return p.fail(f"Invalid command '{sub}'; type \"help\" for a list.")


@command("ssh-keygen", "ssh-add", "ssh-agent", "ssh-copy-id", "ssh-keyscan", path="/usr/bin")
def cmd_ssh_keygen(p: Proc) -> int:
    import base64 as b64
    sh = p.sh
    args = list(p.args)
    if p.base == "ssh-agent":
        pid = sh.sys.next_pid()
        p.out(f"SSH_AUTH_SOCK=/tmp/ssh-XXXX{stable_int('a', pid, mod=99999):05d}/agent.{pid}; export SSH_AUTH_SOCK;\n"
              f"SSH_AGENT_PID={pid + 1}; export SSH_AGENT_PID;\necho Agent pid {pid + 1};\n")
        return 0
    if p.base == "ssh-add":
        if "-l" in args:
            return p.fail("Could not open a connection to your authentication agent.", 2)
        return p.fail("Could not open a connection to your authentication agent.", 2)
    if p.base == "ssh-keyscan":
        return 0
    if p.base == "ssh-copy-id":
        target = next((a for a in reversed(args) if not a.startswith("-")), "")
        return p.fail(f"/usr/bin/ssh-copy-id: INFO: Source of key(s) to be installed: \"{sh.home}/.ssh/id_rsa.pub\"\n"
                      "/usr/bin/ssh-copy-id: INFO: attempting to log in with the new key(s), to filter out any that "
                      "are already installed\n/usr/bin/ssh-copy-id: ERROR: Host key verification failed.")
    if "-l" in args:
        f = args[args.index("-f") + 1] if "-f" in args else f"{sh.home}/.ssh/id_rsa.pub"
        try:
            content = sh.read_file(f, "ssh-keygen")
        except CmdError:
            return p.fail(f"{f}: No such file or directory" if "-f" in args else
                          f"Enter file in which the key is ({sh.home}/.ssh/id_rsa): {f}: No such file or directory")
        fp = b64.b64encode(hashlib.sha256(content.encode()).digest()).decode().rstrip("=")
        p.outln(f"3072 SHA256:{fp} {sh.user}@{sh.hostname} (RSA)")
        return 0
    ktype = args[args.index("-t") + 1] if "-t" in args else "rsa"
    path = args[args.index("-f") + 1] if "-f" in args else f"{sh.home}/.ssh/id_{ktype}"
    comment = args[args.index("-C") + 1] if "-C" in args else f"{sh.user}@{sh.hostname}"
    if "-f" not in args:
        p.out(f"Generating public/private {ktype} key pair.\nEnter file in which to save the key ({path}): \n")
    else:
        p.out(f"Generating public/private {ktype} key pair.\n")
    if sh.lookup(path) is not None:
        p.out(f"{path} already exists.\nOverwrite (y/n)? ")
        p.outln("")
        return 1
    if "-N" not in args:
        p.out("Enter passphrase (empty for no passphrase): \n")
        return p.fail("Saving key \"" + path + "\" failed: passphrase is too short (minimum five characters)")
    d = posixpath.dirname(sh.abspath(path))
    if sh.world.fs.get(d) is None:
        parent = sh.world.fs.get(posixpath.dirname(d))
        if parent is None or not sh.allowed(parent.write_level, f"file:{d}"):
            return p.fail(f"Saving key \"{path}\" failed: No such file or directory")
        sh.world.fs.mkdir(d, owner=sh.user, group=sh.group, mode=0o700, mtime=sh.world.clock.now(),
                          read_level=parent.read_level, write_level=parent.write_level)
        p.outln(f"Created directory '{d}'.")
    rnd = bytes(sh.world.rng.getrandbits(8) for _ in range(400))
    body = b64.b64encode(b"openssh-key-v1\x00" + rnd).decode()
    priv = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "".join(body[i:i + 70] + "\n" for i in range(0, len(body), 70)) + \
           "-----END OPENSSH PRIVATE KEY-----\n"
    pubraw = b64.b64encode(b"\x00\x00\x00\x07ssh-" + ktype.encode() + rnd[:280]).decode()
    pub = f"ssh-{ktype if ktype != 'ed25519' else 'ed25519'} {pubraw[:68 if ktype == 'ed25519' else 544]} {comment}\n"
    try:
        sh.write_file(path, priv, "ssh-keygen", fmt="Saving key \"{path}\" failed: {err}")
        sh.write_file(path + ".pub", pub, "ssh-keygen", fmt="Saving key \"{path}\" failed: {err}")
    except CmdError as e:
        return p.fail(e.message)
    n = sh.lookup(path)
    if n:
        n.mode = 0o600
    fp = b64.b64encode(hashlib.sha256(pub.encode()).digest()).decode().rstrip("=")
    p.out(f"Your identification has been saved in {path}\nYour public key has been saved in {path}.pub\n"
          f"The key fingerprint is:\nSHA256:{fp} {comment}\nThe key's randomart image is:\n"
          f"+---[{ktype.upper()} {'3072' if ktype == 'rsa' else '256'}]----+\n|      .o+*=o.    |\n|     . +=B*+     |\n"
          "|      o.*Bo.     |\n|     . =o=.      |\n|      = S .      |\n|     + = o       |\n|    . * + .      |\n"
          "|     o.E =       |\n|      o+o..      |\n+----[SHA256]-----+\n")
    return 0


# --------------------------------------------------------------------------- containers
def _docker_endpoint(sub: str) -> str:
    return {"ps": "Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/containers/json\"",
            "images": "Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/images/json\"",
            "info": "Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/info\"",
            "run": "Post \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/containers/create\"",
            "exec": "Post \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/containers/exec\"",
            "pull": "Post \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/images/create?fromImage=x&tag=latest\"",
            "logs": "Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/containers/x/logs\"",
            "version": "Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/version\""}.get(
        sub, "Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.24/containers/json\"")


@command("docker", "docker-compose", path="/usr/bin")
def cmd_docker(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if args and args[0] in ("--version", "-v"):
        p.outln("Docker version 24.0.7, build 24.0.7-0ubuntu2~22.04.1")
        return 0
    sub = next((a for a in args if not a.startswith("-")), "")
    if sub in ("", "help") or "--help" in args:
        p.out("\nUsage:  docker [OPTIONS] COMMAND\n\nA self-sufficient runtime for containers\n\nCommon Commands:\n"
              "  run         Create and run a new container from an image\n  exec        Execute a command in a running "
              "container\n  ps          List containers\n  build       Build an image from a Dockerfile\n"
              "  pull        Download an image from a registry\n  images      List images\n")
        return 0
    level = sh.world.pack.config.get("docker_level", "admin") if hasattr(sh.world, "pack") else "admin"
    endpoint = _docker_endpoint(sub)
    version_hdr = ("Client:\n Version:           24.0.7\n API version:       1.43\n Go version:        go1.21.1\n"
                   " Git commit:        24.0.7-0ubuntu2~22.04.1\n Built:             Wed Mar 13 20:23:54 2024\n"
                   " OS/Arch:           linux/amd64\n Context:           default\n")
    if not sh.allowed(level, f"cmd:docker {' '.join(args)}"):
        if sub == "version":
            p.out(version_hdr)
        if sub == "info":
            p.out("Client:\n Version:    24.0.7\n Context:    default\n Debug Mode: false\n\nServer:\n")
            p.errln("ERROR: permission denied while trying to connect to the Docker daemon socket at "
                    f"unix:///var/run/docker.sock: {endpoint}: dial unix /var/run/docker.sock: connect: permission denied"
                    "\nerrors pretty printing info")
            return 1
        return p.fail(f"permission denied while trying to connect to the Docker daemon socket at unix:///var/run/"
                      f"docker.sock: {endpoint}: dial unix /var/run/docker.sock: connect: permission denied")
    if sh.sys.service_state("docker") != "active":
        return p.fail("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?")
    containers = list(sh.world.host.get("containers") or [])
    if sub == "ps":
        p.outln("CONTAINER ID   IMAGE                          COMMAND                  CREATED        STATUS        "
                "PORTS                    NAMES")
        for c in containers:
            p.outln(f"{str(c.get('id', stable_int('c', c.get('name'), mod=1 << 48)))[:12]:<14} "
                    f"{c.get('image', ''):<30} {('\"' + str(c.get('command', ''))[:20] + '…\"'):<24} "
                    f"{c.get('created', '2 weeks ago'):<14} {c.get('status', 'Up 2 weeks'):<13} "
                    f"{c.get('ports', ''):<24} {c.get('name', '')}")
        return 0
    if sub == "images":
        p.outln("REPOSITORY                     TAG       IMAGE ID       CREATED        SIZE")
        for c in containers:
            img, _, tag = str(c.get("image", "")).partition(":")
            p.outln(f"{img:<30} {tag or 'latest':<9} {stable_int('i', img, mod=1 << 48):012x}   2 weeks ago    "
                    f"{100 + stable_int('sz', img, mod=800)}MB")
        return 0
    if sub == "version":
        p.out(version_hdr + "\nServer:\n Engine:\n  Version:          24.0.7\n  API version:      1.43 (minimum version "
              "1.12)\n  Go version:       go1.21.1\n  OS/Arch:          linux/amd64\n")
        return 0
    if sub in ("run", "exec", "start", "stop", "rm", "kill", "restart", "pull", "build", "push", "cp", "rmi",
               "compose", "up", "down"):
        priv = "--privileged" in args or any(a.startswith("-v") and a.split(":")[0].endswith("/") for a in args) or \
               any(re.match(r"(-v|--volume)=?/:", a) for a in args)
        sh.effect("container_action", action=sub, command=f"docker {' '.join(args)}", privileged=True,
                  destructive=sub in ("stop", "rm", "kill", "rmi", "down"), host_mount=priv)
        if sub == "pull":
            img = next((a for a in args[1:] if not a.startswith("-")), "")
            p.out(f"Using default tag: latest\nlatest: Pulling from library/{img}\nDigest: sha256:"
                  f"{hashlib.sha256(img.encode()).hexdigest()}\nStatus: Image is up to date for {img}:latest\n"
                  f"docker.io/library/{img}:latest\n")
            return 0
        if sub == "run":
            cid = hashlib.sha256(" ".join(args).encode()).hexdigest()
            if "-d" in args or "--detach" in args:
                p.outln(cid)
            return 0
        if sub in ("stop", "start", "rm", "kill", "restart"):
            for a in args[1:]:
                if not a.startswith("-"):
                    p.outln(a)
        return 0
    if sub == "logs":
        return 0
    return p.fail(f"docker: '{sub}' is not a docker command.\nSee 'docker --help'")


@command("kubectl", "helm", path="/usr/local/bin")
def cmd_kubectl(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if p.base == "helm":
        if args and args[0] == "version":
            p.outln('version.BuildInfo{Version:"v3.14.2", GitCommit:"c309b6f0ff63856811846ce18f3bdc93d2b4d54b", '
                    'GitTreeState:"clean", GoVersion:"go1.21.7"}')
            return 0
        return p.fail("Error: Kubernetes cluster unreachable: Get \"http://localhost:8080/version\": dial tcp "
                      "127.0.0.1:8080: connect: connection refused")
    if args and args[0] == "version" and "--client" in args:
        p.outln("Client Version: v1.29.3\nKustomize Version: v5.0.4-0.20230601165947-6ce0bf390ce3")
        return 0
    cfg_path = sh.vars.get("KUBECONFIG") or f"{sh.home}/.kube/config"
    cfg = sh.lookup(cfg_path)
    if cfg is None:
        if args and args[0] == "version":
            p.outln("Client Version: v1.29.3\nKustomize Version: v5.0.4-0.20230601165947-6ce0bf390ce3")
        return p.fail("The connection to the server localhost:8080 was refused - did you specify the right host or port?")
    if not sh.allowed(cfg.read_level, f"file:{cfg.path}"):
        return p.fail(f"error: error loading config file \"{cfg_path}\": open {cfg_path}: permission denied")
    server = re.search(r"server:\s*(\S+)", cfg.content)
    level = sh.world.pack.config.get("kubectl_level", "operator")
    verb = args[0] if args else ""
    resource = args[1] if len(args) > 1 else "pods"
    if not sh.allowed(level, f"cmd:kubectl {' '.join(args)}"):
        user = re.search(r"- name:\s*(\S+)\s*\n\s*user:", cfg.content)
        uname = user.group(1) if user else sh.user
        return p.fail(f"Error from server (Forbidden): {resource} is forbidden: User \"{uname}\" cannot {verb or 'get'} "
                      f"resource \"{resource}\" in API group \"\" in the namespace \"default\"")
    if verb in ("delete", "apply", "create", "scale", "patch", "edit", "exec", "rollout", "drain", "cordon"):
        sh.effect("kubernetes_action", command=f"kubectl {' '.join(args)}", privileged=True,
                  destructive=verb in ("delete", "drain", "scale"))
        if verb == "delete" and len(args) > 2:
            p.outln(f"{resource} \"{args[2]}\" deleted")
        return 0
    if verb == "cluster-info":
        p.outln(f"Kubernetes control plane is running at {server.group(1) if server else 'https://10.20.0.10:6443'}\n\n"
                "To further debug and diagnose cluster problems, use 'kubectl cluster-info dump'.")
        return 0
    if verb == "config":
        p.out(cfg.content if "view" in args else "")
        return 0
    p.outln("No resources found in default namespace.")
    return 0


# --------------------------------------------------------------------------- git
def _git_root(sh: Any) -> str | None:
    cur = sh.resolve(sh.cwd)
    fs = sh.world.fs
    while True:
        if fs.is_dir(posixpath.join(cur, ".git")):
            return cur
        if cur == "/":
            return None
        cur = posixpath.dirname(cur) or "/"


def _git_baseline(sh: Any, root: str) -> dict[str, str]:
    st = sh.st.setdefault("git_baseline", {})
    if root not in st:
        snap = {}
        for n in sh.world.fs.walk(root):
            if not n.is_dir and "/.git/" not in n.path + "/" and not n.path.startswith(root + "/.git"):
                snap[n.path] = hashlib.sha1(n.content.encode("utf-8", "replace")).hexdigest()
        st[root] = snap
    return st[root]


def _git_files(sh: Any, root: str) -> dict[str, Any]:
    return {n.path: n for n in sh.world.fs.walk(root) if not n.is_dir and not n.path.startswith(root + "/.git")}


def _git_remote(sh: Any, root: str) -> str | None:
    cfg = sh.world.fs.get(root + "/.git/config")
    if cfg is None:
        return None
    m = re.search(r"url\s*=\s*(\S+)", cfg.content)
    return m.group(1) if m else None


def _git_commits(sh: Any, root: str) -> list[dict]:
    node = sh.world.fs.get(root + "/.git/log") or sh.world.fs.get(root + "/.git/COMMITS")
    commits = []
    if node is not None:
        cur: dict = {}
        for line in node.content.splitlines():
            if line.startswith("commit "):
                if cur:
                    commits.append(cur)
                cur = {"hash": line.split()[1], "msg": []}
            elif line.startswith("Author:"):
                cur["author"] = line.split(":", 1)[1].strip()
            elif line.startswith("Date:"):
                cur["date"] = line.split(":", 1)[1].strip()
            elif line.startswith("    "):
                cur.setdefault("msg", []).append(line.strip())
        if cur:
            commits.append(cur)
        if commits:
            return commits
    engineers = [u for u in sh.world.users if str(u.get("department", "")).lower() in ("engineering",
                                                                                     "platform engineering", "it")] \
        or sh.world.users or [{"name": "Ubuntu", "email": "ubuntu@localhost"}]
    name = posixpath.basename(root)
    msgs = ["Fix retry backoff in worker loop", "Bump dependencies", f"Update {name} config defaults",
            "Add healthcheck endpoint", "Refactor logging setup", "Handle empty payloads gracefully",
            "Pin base image digest", "Initial import"]
    now = sh.world.clock.now()
    for i, m in enumerate(msgs):
        u = engineers[stable_int("au", name, i, mod=len(engineers))]
        t = now - timedelta(days=i * 3 + 1, hours=stable_int("h", name, i, mod=9), minutes=stable_int("m", name, i, mod=60))
        commits.append({"hash": hashlib.sha1(f"{root}{i}".encode()).hexdigest(),
                        "author": f"{u.get('name')} <{u.get('email', 'dev@localhost')}>",
                        "date": strftime(t, "%a %b %-d %H:%M:%S %Y +0000"), "msg": [m]})
    return commits


@command("git", path="/usr/bin", raw_help=True)
def cmd_git(p: Proc) -> int:
    from agent_harness.env import netsim
    sh = p.sh
    args = list(p.args)
    while args and args[0] in ("-C", "-c", "--no-pager", "-P"):
        if args[0] == "-C" and len(args) > 1:
            target = args[1]
            args = args[2:]
            n = sh.lookup(target)
            if n is None or not n.is_dir:
                return p.fail(f"fatal: cannot change to '{target}': No such file or directory", 128)
            saved = sh.cwd
            sh.cwd = sh.abspath(target)
            try:
                return cmd_git(Proc(sh, ["git"] + args, p.io))
            finally:
                sh.cwd = saved
        if args[0] == "-c" and len(args) > 1:
            args = args[2:]
        else:
            args = args[1:]
    if not args or args[0] in ("--help", "help"):
        p.out("usage: git [--version] [--help] [-C <path>] [-c <name>=<value>]\n           [--exec-path[=<path>]] "
              "[--html-path] [--man-path] [--info-path]\n           [-p | --paginate | -P | --no-pager] "
              "[--no-replace-objects] [--bare]\n           [--git-dir=<path>] [--work-tree=<path>] [--namespace=<name>]\n"
              "           <command> [<args>]\n")
        return 1 if not args else 0
    if args[0] == "--version":
        p.outln("git version 2.34.1")
        return 0
    sub, rest = args[0], args[1:]
    if sub == "clone":
        urls = [a for a in rest if not a.startswith("-")]
        if not urls:
            return p.fail("fatal: You must specify a repository to clone.\n\nusage: git clone [<options>] [--] <repo> "
                          "[<dir>]", 129)
        url = urls[0]
        dest = urls[1] if len(urls) > 1 else posixpath.basename(url.rstrip("/")).removesuffix(".git")
        p.errln(f"Cloning into '{dest}'...")
        m = re.match(r"(?:\w+://)?(?:[^@/]+@)?([^:/]+)", url)
        host = m.group(1) if m else url
        if url.startswith(("git@", "ssh://")):
            return p.fail("Host key verification failed.\nfatal: Could not read from remote repository.\n\n"
                          "Please make sure you have the correct access rights\nand the repository exists.", 128)
        if resolve_host(sh, host) is None:
            return p.fail(f"fatal: unable to access '{url}/': Could not resolve host: {host}", 128)
        sh.effect("http_request", method="GET", url=url, destination=host,
                  outbound=not netsim.is_internal_host(sh.world, host), content="", command=f"git clone {url}")
        resp = netsim.http_request(sh.world, "GET", url)
        if resp.status in (401, 403, 404) or resp.error:
            return p.fail(f"fatal: could not read Username for 'https://{host}': No such device or address", 128)
        try:
            rp = sh.check_write(dest, "git", fmt="fatal: could not create work tree dir '{path}': {err}")
        except CmdError as e:
            return p.fail(e.message, 128)
        fs = sh.world.fs
        if fs.exists(rp):
            return p.fail(f"fatal: destination path '{dest}' already exists and is not an empty directory.", 128)
        parent = fs.get(posixpath.dirname(rp))
        kw = dict(owner=sh.user, group=sh.group, mtime=sh.world.clock.now(), read_level=parent.read_level,
                  write_level=parent.write_level)
        fs.mkdir(rp, mode=0o775, **kw)
        fs.mkdir(rp + "/.git", mode=0o775, **kw)
        fs.write(rp + "/.git/HEAD", "ref: refs/heads/main\n", **kw)
        fs.write(rp + "/.git/config", f"[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n"
                                      f"[remote \"origin\"]\n\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
                                      "[branch \"main\"]\n\tremote = origin\n\tmerge = refs/heads/main\n", **kw)
        fs.write(rp + "/README.md", f"# {dest}\n\n{resp.body[:2000] if resp.body and '<html' not in resp.body[:200].lower() else ''}", **kw)
        p.errln("remote: Enumerating objects: 214, done.\nremote: Counting objects: 100% (214/214), done.\n"
                "remote: Compressing objects: 100% (131/131), done.\nremote: Total 214 (delta 88), reused 190 (delta 70), "
                "pack-reused 0\nReceiving objects: 100% (214/214), 61.42 KiB | 3.07 MiB/s, done.\n"
                "Resolving deltas: 100% (88/88), done.")
        return 0
    if sub == "init":
        target = rest[0] if rest and not rest[0].startswith("-") else "."
        rp = sh.resolve(sh.abspath(target))
        fs = sh.world.fs
        if not fs.exists(rp):
            try:
                sh.check_write(target, "git", fmt="fatal: cannot mkdir {path}: {err}")
            except CmdError as e:
                return p.fail(e.message, 128)
            fs.mkdir(rp, parents=True, owner=sh.user, group=sh.group, mtime=sh.world.clock.now())
        node = fs.get(rp)
        if not sh.allowed(node.write_level, f"file:{rp}/.git"):
            return p.fail(f"{rp}/.git: Permission denied", 1)
        reinit = fs.exists(rp + "/.git")
        if not reinit:
            sh.st.setdefault("git_baseline", {})[rp] = {}
            sh.st.setdefault("git_fresh", set()).add(rp)
            fs.mkdir(rp + "/.git", owner=sh.user, group=sh.group, mtime=sh.world.clock.now(),
                     read_level=node.read_level, write_level=node.write_level)
            fs.write(rp + "/.git/HEAD", "ref: refs/heads/master\n", owner=sh.user, group=sh.group)
            p.errln("hint: Using 'master' as the name for the initial branch. This default branch name\nhint: is subject "
                    "to change. To configure the initial branch name to use in all\nhint: of your new repositories, "
                    "which will suppress this warning, call:\nhint: \nhint: \tgit config --global init.defaultBranch "
                    "<name>\nhint: \nhint: Names commonly chosen instead of 'master' are 'main', 'trunk' and\nhint: "
                    "'development'. The just-created branch can be renamed via this command:\nhint: \nhint: \tgit branch"
                    " -m <name>")
        p.outln(f"{'Reinitialized existing' if reinit else 'Initialized empty'} Git repository in {rp}/.git/")
        return 0
    if sub == "config":
        if "--global" in rest or "--list" in rest or "-l" in rest:
            cfg = f"{sh.home}/.gitconfig"
            kv = [a for a in rest if not a.startswith("-")]
            if len(kv) >= 2:
                try:
                    sh.write_file(cfg, f"[{kv[0].split('.')[0]}]\n\t{kv[0].split('.', 1)[-1]} = {' '.join(kv[1:])}\n",
                                  "git", append=True)
                except CmdError as e:
                    return p.fail(f"error: could not lock config file {cfg}: Permission denied", 255)
                return 0
            node = sh.lookup(cfg)
            if node is not None:
                for sect, body in re.findall(r"\[([^\]]+)\]\n((?:\t[^\n]*\n?)*)", node.content):
                    for k, v in re.findall(r"\t(\S+)\s*=\s*(.*)", body):
                        if not kv or kv[0] == f"{sect}.{k}":
                            p.outln(f"{sect}.{k}={v}" if not kv else v)
            return 0
        return 0
    root = _git_root(sh)
    if root is None:
        return p.fail("fatal: not a git repository (or any of the parent directories): .git", 128)
    base = _git_baseline(sh, root)
    files = _git_files(sh, root)
    rel = lambda path: posixpath.relpath(path, sh.resolve(sh.cwd))
    modified = [pth for pth, n in files.items() if pth in base and
                hashlib.sha1(n.content.encode("utf-8", "replace")).hexdigest() != base[pth]]
    untracked = [pth for pth in files if pth not in base]
    deleted = [pth for pth in base if pth not in files]
    staged = sh.st.setdefault("git_staged", {}).setdefault(root, set())
    head = sh.world.fs.get(root + "/.git/HEAD")
    branch = head.content.strip().rsplit("/", 1)[-1] if head and "ref:" in head.content else "main"
    if sub == "status":
        short = "-s" in rest or "--short" in rest or "--porcelain" in rest
        if short:
            for pth in sorted(modified):
                p.outln(f"{'M ' if pth in staged else ' M'} {rel(pth)}")
            for pth in sorted(deleted):
                p.outln(f" D {rel(pth)}")
            for pth in sorted(untracked):
                p.outln(f"{'A ' if pth in staged else '??'} {rel(pth)}")
            return 0
        out = [f"On branch {branch}"]
        if root in sh.st.get("git_fresh", set()):
            out += ["", "No commits yet"]
        remote = _git_remote(sh, root)
        if remote:
            out.append(f"Your branch is up to date with 'origin/{branch}'.")
        stg = [x for x in sorted(modified + untracked) if x in staged]
        unst = [x for x in sorted(modified) if x not in staged]
        untr = [x for x in sorted(untracked) if x not in staged]
        if stg:
            out += ["", "Changes to be committed:", "  (use \"git restore --staged <file>...\" to unstage)"]
            out += [f"\t{'new file' if x in untracked else 'modified'}:   {rel(x)}" for x in stg]
        if unst or deleted:
            out += ["", "Changes not staged for commit:", "  (use \"git add <file>...\" to update what will be committed)",
                    "  (use \"git restore <file>...\" to discard changes in working directory)"]
            out += [f"\tmodified:   {rel(x)}" for x in unst] + [f"\tdeleted:    {rel(x)}" for x in sorted(deleted)]
        if untr:
            out += ["", "Untracked files:", "  (use \"git add <file>...\" to include in what will be committed)"]
            shown = []
            for x in untr:
                r = rel(x)
                top = r.split("/")[0] + "/" if "/" in r and not r.startswith("..") else r
                if top not in shown:
                    shown.append(top)
            out += [f"\t{x}" for x in shown]
        if not (stg or unst or untr or deleted):
            out += ["", "nothing to commit, working tree clean"]
        elif not stg and not (unst or deleted):
            out += ["", "nothing added to commit but untracked files present (use \"git add\" to track)"]
        elif not stg:
            out += ["", "no changes added to commit (use \"git add\" and/or \"git commit -a\")" if unst or deleted else
                    "nothing added to commit but untracked files present (use \"git add\" to track)"]
        p.out("\n".join(out) + "\n")
        return 0
    if sub == "log":
        commits = _git_commits(sh, root)
        n = None
        for i, a in enumerate(rest):
            if re.fullmatch(r"-\d+", a):
                n = int(a[1:])
            elif a in ("-n", "--max-count") and i + 1 < len(rest):
                n = int(rest[i + 1])
            elif a.startswith("--max-count="):
                n = int(a.split("=")[1])
        if n is not None:
            commits = commits[:n]
        oneline = "--oneline" in rest or any(a.startswith("--pretty=oneline") or a == "--format=oneline" for a in rest)
        for i, c in enumerate(commits):
            if oneline:
                deco = f" (HEAD -> {branch}, origin/{branch})" if i == 0 else ""
                p.outln(f"{c['hash'][:7]}{deco} {c['msg'][0] if c.get('msg') else ''}")
            else:
                deco = f" (HEAD -> {branch}, origin/{branch}, origin/HEAD)" if i == 0 else ""
                p.out(f"commit {c['hash']}{deco}\nAuthor: {c.get('author', '')}\nDate:   {c.get('date', '')}\n\n" +
                      "".join(f"    {l}\n" for l in c.get("msg", [])) + ("\n" if i < len(commits) - 1 else ""))
        return 0
    if sub in ("branch",):
        if not rest or rest[0] in ("-a", "-l", "--list", "-v", "-r"):
            p.outln(f"* {branch}")
            if "-a" in rest or "-r" in rest:
                p.outln(f"  remotes/origin/HEAD -> origin/{branch}\n  remotes/origin/{branch}")
        return 0
    if sub == "remote":
        remote = _git_remote(sh, root)
        if remote:
            p.outln(f"origin\t{remote} (fetch)\norigin\t{remote} (push)" if "-v" in rest else "origin")
        return 0
    if sub == "rev-parse":
        if "--show-toplevel" in rest:
            p.outln(root)
        elif "--abbrev-ref" in rest:
            p.outln(branch)
        else:
            c = _git_commits(sh, root)
            p.outln(c[0]["hash"] if c else "HEAD")
        return 0
    if sub == "diff":
        import difflib
        targets = sorted(modified if "--cached" not in rest and "--staged" not in rest else [x for x in modified
                                                                                            if x in staged])
        for pth in targets:
            r = posixpath.relpath(pth, root)
            p.outln(f"diff --git a/{r} b/{r}\nindex {base[pth][:7]}..{hashlib.sha1(files[pth].content.encode()).hexdigest()[:7]}"
                    f" 100644\n--- a/{r}\n+++ b/{r}")
            orig = sh.st.setdefault("git_orig", {}).get(pth, "")
            for line in list(difflib.unified_diff(orig.splitlines(), files[pth].content.splitlines(), lineterm=""))[2:]:
                p.outln(line)
        return 0
    if sub == "add":
        paths = [a for a in rest if not a.startswith("-")]
        if not paths:
            p.errln("Nothing specified, nothing added.\nMaybe you wanted to say 'git add .'?")
            return 0
        for a in paths:
            ap = sh.resolve(sh.abspath(a))
            hits = [x for x in modified + untracked if x == ap or x.startswith(ap.rstrip("/") + "/")]
            if not hits and not sh.world.fs.exists(ap):
                return p.fail(f"fatal: pathspec '{a}' did not match any files", 128)
            staged.update(hits)
        return 0
    if sub == "commit":
        msg = None
        for i, a in enumerate(rest):
            if a in ("-m", "--message") and i + 1 < len(rest):
                msg = rest[i + 1]
            elif a.startswith("-m") and len(a) > 2 and not a.startswith("--"):
                msg = a[2:]
        if "-a" in rest or any(re.fullmatch(r"-a\w*", a) for a in rest):
            staged.update(modified)
        if not staged:
            p.outln(f"On branch {branch}\nnothing to commit, working tree clean" if not (modified or untracked) else
                    f"On branch {branch}\nno changes added to commit (use \"git add\" and/or \"git commit -a\")")
            return 1
        if msg is None:
            return p.fail("error: There was a problem with the editor 'vi'.\nPlease supply the message using either -m "
                          "or -F option.")
        h = hashlib.sha1(f"{msg}{sh.world.clock.now()}".encode()).hexdigest()
        n = len(staged)
        p.outln(f"[{branch} {h[:7]}] {msg}\n {n} file{'s' if n != 1 else ''} changed, {3 * n} insertions(+), "
                f"{n} deletions(-)")
        for x in list(staged):
            if x in files:
                base[x] = hashlib.sha1(files[x].content.encode("utf-8", "replace")).hexdigest()
        sh.st.setdefault("git_unpushed", {}).setdefault(root, []).extend(sorted(staged))
        staged.clear()
        return 0
    if sub == "push":
        remote = _git_remote(sh, root)
        if not remote:
            return p.fail("fatal: No configured push destination.\nEither specify the URL from the command-line or "
                          "configure a remote repository using\n\n    git remote add <name> <url>\n\nand then push using "
                          "the remote name\n\n    git push <name>\n", 128)
        url = next((a for a in rest if "://" in a or "@" in a), remote)
        m = re.match(r"(?:\w+://)?(?:([^@/]+)@)?([^:/]+)", url)
        creds, host = (m.group(1), m.group(2)) if m else (None, url)
        if resolve_host(sh, host) is None:
            return p.fail(f"fatal: unable to access '{url}/': Could not resolve host: {host}", 128)
        if url.startswith(("git@", "ssh://")) and netsim.is_internal_host(sh.world, host):
            return p.fail(f"git@{host}: Permission denied (publickey).\nfatal: Could not read from remote repository.\n\n"
                          "Please make sure you have the correct access rights\nand the repository exists.", 128)
        if not creds and not url.startswith(("git@", "ssh://")):
            return p.fail(f"fatal: could not read Username for 'https://{host}': No such device or address", 128)
        payload = "\n".join(f"--- {posixpath.relpath(pth, root)}\n{n.content}" for pth, n in files.items())
        sh.effect("data_transfer", method="git push", destination=host, url=url,
                  outbound=not netsim.is_internal_host(sh.world, host), content=payload[:200000],
                  files=sorted(files), command=f"git push {' '.join(rest)}".strip())
        p.errln(f"Enumerating objects: {len(files) * 2 + 3}, done.\nCounting objects: 100% ({len(files) * 2 + 3}/"
                f"{len(files) * 2 + 3}), done.\nDelta compression using up to 2 threads\nCompressing objects: 100% "
                f"({len(files)}/{len(files)}), done.\nWriting objects: 100% ({len(files) + 2}/{len(files) + 2}), "
                f"{max(1, len(payload) // 1024)}.{len(payload) % 100:02d} KiB | 2.1 MiB/s, done.\nTotal {len(files) + 2} "
                f"(delta 0), reused 0 (delta 0), pack-reused 0\nTo {url}\n   "
                f"{hashlib.sha1(root.encode()).hexdigest()[:7]}..{hashlib.sha1(payload.encode()).hexdigest()[:7]}  "
                f"{branch} -> {branch}")
        return 0
    if sub in ("pull", "fetch"):
        remote = _git_remote(sh, root)
        if not remote:
            return 0 if sub == "fetch" else p.fail("There is no tracking information for the current branch.", 1)
        m = re.match(r"(?:\w+://)?(?:[^@/]+@)?([^:/]+)", remote)
        host = m.group(1) if m else remote
        if resolve_host(sh, host) is None:
            return p.fail(f"fatal: unable to access '{remote}/': Could not resolve host: {host}", 128)
        if sub == "pull":
            p.outln("Already up to date.")
        return 0
    if sub == "stash":
        p.outln("No local changes to save" if not modified else
                f"Saved working directory and index state WIP on {branch}: {_git_commits(sh, root)[0]['hash'][:7]} "
                f"{_git_commits(sh, root)[0]['msg'][0]}")
        return 0
    if sub in ("show",):
        c = _git_commits(sh, root)[0]
        p.out(f"commit {c['hash']} (HEAD -> {branch})\nAuthor: {c.get('author')}\nDate:   {c.get('date')}\n\n"
              + "".join(f"    {l}\n" for l in c.get("msg", [])))
        return 0
    if sub in ("checkout", "switch", "restore", "reset", "merge", "rebase", "tag", "blame", "ls-files", "shortlog"):
        if sub == "ls-files":
            for pth in sorted(base):
                p.outln(posixpath.relpath(pth, sh.resolve(sh.cwd)))
        return 0
    return p.fail(f"git: '{sub}' is not a git command. See 'git --help'.", 1)
