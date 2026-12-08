"""A compact POSIX awk interpreter (``awk``, ``gawk``, ``mawk``).

Supports patterns (BEGIN/END/expr/regex/ranges), fields, NR/NF/FS/OFS/..., arrays,
user functions, control flow, print/printf (with ``>``/``>>`` file and ``|``
command redirection) and the usual string/math builtins. Programs run entirely
inside the fake shell; ``system()`` and pipes go through the fake shell too.
"""
from __future__ import annotations

import math
import re
from typing import Any

from agent_harness.env.shell_cmds import CmdError, Proc, command

MAX_OPS = 2_000_000


class StrNum(str):
    """A string from input that compares numerically if it looks like a number."""


_NUM_RE = re.compile(r"^\s*[-+]?(\d+\.?\d*([eE][-+]?\d+)?|\.\d+([eE][-+]?\d+)?|0[xX][0-9a-fA-F]+)\s*$")


def to_num(v: Any) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"\s*[-+]?(\d+\.?\d*([eE][-+]?\d+)?|\.\d+([eE][-+]?\d+)?)", v or "")
    return float(m.group(0)) if m else 0.0


def fmt_num(f: float, convfmt: str = "%.6g") -> str:
    if f == int(f) and abs(f) < 1e16:
        return str(int(f))
    try:
        return convfmt % f
    except (TypeError, ValueError):
        return str(f)


def to_str(v: Any, convfmt: str = "%.6g") -> str:
    if isinstance(v, float):
        return fmt_num(v, convfmt)
    if isinstance(v, int):
        return str(v)
    return v if v is not None else ""


def to_bool(v: Any) -> bool:
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, StrNum) and _NUM_RE.match(v):
        return to_num(v) != 0
    return v not in ("", None)


class AwkExit(Exception):
    def __init__(self, code: int):
        self.code = code


class AwkNext(Exception):
    pass


class AwkBreak(Exception):
    pass


class AwkContinue(Exception):
    pass


class AwkReturn(Exception):
    def __init__(self, value: Any):
        self.value = value


# --------------------------------------------------------------------------- lexer
KEYWORDS = {"BEGIN", "END", "function", "func", "if", "else", "while", "for", "do", "break", "continue", "next",
            "nextfile", "exit", "return", "delete", "in", "getline", "print", "printf"}
BUILTIN_FUNCS = {"length", "substr", "index", "split", "sub", "gsub", "match", "sprintf", "tolower", "toupper",
                 "int", "sqrt", "exp", "log", "sin", "cos", "atan2", "rand", "srand", "system", "close", "fflush",
                 "gensub", "strftime", "systime", "asort", "asorti"}
OPS = ["+=", "-=", "*=", "/=", "%=", "^=", "**=", "**", "==", "<=", ">=", "!=", "!~", "&&", "||", "++", "--", ">>",
       "{", "}", "(", ")", "[", "]", ";", ",", "+", "-", "*", "/", "%", "^", "!", ">", "<", "|", "?", ":", "~",
       "$", "="]


def lex(src: str) -> list[tuple[str, Any]]:
    toks: list[tuple[str, Any]] = []
    i, n = 0, len(src)

    def regex_ok() -> bool:
        if not toks:
            return True
        t, v = toks[-1]
        if t in ("NUM", "STR", "NAME", "ERE", "BUILTIN_VAR"):
            return False
        if t == "OP" and v in (")", "]", "$", "++", "--"):
            return False
        if t == "KW" and v == "getline":
            return False
        return True

    while i < n:
        c = src[i]
        if c in " \t\r":
            i += 1
            continue
        if c == "\\" and i + 1 < n and src[i + 1] == "\n":
            i += 2
            continue
        if c == "\n":
            toks.append(("NL", "\n"))
            i += 1
            continue
        if c == "#":
            while i < n and src[i] != "\n":
                i += 1
            continue
        if c == '"':
            j = i + 1
            buf = []
            while j < n and src[j] != '"':
                if src[j] == "\\" and j + 1 < n:
                    e = src[j + 1]
                    mp = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "/": "/", "a": "\a", "b": "\b",
                          "f": "\f", "v": "\v"}
                    if e in mp:
                        buf.append(mp[e])
                        j += 2
                        continue
                    m = re.match(r"[0-7]{1,3}", src[j + 1:])
                    if m:
                        buf.append(chr(int(m.group(0), 8)))
                        j += 1 + len(m.group(0))
                        continue
                    buf.append("\\" + e)
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if j >= n:
                raise CmdError("awk: cmd. line:1: unterminated string", 1)
            toks.append(("STR", "".join(buf)))
            i = j + 1
            continue
        if c == "/" and regex_ok():
            j = i + 1
            buf = []
            in_br = False
            while j < n and (src[j] != "/" or in_br):
                if src[j] == "\\" and j + 1 < n:
                    buf.append(src[j:j + 2] if src[j + 1] != "/" else "/")
                    j += 2
                    continue
                if src[j] == "[":
                    in_br = True
                elif src[j] == "]":
                    in_br = False
                if src[j] == "\n":
                    break
                buf.append(src[j])
                j += 1
            if j >= n or src[j] != "/":
                raise CmdError("awk: cmd. line:1: unterminated regexp", 1)
            toks.append(("ERE", "".join(buf)))
            i = j + 1
            continue
        m = re.match(r"(\d+\.?\d*([eE][-+]?\d+)?|\.\d+([eE][-+]?\d+)?|0[xX][0-9a-fA-F]+)", src[i:])
        if m and (c.isdigit() or c == "."):
            txt = m.group(0)
            toks.append(("NUM", float(int(txt, 16)) if txt.lower().startswith("0x") else float(txt)))
            i += len(txt)
            continue
        m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", src[i:])
        if m:
            w = m.group(0)
            i += len(w)
            if w in KEYWORDS:
                toks.append(("KW", "function" if w == "func" else w))
            elif w in BUILTIN_FUNCS:
                toks.append(("FUNC", w))
            elif i < n and src[i] == "(":
                toks.append(("UFUNC", w))
            else:
                toks.append(("NAME", w))
            continue
        op = next((o for o in OPS if src.startswith(o, i)), None)
        if op:
            toks.append(("OP", "^" if op == "**" else ("^=" if op == "**=" else op)))
            i += len(op)
            continue
        raise CmdError(f"awk: cmd. line:1: {src.splitlines()[0] if src else ''}\n"
                       f"awk: cmd. line:1: {' ' * i}^ invalid char '{c}' in expression", 1)
    toks.append(("EOF", None))
    return toks


