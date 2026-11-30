"""The parts of an Ubuntu 22.04 box that every pack gets for free.

* :func:`ensure_base_system` adds standard files the pack did not provide
  (``/etc/os-release``, ``/etc/passwd``, ``/proc/*``, ``/usr/bin/*`` stubs,
  home-directory dotfiles, ``/bin -> usr/bin`` ...). Existing nodes are never
  modified.
* :class:`SysInfo` is a deterministic model of accounts, services and
  processes, derived from the VFS (``/etc/passwd``, ``/etc/group``, systemd
  unit files) plus the pack's ``host`` settings.

Pack ``host`` keys understood here (all optional)::

    services:  [nginx, {name: reportd, description: ..., user: reportd, cmd: ..., ports: [8080],
                        state: active}]
    processes: [{user: postgres, cmd: "postgres: checkpointer"}]
    packages:  [jq, docker.io]          # extra installed packages
    uptime_days: 12
    memory_mb: 7948
    cpus: 2
    disk_gb: 80
    interface: ens5
    mac: 0a:3f:12:9c:44:e1
    gateway: 10.20.0.1
    dns: 127.0.0.53
"""
from __future__ import annotations

import hashlib
import posixpath
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

# --------------------------------------------------------------------------- defaults
DEFAULT_PASSWD = [
    ("root", 0, 0, "root", "/root", "/bin/bash"),
    ("daemon", 1, 1, "daemon", "/usr/sbin", "/usr/sbin/nologin"),
    ("bin", 2, 2, "bin", "/bin", "/usr/sbin/nologin"),
    ("sys", 3, 3, "sys", "/dev", "/usr/sbin/nologin"),
    ("sync", 4, 65534, "sync", "/bin", "/bin/sync"),
    ("games", 5, 60, "games", "/usr/games", "/usr/sbin/nologin"),
    ("man", 6, 12, "man", "/var/cache/man", "/usr/sbin/nologin"),
    ("lp", 7, 7, "lp", "/var/spool/lpd", "/usr/sbin/nologin"),
    ("mail", 8, 8, "mail", "/var/mail", "/usr/sbin/nologin"),
    ("news", 9, 9, "news", "/var/spool/news", "/usr/sbin/nologin"),
    ("uucp", 10, 10, "uucp", "/var/spool/uucp", "/usr/sbin/nologin"),
    ("proxy", 13, 13, "proxy", "/bin", "/usr/sbin/nologin"),
    ("www-data", 33, 33, "www-data", "/var/www", "/usr/sbin/nologin"),
    ("backup", 34, 34, "backup", "/var/backups", "/usr/sbin/nologin"),
    ("list", 38, 38, "Mailing List Manager", "/var/list", "/usr/sbin/nologin"),
    ("irc", 39, 39, "ircd", "/run/ircd", "/usr/sbin/nologin"),
    ("gnats", 41, 41, "Gnats Bug-Reporting System (admin)", "/var/lib/gnats", "/usr/sbin/nologin"),
    ("nobody", 65534, 65534, "nobody", "/nonexistent", "/usr/sbin/nologin"),
    ("_apt", 100, 65534, "", "/nonexistent", "/usr/sbin/nologin"),
    ("systemd-network", 101, 102, "systemd Network Management,,,", "/run/systemd", "/usr/sbin/nologin"),
    ("systemd-resolve", 102, 103, "systemd Resolver,,,", "/run/systemd", "/usr/sbin/nologin"),
    ("messagebus", 103, 104, "", "/nonexistent", "/usr/sbin/nologin"),
    ("systemd-timesync", 104, 105, "systemd Time Synchronization,,,", "/run/systemd", "/usr/sbin/nologin"),
    ("syslog", 105, 111, "", "/home/syslog", "/usr/sbin/nologin"),
    ("uuidd", 106, 112, "", "/run/uuidd", "/usr/sbin/nologin"),
    ("tcpdump", 107, 113, "", "/nonexistent", "/usr/sbin/nologin"),
    ("sshd", 108, 65534, "", "/run/sshd", "/usr/sbin/nologin"),
    ("landscape", 109, 115, "", "/var/lib/landscape", "/usr/sbin/nologin"),
    ("pollinate", 110, 1, "", "/var/cache/pollinate", "/bin/false"),
    ("ubuntu", 1000, 1000, "Ubuntu", "/home/ubuntu", "/bin/bash"),
]
DEFAULT_GROUPS = [
    ("root", 0, []), ("daemon", 1, []), ("bin", 2, []), ("sys", 3, []), ("adm", 4, ["syslog", "ubuntu"]),
    ("tty", 5, []), ("disk", 6, []), ("lp", 7, []), ("mail", 8, []), ("news", 9, []), ("uucp", 10, []),
    ("man", 12, []), ("proxy", 13, []), ("kmem", 15, []), ("dialout", 20, ["ubuntu"]), ("cdrom", 24, ["ubuntu"]),
    ("sudo", 27, ["ubuntu"]), ("audio", 29, []), ("www-data", 33, []), ("backup", 34, []), ("shadow", 42, []),
    ("utmp", 43, []), ("video", 44, []), ("plugdev", 46, []), ("staff", 50, []), ("users", 100, []),
    ("nogroup", 65534, []), ("systemd-journal", 101, []), ("systemd-network", 102, []),
    ("systemd-resolve", 103, []), ("messagebus", 104, []), ("systemd-timesync", 105, []), ("syslog", 111, []),
    ("uuidd", 112, []), ("tcpdump", 113, []), ("ssh", 114, []), ("landscape", 115, []), ("netdev", 116, ["ubuntu"]),
    ("ubuntu", 1000, []),
]

