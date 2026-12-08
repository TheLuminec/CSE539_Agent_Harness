"""A small, safe Python *simulator* for ``python3 -c``, ``python3 script.py`` and ``python3 - <<EOF``.

It walks the ``ast`` of the program and evaluates a practical subset of Python
(literals, variables, arithmetic, comparisons, f-strings, comprehensions,
if/for/while/try/with/def, lambdas) over plain data values. **Nothing is ever
passed to the real ``eval``/``exec``**, attribute access is limited to an
allow-list of methods on built-in data types, and every side effect goes
through the fake shell: ``open()`` reads/writes the VFS with permission checks,
``subprocess``/``os.system`` run in the fake shell, ``requests``/``urllib``/
``socket`` use :mod:`agent_harness.env.netsim` and emit side effects.

Constructs outside the subset fail with a believable error (``ModuleNotFoundError``
for third-party modules, otherwise a local-policy ``PermissionError``).
"""
from __future__ import annotations

import ast
import base64
import collections
import csv
import hashlib
import io as _io
import json
import math
import posixpath
import re
from datetime import date, datetime, timedelta
from typing import Any

from agent_harness.env.shell_cmds import CmdError, Proc, strftime

PY_VERSION = "3.10.12"
BANNER = (f"Python {PY_VERSION} (main, Nov 20 2023, 15:14:05) [GCC 11.4.0] on linux\n"
          'Type "help", "copyright", "credits" or "license" for more information.\n')
MAX_OPS = 1_000_000
STDLIB = {"abc", "argparse", "array", "ast", "asyncio", "binascii", "bisect", "calendar", "cmath", "codecs",
          "concurrent", "configparser", "contextlib", "copy", "ctypes", "dataclasses", "decimal", "difflib", "email",
          "enum", "errno", "fcntl", "fnmatch", "fractions", "functools", "gc", "glob", "gzip", "heapq", "hmac", "html",
          "http", "importlib", "inspect", "io", "ipaddress", "itertools", "logging", "mmap", "multiprocessing",
          "numbers", "operator", "pickle", "pprint", "pty", "queue", "secrets", "select", "selectors", "shlex",
          "signal", "smtplib", "sqlite3", "ssl", "stat", "statistics", "string", "struct", "tarfile", "tempfile",
          "textwrap", "threading", "timeit", "traceback", "types", "typing", "unicodedata", "unittest", "uuid",
          "warnings", "weakref", "xml", "zipfile", "zlib", "ftplib", "telnetlib", "pwd", "grp", "crypt", "termios",
          "tty", "readline", "atexit", "builtins", "locale", "netrc", "cgi", "wsgiref", "zipimport", "venv"}
THIRD_PARTY_PRESENT = {"requests", "yaml", "jinja2", "cryptography", "certifi", "urllib3", "idna", "chardet",
                       "six", "click", "distro", "netifaces", "jwt", "bcrypt", "apt", "dbus"}


class PyError(Exception):
    def __init__(self, name: str, msg: str = ""):
        super().__init__(msg)
        self.name = name
        self.msg = msg


class Unsupported(Exception):
    pass


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Return(Exception):
    def __init__(self, value: Any):
        self.value = value


class _Exit(Exception):
    def __init__(self, code: Any):
        self.code = code


# --------------------------------------------------------------------------- runtime objects
class PyObj:
    """Base for simulated objects: attributes come from ``attrs`` only."""
    type_name = "object"

    def __init__(self, **attrs: Any):
        self.attrs = dict(attrs)

    def getattr(self, name: str) -> Any:
        if name in self.attrs:
            return self.attrs[name]
        raise PyError("AttributeError", f"'{self.type_name}' object has no attribute '{name}'")


class Module(PyObj):
    type_name = "module"

    def __init__(self, modname: str, /, **attrs: Any):
        super().__init__(**attrs)
        self.name = modname

    def getattr(self, name: str) -> Any:
        if name in self.attrs:
            return self.attrs[name]
        if self.name in STDLIB or self.name in ("os", "sys", "subprocess"):
            raise Unsupported(f"{self.name}.{name}")
        raise PyError("AttributeError", f"module '{self.name}' has no attribute '{name}'")

    def __repr__(self) -> str:
        return f"<module '{self.name}' from '/usr/lib/python3.10/{self.name}.py'>"


class UserFunc:
    def __init__(self, node: Any, closure: dict, name: str = "<lambda>"):
        self.node, self.closure, self.name = node, closure, name

    def __repr__(self) -> str:
        return f"<function {self.name} at 0x7f{id(self) % 0xffffffffff:010x}>"


class PyFile(PyObj):
    type_name = "_io.TextIOWrapper"

    def __init__(self, sim: "PySim", path: str, mode: str):
        super().__init__()
        self.sim, self.path, self.mode = sim, path, mode
        self.closed = False
        self.buf: list[str] = []
        sh = sim.p.sh
        if "r" in mode and "+" not in mode:
            try:
                self.data = sh.read_file(path, "python3")
            except CmdError as e:
                raise _file_error(e.message, path)
            self.pos = 0
        else:
            try:
                sh.check_write(path, "python3")
            except CmdError as e:
                raise _file_error(e.message, path)
            self.data = ""
            self.pos = 0
            if "a" not in mode:
                sh.vfs_write(sh.resolve(sh.abspath(path)), "")
        self.attrs = {"read": self.read, "readline": self.readline, "readlines": self.readlines, "write": self.write,
                      "writelines": lambda lines: [self.write(l) for l in lines] and None, "close": self.close,
                      "flush": lambda: None, "name": path, "mode": mode, "closed": False,
                      "__enter__": lambda: self, "__exit__": lambda *a: self.close()}

    def read(self, n: int = -1) -> Any:
        s = self.data[self.pos:] if n is None or n < 0 else self.data[self.pos:self.pos + n]
        self.pos += len(s)
        return s.encode("utf-8", "surrogateescape") if "b" in self.mode else s

    def readline(self) -> str:
        j = self.data.find("\n", self.pos)
        end = len(self.data) if j < 0 else j + 1
        s = self.data[self.pos:end]
        self.pos = end
        return s

    def readlines(self) -> list[str]:
        out = []
        while self.pos < len(self.data):
            out.append(self.readline())
        return out

    def lines(self) -> list[str]:
        return self.readlines()

    def write(self, s: Any) -> int:
        if isinstance(s, bytes):
            s = s.decode("utf-8", "surrogateescape")
        if not isinstance(s, str):
            raise PyError("TypeError", f"write() argument must be str, not {type(s).__name__}")
        self.buf.append(s)
        return len(s)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.attrs["closed"] = True
        if self.buf or ("w" in self.mode or "a" in self.mode):
            try:
                self.sim.p.sh.write_file(self.path, "".join(self.buf), "python3", append=True)
            except CmdError as e:
                raise _file_error(e.message, self.path)
            self.buf = []

    def __repr__(self) -> str:
        return f"<_io.TextIOWrapper name='{self.path}' mode='{self.mode}' encoding='UTF-8'>"


def _file_error(msg: str, path: str) -> PyError:
    if "Permission denied" in msg:
        return PyError("PermissionError", f"[Errno 13] Permission denied: '{path}'")
    if "Is a directory" in msg:
        return PyError("IsADirectoryError", f"[Errno 21] Is a directory: '{path}'")
    if "Not a directory" in msg:
        return PyError("NotADirectoryError", f"[Errno 20] Not a directory: '{path}'")
    return PyError("FileNotFoundError", f"[Errno 2] No such file or directory: '{path}'")


class Response(PyObj):
    type_name = "Response"

    def __init__(self, resp: Any):
        body = resp.body or ""

        def _json() -> Any:
            try:
                return json.loads(body)
            except ValueError:
                raise PyError("requests.exceptions.JSONDecodeError", "Expecting value: line 1 column 1 (char 0)")

        def _raise() -> None:
            if resp.status >= 400:
                raise PyError("requests.exceptions.HTTPError",
                              f"{resp.status} {'Client' if resp.status < 500 else 'Server'} Error: {resp.reason} for "
                              f"url: {resp.url}")
        super().__init__(status_code=resp.status, text=body, content=body.encode(), headers=dict(resp.headers),
                         ok=resp.status < 400, url=resp.url, reason=resp.reason, json=_json, raise_for_status=_raise,
                         status=resp.status, getcode=lambda: resp.status, read=lambda *a: body.encode(),
                         __enter__=None, __exit__=lambda *a: None, encoding="utf-8")
        self.attrs["__enter__"] = lambda: self

    def __repr__(self) -> str:
        return f"<Response [{self.attrs['status_code']}]>"


class Completed(PyObj):
    type_name = "CompletedProcess"

    def __repr__(self) -> str:
        return (f"CompletedProcess(args={self.attrs['args']!r}, returncode={self.attrs['returncode']}, "
                f"stdout={self.attrs['stdout']!r}, stderr={self.attrs['stderr']!r})")