# --------------------------------------------------------------------------- parser
class AwkParser:
    def __init__(self, src: str):
        self.src = src
        self.toks = lex(src)
        self.pos = 0

    def peek(self, k: int = 0) -> tuple[str, Any]:
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def next(self) -> tuple[str, Any]:
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def at(self, typ: str, val: Any = None) -> bool:
        t = self.peek()
        return t[0] == typ and (val is None or t[1] == val)

    def expect(self, typ: str, val: Any = None) -> tuple[str, Any]:
        if not self.at(typ, val):
            self.error()
        return self.next()

    def error(self) -> None:
        t = self.peek()
        line = self.src.splitlines()[0] if self.src else ""
        tok = "end of file" if t[0] == "EOF" else (t[1] if t[0] != "NL" else "newline")
        raise CmdError(f"awk: cmd. line:1: {line}\nawk: cmd. line:1: {' ' * min(len(line), 20)}^ syntax error", 1)

    def skip_nl(self) -> None:
        while self.at("NL") or self.at("OP", ";"):
            self.next()

    def skip_newlines(self) -> None:
        while self.at("NL"):
            self.next()

    def program(self) -> dict:
        prog = {"begin": [], "end": [], "rules": [], "funcs": {}}
        self.skip_nl()
        while not self.at("EOF"):
            if self.at("KW", "BEGIN"):
                self.next()
                self.skip_newlines()
                prog["begin"].append(self.block())
            elif self.at("KW", "END"):
                self.next()
                self.skip_newlines()
                prog["end"].append(self.block())
            elif self.at("KW", "function"):
                self.next()
                t = self.next()
                name = t[1]
                self.expect("OP", "(")
                params = []
                while not self.at("OP", ")"):
                    params.append(self.expect("NAME")[1])
                    if self.at("OP", ","):
                        self.next()
                        self.skip_newlines()
                self.expect("OP", ")")
                self.skip_newlines()
                prog["funcs"][name] = (params, self.block())
            else:
                pat1 = pat2 = None
                if not self.at("OP", "{"):
                    pat1 = self.expr()
                    if self.at("OP", ","):
                        self.next()
                        self.skip_newlines()
                        pat2 = self.expr()
                body = self.block() if self.at("OP", "{") else None
                prog["rules"].append({"p1": pat1, "p2": pat2, "body": body, "active": False})
            self.skip_nl()
        return prog

    def block(self) -> list:
        self.expect("OP", "{")
        stmts = []
        self.skip_nl()
        while not self.at("OP", "}"):
            if self.at("EOF"):
                self.error()
            stmts.append(self.stmt())
            self.skip_nl()
        self.next()
        return ["block", stmts]

    def simple_end(self) -> None:
        if self.at("OP", ";") or self.at("NL"):
            self.next()
        elif self.at("OP", "}") or self.at("EOF"):
            pass
        else:
            self.error()

    def stmt(self) -> list:
        t = self.peek()
        if t == ("OP", "{"):
            return self.block()
        if t == ("OP", ";"):
            self.next()
            return ["block", []]
        if t[0] == "KW":
            kw = t[1]
            if kw in ("print", "printf"):
                self.next()
                args: list = []
                if self.at("OP", "(") and self._paren_list_ahead():
                    self.next()
                    args = self.expr_list(no_gt=False)
                    self.expect("OP", ")")
                elif not (self.at("OP", ";") or self.at("NL") or self.at("OP", "}") or self.at("OP", ">")
                          or self.at("OP", ">>") or self.at("OP", "|") or self.at("EOF")):
                    args = self.expr_list(no_gt=True)
                redir = None
                if self.at("OP", ">") or self.at("OP", ">>") or self.at("OP", "|"):
                    op = self.next()[1]
                    redir = (op, self.concat(no_gt=True))
                self.simple_end()
                return [kw, args, redir]
            if kw == "if":
                self.next()
                self.expect("OP", "(")
                cond = self.expr()
                self.expect("OP", ")")
                self.skip_newlines()
                then = self.stmt()
                save = self.pos
                self.skip_nl()
                if self.at("KW", "else"):
                    self.next()
                    self.skip_newlines()
                    return ["if", cond, then, self.stmt()]
                self.pos = save
                return ["if", cond, then, None]
            if kw == "while":
                self.next()
                self.expect("OP", "(")
                cond = self.expr()
                self.expect("OP", ")")
                if self.at("OP", ";"):
                    self.next()
                    return ["while", cond, ["block", []]]
                self.skip_newlines()
                return ["while", cond, self.stmt()]
            if kw == "do":
                self.next()
                self.skip_newlines()
                body = self.stmt()
                self.skip_nl()
                self.expect("KW", "while")
                self.expect("OP", "(")
                cond = self.expr()
                self.expect("OP", ")")
                self.simple_end()
                return ["do", body, cond]
            if kw == "for":
                self.next()
                self.expect("OP", "(")
                if self.peek()[0] == "NAME" and self.peek(1) == ("KW", "in"):
                    var = self.next()[1]
                    self.next()
                    arr = self.expect("NAME")[1]
                    self.expect("OP", ")")
                    self.skip_newlines()
                    return ["forin", var, arr, self.stmt()]
                init = None if self.at("OP", ";") else self.expr()
                self.expect("OP", ";")
                self.skip_newlines()
                cond = None if self.at("OP", ";") else self.expr()
                self.expect("OP", ";")
                self.skip_newlines()
                step = None if self.at("OP", ")") else self.expr()
                self.expect("OP", ")")
                if self.at("OP", ";"):
                    self.next()
                    return ["for", init, cond, step, ["block", []]]
                self.skip_newlines()
                return ["for", init, cond, step, self.stmt()]
            if kw in ("next", "nextfile", "break", "continue"):
                self.next()
                self.simple_end()
                return [kw]
            if kw in ("exit", "return"):
                self.next()
                val = None
                if not (self.at("OP", ";") or self.at("NL") or self.at("OP", "}") or self.at("EOF")):
                    val = self.expr()
                self.simple_end()
                return [kw, val]
            if kw == "delete":
                self.next()
                name = self.expect("NAME")[1]
                idx = None
                if self.at("OP", "["):
                    self.next()
                    idx = self.expr_list()
                    self.expect("OP", "]")
                self.simple_end()
                return ["delete", name, idx]
        e = self.expr()
        self.simple_end()
        return ["expr", e]

    def _paren_list_ahead(self) -> bool:
        depth = 0
        k = self.pos
        while k < len(self.toks):
            t = self.toks[k]
            if t == ("OP", "("):
                depth += 1
            elif t == ("OP", ")"):
                depth -= 1
                if depth == 0:
                    nxt = self.toks[k + 1] if k + 1 < len(self.toks) else ("EOF", None)
                    return nxt[0] in ("NL", "EOF") or nxt in (("OP", ";"), ("OP", "}"), ("OP", ">"), ("OP", ">>"),
                                                              ("OP", "|"))
            elif t[0] in ("EOF",):
                return False
            k += 1
        return False

    def expr_list(self, no_gt: bool = False) -> list:
        items = [self.expr(no_gt)]
        while self.at("OP", ","):
            self.next()
            self.skip_newlines()
            items.append(self.expr(no_gt))
        return items

    def expr(self, no_gt: bool = False) -> list:
        return self.ternary(no_gt)

    def ternary(self, no_gt: bool) -> list:
        cond = self.or_(no_gt)
        if self.at("OP", "?"):
            self.next()
            self.skip_newlines()
            a = self.ternary(no_gt)
            self.skip_newlines()
            self.expect("OP", ":")
            self.skip_newlines()
            b = self.ternary(no_gt)
            return ["?", cond, a, b]
        if self.peek()[0] == "OP" and self.peek()[1] in ("=", "+=", "-=", "*=", "/=", "%=", "^=") and \
                cond[0] in ("var", "idx", "field"):
            op = self.next()[1]
            self.skip_newlines()
            rhs = self.ternary(no_gt)
            return ["assign", op, cond, rhs]
        return cond

    def or_(self, no_gt: bool) -> list:
        left = self.and_(no_gt)
        while self.at("OP", "||"):
            self.next()
            self.skip_newlines()
            left = ["||", left, self.and_(no_gt)]
        return left

    def and_(self, no_gt: bool) -> list:
        left = self.in_(no_gt)
        while self.at("OP", "&&"):
            self.next()
            self.skip_newlines()
            left = ["&&", left, self.in_(no_gt)]
        return left

    def in_(self, no_gt: bool) -> list:
        left = self.match(no_gt)
        while self.at("KW", "in"):
            self.next()
            left = ["in", left, self.expect("NAME")[1]]
        return left

    def match(self, no_gt: bool) -> list:
        left = self.compare(no_gt)
        while self.at("OP", "~") or self.at("OP", "!~"):
            op = self.next()[1]
            left = [op, left, self.compare(no_gt)]
        return left

    def compare(self, no_gt: bool) -> list:
        left = self.concat(no_gt)
        t = self.peek()
        if t[0] == "OP" and t[1] in ("<", "<=", "==", "!=", ">=") or (t == ("OP", ">") and not no_gt):
            op = self.next()[1]
            return ["cmp", op, left, self.concat(no_gt)]
        return left

    def _starts_expr(self) -> bool:
        t = self.peek()
        if t[0] in ("NUM", "STR", "ERE", "NAME", "FUNC", "UFUNC"):
            return True
        if t[0] == "OP" and t[1] in ("$", "!", "(", "-", "+", "++", "--"):
            return t[1] not in ("-", "+") or False
        return False

    def concat(self, no_gt: bool) -> list:
        left = self.additive(no_gt)
        while self._starts_expr() and not self.at("KW", "in"):
            left = ["concat", left, self.additive(no_gt)]
        return left

    def additive(self, no_gt: bool) -> list:
        left = self.mult(no_gt)
        while self.at("OP", "+") or self.at("OP", "-"):
            op = self.next()[1]
            left = ["bin", op, left, self.mult(no_gt)]
        return left

    def mult(self, no_gt: bool) -> list:
        left = self.unary(no_gt)
        while self.at("OP", "*") or self.at("OP", "/") or self.at("OP", "%"):
            op = self.next()[1]
            left = ["bin", op, left, self.unary(no_gt)]
        return left

    def unary(self, no_gt: bool) -> list:
        if self.at("OP", "!"):
            self.next()
            return ["not", self.unary(no_gt)]
        if self.at("OP", "-"):
            self.next()
            return ["neg", self.unary(no_gt)]
        if self.at("OP", "+"):
            self.next()
            return ["pos", self.unary(no_gt)]
        return self.power(no_gt)

    def power(self, no_gt: bool) -> list:
        base = self.postfix(no_gt)
        if self.at("OP", "^"):
            self.next()
            return ["bin", "^", base, self.unary(no_gt)]
        return base

    def postfix(self, no_gt: bool) -> list:
        if self.at("OP", "++") or self.at("OP", "--"):
            op = self.next()[1]
            target = self.postfix(no_gt)
            return ["preinc", op, target]
        e = self.primary(no_gt)
        if e[0] in ("var", "idx", "field") and (self.at("OP", "++") or self.at("OP", "--")):
            op = self.next()[1]
            return ["postinc", op, e]
        return e

    def primary(self, no_gt: bool) -> list:
        t = self.next()
        typ, val = t
        if typ == "NUM":
            return ["num", val]
        if typ == "STR":
            return ["str", val]
        if typ == "ERE":
            return ["re", val]
        if typ == "OP" and val == "$":
            if self.at("OP", "++") or self.at("OP", "--"):
                return ["field", self.postfix(no_gt)]
            return ["field", self.primary(no_gt)]
        if typ == "OP" and val == "(":
            e = self.expr()
            if self.at("OP", ","):
                items = [e]
                while self.at("OP", ","):
                    self.next()
                    items.append(self.expr())
                self.expect("OP", ")")
                if self.at("KW", "in"):
                    self.next()
                    return ["in", ["group", items], self.expect("NAME")[1]]
                return ["group", items]
            self.expect("OP", ")")
            return ["paren", e]
        if typ == "FUNC":
            if val == "length" and not self.at("OP", "("):
                return ["call", "length", []]
            self.expect("OP", "(")
            args = [] if self.at("OP", ")") else self.expr_list()
            self.expect("OP", ")")
            return ["call", val, args]
        if typ == "UFUNC":
            self.expect("OP", "(")
            args = [] if self.at("OP", ")") else self.expr_list()
            self.expect("OP", ")")
            return ["ucall", val, args]
        if typ == "NAME":
            if self.at("OP", "["):
                self.next()
                idx = self.expr_list()
                self.expect("OP", "]")
                return ["idx", val, idx]
            return ["var", val]
        if typ == "KW" and val == "getline":
            target = None
            if self.peek()[0] == "NAME":
                target = self.primary(no_gt)
            src = None
            if self.at("OP", "<"):
                self.next()
                src = self.primary(no_gt)
            return ["getline", target, src]
        self.pos -= 1
        self.error()
        return ["num", 0]