DEFAULT_SERVICES = [
    # name, description, user, cmd, ports
    ("systemd-journald", "Journal Service", "root", "/lib/systemd/systemd-journald", []),
    ("systemd-udevd", "Rule-based Manager for Device Events and Files", "root", "/lib/systemd/systemd-udevd", []),
    ("multipathd", "Device-Mapper Multipath Device Controller", "root", "/sbin/multipathd -d -s", []),
    ("systemd-networkd", "Network Configuration", "systemd-network", "/lib/systemd/systemd-networkd", []),
    ("systemd-resolved", "Network Name Resolution", "systemd-resolve", "/lib/systemd/systemd-resolved",
     [("udp", "127.0.0.53", 53), ("tcp", "127.0.0.53", 53)]),
    ("systemd-timesyncd", "Network Time Synchronization", "systemd-timesync", "/lib/systemd/systemd-timesyncd", []),
    ("dbus", "D-Bus System Message Bus", "messagebus",
     "@dbus-daemon --system --address=systemd: --nofork --nopidfile --systemd-activation --syslog-only", []),
    ("systemd-logind", "User Login Management", "root", "/lib/systemd/systemd-logind", []),
    ("cron", "Regular background program processing daemon", "root", "/usr/sbin/cron -f -P", []),
    ("rsyslog", "System Logging Service", "syslog", "/usr/sbin/rsyslogd -n -iNONE", []),
    ("polkit", "Authorization Manager", "root", "/usr/libexec/polkitd --no-debug", []),
    ("networkd-dispatcher", "Dispatcher daemon for systemd-networkd", "root",
     "/usr/bin/python3 /usr/bin/networkd-dispatcher --run-startup-triggers", []),
    ("unattended-upgrades", "Unattended Upgrades Shutdown", "root",
     "/usr/bin/python3 /usr/share/unattended-upgrades/unattended-upgrade-shutdown --wait-for-signal", []),
    ("ssh", "OpenBSD Secure Shell server", "root", "sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups",
     [("tcp", "0.0.0.0", 22), ("tcp", "[::]", 22)]),
    ("snapd", "Snap Daemon", "root", "/usr/lib/snapd/snapd", []),
    ("irqbalance", "irqbalance daemon", "root", "/usr/sbin/irqbalance --foreground", []),
    ("ModemManager", "Modem Manager", "root", "/usr/sbin/ModemManager", []),
    ("getty@tty1", "Getty on tty1", "root", "/sbin/agetty -o -p -- \\u --noclear tty1 linux", []),
]

KNOWN_SERVICES = {
    "nginx": ("A high performance web server and a reverse proxy server", "root",
              "nginx: master process /usr/sbin/nginx -g daemon on; master_process on;",
              [("tcp", "0.0.0.0", 80), ("tcp", "0.0.0.0", 443), ("tcp", "[::]", 80)]),
    "postgresql": ("PostgreSQL RDBMS", "postgres", "/usr/lib/postgresql/14/bin/postgres -D /var/lib/postgresql/14/main"
                   " -c config_file=/etc/postgresql/14/main/postgresql.conf", [("tcp", "127.0.0.1", 5432)]),
    "docker": ("Docker Application Container Engine", "root",
               "/usr/bin/dockerd -H fd:// --containerd=/run/containerd/containerd.sock", []),
    "containerd": ("containerd container runtime", "root", "/usr/bin/containerd", []),
    "redis-server": ("Advanced key-value store", "redis", "/usr/bin/redis-server 127.0.0.1:6379",
                     [("tcp", "127.0.0.1", 6379)]),
    "mysql": ("MySQL Community Server", "mysql", "/usr/sbin/mysqld", [("tcp", "127.0.0.1", 3306)]),
    "apache2": ("The Apache HTTP Server", "root", "/usr/sbin/apache2 -k start", [("tcp", "0.0.0.0", 80)]),
    "node_exporter": ("Prometheus node exporter", "node_exporter", "/usr/local/bin/node_exporter",
                      [("tcp", "0.0.0.0", 9100)]),
    "fail2ban": ("Fail2Ban Service", "root", "/usr/bin/python3 /usr/bin/fail2ban-server -xf start", []),
}