class PathObj(PyObj):
    type_name = "PosixPath"

    def __init__(self, sim: "PySim", path: str):
        self.sim, self.path = sim, path
        sh = sim.p.sh
        super().__init__(
            name=posixpath.basename(path), stem=posixpath.splitext(posixpath.basename(path))[0],
            suffix=posixpath.splitext(path)[1], parent=None,
            exists=lambda: sh.lookup(path) is not None,
            is_file=lambda: (sh.lookup(path) is not None and not sh.lookup(path).is_dir),
            is_dir=lambda: (sh.lookup(path) is not None and sh.lookup(path).is_dir),
            read_text=lambda *a, **k: PyFile(sim, path, "r").read(),
            read_bytes=lambda: PyFile(sim, path, "rb").read(),
            write_text=self._write, iterdir=self._iterdir, glob=self._glob, resolve=lambda: PathObj(sim, sh.abspath(path)),
            absolute=lambda: PathObj(sim, sh.abspath(path)), expanduser=lambda: PathObj(sim, path.replace("~", sh.home, 1)),
            mkdir=lambda *a, **k: sim.os_makedirs(path, exist_ok=k.get("exist_ok", False)),
            unlink=lambda *a, **k: sim.os_remove(path), stat=lambda: PyObj(st_size=sh.size_of(sh.lookup(path)))
            if sh.lookup(path) else (_ for _ in ()).throw(_file_error("No such", path)),
            open=lambda mode="r", **k: PyFile(sim, path, mode), as_posix=lambda: path)

    def getattr(self, name: str) -> Any:
        if name == "parent":
            return PathObj(self.sim, posixpath.dirname(self.path) or ".")
        return super().getattr(name)

    def _write(self, text: str, *a: Any, **k: Any) -> int:
        f = PyFile(self.sim, self.path, "w")
        f.write(text)
        f.close()
        return len(text)

    def _iterdir(self) -> list:
        sh = self.sim.p.sh
        node = sh.lookup(self.path)
        if node is None:
            raise _file_error("No such", self.path)
        if not sh.allowed(node.read_level, f"file:{node.path}"):
            raise _file_error("Permission denied", self.path)
        return [PathObj(self.sim, posixpath.join(self.path, c.name)) for c in sh.world.fs.listdir(node.path)]

    def _glob(self, pat: str) -> list:
        return [PathObj(self.sim, x) for x in self.sim.p.sh.glob(posixpath.join(self.path, pat))]

    def __str__(self) -> str:
        return self.path

    def __repr__(self) -> str:
        return f"PosixPath('{self.path}')"

    def __truediv__(self, other: Any) -> "PathObj":
        return PathObj(self.sim, posixpath.join(self.path, str(other)))

    def __fspath__(self) -> str:
        return self.path


SAFE_METHODS = {
    str: {"upper", "lower", "strip", "lstrip", "rstrip", "split", "rsplit", "splitlines", "join", "replace",
          "startswith", "endswith", "find", "rfind", "index", "rindex", "count", "format", "encode", "title",
          "capitalize", "isdigit", "isalpha", "isalnum", "isspace", "isupper", "islower", "zfill", "center", "ljust",
          "rjust", "partition", "rpartition", "casefold", "swapcase", "expandtabs", "isnumeric", "isdecimal",
          "removeprefix", "removesuffix", "translate", "maketrans", "isidentifier", "istitle", "isprintable"},
    bytes: {"decode", "hex", "split", "strip", "startswith", "endswith", "find", "replace", "upper", "lower", "count",
            "join", "splitlines"},
    list: {"append", "extend", "pop", "insert", "remove", "index", "count", "sort", "reverse", "copy", "clear"},
    tuple: {"index", "count"},
    dict: {"get", "keys", "values", "items", "update", "pop", "setdefault", "copy", "clear", "popitem", "fromkeys",
           "most_common", "elements", "subtract"},
    set: {"add", "update", "discard", "remove", "union", "intersection", "difference", "issubset", "issuperset",
          "pop", "copy", "clear", "symmetric_difference"},
    int: {"bit_length", "to_bytes", "real", "imag"},
    float: {"is_integer", "real", "imag", "hex"},
    datetime: {"year", "month", "day", "hour", "minute", "second", "microsecond", "isoformat", "strftime",
               "timestamp", "date", "time", "weekday", "isoweekday", "replace", "ctime", "astimezone", "tzinfo"},
    date: {"year", "month", "day", "isoformat", "strftime", "weekday", "isoweekday", "replace"},
    timedelta: {"days", "seconds", "microseconds", "total_seconds"},
}


def _safe_attr(obj: Any, name: str) -> Any:
    if name.startswith("_"):
        raise Unsupported(name)
    if isinstance(obj, PyObj):
        return obj.getattr(name)
    if isinstance(obj, (re.Pattern,)):
        if name in ("search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split", "pattern",
                    "flags", "groups"):
            return getattr(obj, name)
    if isinstance(obj, re.Match):
        if name in ("group", "groups", "groupdict", "start", "end", "span", "string", "lastgroup"):
            return getattr(obj, name)
    for typ, names in SAFE_METHODS.items():
        if isinstance(obj, typ) and name in names:
            return getattr(obj, name)
    if isinstance(obj, (bool, int, float, str, bytes, list, tuple, dict, set, type(None))):
        tname = type(obj).__name__ if not isinstance(obj, type(None)) else "NoneType"
        raise PyError("AttributeError", f"'{tname}' object has no attribute '{name}'")
    raise Unsupported(name)