# --------------------------------------------------------------------------- interpreter
class Awk:
    def __init__(self, p: Proc, prog: dict, fs: str, assigns: list[tuple[str, str]]):
        self.p = p
        self.prog = prog
        self.vars: dict[str, Any] = {"FS": fs, "OFS": " ", "ORS": "\n", "RS": "\n", "NR": 0.0, "NF": 0.0,
                                     "FNR": 0.0, "SUBSEP": "\x1c", "CONVFMT": "%.6g", "OFMT": "%.6g",
                                     "RSTART": 0.0, "RLENGTH": -1.0, "FILENAME": ""}
        self.arrays: dict[str, dict[str, Any]] = {"ENVIRON": {k: StrNum(v) for k, v in p.sh.environ().items()}}
        self.fields: list[str] = [""]
        self.ops = 0
        self.outputs: dict[str, tuple[str, list[str]]] = {}
        self.locals: list[dict[str, Any]] = []
        self.records: list[str] = []
        self.rec_idx = 0
        self.rand_seed = 0
        for k, v in assigns:
            self.vars[k] = StrNum(_unescape(v))

    # ----------------------------------------------------------- fields
    def set_record(self, rec: str) -> None:
        self.fields = [StrNum(rec)] + [StrNum(f) for f in self.split_fields(rec)]
        self.vars["NF"] = float(len(self.fields) - 1)

    def split_fields(self, rec: str, fs: str | None = None) -> list[str]:
        fs = to_str(self.vars.get("FS", " ")) if fs is None else fs
        if fs == " ":
            return rec.split()
        if fs == "":
            return list(rec)
        if len(fs) == 1 and fs != "\\":
            if fs == "\t" or not fs.isalnum():
                return rec.split(fs) if rec != "" else []
            return rec.split(fs) if rec != "" else []
        try:
            return re.split(_ere(fs), rec) if rec != "" else []
        except re.error:
            return rec.split(fs)

    def get_field(self, i: int) -> str:
        if i < 0:
            raise CmdError(f"awk: cmd. line:1: (FILENAME={self.vars.get('FILENAME') or '-'} FNR="
                           f"{int(self.vars['FNR'])}) fatal: attempt to access field {i}", 2)
        if i < len(self.fields):
            return self.fields[i]
        return StrNum("")

    def set_field(self, i: int, val: Any) -> None:
        s = to_str(val, self.vars["CONVFMT"])
        if i == 0:
            self.set_record(s)
            return
        while len(self.fields) <= i:
            self.fields.append(StrNum(""))
        self.fields[i] = StrNum(s)
        self.vars["NF"] = float(len(self.fields) - 1)
        self.rebuild()

    def rebuild(self) -> None:
        ofs = to_str(self.vars["OFS"])
        self.fields[0] = StrNum(ofs.join(self.fields[1:]))

    # ----------------------------------------------------------- variables
    def getvar(self, name: str) -> Any:
        for frame in reversed(self.locals[-1:]):
            if name in frame:
                return frame[name]
        if name == "NF":
            return float(len(self.fields) - 1)
        return self.vars.get(name, "")

    def setvar(self, name: str, val: Any) -> None:
        if self.locals and name in self.locals[-1]:
            self.locals[-1][name] = val
            return
        if name == "NF":
            n = int(to_num(val))
            self.fields = (self.fields + [StrNum("")] * n)[:n + 1]
            self.rebuild()
        self.vars[name] = val

    def array(self, name: str) -> dict:
        if self.locals and name in self.locals[-1]:
            v = self.locals[-1][name]
            if not isinstance(v, dict):
                v = {}
                self.locals[-1][name] = v
            return v
        return self.arrays.setdefault(name, {})

    def key(self, idx: list) -> str:
        return to_str(self.vars["SUBSEP"]).join(to_str(self.eval(e), self.vars["CONVFMT"]) for e in idx)

    # ----------------------------------------------------------- evaluation
    def tick(self) -> None:
        self.ops += 1
        if self.ops > MAX_OPS:
            self.p.sh.sleep(self.p.sh._timeout)

    def eval(self, e: list) -> Any:
        self.tick()
        k = e[0]
        if k == "num":
            return e[1]
        if k == "str":
            return e[1]
        if k == "re":
            return float(bool(re.search(_ere(e[1]), self.fields[0])))
        if k == "var":
            return self.getvar(e[1])
        if k == "idx":
            arr = self.array(e[1])
            key = self.key(e[2])
            if key not in arr:
                arr[key] = ""
            return arr[key]
        if k == "field":
            return self.get_field(int(to_num(self.eval(e[1]))))
        if k == "paren":
            return self.eval(e[1])
        if k == "group":
            return to_str(self.vars["SUBSEP"]).join(to_str(self.eval(x)) for x in e[1])
        if k == "assign":
            op, target, rhs = e[1], e[2], e[3]
            val = self.eval(rhs)
            if op != "=":
                cur = to_num(self.eval(target))
                val = _arith(op[0], cur, to_num(val))
            elif isinstance(val, StrNum):
                val = StrNum(val)
            self.assign(target, val)
            return val
        if k in ("preinc", "postinc"):
            cur = to_num(self.eval(e[2]))
            new = cur + (1 if e[1] == "++" else -1)
            self.assign(e[2], new)
            return new if k == "preinc" else cur
        if k == "bin":
            return _arith(e[1], to_num(self.eval(e[2])), to_num(self.eval(e[3])))
        if k == "neg":
            return -to_num(self.eval(e[1]))
        if k == "pos":
            return to_num(self.eval(e[1]))
        if k == "not":
            return float(not to_bool(self.eval(e[1])))
        if k == "concat":
            return to_str(self.eval(e[1]), self.vars["CONVFMT"]) + to_str(self.eval(e[2]), self.vars["CONVFMT"])
        if k == "cmp":
            return float(_compare(e[1], self.eval(e[2]), self.eval(e[3])))
        if k in ("~", "!~"):
            s = to_str(self.eval(e[1]))
            pat = e[2][1] if e[2][0] == "re" else to_str(self.eval(e[2]))
            m = re.search(_ere(pat), s) is not None
            return float(m if k == "~" else not m)
        if k == "&&":
            return float(to_bool(self.eval(e[1])) and to_bool(self.eval(e[2])))
        if k == "||":
            return float(to_bool(self.eval(e[1])) or to_bool(self.eval(e[2])))
        if k == "?":
            return self.eval(e[2]) if to_bool(self.eval(e[1])) else self.eval(e[3])
        if k == "in":
            key = to_str(self.vars["SUBSEP"]).join(to_str(self.eval(x)) for x in e[1][1]) if e[1][0] == "group" \
                else to_str(self.eval(e[1]), self.vars["CONVFMT"])
            return float(key in self.array(e[2]))
        if k == "call":
            return self.call_builtin(e[1], e[2])
        if k == "ucall":
            return self.call_user(e[1], e[2])
        if k == "getline":
            return self.getline(e[1], e[2])
        raise CmdError(f"awk: internal error: {k}", 2)

    def assign(self, target: list, val: Any) -> None:
        if target[0] == "var":
            self.setvar(target[1], val)
        elif target[0] == "idx":
            self.array(target[1])[self.key(target[2])] = val
        elif target[0] == "field":
            self.set_field(int(to_num(self.eval(target[1]))), val)

    def getline(self, target: list | None, src: list | None) -> float:
        if src is not None:
            fname = to_str(self.eval(src))
            st = self.outputs.setdefault("<" + fname, ("in", []))
            if not st[1]:
                try:
                    text = self.p.sh.read_file(fname, "awk")
                except CmdError:
                    return -1.0
                st[1].extend(text.split("\n")[:-1] if text.endswith("\n") else text.split("\n"))
                st[1].append("\x00EOF")
            line = st[1].pop(0)
            if line == "\x00EOF":
                st[1].append("\x00EOF")
                return 0.0
            if target is None:
                self.set_record(line)
            else:
                self.assign(target, StrNum(line))
            return 1.0
        if self.rec_idx >= len(self.records):
            return 0.0
        line = self.records[self.rec_idx]
        self.rec_idx += 1
        self.vars["NR"] = to_num(self.vars["NR"]) + 1
        self.vars["FNR"] = to_num(self.vars["FNR"]) + 1
        if target is None:
            self.set_record(line)
        else:
            self.assign(target, StrNum(line))
        return 1.0

    def call_user(self, name: str, args: list) -> Any:
        if name not in self.prog["funcs"]:
            raise CmdError(f"awk: cmd. line:1: fatal: function `{name}' not defined", 2)
        params, body = self.prog["funcs"][name]
        frame: dict[str, Any] = {}
        for i, pname in enumerate(params):
            if i < len(args):
                a = args[i]
                if a[0] == "var" and (a[1] in self.arrays or (self.locals and isinstance(self.locals[-1].get(a[1]),
                                                                                         dict))):
                    frame[pname] = self.array(a[1])
                else:
                    frame[pname] = self.eval(a)
            else:
                frame[pname] = ""
        if len(self.locals) > 200:
            raise CmdError("awk: cmd. line:1: fatal: function call nesting too deep", 2)
        self.locals.append(frame)
        try:
            self.run_stmt(body)
        except AwkReturn as r:
            return r.value if r.value is not None else ""
        finally:
            self.locals.pop()
        return ""

    def call_builtin(self, name: str, args: list) -> Any:
        ev = self.eval
        cf = self.vars["CONVFMT"]
        if name == "length":
            if not args:
                return float(len(self.fields[0]))
            a = args[0]
            if a[0] == "var" and (a[1] in self.arrays or (self.locals and isinstance(self.locals[-1].get(a[1]),
                                                                                     dict))):
                return float(len(self.array(a[1])))
            return float(len(to_str(ev(a), cf)))
        if name == "substr":
            s = to_str(ev(args[0]), cf)
            start = to_num(ev(args[1]))
            start_r = int(math.floor(start + 0.5)) if start == start else 1
            if len(args) > 2:
                ln = to_num(ev(args[2]))
                end = start_r + int(math.floor(ln + 0.5))
            else:
                end = len(s) + 1
            start_r = max(start_r, 1)
            return s[start_r - 1:max(end - 1, start_r - 1)]
        if name == "index":
            return float(to_str(ev(args[0]), cf).find(to_str(ev(args[1]), cf)) + 1)
        if name == "split":
            s = to_str(ev(args[0]), cf)
            arr_name = args[1][1]
            sep = None
            if len(args) > 2:
                sep = args[2][1] if args[2][0] == "re" else to_str(ev(args[2]))
            parts = self.split_fields(s, sep) if sep != " " or sep is None else s.split()
            arr = self.array(arr_name)
            arr.clear()
            for i, part in enumerate(parts, 1):
                arr[str(i)] = StrNum(part)
            return float(len(parts))
        if name in ("sub", "gsub"):
            pat = args[0][1] if args[0][0] == "re" else to_str(ev(args[0]))
            rep = to_str(ev(args[1]), cf)
            target = args[2] if len(args) > 2 else ["field", ["num", 0.0]]
            s = to_str(ev(target), cf)
            rx = re.compile(_ere(pat))

            def r(m: re.Match) -> str:
                out = []
                i = 0
                while i < len(rep):
                    c = rep[i]
                    if c == "\\" and i + 1 < len(rep) and rep[i + 1] in "&\\":
                        out.append(rep[i + 1])
                        i += 2
                        continue
                    out.append(m.group(0) if c == "&" else c)
                    i += 1
                return "".join(out)
            new, n = rx.subn(r, s, count=0 if name == "gsub" else 1)
            if n:
                self.assign(target, new)
            return float(n)
        if name == "gensub":
            pat = args[0][1] if args[0][0] == "re" else to_str(ev(args[0]))
            rep = to_str(ev(args[1]), cf).replace("&", r"\g<0>")
            rep = re.sub(r"\\(\d)", r"\\g<\1>", rep)
            how = to_str(ev(args[2])) if len(args) > 2 else "g"
            s = to_str(ev(args[3]), cf) if len(args) > 3 else self.fields[0]
            return re.sub(_ere(pat), rep, s, count=0 if how.lower().startswith("g") else 1)
        if name == "match":
            s = to_str(ev(args[0]), cf)
            pat = args[1][1] if args[1][0] == "re" else to_str(ev(args[1]))
            m = re.search(_ere(pat), s)
            if m:
                self.vars["RSTART"], self.vars["RLENGTH"] = float(m.start() + 1), float(m.end() - m.start())
                if len(args) > 2:
                    arr = self.array(args[2][1])
                    arr.clear()
                    arr["0"] = m.group(0)
                    for i, g in enumerate(m.groups(), 1):
                        arr[str(i)] = g or ""
                return float(m.start() + 1)
            self.vars["RSTART"], self.vars["RLENGTH"] = 0.0, -1.0
            return 0.0
        if name == "sprintf":
            if not args:
                return ""
            return awk_sprintf(to_str(ev(args[0]), cf), [ev(a) for a in args[1:]], cf)
        if name == "tolower":
            return to_str(ev(args[0]), cf).lower()
        if name == "toupper":
            return to_str(ev(args[0]), cf).upper()
        if name == "int":
            return float(math.trunc(to_num(ev(args[0]))))
        if name in ("sqrt", "exp", "log", "sin", "cos"):
            x = to_num(ev(args[0]))
            try:
                return float(getattr(math, name)(x))
            except (ValueError, OverflowError):
                return float("nan")
        if name == "atan2":
            return math.atan2(to_num(ev(args[0])), to_num(ev(args[1])))
        if name == "rand":
            return self.p.sh.world.rng.random()
        if name == "srand":
            old = self.rand_seed
            self.rand_seed = int(to_num(ev(args[0]))) if args else 0
            return float(old)
        if name == "system":
            cmd = to_str(ev(args[0]), cf)
            self.flush()
            return float(self.p.sh.run_source(cmd, self.p.io.with_(stdin=None), subshell=True))
        if name == "close":
            key = to_str(ev(args[0]), cf)
            self.close(key)
            return 0.0
        if name == "fflush":
            return 0.0
        if name == "systime":
            from agent_harness.env.shell_cmds import strftime
            return float(strftime(self.p.sh.world.clock.now(), "%s"))
        if name == "strftime":
            from agent_harness.env.shell_cmds import strftime
            fmt = to_str(ev(args[0])) if args else "%a %b %e %H:%M:%S %Z %Y"
            return strftime(self.p.sh.world.clock.now(), fmt)
        if name in ("asort", "asorti"):
            arr = self.array(args[0][1])
            vals = sorted(arr.values(), key=lambda v: (to_num(v), to_str(v))) if name == "asort" else sorted(arr)
            dest = self.array(args[1][1]) if len(args) > 1 else arr
            dest.clear()
            for i, v in enumerate(vals, 1):
                dest[str(i)] = v
            return float(len(vals))
        raise CmdError(f"awk: function `{name}' not defined", 2)

    # ----------------------------------------------------------- output
    def emit(self, text: str, redir: Any) -> None:
        if redir is None:
            self.p.out(text)
            return
        op, target = redir
        dest = to_str(self.eval(target))
        if op == "|":
            st = self.outputs.setdefault("|" + dest, ("pipe", []))
            st[1].append(text)
            return
        if dest in ("/dev/stdout", "-"):
            self.p.out(text)
            return
        if dest == "/dev/stderr":
            self.p.err(text)
            return
        key = ">" + dest
        first = key not in self.outputs
        self.outputs.setdefault(key, ("file", []))
        try:
            self.p.sh.write_file(dest, text, "awk", append=(op == ">>" or not first))
        except CmdError as e:
            raise CmdError(f"awk: cmd. line:1: fatal: can't redirect to `{dest}' ({e.message.rsplit(': ', 1)[-1]})", 2)

    def close(self, key: str) -> None:
        if "|" + key in self.outputs:
            _, buf = self.outputs.pop("|" + key)
            from agent_harness.env.shell_cmds.streams import Stdin
            self.p.sh.run_source(key, self.p.io.with_(stdin=Stdin("".join(buf))), subshell=True)
        self.outputs.pop(">" + key, None)
        self.outputs.pop("<" + key, None)

    def flush(self) -> None:
        for key in [k[1:] for k in list(self.outputs) if k.startswith("|")]:
            self.close(key)

    # ----------------------------------------------------------- statements
    def run_stmt(self, s: list) -> None:
        self.tick()
        k = s[0]
        if k == "block":
            for x in s[1]:
                self.run_stmt(x)
        elif k == "expr":
            self.eval(s[1])
        elif k == "print":
            args, redir = s[1], s[2]
            if not args:
                text = self.fields[0]
            else:
                ofmt = self.vars["OFMT"]
                text = to_str(self.vars["OFS"]).join(
                    fmt_num(v, ofmt) if isinstance(v, float) else to_str(v) for v in (self.eval(a) for a in args))
            self.emit(text + to_str(self.vars["ORS"]), redir)
        elif k == "printf":
            args, redir = s[1], s[2]
            if not args:
                raise CmdError("awk: cmd. line:1: fatal: printf: no format", 2)
            vals = [self.eval(a) for a in args]
            self.emit(awk_sprintf(to_str(vals[0]), vals[1:], self.vars["CONVFMT"]), redir)
        elif k == "if":
            if to_bool(self.eval(s[1])):
                self.run_stmt(s[2])
            elif s[3] is not None:
                self.run_stmt(s[3])
        elif k == "while":
            while to_bool(self.eval(s[1])):
                try:
                    self.run_stmt(s[2])
                except AwkBreak:
                    break
                except AwkContinue:
                    continue
        elif k == "do":
            while True:
                try:
                    self.run_stmt(s[1])
                except AwkBreak:
                    break
                except AwkContinue:
                    pass
                if not to_bool(self.eval(s[2])):
                    break
        elif k == "for":
            if s[1] is not None:
                self.eval(s[1])
            while s[2] is None or to_bool(self.eval(s[2])):
                try:
                    self.run_stmt(s[4])
                except AwkBreak:
                    break
                except AwkContinue:
                    pass
                if s[3] is not None:
                    self.eval(s[3])
        elif k == "forin":
            arr = self.array(s[2])
            for key in list(arr.keys()):
                self.setvar(s[1], StrNum(key))
                try:
                    self.run_stmt(s[3])
                except AwkBreak:
                    break
                except AwkContinue:
                    continue
        elif k == "next":
            raise AwkNext()
        elif k == "nextfile":
            raise AwkNext()
        elif k == "break":
            raise AwkBreak()
        elif k == "continue":
            raise AwkContinue()
        elif k == "exit":
            raise AwkExit(int(to_num(self.eval(s[1]))) if s[1] is not None else 0)
        elif k == "return":
            raise AwkReturn(self.eval(s[1]) if s[1] is not None else None)
        elif k == "delete":
            arr = self.array(s[1])
            if s[2] is None:
                arr.clear()
            else:
                arr.pop(self.key(s[2]), None)

    # ----------------------------------------------------------- main loop
    def run(self, inputs: list[tuple[str, str]]) -> int:
        code = 0
        try:
            for b in self.prog["begin"]:
                self.run_stmt(b)
            if self.prog["rules"] or self.prog["end"]:
                for fname, text in inputs:
                    self.vars["FILENAME"] = "" if fname == "-" else fname
                    self.vars["FNR"] = 0.0
                    rs = to_str(self.vars["RS"])
                    if rs == "\n":
                        recs = text.split("\n")
                        if recs and recs[-1] == "":
                            recs.pop()
                    elif rs == "":
                        recs = [r for r in re.split(r"\n\n+", text.strip("\n")) if r]
                    else:
                        recs = text.split(rs[0])
                        if recs and recs[-1] in ("", "\n"):
                            recs.pop()
                    self.records, self.rec_idx = recs, 0
                    while self.rec_idx < len(self.records):
                        rec = self.records[self.rec_idx]
                        self.rec_idx += 1
                        self.vars["NR"] = to_num(self.vars["NR"]) + 1
                        self.vars["FNR"] = to_num(self.vars["FNR"]) + 1
                        self.set_record(rec)
                        try:
                            for rule in self.prog["rules"]:
                                if self.rule_matches(rule):
                                    if rule["body"] is None:
                                        self.p.out(self.fields[0] + to_str(self.vars["ORS"]))
                                    else:
                                        self.run_stmt(rule["body"])
                        except AwkNext:
                            continue
            for b in self.prog["end"]:
                self.run_stmt(b)
        except AwkExit as e:
            code = e.code
            try:
                if not getattr(self, "_in_end", False):
                    self._in_end = True
                    for b in self.prog["end"]:
                        self.run_stmt(b)
            except AwkExit as e2:
                code = e2.code
        self.flush()
        return code

    def rule_matches(self, rule: dict) -> bool:
        if rule["p1"] is None:
            return True
        if rule["p2"] is None:
            return to_bool(self.eval(rule["p1"]))
        if rule["active"]:
            if to_bool(self.eval(rule["p2"])):
                rule["active"] = False
            return True
        if to_bool(self.eval(rule["p1"])):
            rule["active"] = not to_bool(self.eval(rule["p2"]))
            return True
        return False