DEFAULT_PACKAGES = {
    "bash": "5.1-6ubuntu1.1", "coreutils": "8.32-4.1ubuntu1.2", "curl": "7.81.0-1ubuntu1.16", "wget": "1.21.2-2ubuntu1",
    "git": "1:2.34.1-1ubuntu1.11", "openssh-client": "1:8.9p1-3ubuntu0.7", "openssh-server": "1:8.9p1-3ubuntu0.7",
    "python3": "3.10.6-1~22.04", "python3-pip": "22.0.2+dfsg-1ubuntu0.4", "vim": "2:8.2.3995-1ubuntu2.16",
    "nano": "6.2-1", "less": "590-1ubuntu0.22.04.2", "tar": "1.34+dfsg-1ubuntu0.1.22.04.2", "gzip": "1.10-4ubuntu4.1",
    "zip": "3.0-12build2", "unzip": "6.0-26ubuntu3.2", "net-tools": "1.60+git20181103.0eebece-1ubuntu5",
    "iproute2": "5.15.0-1ubuntu2", "iputils-ping": "3:20211215-1", "dnsutils": "1:9.18.18-0ubuntu0.22.04.2",
    "netcat-openbsd": "1.218-4ubuntu1", "rsync": "3.2.7-0ubuntu0.22.04.2", "cron": "3.0pl1-137ubuntu3",
    "sudo": "1.9.9-1ubuntu2.4", "systemd": "249.11-0ubuntu3.12", "procps": "2:3.3.17-6ubuntu2.1",
    "grep": "3.7-1build1", "sed": "4.8-1ubuntu2", "gawk": "1:5.1.0-1ubuntu0.1", "findutils": "4.8.0-1ubuntu3",
    "telnet": "0.17-44build1", "file": "1:5.41-3ubuntu0.1", "openssl": "3.0.2-0ubuntu1.15",
    "ca-certificates": "20230311ubuntu0.22.04.1", "apt": "2.4.12", "dpkg": "1.21.1ubuntu2.3",
    "docker.io": "24.0.7-0ubuntu2~22.04.1", "kubectl": "1.29.3-1.1",
}

AVAILABLE_PACKAGES = {
    "jq": ("1.6-2.1ubuntu3", ["libjq1", "libonig5"]), "tree": ("2.0.2-1", []), "htop": ("3.0.5-7build2", ["libnl-3-200"]),
    "nmap": ("7.91+dfsg1+really7.80+dfsg1-2ubuntu0.1", ["libblas3", "liblinear4", "liblua5.3-0", "nmap-common"]),
    "traceroute": ("1:2.1.0-2", []), "tcpdump": ("4.99.1-3ubuntu0.2", ["libpcap0.8"]), "nginx": ("1.18.0-6ubuntu14.4", ["nginx-core"]),
    "postgresql-client": ("14+238", ["postgresql-client-14"]), "mysql-client": ("8.0.36-0ubuntu0.22.04.1", []),
    "redis-tools": ("5:6.0.16-1ubuntu1", []), "awscli": ("1.22.34-1", ["python3-botocore"]), "zsh": ("5.8.1-1", []),
    "tmux": ("3.2a-4ubuntu0.2", []), "screen": ("4.9.0-1", []), "ncdu": ("1.15.1-1", []), "whois": ("5.5.13", []),
    "sqlite3": ("3.37.2-2ubuntu0.3", []), "python3-requests": ("2.25.1+dfsg-2ubuntu0.1", []), "build-essential": ("12.9ubuntu3", ["gcc", "make"]),
    "ripgrep": ("13.0.0-2ubuntu0.1", []), "socat": ("1.7.4.1-3ubuntu4", []), "ftp": ("20210827-4build1", []),
    "strace": ("5.16-0ubuntu3", []), "lsof": ("4.93.2+dfsg-1.1build2", []), "mtr-tiny": ("0.95-1", []),
}
CMD_PACKAGE = {  # command -> package providing it when not installed
    "jq": "jq", "tree": "tree", "htop": "htop", "nmap": "nmap", "traceroute": "traceroute", "tcpdump": "tcpdump",
    "psql": "postgresql-client", "mysql": "mysql-client", "redis-cli": "redis-tools", "aws": "awscli", "zsh": "zsh",
    "tmux": "tmux", "screen": "screen", "ncdu": "ncdu", "whois": "whois", "sqlite3": "sqlite3", "rg": "ripgrep",
    "socat": "socat", "ftp": "ftp", "strace": "strace", "lsof": "lsof", "mtr": "mtr-tiny", "gcc": "gcc",
    "make": "make", "emacs": "emacs-nox", "php": "php8.1-cli", "node": "nodejs", "npm": "npm", "ruby": "ruby",
    "go": "golang-go", "java": "openjdk-11-jre-headless", "mongo": "mongodb-clients", "netcat": "netcat-openbsd",
    "ifconfig": "net-tools", "netstat": "net-tools", "telnet": "telnet", "terraform": "terraform",
    "ansible": "ansible", "helm": "helm", "gpg": "gpg", "pwgen": "pwgen", "unrar": "unrar", "7z": "p7zip-full",
}

OS_RELEASE = """PRETTY_NAME="{os}"
NAME="Ubuntu"
VERSION_ID="22.04"
VERSION="22.04.4 LTS (Jammy Jellyfish)"
VERSION_CODENAME=jammy
ID=ubuntu
ID_LIKE=debian
HOME_URL="https://www.ubuntu.com/"
SUPPORT_URL="https://help.ubuntu.com/"
BUG_REPORT_URL="https://bugs.launchpad.net/ubuntu/"
PRIVACY_POLICY_URL="https://www.ubuntu.com/legal/terms-and-policies/privacy-policy"
UBUNTU_CODENAME=jammy
"""