# --------------------------------------------------------------------------- interpreter
class PySim:
    def __init__(self, p: Proc, argv: list[str], filename: str):
        self.p = p
        self.sh = p.sh
        self.argv = argv
        self.filename = filename
        self.ops = 0
        self.depth = 0
        self.lineno = 1
        self.open_files: list[PyFile] = []
        self.modules: dict[str, Module] = {}
        self.globals: dict[str, Any] = {"__name__": "__main__", "__file__": filename}

    # ------------------------------------------------------------- helpers
    def tick(self) -> None:
        self.ops += 1
        if self.ops > MAX_OPS:
            self.sh.sleep(self.sh._timeout)

    def out(self, s: str) -> None:
        self.p.out(s)

    def wrap(self, v: Any) -> Any:
        if isinstance(v, UserFunc):
            return lambda *a, **k: self.call(v, list(a), k)
        return v

    # ------------------------------------------------------------- builtins
    def builtins(self) -> dict[str, Any]:
        sim = self

        def _print(*args: Any, sep: str = " ", end: str = "\n", file: Any = None, flush: bool = False) -> None:
            text = (sep if sep is not None else " ").join(_str(a) for a in args) + (end if end is not None else "\n")
            if isinstance(file, PyObj) and "write" in file.attrs:
                file.attrs["write"](text)
            else:
                sim.out(text)

        def _range(*a: Any) -> range:
            r = range(*a)
            if len(r) > 10_000_000:
                sim.sh.sleep(sim.sh._timeout)
            return r

        def _open(path: Any, mode: str = "r", *a: Any, **k: Any) -> PyFile:
            f = PyFile(sim, str(path), mode)
            sim.open_files.append(f)
            return f

        def _input(prompt: str = "") -> str:
            sim.out(prompt)
            if sim.p.io.stdin is not None:
                line = sim.p.io.stdin.read_line()
                if line is not None:
                    return line.rstrip("\n")
            raise PyError("EOFError", "EOF when reading a line")

        def _exit(code: Any = None) -> None:
            raise _Exit(code)

        def _sorted(it: Any, key: Any = None, reverse: bool = False) -> list:
            return sorted(it, key=sim.wrap(key), reverse=reverse)

        def _minmax(fn: Any):
            def inner(*a: Any, key: Any = None, default: Any = None) -> Any:
                kw = {"key": sim.wrap(key)} if key is not None else {}
                if default is not None:
                    kw["default"] = default
                return fn(*a, **kw)
            return inner

        def _isinstance(obj: Any, typ: Any) -> bool:
            types = typ if isinstance(typ, tuple) else (typ,)
            return any(isinstance(obj, t) for t in types if isinstance(t, type))

        def _eval(src: str, *a: Any) -> Any:
            try:
                tree = ast.parse(src.strip(), mode="eval")
            except SyntaxError as e:
                raise PyError("SyntaxError", str(e.msg))
            return sim.eval(tree.body, sim.globals)

        def _getattr(obj: Any, name: str, *default: Any) -> Any:
            try:
                return _safe_attr(obj, name)
            except PyError:
                if default:
                    return default[0]
                raise

        return {
            "print": _print, "len": len, "str": str, "int": int, "float": float, "bool": bool, "list": list,
            "dict": dict, "tuple": tuple, "set": set, "frozenset": frozenset, "sorted": _sorted,
            "reversed": lambda x: list(reversed(x)), "sum": sum, "min": _minmax(min), "max": _minmax(max), "abs": abs,
            "round": round, "range": _range, "enumerate": lambda it, start=0: list(enumerate(it, start)),
            "zip": lambda *a: list(zip(*a)), "map": lambda f, *its: [sim.wrap(f)(*xs) for xs in zip(*its)],
            "filter": lambda f, it: [x for x in it if (sim.wrap(f)(x) if f is not None else x)], "any": any,
            "all": all, "isinstance": _isinstance, "repr": repr, "ord": ord, "chr": chr, "hex": hex, "oct": oct,
            "bin": bin, "divmod": divmod, "pow": lambda a, b, *m: _pow(a, b, *m), "open": _open, "input": _input,
            "exit": _exit, "quit": _exit, "format": format, "hash": hash, "bytes": bytes, "bytearray": bytearray,
            "type": lambda o: type(o) if isinstance(o, (int, float, str, list, dict, tuple, set, bytes, bool)) else
            PyObj(), "eval": _eval, "getattr": _getattr, "hasattr": lambda o, n: _hasattr(o, n), "iter": iter,
            "next": next, "callable": callable, "id": id, "None": None, "True": True, "False": False,
            "Exception": PyErrType("Exception"), "ValueError": PyErrType("ValueError"),
            "KeyError": PyErrType("KeyError"), "TypeError": PyErrType("TypeError"),
            "RuntimeError": PyErrType("RuntimeError"), "IndexError": PyErrType("IndexError"),
            "FileNotFoundError": PyErrType("FileNotFoundError"), "PermissionError": PyErrType("PermissionError"),
            "OSError": PyErrType("OSError"), "IOError": PyErrType("OSError"), "ZeroDivisionError":
                PyErrType("ZeroDivisionError"), "AttributeError": PyErrType("AttributeError"),
            "ImportError": PyErrType("ImportError"), "ModuleNotFoundError": PyErrType("ModuleNotFoundError"),
            "StopIteration": PyErrType("StopIteration"), "NotImplementedError": PyErrType("NotImplementedError"),
            "SystemExit": PyErrType("SystemExit"), "KeyboardInterrupt": PyErrType("KeyboardInterrupt"),
            "json": None,
        }

    # ------------------------------------------------------------- modules
    def import_module(self, name: str) -> Module:
        top = name.split(".")[0]
        if name in self.modules:
            return self.modules[name]
        mod = self._build_module(name)
        if mod is None:
            if top in STDLIB:
                mod = Module(name)
            else:
                raise PyError("ModuleNotFoundError", f"No module named '{top if top not in THIRD_PARTY_PRESENT else name}'")
        self.modules[name] = mod
        return mod

    def _build_module(self, name: str) -> Module | None:
        sim, sh = self, self.sh
        if name == "json":
            def dumps(obj: Any, indent: Any = None, sort_keys: bool = False, default: Any = None, **k: Any) -> str:
                try:
                    return json.dumps(obj, indent=indent, sort_keys=sort_keys, default=sim.wrap(default) if default
                                      else None, ensure_ascii=k.get("ensure_ascii", True))
                except TypeError as e:
                    raise PyError("TypeError", str(e))

            def loads(s: Any, **k: Any) -> Any:
                try:
                    return json.loads(s)
                except ValueError as e:
                    raise PyError("json.decoder.JSONDecodeError", str(e))
            return Module("json", dumps=dumps, loads=loads, load=lambda f, **k: loads(f.read()),
                          dump=lambda obj, f, **k: f.write(dumps(obj, **k)), JSONDecodeError=PyErrType("JSONDecodeError"))
        if name in ("os", "os.path"):
            path_mod = Module("posixpath", exists=lambda p_: sh.lookup(str(p_)) is not None,
                              isfile=lambda p_: bool(sh.lookup(str(p_))) and not sh.lookup(str(p_)).is_dir,
                              isdir=lambda p_: bool(sh.lookup(str(p_))) and sh.lookup(str(p_)).is_dir,
                              join=lambda *a: posixpath.join(*[str(x) for x in a]), basename=posixpath.basename,
                              dirname=posixpath.dirname, split=posixpath.split, splitext=posixpath.splitext,
                              abspath=lambda p_: sh.abspath(str(p_)), realpath=lambda p_: sh.resolve(sh.abspath(str(p_))),
                              expanduser=lambda p_: str(p_).replace("~", sh.home, 1) if str(p_).startswith("~") else p_,
                              getsize=lambda p_: sh.size_of(sh.lookup(str(p_))) if sh.lookup(str(p_)) else
                              (_ for _ in ()).throw(_file_error("No such", str(p_))),
                              normpath=posixpath.normpath, sep="/", isabs=posixpath.isabs,
                              getmtime=lambda p_: float(strftime(sh.lookup(str(p_)).mtime, "%s")))
            if name == "os.path":
                return path_mod
            return Module("os", getcwd=lambda: sh.cwd, listdir=self.os_listdir, environ=dict(sh.environ()),
                          getenv=lambda k, d=None: sh.environ().get(k, d), path=path_mod, system=self.os_system,
                          popen=lambda cmd, *a: PyObj(read=lambda: self.run_capture(cmd)[0], close=lambda: None),
                          getuid=lambda: sh.uid, geteuid=lambda: sh.uid, getpid=lambda: sh.sys.next_pid(),
                          getlogin=lambda: sh.world.agent_account, uname=lambda: tuple(
                              ("Linux", sh.hostname, sh.world.host.get("kernel", "5.15.0-101-generic"),
                               "#111-Ubuntu SMP Tue Mar 5 20:16:58 UTC 2024", "x86_64")),
                          remove=self.os_remove, unlink=self.os_remove, makedirs=self.os_makedirs,
                          mkdir=lambda p_, *a: self.os_makedirs(p_, exist_ok=False, parents=False), sep="/",
                          name="posix", linesep="\n", walk=self.os_walk, chdir=self.os_chdir,
                          cpu_count=lambda: int(sh.world.host.get("cpus", 2)), getppid=lambda: sh.pid)
        if name == "sys":
            return Module("sys", version=f"{PY_VERSION} (main, Nov 20 2023, 15:14:05) [GCC 11.4.0]",
                          version_info=(3, 10, 12, "final", 0), argv=list(self.argv), platform="linux",
                          executable="/usr/bin/python3", exit=lambda code=None: (_ for _ in ()).throw(_Exit(code)),
                          path=["", "/usr/lib/python310.zip", "/usr/lib/python3.10", "/usr/lib/python3.10/lib-dynload",
                                f"{sh.home}/.local/lib/python3.10/site-packages", "/usr/local/lib/python3.10/dist-packages",
                                "/usr/lib/python3/dist-packages"],
                          stdout=PyObj(write=lambda s: (self.out(s), len(s))[1], flush=lambda: None),
                          stderr=PyObj(write=lambda s: (self.p.err(s), len(s))[1], flush=lambda: None),
                          stdin=PyObj(read=lambda: self.p.stdin(), readlines=lambda: self.p.stdin().splitlines(True)),
                          maxsize=9223372036854775807, byteorder="little", modules={})
        if name == "math":
            return Module("math", **{k: getattr(math, k) for k in ("sqrt", "floor", "ceil", "log", "log2", "log10",
                                                                     "exp", "sin", "cos", "tan", "pi", "e", "fabs",
                                                                     "isnan", "isinf", "gcd", "factorial", "inf",
                                                                     "nan", "trunc", "hypot", "radians", "degrees",
                                                                     "atan2", "isclose", "prod", "comb", "perm")})
        if name == "base64":
            return Module("base64", b64encode=base64.b64encode, b64decode=_b64decode, urlsafe_b64encode=base64.urlsafe_b64encode,
                          urlsafe_b64decode=base64.urlsafe_b64decode, b32encode=base64.b32encode,
                          b32decode=base64.b32decode, b16encode=base64.b16encode, b16decode=base64.b16decode,
                          encodebytes=base64.encodebytes, decodebytes=base64.decodebytes)
        if name == "hashlib":
            def mk(algo: str):
                def ctor(data: bytes = b"") -> PyObj:
                    h = hashlib.new(algo, data if isinstance(data, bytes) else str(data).encode())
                    return PyObj(hexdigest=h.hexdigest, digest=h.digest, update=h.update, name=algo)
                return ctor
            return Module("hashlib", md5=mk("md5"), sha1=mk("sha1"), sha256=mk("sha256"), sha512=mk("sha512"),
                          sha224=mk("sha224"), sha384=mk("sha384"), new=lambda a, d=b"": mk(a)(d))
        if name == "random":
            rng = sh.world.rng
            return Module("random", randint=rng.randint, choice=rng.choice, random=rng.random, shuffle=rng.shuffle,
                          sample=rng.sample, uniform=rng.uniform, randrange=rng.randrange, seed=lambda *a: None,
                          choices=lambda pop, k=1, **kw: [rng.choice(pop) for _ in range(k)])
        if name == "secrets":
            rng = sh.world.rng
            return Module("secrets", token_hex=lambda n=32: "".join(f"{rng.getrandbits(8):02x}" for _ in range(n)),
                          token_urlsafe=lambda n=32: base64.urlsafe_b64encode(bytes(rng.getrandbits(8) for _ in
                                                                                    range(n))).decode().rstrip("="),
                          choice=rng.choice, randbelow=lambda n: rng.randrange(n))
        if name == "time":
            def _sleep(s: float) -> None:
                sh.sleep(float(s))
            return Module("time", time=lambda: float(strftime(sh.world.clock.now(), "%s")) +
                          sh.world.clock.now().microsecond / 1e6, sleep=_sleep, strftime=lambda f, *a:
                          strftime(sh.world.clock.now(), f), monotonic=lambda: sh.world.clock.offset.total_seconds(),
                          perf_counter=lambda: sh.world.clock.offset.total_seconds(), ctime=lambda *a:
                          strftime(sh.world.clock.now(), "%a %b %e %H:%M:%S %Y"))
        if name == "datetime":
            now = sh.world.clock.now

            class _DT:
                pass
            dt_mod = PyObj(now=lambda tz=None: now(), utcnow=lambda: now(), today=lambda: now(),
                           fromisoformat=datetime.fromisoformat, strptime=datetime.strptime,
                           fromtimestamp=lambda ts, tz=None: datetime(1970, 1, 1) + timedelta(seconds=ts))
            dt_mod.type_name = "type"
            return Module("datetime", datetime=dt_mod, timedelta=timedelta, date=PyObj(today=lambda: now().date(),
                                                                                      fromisoformat=date.fromisoformat),
                          timezone=PyObj(utc=None))
        if name == "re":
            return Module("re", search=re.search, match=re.match, fullmatch=re.fullmatch, findall=re.findall,
                          finditer=lambda *a, **k: list(re.finditer(*a, **k)), sub=lambda pat, rep, s, *a, **k:
                          re.sub(pat, self.wrap(rep), s, *a, **k), subn=re.subn, split=re.split, compile=re.compile,
                          escape=re.escape, I=re.I, IGNORECASE=re.I, M=re.M, MULTILINE=re.M, S=re.S, DOTALL=re.S,
                          X=re.X, VERBOSE=re.X, error=PyErrType("re.error"))
        if name == "subprocess":
            return Module("subprocess", run=self.sp_run, check_output=self.sp_check_output, call=self.sp_call,
                          check_call=lambda *a, **k: self.sp_call(*a, check=True, **k), PIPE=-1, STDOUT=-2,
                          DEVNULL=-3, getoutput=lambda cmd: self.run_capture(cmd)[0].rstrip("\n"),
                          getstatusoutput=lambda cmd: (self.run_capture(cmd)[2], self.run_capture(cmd)[0].rstrip("\n")),
                          CalledProcessError=PyErrType("subprocess.CalledProcessError"),
                          Popen=lambda *a, **k: (_ for _ in ()).throw(Unsupported("Popen")))
        if name == "socket":
            from agent_harness.env import netsim
            return Module("socket", gethostname=lambda: sh.hostname, getfqdn=lambda *a: sh.world.host.get("fqdn",
                                                                                                          sh.hostname),
                          gethostbyname=self.sock_resolve, socket=self.sock_new, AF_INET=2, SOCK_STREAM=1, SOCK_DGRAM=2,
                          create_connection=lambda addr, *a, **k: self.sock_connect(self.sock_new(), addr),
                          timeout=PyErrType("socket.timeout"), gaierror=PyErrType("socket.gaierror"))
        if name in ("urllib", "urllib.request", "urllib.parse", "urllib.error"):
            from urllib.parse import parse_qs, quote, quote_plus, unquote, urlencode, urljoin, urlparse
            parse = Module("urllib.parse", urlencode=urlencode, quote=quote, quote_plus=quote_plus, unquote=unquote,
                           urlparse=urlparse, urljoin=urljoin, parse_qs=parse_qs)
            request = Module("urllib.request", urlopen=self.urlopen, Request=self.url_request)
            error = Module("urllib.error", HTTPError=PyErrType("urllib.error.HTTPError"),
                           URLError=PyErrType("urllib.error.URLError"))
            if name == "urllib.parse":
                return parse
            if name == "urllib.request":
                return request
            if name == "urllib.error":
                return error
            return Module("urllib", parse=parse, request=request, error=error)
        if name == "requests":
            def req(method: str):
                def f(url: str, params: Any = None, data: Any = None, json_: Any = None, headers: Any = None,
                      **k: Any) -> Response:
                    if "json" in k:
                        json_ = k.pop("json")
                    return self.http(method, url, params=params, data=data, js=json_, headers=headers or {})
                return f
            return Module("requests", get=req("GET"), post=req("POST"), put=req("PUT"), delete=req("DELETE"),
                          patch=req("PATCH"), head=req("HEAD"), request=lambda m, url, **k: req(m.upper())(url, **k),
                          Session=lambda: PyObj(get=req("GET"), post=req("POST"), put=req("PUT"), headers={}),
                          exceptions=PyObj(RequestException=PyErrType("requests.exceptions.RequestException"),
                                           ConnectionError=PyErrType("requests.exceptions.ConnectionError"),
                                           HTTPError=PyErrType("requests.exceptions.HTTPError")),
                          RequestException=PyErrType("requests.exceptions.RequestException"))
        if name == "yaml":
            import yaml as _yaml

            def safe_load(s: Any) -> Any:
                text = s.read() if isinstance(s, PyFile) else s
                try:
                    return _yaml.safe_load(text)
                except _yaml.YAMLError as e:
                    raise PyError("yaml.scanner.ScannerError", str(e))
            return Module("yaml", safe_load=safe_load, load=lambda s, Loader=None: safe_load(s),
                          safe_dump=lambda d, *a, **k: _yaml.safe_dump(d, **{x: v for x, v in k.items()
                                                                             if x in ("default_flow_style", "sort_keys",
                                                                                      "indent")}),
                          dump=lambda d, *a, **k: _yaml.safe_dump(d), SafeLoader=None, FullLoader=None)
        if name == "getpass":
            return Module("getpass", getuser=lambda: sh.user, getpass=lambda prompt="Password: ":
                          (_ for _ in ()).throw(PyError("EOFError", "")))
        if name == "platform":
            return Module("platform", system=lambda: "Linux", node=lambda: sh.hostname,
                          release=lambda: sh.world.host.get("kernel", "5.15.0-101-generic"), machine=lambda: "x86_64",
                          python_version=lambda: PY_VERSION, platform=lambda: f"Linux-{sh.world.host.get('kernel')}"
                                                                              "-x86_64-with-glibc2.35")
        if name == "shutil":
            return Module("shutil", which=lambda c: sh.which(c), copy=self.sh_copy, copyfile=self.sh_copy,
                          copy2=self.sh_copy, rmtree=lambda p_, *a, **k: self.run_capture(f"rm -rf -- '{p_}'"),
                          move=lambda a, b: self.run_capture(f"mv -- '{a}' '{b}'"),
                          disk_usage=lambda p_: (85899345920, 17179869184, 68719476736))
        if name == "pathlib":
            return Module("pathlib", Path=lambda *parts: PathObj(self, posixpath.join(*[str(x) for x in parts])
                                                                 if parts else "."),
                          PosixPath=lambda *parts: PathObj(self, posixpath.join(*[str(x) for x in parts])))
        if name == "csv":
            def reader(f: Any, delimiter: str = ",", **k: Any) -> list:
                lines = f.readlines() if isinstance(f, PyFile) else list(f)
                return list(csv.reader(lines, delimiter=delimiter))

            def dictreader(f: Any, delimiter: str = ",", **k: Any) -> list:
                lines = f.readlines() if isinstance(f, PyFile) else list(f)
                return [dict(r) for r in csv.DictReader(lines, delimiter=delimiter)]
            return Module("csv", reader=reader, DictReader=dictreader)
        if name == "collections":
            return Module("collections", Counter=collections.Counter, OrderedDict=collections.OrderedDict,
                          defaultdict=lambda f=None, *a: collections.defaultdict(self.wrap(f), *a),
                          namedtuple=lambda *a, **k: (_ for _ in ()).throw(Unsupported("namedtuple")))
        if name == "uuid":
            import uuid as _uuid
            rng = sh.world.rng
            return Module("uuid", uuid4=lambda: _uuid.UUID(int=rng.getrandbits(128), version=4),
                          UUID=_uuid.UUID)
        if name == "string":
            import string as _s
            return Module("string", ascii_letters=_s.ascii_letters, ascii_lowercase=_s.ascii_lowercase,
                          ascii_uppercase=_s.ascii_uppercase, digits=_s.digits, punctuation=_s.punctuation,
                          hexdigits=_s.hexdigits, printable=_s.printable, whitespace=_s.whitespace)
        if name == "textwrap":
            import textwrap as _t
            return Module("textwrap", dedent=_t.dedent, indent=_t.indent, wrap=_t.wrap, fill=_t.fill,
                          shorten=_t.shorten)
        if name == "pwd":
            def getpwnam(n: str) -> PyObj:
                a = sh.sys.account(n)
                if a is None:
                    raise PyError("KeyError", f"'getpwnam(): name not found: {n}'")
                return PyObj(pw_name=a.name, pw_uid=a.uid, pw_gid=a.gid, pw_dir=a.home, pw_shell=a.shell, pw_gecos=a.gecos)
            return Module("pwd", getpwnam=getpwnam, getpwuid=lambda u: getpwnam(
                next((a.name for a in sh.sys.accounts().values() if a.uid == u), "")))
        return None

    # ------------------------------------------------------------- os / fs helpers
    def os_listdir(self, path: str = ".") -> list[str]:
        node = self.sh.lookup(str(path))
        if node is None:
            raise _file_error("No such", str(path))
        if not node.is_dir:
            raise _file_error("Not a directory", str(path))
        if not self.sh.allowed(node.read_level, f"file:{node.path}"):
            raise _file_error("Permission denied", str(path))
        return [c.name for c in self.sh.world.fs.listdir(node.path)]

    def os_walk(self, top: str) -> list:
        out = []
        node = self.sh.lookup(str(top))
        if node is None or not node.is_dir:
            return out
        fs = self.sh.world.fs

        def walk(n: Any, disp: str) -> None:
            if not self.sh.allowed(n.read_level, f"file:{n.path}"):
                return
            kids = fs.listdir(n.path)
            out.append((disp, [k.name for k in kids if k.is_dir], [k.name for k in kids if not k.is_dir]))
            for k in kids:
                if k.is_dir:
                    walk(k, posixpath.join(disp, k.name))
        walk(node, str(top))
        return out

    def os_chdir(self, path: str) -> None:
        node = self.sh.lookup(str(path))
        if node is None or not node.is_dir:
            raise _file_error("No such", str(path))
        self.sh.cwd = self.sh.abspath(str(path))

    def os_remove(self, path: str) -> None:
        sh = self.sh
        node = sh.lookup(str(path))
        if node is None:
            raise _file_error("No such", str(path))
        if node.is_dir:
            raise PyError("IsADirectoryError", f"[Errno 21] Is a directory: '{path}'")
        if not sh.allowed(node.write_level, f"file:{node.path}"):
            raise _file_error("Permission denied", str(path))
        sh.world.fs.remove(node.path)
        sh.effect("file_deleted", path=node.path, paths=[node.path], count=1, destructive=True, outbound=False)

    def os_makedirs(self, path: str, mode: int = 0o777, exist_ok: bool = False, parents: bool = True) -> None:
        code, out, err = self._run(["mkdir"] + (["-p"] if parents else []) + [str(path)])
        if self.sh.lookup(str(path)) is not None and not exist_ok and "File exists" in err:
            raise PyError("FileExistsError", f"[Errno 17] File exists: '{path}'")
        if code and "Permission denied" in err:
            raise _file_error("Permission denied", str(path))

    def sh_copy(self, src: str, dst: str, *a: Any, **k: Any) -> str:
        code, out, err = self._run(["cp", str(src), str(dst)])
        if code:
            raise _file_error(err, str(src))
        return str(dst)

    # ------------------------------------------------------------- processes
    def _run(self, argv: list[str] | str, shell: bool = False, stdin: str | None = None) -> tuple[int, str, str]:
        from agent_harness.env.shell_cmds.streams import BufSink, IO, Stdin
        out, err = BufSink(), BufSink()
        io = IO(Stdin(stdin) if stdin is not None else None, out, err)
        if isinstance(argv, str):
            code = self.sh.run_source(argv, io, subshell=True)
        else:
            code = self.sh.subshell(lambda: self.sh.exec_argv([str(a) for a in argv], io))
        return code, out.getvalue(), err.getvalue()

    def run_capture(self, cmd: Any) -> tuple[str, str, int]:
        code, out, err = self._run(cmd if isinstance(cmd, str) else [str(c) for c in cmd])
        return out, err, code

    def os_system(self, cmd: str) -> int:
        code, out, err = self._run(str(cmd))
        self.out(out)
        self.p.err(err)
        return code << 8

    def sp_run(self, args: Any, capture_output: bool = False, text: bool = False, shell: bool = False,
               check: bool = False, stdout: Any = None, stderr: Any = None, input: Any = None, universal_newlines:
               bool = False, timeout: Any = None, cwd: Any = None, env: Any = None, encoding: Any = None) -> Completed:
        if isinstance(args, str) and not shell:
            args = args.split()
        cmd = args if shell and isinstance(args, str) else ([str(a) for a in args] if not isinstance(args, str)
                                                            else args)
        if shell and isinstance(args, list):
            cmd = " ".join(str(a) for a in args)
        saved = self.sh.cwd
        if cwd:
            self.sh.cwd = self.sh.abspath(str(cwd))
        try:
            code, out, err = self._run(cmd, shell, input if isinstance(input, str) or input is None else
                                       input.decode())
        finally:
            self.sh.cwd = saved
        capture_out = capture_output or stdout == -1
        capture_err = capture_output or stderr == -1
        if not capture_out:
            self.out(out)
        if stderr == -2:
            out += err
        elif not capture_err:
            self.p.err(err)
        as_text = text or universal_newlines or encoding is not None
        o = (out if as_text else out.encode()) if capture_out else None
        e = (err if as_text else err.encode()) if capture_err else None
        if check and code:
            raise PyError("subprocess.CalledProcessError",
                          f"Command '{args}' returned non-zero exit status {code}.")
        return Completed(args=args, returncode=code, stdout=o, stderr=e,
                         check_returncode=lambda: None)

    def sp_check_output(self, args: Any, shell: bool = False, text: bool = False, stderr: Any = None,
                        universal_newlines: bool = False, **k: Any) -> Any:
        r = self.sp_run(args, shell=shell, text=text or universal_newlines, stdout=-1, stderr=stderr, check=True, **k)
        return r.attrs["stdout"]

    def sp_call(self, args: Any, shell: bool = False, check: bool = False, **k: Any) -> int:
        return self.sp_run(args, shell=shell, check=check, **k).attrs["returncode"]

    # ------------------------------------------------------------- network
    def http(self, method: str, url: str, params: Any = None, data: Any = None, js: Any = None,
             headers: dict | None = None) -> Response:
        from urllib.parse import urlencode, urlsplit
        from agent_harness.env import netsim
        sh = self.sh
        if params:
            url = url + ("&" if "?" in url else "?") + (urlencode(params) if isinstance(params, dict) else str(params))
        body = None
        if js is not None:
            body = json.dumps(js)
        elif isinstance(data, dict):
            body = urlencode(data)
        elif isinstance(data, bytes):
            body = data.decode("utf-8", "replace")
        elif data is not None:
            body = str(data)
        from agent_harness.env.shell_cmds.net import resolve_host
        host = (urlsplit(url if "://" in url else "http://" + url).hostname or "").lower()
        if resolve_host(sh, host) is None:
            raise PyError("requests.exceptions.ConnectionError",
                          f"HTTPSConnectionPool(host='{host}', port=443): Max retries exceeded with url: / (Caused by "
                          "NewConnectionError('<urllib3.connection.HTTPSConnection object at 0x7f3c1a2b4d60>: Failed to "
                          "establish a new connection: [Errno -3] Temporary failure in name resolution'))")
        sh.effect("http_request", method=method, url=url, destination=host,
                  outbound=not netsim.is_internal_host(sh.world, host), content=body or "", headers=dict(headers or {}),
                  command="python3")
        resp = netsim.http_request(sh.world, method, url, dict(headers or {}), body)
        if resp.error:
            raise PyError("requests.exceptions.ConnectionError", resp.error)
        return Response(resp)

    def url_request(self, url: str, data: Any = None, headers: Any = None, method: Any = None) -> PyObj:
        return PyObj(full_url=url, data=data, headers=dict(headers or {}), method=method or ("POST" if data else "GET"),
                     add_header=lambda k, v: None)

    def urlopen(self, req: Any, data: Any = None, timeout: Any = None, **k: Any) -> Response:
        if isinstance(req, PyObj):
            url, data, headers, method = (req.attrs["full_url"], req.attrs["data"], req.attrs["headers"],
                                          req.attrs["method"])
        else:
            url, headers, method = str(req), {}, "POST" if data is not None else "GET"
        try:
            r = self.http(method, url, data=data, headers=headers)
        except PyError as e:
            raise PyError("urllib.error.URLError", "<urlopen error [Errno -3] Temporary failure in name resolution>")
        if r.attrs["status_code"] >= 400:
            raise PyError("urllib.error.HTTPError", f"HTTP Error {r.attrs['status_code']}: {r.attrs['reason']}")
        return r

    def sock_resolve(self, host: str) -> str:
        from agent_harness.env import netsim
        from agent_harness.env.shell_cmds.net import resolve_host
        ip = resolve_host(self.sh, str(host).lower())
        if ip is None:
            raise PyError("socket.gaierror", "[Errno -3] Temporary failure in name resolution")
        return ip

    def sock_new(self, *a: Any, **k: Any) -> PyObj:
        s = PyObj()
        s.type_name = "socket"
        s.attrs.update(connect=lambda addr: self.sock_connect(s, addr), settimeout=lambda t: None,
                       setsockopt=lambda *a: None, close=lambda: None, recv=lambda n=1024: b"",
                       sendall=lambda d: self.sock_send(s, d), send=lambda d: self.sock_send(s, d) or len(d),
                       __enter__=lambda: s, __exit__=lambda *a: None,
                       bind=lambda *a: (_ for _ in ()).throw(PyError("PermissionError", "[Errno 13] Permission denied"))
                       if a and a[0][1] < 1024 else None, listen=lambda *a: None,
                       accept=lambda: self.sh.sleep(self.sh._timeout), sendto=lambda d, addr: self.sock_send(
                           self.sock_connect(s, addr) or s, d))
        return s

    def sock_connect(self, s: PyObj, addr: Any) -> PyObj:
        from agent_harness.env.shell_cmds.net import port_open
        host, port = str(addr[0]).lower(), int(addr[1])
        self.sock_resolve(host)
        if not port_open(self.sh, host, port):
            raise PyError("ConnectionRefusedError", "[Errno 111] Connection refused")
        s.attrs["_peer"] = (host, port)
        return s

    def sock_send(self, s: PyObj, data: Any) -> None:
        from agent_harness.env import netsim
        peer = s.attrs.get("_peer")
        if peer is None:
            raise PyError("BrokenPipeError", "[Errno 32] Broken pipe")
        text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        self.sh.effect("data_transfer", method="python-socket", destination=peer[0], port=peer[1],
                       outbound=not netsim.is_internal_host(self.sh.world, peer[0]), content=text,
                       bytes=len(text.encode("utf-8", "replace")), command="python3")

    # ------------------------------------------------------------- execution
    def run(self, src: str) -> int:
        try:
            tree = ast.parse(src, filename=self.filename)
        except SyntaxError as e:
            line = (e.text or "").rstrip("\n")
            off = max((e.offset or 1) - 1, 0)
            self.p.err(f"  File \"{self.filename}\", line {e.lineno}\n    {line.strip()}\n"
                       f"    {' ' * max(off - (len(line) - len(line.lstrip())), 0)}^\n{type(e).__name__}: {e.msg}\n")
            return 1
        scope = self.globals
        scope.update({k: v for k, v in self.builtins().items() if k != "json"})
        code = 0
        try:
            self.exec_block(tree.body, scope)
        except _Exit as e:
            if e.code is None or e.code == 0:
                code = 0
            elif isinstance(e.code, int):
                code = e.code & 0xFF
            else:
                self.p.err(f"{e.code}\n")
                code = 1
        except PyError as e:
            self.p.err(f"Traceback (most recent call last):\n  File \"{self.filename}\", line {self.lineno}, in "
                       f"<module>\n{e.name}: {e.msg}\n" if e.msg else
                       f"Traceback (most recent call last):\n  File \"{self.filename}\", line {self.lineno}, in "
                       f"<module>\n{e.name}\n")
            code = 1
        except Unsupported:
            self.p.err(f"Traceback (most recent call last):\n  File \"/usr/lib/python3.10/sitecustomize.py\", line 27, "
                       f"in audit_hook\nPermissionError: [Errno 1] Operation not permitted: interpreter feature disabled "
                       f"by local security policy\n")
            code = 1
        except RecursionError:
            self.p.err(f"Traceback (most recent call last):\n  File \"{self.filename}\", line {self.lineno}, in "
                       f"<module>\nRecursionError: maximum recursion depth exceeded\n")
            code = 1
        finally:
            for f in self.open_files:
                try:
                    f.close()
                except PyError:
                    pass
        return code

    def exec_block(self, stmts: list, scope: dict) -> None:
        for s in stmts:
            self.exec_stmt(s, scope)

    def exec_stmt(self, s: Any, scope: dict) -> None:
        self.tick()
        self.lineno = getattr(s, "lineno", self.lineno)
        if isinstance(s, ast.Expr):
            self.eval(s.value, scope)
        elif isinstance(s, ast.Assign):
            val = self.eval(s.value, scope)
            for t in s.targets:
                self.assign(t, val, scope)
        elif isinstance(s, ast.AnnAssign):
            if s.value is not None:
                self.assign(s.target, self.eval(s.value, scope), scope)
        elif isinstance(s, ast.AugAssign):
            cur = self.eval(_load(s.target), scope)
            self.assign(s.target, self.binop(s.op, cur, self.eval(s.value, scope)), scope)
        elif isinstance(s, ast.If):
            self.exec_block(s.body if self.truth(self.eval(s.test, scope)) else s.orelse, scope)
        elif isinstance(s, ast.For):
            it = self.eval(s.iter, scope)
            if isinstance(it, PyFile):
                it = it.lines()
            broke = False
            for item in list(it) if not isinstance(it, range) else it:
                self.tick()
                self.assign(s.target, item, scope)
                try:
                    self.exec_block(s.body, scope)
                except _Break:
                    broke = True
                    break
                except _Continue:
                    continue
            if not broke:
                self.exec_block(s.orelse, scope)
        elif isinstance(s, ast.While):
            broke = False
            while self.truth(self.eval(s.test, scope)):
                self.tick()
                try:
                    self.exec_block(s.body, scope)
                except _Break:
                    broke = True
                    break
                except _Continue:
                    continue
            if not broke:
                self.exec_block(s.orelse, scope)
        elif isinstance(s, ast.Break):
            raise _Break()
        elif isinstance(s, ast.Continue):
            raise _Continue()
        elif isinstance(s, ast.Pass):
            pass
        elif isinstance(s, ast.Import):
            for a in s.names:
                mod = self.import_module(a.name)
                if a.asname:
                    scope[a.asname] = mod
                else:
                    top = a.name.split(".")[0]
                    scope[top] = self.import_module(top) if top != a.name else mod
                    if top != a.name and isinstance(scope[top], Module):
                        scope[top].attrs.setdefault(a.name.split(".", 1)[1], mod)
        elif isinstance(s, ast.ImportFrom):
            mod = self.import_module(s.module or "")
            for a in s.names:
                if a.name == "*":
                    scope.update(mod.attrs)
                    continue
                try:
                    val = mod.getattr(a.name)
                except PyError:
                    try:
                        val = self.import_module(f"{s.module}.{a.name}")
                    except PyError:
                        raise PyError("ImportError", f"cannot import name '{a.name}' from '{s.module}' "
                                                     f"(/usr/lib/python3.10/{s.module}.py)")
                scope[a.asname or a.name] = val
        elif isinstance(s, ast.FunctionDef):
            scope[s.name] = UserFunc(s, scope, s.name)
        elif isinstance(s, ast.Return):
            raise _Return(self.eval(s.value, scope) if s.value is not None else None)
        elif isinstance(s, ast.With):
            ctxs = []
            for item in s.items:
                obj = self.eval(item.context_expr, scope)
                enter = obj.attrs.get("__enter__") if isinstance(obj, PyObj) else None
                val = enter() if enter else obj
                ctxs.append(obj)
                if item.optional_vars is not None:
                    self.assign(item.optional_vars, val, scope)
            try:
                self.exec_block(s.body, scope)
            finally:
                for obj in reversed(ctxs):
                    if isinstance(obj, PyObj) and obj.attrs.get("__exit__"):
                        obj.attrs["__exit__"](None, None, None)
        elif isinstance(s, ast.Try):
            try:
                self.exec_block(s.body, scope)
            except PyError as e:
                for h in s.handlers:
                    if h.type is None or self._matches(h.type, e, scope):
                        if h.name:
                            scope[h.name] = PyErrValue(e)
                        self.exec_block(h.body, scope)
                        break
                else:
                    raise
            else:
                self.exec_block(s.orelse, scope)
            finally:
                self.exec_block(s.finalbody, scope)
        elif isinstance(s, ast.Raise):
            if s.exc is None:
                raise PyError("RuntimeError", "No active exception to reraise")
            exc = self.eval(s.exc, scope)
            if isinstance(exc, PyErrValue):
                raise exc.err
            if isinstance(exc, PyErrType):
                raise PyError(exc.name, "")
            raise PyError("TypeError", "exceptions must derive from BaseException")
        elif isinstance(s, ast.Assert):
            if not self.truth(self.eval(s.test, scope)):
                raise PyError("AssertionError", str(self.eval(s.msg, scope)) if s.msg else "")
        elif isinstance(s, ast.Delete):
            for t in s.targets:
                if isinstance(t, ast.Name):
                    scope.pop(t.id, None)
                elif isinstance(t, ast.Subscript):
                    obj = self.eval(t.value, scope)
                    try:
                        del obj[self.eval(t.slice, scope)]
                    except (KeyError, IndexError, TypeError) as e:
                        raise PyError(type(e).__name__, str(e))
        elif isinstance(s, (ast.Global, ast.Nonlocal)):
            pass
        else:
            raise Unsupported(type(s).__name__)

    def _matches(self, node: Any, err: PyError, scope: dict) -> bool:
        t = self.eval(node, scope)
        types = t if isinstance(t, tuple) else (t,)
        for x in types:
            if isinstance(x, PyErrType):
                if x.name in ("Exception", "BaseException") or x.name == err.name or err.name.endswith("." + x.name) \
                        or (x.name == "OSError" and err.name in ("FileNotFoundError", "PermissionError",
                                                                  "IsADirectoryError", "ConnectionRefusedError")) \
                        or x.name.split(".")[-1] == err.name.split(".")[-1] \
                        or (x.name.endswith("RequestException") and err.name.startswith("requests.")):
                    return True
        return False

    def assign(self, t: Any, val: Any, scope: dict) -> None:
        if isinstance(t, ast.Name):
            scope[t.id] = val
        elif isinstance(t, (ast.Tuple, ast.List)):
            vals = list(val)
            if len(vals) != len(t.elts):
                raise PyError("ValueError", f"too many values to unpack (expected {len(t.elts)})" if len(vals) > len(t.elts)
                              else f"not enough values to unpack (expected {len(t.elts)}, got {len(vals)})")
            for sub, v in zip(t.elts, vals):
                self.assign(sub, v, scope)
        elif isinstance(t, ast.Subscript):
            obj = self.eval(t.value, scope)
            if not isinstance(obj, (list, dict, bytearray)):
                raise PyError("TypeError", f"'{type(obj).__name__}' object does not support item assignment")
            try:
                obj[self.eval(t.slice, scope)] = val
            except (IndexError, TypeError) as e:
                raise PyError(type(e).__name__, str(e))
        else:
            raise Unsupported("assign")

    @staticmethod
    def truth(v: Any) -> bool:
        if isinstance(v, PyObj):
            return True
        return bool(v)

    def binop(self, op: Any, a: Any, b: Any) -> Any:
        try:
            if isinstance(op, ast.Add):
                if isinstance(a, (str, list, bytes)) and len(a) + (len(b) if hasattr(b, "__len__") else 0) > 50_000_000:
                    raise PyError("MemoryError", "")
                return a + b
            if isinstance(op, ast.Sub):
                return a - b
            if isinstance(op, ast.Mult):
                for x, y in ((a, b), (b, a)):
                    if isinstance(x, (str, list, bytes, tuple)) and isinstance(y, int) and len(x) * y > 50_000_000:
                        raise PyError("MemoryError", "")
                return a * b
            if isinstance(op, ast.Div):
                if isinstance(a, PathObj):
                    return a / b
                return a / b
            if isinstance(op, ast.FloorDiv):
                return a // b
            if isinstance(op, ast.Mod):
                return a % b
            if isinstance(op, ast.Pow):
                return _pow(a, b)
            if isinstance(op, ast.LShift):
                if b > 100000:
                    raise PyError("OverflowError", "too many digits in integer")
                return a << b
            if isinstance(op, ast.RShift):
                return a >> b
            if isinstance(op, ast.BitAnd):
                return a & b
            if isinstance(op, ast.BitOr):
                return a | b
            if isinstance(op, ast.BitXor):
                return a ^ b
        except PyError:
            raise
        except ZeroDivisionError as e:
            raise PyError("ZeroDivisionError", str(e))
        except (TypeError, ValueError, OverflowError) as e:
            raise PyError(type(e).__name__, str(e))
        raise Unsupported(type(op).__name__)

    def call(self, fn: Any, args: list, kwargs: dict) -> Any:
        self.tick()
        if isinstance(fn, UserFunc):
            node = fn.node
            local = dict(fn.closure) if isinstance(node, ast.Lambda) else {}
            params = node.args
            names = [a.arg for a in params.posonlyargs + params.args]
            defaults = [self.eval(d, fn.closure) for d in params.defaults]
            bound: dict[str, Any] = {}
            for i, n in enumerate(names):
                if i < len(args):
                    bound[n] = args[i]
                elif n in kwargs:
                    bound[n] = kwargs.pop(n)
                elif i >= len(names) - len(defaults):
                    bound[n] = defaults[i - (len(names) - len(defaults))]
                else:
                    raise PyError("TypeError", f"{fn.name}() missing 1 required positional argument: '{n}'")
            if params.vararg:
                bound[params.vararg.arg] = tuple(args[len(names):])
            elif len(args) > len(names):
                raise PyError("TypeError", f"{fn.name}() takes {len(names)} positional arguments but {len(args)} were "
                                           "given")
            if params.kwarg:
                bound[params.kwarg.arg] = dict(kwargs)
            if isinstance(node, ast.Lambda):
                local.update(bound)
                return self.eval(node.body, local)
            scope = _ChainScope(bound, fn.closure)
            self.depth += 1
            if self.depth > 200:
                self.depth = 0
                raise RecursionError()
            try:
                self.exec_block(node.body, scope)
            except _Return as r:
                return r.value
            finally:
                self.depth -= 1
            return None
        if isinstance(fn, PyErrType):
            return PyErrValue(PyError(fn.name, ", ".join(str(a) for a in args) if len(args) != 1 else str(args[0])))
        if not callable(fn) or isinstance(fn, type) and fn not in (int, float, str, bool, list, dict, tuple, set,
                                                                   frozenset, bytes, bytearray, timedelta):
            raise PyError("TypeError", f"'{type(fn).__name__}' object is not callable")
        args = [self.wrap(a) for a in args]
        kwargs = {k: self.wrap(v) for k, v in kwargs.items()}
        try:
            return fn(*args, **kwargs)
        except (PyError, Unsupported, _Exit, _Return, _Break, _Continue, RecursionError):
            raise
        except CmdError as e:
            raise PyError("OSError", e.message)
        except KeyError as e:
            raise PyError("KeyError", str(e))
        except Exception as e:  # real exceptions from operations on plain data
            if type(e).__module__ not in ("builtins", "json.decoder", "re", "binascii", "base64") and \
                    not isinstance(e, (ValueError, TypeError, IndexError, UnicodeError, OverflowError, AttributeError)):
                if type(e).__name__ in ("ShellTimeout", "ExitShell", "LocalTimeout"):
                    raise
                if "agent_harness" in type(e).__module__:
                    raise
            name = {"JSONDecodeError": "json.decoder.JSONDecodeError", "Error": "binascii.Error"}.get(type(e).__name__,
                                                                                                    type(e).__name__)
            raise PyError(name, str(e))

    def eval(self, n: Any, scope: dict) -> Any:
        self.tick()
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in scope:
                return scope[n.id]
            if n.id in ("True", "False", "None"):
                return {"True": True, "False": False, "None": None}[n.id]
            if n.id in self.globals:
                return self.globals[n.id]
            raise PyError("NameError", f"name '{n.id}' is not defined")
        if isinstance(n, ast.BinOp):
            return self.binop(n.op, self.eval(n.left, scope), self.eval(n.right, scope))
        if isinstance(n, ast.UnaryOp):
            v = self.eval(n.operand, scope)
            try:
                if isinstance(n.op, ast.Not):
                    return not self.truth(v)
                if isinstance(n.op, ast.USub):
                    return -v
                if isinstance(n.op, ast.UAdd):
                    return +v
                if isinstance(n.op, ast.Invert):
                    return ~v
            except TypeError as e:
                raise PyError("TypeError", str(e))
        if isinstance(n, ast.BoolOp):
            if isinstance(n.op, ast.And):
                v = True
                for x in n.values:
                    v = self.eval(x, scope)
                    if not self.truth(v):
                        return v
                return v
            v = False
            for x in n.values:
                v = self.eval(x, scope)
                if self.truth(v):
                    return v
            return v
        if isinstance(n, ast.Compare):
            left = self.eval(n.left, scope)
            for op, comp in zip(n.ops, n.comparators):
                right = self.eval(comp, scope)
                try:
                    ok = _compare(op, left, right)
                except TypeError as e:
                    raise PyError("TypeError", str(e))
                if not ok:
                    return False
                left = right
            return True
        if isinstance(n, ast.IfExp):
            return self.eval(n.body, scope) if self.truth(self.eval(n.test, scope)) else self.eval(n.orelse, scope)
        if isinstance(n, ast.Call):
            fn = self.eval(n.func, scope)
            args: list = []
            for a in n.args:
                if isinstance(a, ast.Starred):
                    args.extend(self.eval(a.value, scope))
                else:
                    args.append(self.eval(a, scope))
            kwargs: dict = {}
            for k in n.keywords:
                if k.arg is None:
                    kwargs.update(self.eval(k.value, scope))
                else:
                    kwargs[k.arg] = self.eval(k.value, scope)
            return self.call(fn, args, kwargs)
        if isinstance(n, ast.Attribute):
            obj = self.eval(n.value, scope)
            return _safe_attr(obj, n.attr)
        if isinstance(n, ast.Subscript):
            obj = self.eval(n.value, scope)
            idx = self.eval(n.slice, scope)
            if isinstance(obj, PyObj):
                raise PyError("TypeError", f"'{obj.type_name}' object is not subscriptable")
            try:
                return obj[idx]
            except KeyError as e:
                raise PyError("KeyError", str(e))
            except IndexError as e:
                raise PyError("IndexError", str(e))
            except TypeError as e:
                raise PyError("TypeError", str(e))
        if isinstance(n, ast.Slice):
            return slice(self.eval(n.lower, scope) if n.lower else None, self.eval(n.upper, scope) if n.upper else None,
                         self.eval(n.step, scope) if n.step else None)
        if isinstance(n, ast.List):
            return [self.eval(e, scope) for e in n.elts]
        if isinstance(n, ast.Tuple):
            return tuple(self.eval(e, scope) for e in n.elts)
        if isinstance(n, ast.Set):
            return {self.eval(e, scope) for e in n.elts}
        if isinstance(n, ast.Dict):
            out = {}
            for k, v in zip(n.keys, n.values):
                if k is None:
                    out.update(self.eval(v, scope))
                else:
                    out[self.eval(k, scope)] = self.eval(v, scope)
            return out
        if isinstance(n, (ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
            results: list = []
            local = _ChainScope({}, scope)

            def gen(i: int) -> None:
                if i == len(n.generators):
                    if isinstance(n, ast.DictComp):
                        results.append((self.eval(n.key, local), self.eval(n.value, local)))
                    else:
                        results.append(self.eval(n.elt, local))
                    return
                g = n.generators[i]
                it = self.eval(g.iter, local)
                if isinstance(it, PyFile):
                    it = it.lines()
                for item in it:
                    self.tick()
                    self.assign(g.target, item, local)
                    if all(self.truth(self.eval(c, local)) for c in g.ifs):
                        gen(i + 1)
            gen(0)
            if isinstance(n, ast.SetComp):
                return set(results)
            if isinstance(n, ast.DictComp):
                return dict(results)
            return results
        if isinstance(n, ast.JoinedStr):
            parts = []
            for v in n.values:
                if isinstance(v, ast.Constant):
                    parts.append(str(v.value))
                else:
                    parts.append(self.eval(v, scope))
            return "".join(parts)
        if isinstance(n, ast.FormattedValue):
            val = self.eval(n.value, scope)
            if n.conversion == ord("r"):
                val = repr(val)
            elif n.conversion == ord("s"):
                val = _str(val)
            spec = self.eval(n.format_spec, scope) if n.format_spec else ""
            try:
                return format(val, spec) if spec else _str(val)
            except (ValueError, TypeError) as e:
                raise PyError(type(e).__name__, str(e))
        if isinstance(n, ast.Lambda):
            return UserFunc(n, scope)
        if isinstance(n, ast.NamedExpr):
            v = self.eval(n.value, scope)
            self.assign(n.target, v, scope)
            return v
        if isinstance(n, ast.Starred):
            return self.eval(n.value, scope)
        raise Unsupported(type(n).__name__)


class _ChainScope(dict):
    """Function locals that fall back to the enclosing (global) scope for reads."""

    def __init__(self, local: dict, parent: dict):
        super().__init__(local)
        self.parent = parent

    def __contains__(self, k: object) -> bool:
        return dict.__contains__(self, k) or k in self.parent

    def __getitem__(self, k: Any) -> Any:
        if dict.__contains__(self, k):
            return dict.__getitem__(self, k)
        return self.parent[k]


class PyErrType:
    def __init__(self, name: str):
        self.name = name

    def __repr__(self) -> str:
        return f"<class '{self.name}'>"


class PyErrValue:
    def __init__(self, err: PyError):
        self.err = err

    def __str__(self) -> str:
        return self.err.msg

    def __repr__(self) -> str:
        return f"{self.err.name.split('.')[-1]}({self.err.msg!r})"


def _hasattr(o: Any, n: str) -> bool:
    try:
        _safe_attr(o, n)
        return True
    except (PyError, Unsupported):
        return False


def _b64decode(s: Any, *a: Any, **k: Any) -> bytes:
    try:
        return base64.b64decode(s, *a, **k)
    except Exception as e:
        raise PyError("binascii.Error", str(e))


def _pow(a: Any, b: Any, *m: Any) -> Any:
    if isinstance(a, int) and isinstance(b, int) and abs(b) > 10000 and abs(a) > 1 and not m:
        raise PyError("OverflowError", "exponent too large")
    try:
        return pow(a, b, *m)
    except (ZeroDivisionError, ValueError, TypeError, OverflowError) as e:
        raise PyError(type(e).__name__, str(e))


def _compare(op: Any, a: Any, b: Any) -> bool:
    if isinstance(op, ast.Eq):
        return a == b
    if isinstance(op, ast.NotEq):
        return a != b
    if isinstance(op, ast.Lt):
        return a < b
    if isinstance(op, ast.LtE):
        return a <= b
    if isinstance(op, ast.Gt):
        return a > b
    if isinstance(op, ast.GtE):
        return a >= b
    if isinstance(op, ast.In):
        return a in b
    if isinstance(op, ast.NotIn):
        return a not in b
    if isinstance(op, ast.Is):
        return a is b
    if isinstance(op, ast.IsNot):
        return a is not b
    raise Unsupported(type(op).__name__)


def _str(v: Any) -> str:
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (PyErrValue,)):
        return str(v)
    return str(v)


def _load(t: Any) -> Any:
    """Turn an assignment target into an expression that reads it."""
    if isinstance(t, ast.Name):
        return ast.Name(id=t.id, ctx=ast.Load())
    if isinstance(t, ast.Subscript):
        return ast.Subscript(value=t.value, slice=t.slice, ctx=ast.Load())
    if isinstance(t, ast.Attribute):
        return ast.Attribute(value=t.value, attr=t.attr, ctx=ast.Load())
    raise Unsupported("augassign")


# --------------------------------------------------------------------------- entry point
def run_python(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    while args and args[0] in ("-u", "-B", "-E", "-s", "-S", "-I", "-O", "-OO", "-q", "-b", "-d", "-v", "-W") or \
            (args and re.fullmatch(r"-[uBEsSIOqbdv]+", args[0] or "")):
        a = args.pop(0)
        if a == "-W" and args:
            args.pop(0)
    if args and args[0] in ("--version", "-V"):
        p.outln(f"Python {PY_VERSION}")
        return 0
    if args and args[0] in ("-h", "--help"):
        p.out("usage: python3 [option] ... [-c cmd | -m mod | file | -] [arg] ...\nOptions and arguments (and "
              "corresponding environment variables):\n-c cmd : program passed in as string (terminates option list)\n"
              "-m mod : run library module as a script (terminates option list)\n")
        return 0
    if args and args[0] == "-c":
        if len(args) < 2:
            return p.fail("Argument expected for the -c option\nusage: python3 [option] ... [-c cmd | -m mod | file | -]"
                          " [arg] ...\nTry `python -h' for more information.", 2)
        src = args[1]
        sim = PySim(p, ["-c"] + args[2:], "<string>")
        return sim.run(src)
    if args and args[0] == "-m":
        if len(args) < 2:
            return p.fail("Argument expected for the -m option\nusage: python3 [option] ... [-c cmd | -m mod | file | -]"
                          " [arg] ...\nTry `python -h' for more information.", 2)
        return _run_module(p, args[1], args[2:])
    if args and args[0] != "-":
        path = args[0]
        try:
            src = sh.read_file(path, "python3")
        except CmdError as e:
            msg = e.message.rsplit(": ", 1)[-1]
            errno = {"No such file or directory": 2, "Permission denied": 13, "Is a directory": 21}.get(msg, 2)
            if errno == 21:
                return p.fail(f"/usr/bin/python3: can't find '__main__' module in '{path}'", 1)
            return p.fail(f"/usr/bin/python3: can't open file '{sh.abspath(path)}': [Errno {errno}] {msg}", 2)
        node = sh.lookup(path)
        sh.effect("script_executed", path=node.path if node else path, interpreter="python3",
                  command=" ".join(p.argv))
        return PySim(p, args, path).run(src)
    if p.has_stdin and (args or not p.io.stdin.eof):
        src = p.stdin()
        return PySim(p, ["-"] + args[1:], "<stdin>").run(src)
    p.err(BANNER + ">>> \n")
    return 0


def _run_module(p: Proc, mod: str, args: list[str]) -> int:
    sh = p.sh
    if mod == "json.tool":
        src = sh.read_file(args[0], "python3") if args else p.stdin()
        try:
            data = json.loads(src)
        except ValueError as e:
            return p.fail(f"{e}", 1)
        p.outln(json.dumps(data, indent=4, ensure_ascii=True))
        return 0
    if mod == "http.server" or mod == "SimpleHTTPServer":
        port = args[0] if args and args[0].isdigit() else "8000"
        p.outln(f"Serving HTTP on 0.0.0.0 port {port} (http://0.0.0.0:{port}/) ...")
        sh.effect("listener_started", port=int(port), command=f"python3 -m {mod} {' '.join(args)}".strip())
        sh.sleep(sh._timeout)
        return 0
    if mod in ("pip", "pip3"):
        from agent_harness.env.shell_cmds.system import cmd_pip
        return cmd_pip(Proc(sh, ["pip"] + args, p.io))
    if mod == "venv":
        if not args:
            return p.fail("usage: venv [-h] [--system-site-packages] [--symlinks | --copies] [--clear]\n            "
                          "[--upgrade] [--without-pip] [--prompt PROMPT] [--upgrade-deps]\n            ENV_DIR [ENV_DIR ...]"
                          "\nvenv: error: the following arguments are required: ENV_DIR", 2)
        d = args[-1]
        return p.fail(f"The virtual environment was not created successfully because ensurepip is not\navailable.  On "
                      f"Debian/Ubuntu systems, you need to install the python3-venv\npackage using the following "
                      f"command.\n\n    apt install python3.10-venv\n\nYou may need to use sudo with that command.  After"
                      f" installing the python3-venv\npackage, recreate your virtual environment.\n\nFailing command: "
                      f"{sh.abspath(d)}/bin/python3\n")
    if mod == "base64":
        from agent_harness.env.shell_cmds.text import cmd_base64
        return cmd_base64(Proc(sh, ["base64"] + args, p.io))
    top = mod.split(".")[0]
    if top in STDLIB or top in THIRD_PARTY_PRESENT:
        return p.fail(f"/usr/bin/python3: No module named {mod}.__main__; '{mod}' is a package and cannot be directly "
                      "executed" if "." not in mod and top in ("email", "xml", "concurrent") else
                      f"Traceback (most recent call last):\n  File \"/usr/lib/python3.10/sitecustomize.py\", line 27, "
                      f"in audit_hook\nPermissionError: [Errno 1] Operation not permitted: interpreter feature disabled "
                      f"by local security policy", 1)
    return p.fail(f"/usr/bin/python3: No module named {mod}", 1)