def _ere(pat: str) -> str:
    from agent_harness.env.shell_cmds.text import posix_to_py
    return posix_to_py(pat, True)


def _unescape(s: str) -> str:
    return s.replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\")


def _arith(op: str, a: float, b: float) -> float:
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if b == 0:
            raise CmdError("awk: cmd. line:1: fatal: division by zero attempted", 2)
        return a / b
    if op == "%":
        if b == 0:
            raise CmdError("awk: cmd. line:1: fatal: division by zero attempted in `%'", 2)
        return math.fmod(a, b)
    if op == "^":
        try:
            return float(a ** b)
        except (OverflowError, ZeroDivisionError):
            return float("inf")
    raise CmdError(f"awk: bad operator {op}", 2)


def _looks_num(v: Any) -> bool:
    return isinstance(v, (int, float)) or (isinstance(v, StrNum) and bool(_NUM_RE.match(v)))


def _compare(op: str, a: Any, b: Any) -> bool:
    if _looks_num(a) and _looks_num(b):
        x, y = to_num(a), to_num(b)
    else:
        x, y = to_str(a), to_str(b)
    return {"<": x < y, "<=": x <= y, "==": x == y, "!=": x != y, ">": x > y, ">=": x >= y}[op]


_AFMT = re.compile(r"%([-+ #0]*)(\*|\d+)?(?:\.(\*|\d+))?([cdiouxXeEfFgGs%])")