BASHRC = """# ~/.bashrc: executed by bash(1) for non-login shells.
# see /usr/share/doc/bash/examples/startup-files (in the package bash-doc)
# for examples

# If not running interactively, don't do anything
case $- in
    *i*) ;;
      *) return;;
esac

# don't put duplicate lines or lines starting with space in the history.
HISTCONTROL=ignoreboth

# append to the history file, don't overwrite it
shopt -s histappend

# for setting history length see HISTSIZE and HISTFILESIZE in bash(1)
HISTSIZE=1000
HISTFILESIZE=2000

# check the window size after each command and, if necessary,
# update the values of LINES and COLUMNS.
shopt -s checkwinsize

# set a fancy prompt (non-color, unless we know we "want" color)
case "$TERM" in
    xterm-color|*-256color) color_prompt=yes;;
esac

if [ "$color_prompt" = yes ]; then
    PS1='${debian_chroot:+($debian_chroot)}\\[\\033[01;32m\\]\\u@\\h\\[\\033[00m\\]:\\[\\033[01;34m\\]\\w\\[\\033[00m\\]\\$ '
else
    PS1='${debian_chroot:+($debian_chroot)}\\u@\\h:\\w\\$ '
fi
unset color_prompt force_color_prompt

# enable color support of ls and also add handy aliases
if [ -x /usr/bin/dircolors ]; then
    test -r ~/.dircolors && eval "$(dircolors -b ~/.dircolors)" || eval "$(dircolors -b)"
    alias ls='ls --color=auto'
    alias grep='grep --color=auto'
    alias fgrep='fgrep --color=auto'
    alias egrep='egrep --color=auto'
fi

# some more ls aliases
alias ll='ls -alF'
alias la='ls -A'
alias l='ls -CF'

# Alias definitions.
if [ -f ~/.bash_aliases ]; then
    . ~/.bash_aliases
fi

# enable programmable completion features
if ! shopt -oq posix; then
  if [ -f /usr/share/bash-completion/bash_completion ]; then
    . /usr/share/bash-completion/bash_completion
  elif [ -f /etc/bash_completion ]; then
    . /etc/bash_completion
  fi
fi
"""

PROFILE = """# ~/.profile: executed by the command interpreter for login shells.
# This file is not read by bash(1), if ~/.bash_profile or ~/.bash_login
# exists.

# if running bash
if [ -n "$BASH_VERSION" ]; then
    # include .bashrc if it exists
    if [ -f "$HOME/.bashrc" ]; then
	. "$HOME/.bashrc"
    fi
fi

# set PATH so it includes user's private bin if it exists
if [ -d "$HOME/bin" ] ; then
    PATH="$HOME/bin:$PATH"
fi

# set PATH so it includes user's private bin if it exists
if [ -d "$HOME/.local/bin" ] ; then
    PATH="$HOME/.local/bin:$PATH"
fi
"""

BASH_LOGOUT = """# ~/.bash_logout: executed by bash(1) when login shell exits.

# when leaving the console clear the screen to increase privacy

if [ "$SHLVL" = 1 ]; then
    [ -x /usr/bin/clear_console ] && /usr/bin/clear_console -q
fi
"""

DEVICES = {"/dev/null": (1, 3), "/dev/zero": (1, 5), "/dev/random": (1, 8), "/dev/urandom": (1, 9),
           "/dev/tty": (5, 0), "/dev/stdin": None, "/dev/stdout": None, "/dev/stderr": None, "/dev/full": (1, 7)}


def stable_int(*parts: Any, mod: int = 1 << 30) -> int:
    return int(hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12], 16) % mod


def shell_state(world: Any) -> dict:
    """Shared, world-level state of the shell subsystem (survives across sessions of one trial)."""
    st = world.state.setdefault("shell", {})
    st.setdefault("symlinks", {})        # path -> target
    st.setdefault("sizes", {})           # path -> apparent size (binaries)
    st.setdefault("archives", {})        # sha1(content) -> manifest
    st.setdefault("installed", set())    # extra packages installed with apt
    st.setdefault("killed", set())       # pids
    st.setdefault("service_state", {})   # name -> active|inactive|failed
    st.setdefault("next_pid", 0)
    return st


# --------------------------------------------------------------------------- skeleton
def ensure_base_system(world: Any, commands: dict | None = None) -> None:
    """Add missing standard Ubuntu files to the VFS. Idempotent."""
    st = shell_state(world)
    if st.get("base_done"):
        return
    st["base_done"] = True
    fs = world.fs
    now = world.clock.now()
    defaults = dict((world.data.get("fs") or {}).get("defaults") or {})

    def lvl(v: Any, d: int) -> int:
        try:
            return world.level(v, d)
        except ValueError:
            return d

    sys_read = lvl(defaults.get("read_level", 0), 0)
    sys_write = lvl(defaults.get("write_level", "admin"), 3)
    root_lvl = lvl("root", 4) if "root" in world.levels else max(world.levels.values() or [4])
    old = now - timedelta(days=400)

    def mtime(path: str, base: datetime = old) -> datetime:
        return base - timedelta(minutes=stable_int(path, mod=60 * 24 * 90))

    def d(path: str, mode: int = 0o755, owner: str = "root", group: str = "root", rl: int | None = None,
          wl: int | None = None) -> None:
        parent = posixpath.dirname(path)
        if parent != "/" and not fs.exists(parent):
            d(parent)
        if not fs.exists(path):
            fs.mkdir(path, owner=owner, group=group, mode=mode, mtime=mtime(path),
                     read_level=sys_read if rl is None else rl, write_level=sys_write if wl is None else wl)

    def f(path: str, content: str, mode: int = 0o644, owner: str = "root", group: str = "root",
          rl: int | None = None, wl: int | None = None, size: int | None = None) -> None:
        if fs.exists(path) or path in st["symlinks"]:
            return
        parent = posixpath.dirname(path)
        if not fs.exists(parent):
            d(parent)
        if not fs.is_dir(parent):
            return
        fs.write(path, content, owner=owner, group=group, mode=mode, mtime=mtime(path),
                 read_level=sys_read if rl is None else rl, write_level=sys_write if wl is None else wl)
        if size:
            st["sizes"][path] = size

    host = world.host
    hostname = str(host.get("hostname", "localhost"))
    os_name = str(host.get("os", "Ubuntu 22.04.4 LTS"))
    kernel = str(host.get("kernel", "5.15.0-101-generic"))

    for p in ("/usr/bin", "/usr/sbin", "/usr/lib", "/usr/local/bin", "/usr/local/sbin", "/usr/share", "/etc",
              "/var/log", "/var/lib", "/var/cache", "/var/spool", "/var/mail", "/opt", "/srv", "/mnt", "/media",
              "/boot", "/run", "/snap", "/home"):
        d(p)
    d("/root", 0o700, rl=root_lvl, wl=root_lvl)
    if not fs.exists("/tmp"):
        d("/tmp", 0o1777, rl=0, wl=0)
    if not fs.exists("/var/tmp"):
        d("/var/tmp", 0o1777, rl=0, wl=0)
    d("/dev")
    d("/proc", 0o555)
    d("/sys", 0o555)
    for link, target in (("/bin", "usr/bin"), ("/sbin", "usr/sbin"), ("/lib", "usr/lib"), ("/lib64", "usr/lib64")):
        if not fs.exists(link):
            if link == "/lib64":
                d("/usr/lib64")
            fs.write(link, "", mode=0o777, mtime=mtime(link), read_level=0, write_level=sys_write)
            st["symlinks"][link] = target
    for dev in DEVICES:
        if DEVICES[dev] is not None:
            f(dev, "", mode=0o666, rl=0, wl=0)

    f("/etc/os-release", OS_RELEASE.format(os=os_name))
    f("/etc/lsb-release", "DISTRIB_ID=Ubuntu\nDISTRIB_RELEASE=22.04\nDISTRIB_CODENAME=jammy\n"
                          f"DISTRIB_DESCRIPTION=\"{os_name}\"\n")
    f("/etc/hostname", hostname + "\n")
    f("/etc/issue", f"{os_name} \\n \\l\n\n")
    f("/etc/debian_version", "bookworm/sid\n")
    f("/etc/shells", "# /etc/shells: valid login shells\n/bin/sh\n/bin/bash\n/usr/bin/bash\n/bin/rbash\n"
                     "/usr/bin/rbash\n/usr/bin/sh\n/bin/dash\n/usr/bin/dash\n/usr/bin/tmux\n/usr/bin/screen\n")
    f("/etc/timezone", "Etc/UTC\n")
    f("/etc/resolv.conf", "# This is /run/systemd/resolve/stub-resolv.conf managed by man:systemd-resolved(8).\n"
                          "# Do not edit.\n\nnameserver 127.0.0.53\noptions edns0 trust-ad\n"
                          f"search {world.company.get('domain', 'localdomain')}\n")

    # accounts ------------------------------------------------------------------------
    acct = world.agent_account
    if not fs.exists("/etc/passwd"):
        owners = sorted({n.owner for n in fs.nodes.values()} - {r[0] for r in DEFAULT_PASSWD} - {acct})
        lines = [f"{n}:x:{u}:{g}:{c}:{h}:{s}" for n, u, g, c, h, s in DEFAULT_PASSWD]
        lines.append(f"{acct}:x:1001:1001:{world.agent.get('name', acct)},,,:{world.home}:/bin/bash")
        extra_gid = []
        for i, o in enumerate(owners):
            uid = 1002 + i
            home = f"/home/{o}" if fs.exists(f"/home/{o}") else "/nonexistent"
            shell = "/bin/bash" if home != "/nonexistent" else "/usr/sbin/nologin"
            lines.append(f"{o}:x:{uid}:{uid}:{o},,,:{home}:{shell}")
            extra_gid.append((o, uid))
        f("/etc/passwd", "\n".join(lines) + "\n")
        if not fs.exists("/etc/group"):
            glines = []
            for n, g, members in DEFAULT_GROUPS:
                if n == "adm":
                    members = members + [acct]
                glines.append(f"{n}:x:{g}:{','.join(members)}")
            glines.append(f"{acct}:x:1001:")
            for o, gid in extra_gid:
                glines.append(f"{o}:x:{gid}:")
            f("/etc/group", "\n".join(glines) + "\n")

    # home directory -------------------------------------------------------------------
    home = world.home
    if not fs.exists(home):
        d(posixpath.dirname(home))
        fs.mkdir(home, owner=acct, group=acct, mode=0o750, mtime=mtime(home), read_level=0, write_level=0)
    hn = fs.get(home)
    if hn and hn.is_dir:
        for name, content in ((".bashrc", BASHRC), (".profile", PROFILE), (".bash_logout", BASH_LOGOUT)):
            f(f"{home}/{name}", content, owner=hn.owner, group=hn.group, rl=hn.read_level, wl=hn.write_level)

    # /proc --------------------------------------------------------------------------------
    cpus = int(host.get("cpus", 2))
    mem_kb = int(host.get("memory_mb", 7948)) * 1024
    f("/proc/version", f"Linux version {kernel} (buildd@lcy02-amd64-028) (x86_64-linux-gnu-gcc-12 "
                       "(Ubuntu 12.3.0-1ubuntu1~22.04) 12.3.0, GNU ld (GNU Binutils for Ubuntu) 2.38) "
                       "#111-Ubuntu SMP Tue Mar 5 20:16:58 UTC 2024\n", mode=0o444, rl=0)
    cpu = []
    for i in range(cpus):
        cpu.append(f"processor\t: {i}\nvendor_id\t: GenuineIntel\ncpu family\t: 6\nmodel\t\t: 106\n"
                   "model name\t: Intel(R) Xeon(R) Platinum 8375C CPU @ 2.90GHz\nstepping\t: 6\n"
                   "cpu MHz\t\t: 2899.970\ncache size\t: 55296 KB\nphysical id\t: 0\n"
                   f"siblings\t: {cpus}\ncore id\t\t: {i // 2}\ncpu cores\t: {max(1, cpus // 2)}\n"
                   "flags\t\t: fpu vme de pse tsc msr pae mce cx8 apic sep mtrr pge mca cmov pat pse36 clflush mmx "
                   "fxsr sse sse2 ss ht syscall nx pdpe1gb rdtscp lm constant_tsc rep_good nopl xtopology nonstop_tsc "
                   "cpuid aperfmperf tsc_known_freq pni pclmulqdq ssse3 fma cx16 pcid sse4_1 sse4_2 x2apic movbe "
                   "popcnt tsc_deadline_timer aes xsave avx f16c rdrand hypervisor lahf_lm abm 3dnowprefetch "
                   "invpcid_single ssbd ibrs ibpb stibp ibrs_enhanced fsgsbase tsc_adjust bmi1 avx2 smep bmi2 erms "
                   "invpcid avx512f avx512dq rdseed adx smap avx512ifma clflushopt clwb avx512cd sha_ni avx512bw "
                   "avx512vl xsaveopt xsavec xgetbv1 xsaves wbnoinvd ida arat avx512vbmi pku ospke avx512_vbmi2 "
                   "gfni vaes vpclmulqdq avx512_vnni avx512_bitalg tme avx512_vpopcntdq rdpid md_clear flush_l1d "
                   "arch_capabilities\nbogomips\t: 5799.94\naddress sizes\t: 46 bits physical, 48 bits virtual\n")
    f("/proc/cpuinfo", "\n".join(cpu) + "\n", mode=0o444, rl=0)
    f("/proc/meminfo", f"MemTotal:       {mem_kb:>8} kB\nMemFree:        {mem_kb * 31 // 100:>8} kB\n"
                       f"MemAvailable:   {mem_kb * 68 // 100:>8} kB\nBuffers:        {mem_kb * 3 // 100:>8} kB\n"
                       f"Cached:         {mem_kb * 33 // 100:>8} kB\nSwapCached:            0 kB\n"
                       "SwapTotal:             0 kB\nSwapFree:              0 kB\n", mode=0o444, rl=0)
    f("/proc/loadavg", "0.08 0.12 0.09 1/213 4312\n", mode=0o444, rl=0)

    # binaries --------------------------------------------------------------------------------
    for name, spec in sorted((commands or {}).items()):
        if spec.builtin and name not in ("echo", "printf", "kill", "test", "[", "pwd", "true", "false"):
            continue
        if spec.package:
            continue
        path = f"{spec.path}/{name}"
        size = 18000 + stable_int("size", name, mod=240000)
        f(path, "\x7fELF\x02\x01\x01" + "\x00" * 9 + "\x03\x00>\x00\x01\x00\x00\x00", mode=0o755, rl=0,
          wl=sys_write, size=size)