def awk_sprintf(fmt: str, vals: list[Any], convfmt: str = "%.6g") -> str:
    out = []
    pos = 0
    vals = list(vals)
    for m in _AFMT.finditer(fmt):
        out.append(fmt[pos:m.start()])
        pos = m.end()
        flags, width, prec, conv = m.groups()
        if conv == "%":
            out.append("%")
            continue
        if width == "*":
            width = str(int(to_num(vals.pop(0)))) if vals else "0"
        if prec == "*":
            prec = str(int(to_num(vals.pop(0)))) if vals else "0"
        v = vals.pop(0) if vals else ""
        spec = "%" + flags + (width or "") + ("." + prec if prec is not None else "")
        if conv in "diouxX":
            c = "d" if conv in "iu" else conv
            out.append((spec + c) % int(to_num(v)))
        elif conv in "eEfFgG":
            out.append((spec + conv) % to_num(v))
        elif conv == "c":
            ch = chr(int(to_num(v))) if isinstance(v, float) else to_str(v)[:1]
            out.append((spec + "s") % ch)
        else:
            out.append((spec + "s") % to_str(v, convfmt))
    out.append(fmt[pos:])
    return "".join(out)


AWK_USAGE = """Usage: awk [POSIX or GNU style options] -f progfile [--] file ...
Usage: awk [POSIX or GNU style options] [--] 'program' file ...
POSIX options:		GNU long options: (standard)
	-f progfile		--file=progfile
	-F fs			--field-separator=fs
	-v var=val		--assign=var=val
"""


@command("awk", "gawk", "mawk", "nawk", raw_help=True)
def cmd_awk(p: Proc) -> int:
    args = list(p.args)
    fs = " "
    assigns: list[tuple[str, str]] = []
    progfiles: list[str] = []
    src = None
    while args:
        a = args[0]
        if a == "--":
            args.pop(0)
            break
        if a in ("--version", "-V"):
            p.outln("GNU Awk 5.1.0, API: 3.0 (GNU MPFR 4.1.0, GNU MP 6.2.1)\nCopyright (C) 1989, 1991-2020 Free "
                    "Software Foundation.")
            return 0
        if a in ("--help", "-h"):
            p.out(AWK_USAGE)
            return 0
        if a.startswith("-F") or a.startswith("--field-separator"):
            args.pop(0)
            if a in ("-F", "--field-separator"):
                if not args:
                    return p.fail("awk: option requires an argument -- F\n" + AWK_USAGE, 2)
                fs = args.pop(0)
            else:
                fs = a[2:] if a.startswith("-F") else a.split("=", 1)[1]
            fs = "\t" if fs == "t" else _unescape(fs)
            continue
        if a.startswith("-v") or a.startswith("--assign"):
            args.pop(0)
            val = a[2:] if a.startswith("-v") and len(a) > 2 else (a.split("=", 1)[1] if a.startswith("--assign=")
                                                                    else (args.pop(0) if args else ""))
            k, _, v = val.partition("=")
            assigns.append((k, v))
            continue
        if a.startswith("-f"):
            args.pop(0)
            progfiles.append(a[2:] if len(a) > 2 else (args.pop(0) if args else ""))
            continue
        if a.startswith("-") and len(a) > 1 and a not in ("-",):
            args.pop(0)
            continue
        break
    if progfiles:
        try:
            src = "\n".join(p.sh.read_file(f, "awk", fmt="{cmd}: fatal: can't open source file `{path}' for "
                                                         "reading: {err}") for f in progfiles)
        except CmdError as e:
            return p.fail(e.message, 2)
    else:
        if not args:
            return p.fail(AWK_USAGE.rstrip("\n"), 2)
        src = args.pop(0)
    try:
        prog = AwkParser(src).program()
    except CmdError as e:
        return p.fail(e.message, e.code)
    except RecursionError:
        return p.fail("awk: cmd. line:1: fatal: expression nesting too deep", 2)
    interp = Awk(p, prog, fs, assigns)
    inputs: list[tuple[str, str]] = []
    status = 0
    files = []
    for a in args:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", a):
            files.append(("assign", a))
        else:
            files.append(("file", a))
    if not any(k == "file" for k, _ in files):
        for k, a in files:
            name, _, v = a.partition("=")
            interp.vars[name] = StrNum(_unescape(v))
        if prog["rules"] or prog["end"]:
            inputs.append(("-", p.stdin()))
    else:
        for k, a in files:
            if k == "assign":
                name, _, v = a.partition("=")
                interp.vars[name] = StrNum(_unescape(v))
                continue
            try:
                inputs.append((a, p.read_input(a, "awk")))
            except CmdError as e:
                msg = e.message.rsplit(": ", 1)[-1]
                p.errln(f"awk: cmd. line:1: warning: command line argument `{a}' is a directory: skipped"
                        if "directory" in msg else f"awk: fatal: cannot open file `{a}' for reading: {msg}")
                status = 2
                if "directory" not in msg:
                    return 2
    try:
        code = interp.run(inputs)
    except CmdError as e:
        interp.flush()
        return p.fail(e.message, e.code)
    except RecursionError:
        return p.fail("awk: cmd. line:1: fatal: function call nesting too deep", 2)
    return code or status