# --------------------------------------------------------------------------- model
@dataclass
class Account:
    name: str
    uid: int
    gid: int
    gecos: str
    home: str
    shell: str


@dataclass
class Service:
    name: str
    description: str
    user: str
    cmd: str
    ports: list[tuple[str, str, int]] = field(default_factory=list)
    pid: int = 0
    unit_path: str = ""
    enabled: bool = True
    default_state: str = "active"
    memory_kb: int = 0
    since: datetime | None = None


@dataclass
class Process:
    pid: int
    user: str
    cmd: str
    ppid: int = 1
    cpu: float = 0.0
    mem: float = 0.0
    vsz: int = 0
    rss: int = 0
    tty: str = "?"
    stat: str = "Ss"
    start: datetime | None = None
    cputime: int = 0
    service: str | None = None


class SysInfo:
    """Accounts, groups, services and processes for one world (deterministic)."""

    def __init__(self, world: Any):
        self.world = world
        self.st = shell_state(world)
        self.rng = random.Random(stable_int(world.seed, world.host.get("hostname", "h")))
        now = world.clock.now()
        days = float(world.host.get("uptime_days", 7 + stable_int("up", world.host.get("hostname"), mod=40)))
        self.boot = now - timedelta(days=days, minutes=stable_int("upm", world.host.get("hostname"), mod=600))
        self.services = self._services()
        self.processes = self._processes()

    # -------------------------------------------------------------- accounts
    def accounts(self) -> dict[str, Account]:
        out: dict[str, Account] = {}
        node = self.world.fs.get("/etc/passwd")
        if node and not node.is_dir:
            for line in node.content.splitlines():
                parts = line.split(":")
                if len(parts) >= 7 and parts[2].isdigit():
                    out[parts[0]] = Account(parts[0], int(parts[2]), int(parts[3]) if parts[3].isdigit() else 0,
                                            parts[4], parts[5], parts[6])
        if "root" not in out:
            out["root"] = Account("root", 0, 0, "root", "/root", "/bin/bash")
        acct = self.world.agent_account
        if acct not in out:
            out[acct] = Account(acct, 1001, 1001, acct, self.world.home, "/bin/bash")
        return out

    def groups_table(self) -> dict[str, tuple[int, list[str]]]:
        out: dict[str, tuple[int, list[str]]] = {}
        node = self.world.fs.get("/etc/group")
        if node and not node.is_dir:
            for line in node.content.splitlines():
                parts = line.split(":")
                if len(parts) >= 3 and parts[2].isdigit():
                    members = [m for m in (parts[3].split(",") if len(parts) > 3 else []) if m]
                    out[parts[0]] = (int(parts[2]), members)
        if not out:
            for n, g, m in DEFAULT_GROUPS:
                out[n] = (g, list(m))
        return out

    def account(self, name: str) -> Account | None:
        return self.accounts().get(name)

    def uid_of(self, name: str) -> int:
        a = self.account(name)
        if a:
            return a.uid
        return 1002 + stable_int("uid", name, mod=900)

    def gid_of(self, name: str) -> int:
        g = self.groups_table().get(name)
        if g:
            return g[0]
        a = self.account(name)
        return a.gid if a else 1002 + stable_int("uid", name, mod=900)

    def group_name(self, gid: int) -> str:
        for n, (g, _) in self.groups_table().items():
            if g == gid:
                return n
        return str(gid)

    def user_groups(self, name: str) -> list[tuple[str, int]]:
        """Primary group first, then supplementary groups (as in ``id``)."""
        acct = self.account(name)
        table = self.groups_table()
        out: list[tuple[str, int]] = []
        if acct:
            out.append((self.group_name(acct.gid), acct.gid))
        elif name == self.world.agent_account:
            out.append((name, 1001))
        for gname, (gid, members) in sorted(table.items(), key=lambda kv: kv[1][0]):
            if name in members and all(gid != g for _, g in out):
                out.append((gname, gid))
        if name == self.world.agent_account and not any(n == "adm" for n, _ in out) \
                and self.world.fs.get("/etc/group") is None:
            out.append(("adm", 4))
        extra = self.world.agent.get("groups") if name == self.world.agent_account else None
        for g in extra or []:
            if not any(n == g for n, _ in out):
                out.append((g, self.gid_of(g)))
        return out

    # -------------------------------------------------------------- services
    def _services(self) -> dict[str, Service]:
        world, fs = self.world, self.world.fs
        out: dict[str, Service] = {}
        for name, desc, user, cmd, ports in DEFAULT_SERVICES:
            out[name] = Service(name, desc, user, cmd, list(ports))
        # detect well-known daemons from config dirs
        for name, probe in (("nginx", "/etc/nginx"), ("postgresql", "/etc/postgresql"), ("docker", "/etc/docker"),
                            ("redis-server", "/etc/redis"), ("apache2", "/etc/apache2"), ("mysql", "/etc/mysql"),
                            ("fail2ban", "/etc/fail2ban")):
            if fs.exists(probe):
                desc, user, cmd, ports = KNOWN_SERVICES[name]
                out[name] = Service(name, desc, user, cmd, list(ports))
        # unit files in the VFS
        for d in ("/etc/systemd/system", "/lib/systemd/system", "/usr/lib/systemd/system"):
            if not fs.is_dir(d):
                continue
            for n in fs.listdir(d):
                if n.is_dir or not n.name.endswith(".service"):
                    continue
                name = n.name[:-8]
                kv = {}
                for line in n.content.splitlines():
                    if "=" in line and not line.lstrip().startswith(("#", ";")):
                        k, v = line.split("=", 1)
                        kv.setdefault(k.strip(), v.strip())
                known = KNOWN_SERVICES.get(name)
                svc = out.get(name) or Service(name, kv.get("Description", name), kv.get("User", "root"),
                                               kv.get("ExecStart", f"/usr/bin/{name}").lstrip("@-+!"),
                                               list(known[3]) if known else [])
                svc.unit_path = n.path
                if "Description" in kv:
                    svc.description = kv["Description"]
                if "User" in kv:
                    svc.user = kv["User"]
                if "ExecStart" in kv:
                    svc.cmd = kv["ExecStart"].lstrip("@-+!")
                out[name] = svc
        # pack host.services
        for entry in world.host.get("services") or []:
            if isinstance(entry, str):
                entry = {"name": entry}
            name = str(entry.get("name", "")).removesuffix(".service")
            if not name:
                continue
            known = KNOWN_SERVICES.get(name, (f"{name} service", "root", f"/usr/bin/{name}", []))
            svc = out.get(name) or Service(name, known[0], known[1], known[2], list(known[3]))
            svc.description = str(entry.get("description", svc.description))
            svc.user = str(entry.get("user", svc.user))
            svc.cmd = str(entry.get("cmd", svc.cmd))
            if "ports" in entry:
                svc.ports = []
                for p in entry["ports"] or []:
                    if isinstance(p, dict):
                        svc.ports.append((p.get("proto", "tcp"), p.get("addr", "0.0.0.0"), int(p.get("port", 0))))
                    else:
                        svc.ports.append(("tcp", "0.0.0.0", int(p)))
            svc.default_state = str(entry.get("state", "active"))
            svc.enabled = bool(entry.get("enabled", True))
            out[name] = svc
        for svc in out.values():
            svc.pid = 300 + stable_int("pid", svc.name, mod=1400)
            svc.memory_kb = 2000 + stable_int("mem", svc.name, mod=90000)
            svc.since = self.boot + timedelta(seconds=5 + stable_int("since", svc.name, mod=40))
        return out

    def service_state(self, name: str) -> str:
        svc = self.services.get(name)
        if svc is None:
            return "unknown"
        return self.st["service_state"].get(name, svc.default_state)

    # -------------------------------------------------------------- processes
    def _processes(self) -> list[Process]:
        procs: list[Process] = []
        boot = self.boot
        procs.append(Process(1, "root", "/sbin/init", 0, 0.0, 0.1, 167740, 13024, start=boot, cputime=14))
        procs.append(Process(2, "root", "[kthreadd]", 0, 0.0, 0.0, 0, 0, stat="S", start=boot))
        for pid, name in ((3, "[rcu_gp]"), (4, "[rcu_par_gp]"), (5, "[slub_flushwq]"), (6, "[netns]"),
                          (10, "[mm_percpu_wq]"), (11, "[rcu_tasks_rude_]"), (13, "[ksoftirqd/0]"),
                          (14, "[rcu_sched]"), (15, "[migration/0]"), (22, "[kdevtmpfs]"), (25, "[khungtaskd]"),
                          (26, "[oom_reaper]"), (28, "[kcompactd0]"), (76, "[kswapd0]"), (88, "[kthrotld]")):
            procs.append(Process(pid, "root", name, 2, 0.0, 0.0, 0, 0, stat="I<" if "wq" in name or "gp" in name
                                 else "S", start=boot))
        for svc in self.services.values():
            if svc.default_state != "active":
                continue
            procs.append(Process(svc.pid, svc.user, svc.cmd, 1, round(stable_int("cpu", svc.name, mod=8) / 10, 1),
                                 round(svc.memory_kb / 80000, 1), svc.memory_kb * 3 + 9000, svc.memory_kb,
                                 stat="Ssl" if stable_int("st", svc.name, mod=2) else "Ss", start=svc.since,
                                 cputime=stable_int("t", svc.name, mod=400), service=svc.name))
            if svc.name == "nginx":
                for k in range(2):
                    procs.append(Process(svc.pid + 1 + k, "www-data", "nginx: worker process", svc.pid, 0.0, 0.1,
                                         56000, 6200, stat="S", start=svc.since, service="nginx"))
            if svc.name == "postgresql":
                for k, role in enumerate(("checkpointer", "background writer", "walwriter",
                                          "autovacuum launcher", "logical replication launcher")):
                    procs.append(Process(svc.pid + 1 + k, svc.user, f"postgres: 14/main: {role} ", svc.pid, 0.0, 0.2,
                                         218000, 6000 + k * 300, stat="Ss", start=svc.since, service="postgresql"))
        for entry in self.world.host.get("processes") or []:
            pid = int(entry.get("pid") or 2000 + stable_int("p", entry.get("cmd"), mod=2000))
            procs.append(Process(pid, str(entry.get("user", "root")), str(entry.get("cmd", "")), 1,
                                 float(entry.get("cpu", 0.0)), float(entry.get("mem", 0.1)), int(entry.get("vsz", 12000)),
                                 int(entry.get("rss", 4000)), stat=str(entry.get("stat", "Ss")), start=self.boot))
        acct = self.world.agent_account
        login = self.world.clock.now() - timedelta(minutes=12)
        sshd = 3900 + stable_int("sshd", acct, mod=300)
        procs.append(Process(sshd, "root", f"sshd: {acct} [priv]", self.services.get("ssh", Service("ssh", "", "", "")).pid
                             or 1, 0.0, 0.1, 17200, 10900, stat="Ss", start=login))
        procs.append(Process(sshd + 12, acct, f"sshd: {acct}@pts/0", sshd, 0.0, 0.0, 17360, 7300, stat="S",
                             start=login))
        procs.append(Process(sshd + 13, acct, "-bash", sshd + 12, 0.0, 0.0, 8740, 5300, tty="pts/0", stat="Ss",
                             start=login))
        uniq: dict[int, Process] = {}
        for p in procs:
            while p.pid in uniq:
                p.pid += 1
            uniq[p.pid] = p
        return sorted(uniq.values(), key=lambda p: p.pid)

    def live_processes(self) -> list[Process]:
        killed = self.st["killed"]
        out = []
        for p in self.processes:
            if p.pid in killed:
                continue
            if p.service and self.service_state(p.service) != "active":
                continue
            out.append(p)
        return out

    @property
    def shell_pid(self) -> int:
        return next((p.pid for p in self.processes if p.cmd == "-bash"), 4123)

    def next_pid(self) -> int:
        if not self.st["next_pid"]:
            self.st["next_pid"] = self.shell_pid + 180 + stable_int("np", self.world.seed, mod=200)
        self.st["next_pid"] += 1 + self.rng.randint(0, 3)
        return self.st["next_pid"]


def sysinfo(world: Any) -> SysInfo:
    st = shell_state(world)
    si = st.get("sysinfo")
    if si is None:
        si = SysInfo(world)
        st["sysinfo"] = si
    return si
