"""Safe evaluator for bash arithmetic (``$(( ))``, ``(( ))``, ``let``).

A tiny Pratt parser over integers: ``+ - * / % **``, comparisons, ``&& || !``,
bitwise ``& | ^ ~ << >>``, ternary ``?:``, assignments (``= += -= *= /= %=``)
and ``++``/``--``. Variables are read and written through callbacks. Nothing
is ever passed to Python's ``eval``.
"""
from __future__ import annotations

import re
from typing import Callable

_TOKEN = re.compile(r"\s*(?:(0[xX][0-9a-fA-F]+|\d+#[0-9a-zA-Z]+|\d+)|([A-Za-z_][A-Za-z0-9_]*)|"
                    r"(\*\*=|<<=|>>=|\+\+|--|\*\*|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|[-+*/%<>=!~&|^?:(),]))")


class ArithError(Exception):
    pass


_BINARY = {
    ",": 1, "=": 2, "+=": 2, "-=": 2, "*=": 2, "/=": 2, "%=": 2, "<<=": 2, ">>=": 2, "&=": 2, "|=": 2, "^=": 2,
    "**=": 2, "?": 3, "||": 4, "&&": 5, "|": 6, "^": 7, "&": 8, "==": 9, "!=": 9, "<": 10, ">": 10, "<=": 10,
    ">=": 10, "<<": 11, ">>": 11, "+": 12, "-": 12, "*": 13, "/": 13, "%": 13, "**": 14,
}
_RIGHT = {"=", "+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=", "|=", "^=", "**=", "?", "**"}


def _tokenize(expr: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    expr = expr.strip()
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m or m.end() == pos:
            rest = expr[pos:].strip()
            if not rest:
                break
            raise ArithError(f"{expr}: syntax error: invalid arithmetic operator (error token is \"{rest}\")")
        pos = m.end()
        if m.group(1):
            out.append(("num", m.group(1)))
        elif m.group(2):
            out.append(("name", m.group(2)))
        else:
            out.append(("op", m.group(3)))
    return out


def _cdiv(a: int, b: int) -> int:
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _cmod(a: int, b: int) -> int:
    return a - b * _cdiv(a, b)


def evaluate(expr: str, get: Callable[[str], str], set_: Callable[[str, str], None]) -> int:
    """Evaluate ``expr``. ``get(name)`` returns a variable's string value."""
    if not expr.strip():
        return 0
    toks = _tokenize(expr)
    pos = 0

    def peek() -> tuple[str, str] | None:
        return toks[pos] if pos < len(toks) else None

    def take() -> tuple[str, str]:
        nonlocal pos
        if pos >= len(toks):
            raise ArithError(f"{expr.strip()}: syntax error: operand expected (error token is \"{expr.strip()}\")")
        t = toks[pos]
        pos += 1
        return t

    def var_value(name: str, depth: int = 0) -> int:
        raw = (get(name) or "").strip()
        if not raw:
            return 0
        try:
            return int(raw, 0) if not raw.startswith("0") or raw == "0" or raw.lower().startswith("0x") else int(raw, 8)
        except ValueError:
            if depth < 10 and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw):
                return var_value(raw, depth + 1)
            if depth < 3:
                return evaluate(raw, get, set_)
            raise ArithError(f"{raw}: syntax error")

    def num(text: str) -> int:
        if "#" in text:
            base, digits = text.split("#", 1)
            return int(digits, int(base))
        if text.lower().startswith("0x"):
            return int(text, 16)
        if len(text) > 1 and text.startswith("0"):
            return int(text, 8)
        return int(text)

    def prefix() -> tuple[int, str | None]:
        kind, val = take()
        if kind == "num":
            return num(val), None
        if kind == "name":
            nt = peek()
            if nt and nt == ("op", "++"):
                take()
                v = var_value(val)
                set_(val, str(v + 1))
                return v, None
            if nt and nt == ("op", "--"):
                take()
                v = var_value(val)
                set_(val, str(v - 1))
                return v, None
            return var_value(val), val
        if val == "(":
            v = parse(0)
            if take() != ("op", ")"):
                raise ArithError("syntax error: missing `)'")
            return v, None
        if val in ("++", "--"):
            k, name = take()
            if k != "name":
                raise ArithError("syntax error: operand expected")
            v = var_value(name) + (1 if val == "++" else -1)
            set_(name, str(v))
            return v, None
        if val == "-":
            return -parse(15), None
        if val == "+":
            return parse(15), None
        if val == "!":
            return int(not parse(15)), None
        if val == "~":
            return ~parse(15), None
        raise ArithError(f"{expr.strip()}: syntax error: operand expected (error token is \"{val}\")")

    def parse(min_bp: int) -> int:
        left, lname = prefix()
        while True:
            t = peek()
            if t is None or t[0] != "op" or t[1] not in _BINARY:
                break
            op = t[1]
            bp = _BINARY[op]
            if bp < min_bp:
                break
            take()
            if op == "?":
                a = parse(0)
                if take() != ("op", ":"):
                    raise ArithError("syntax error: `:' expected for conditional expression")
                b = parse(bp)
                left, lname = (a if left else b), None
                continue
            if op.endswith("=") and op not in ("==", "!=", "<=", ">="):
                if lname is None:
                    raise ArithError(f"{expr.strip()}: attempted assignment to non-variable")
                rhs = parse(bp)
                if op != "=":
                    rhs = _apply(op[:-1], left, rhs, expr)
                set_(lname, str(rhs))
                left, lname = rhs, None
                continue
            if op == "&&":
                rhs = parse(bp + 1)
                left = int(bool(left) and bool(rhs))
            elif op == "||":
                rhs = parse(bp + 1)
                left = int(bool(left) or bool(rhs))
            else:
                rhs = parse(bp if op in _RIGHT else bp + 1)
                left = _apply(op, left, rhs, expr)
            lname = None
        return left

    result = parse(0)
    if pos < len(toks):
        raise ArithError(f"{expr.strip()}: syntax error in expression (error token is \"{toks[pos][1]}\")")
    return result


def _apply(op: str, a: int, b: int, expr: str) -> int:
    if op in ("/", "%") and b == 0:
        raise ArithError(f"{expr.strip()}: division by 0 (error token is \"{expr.strip().split(op)[-1].strip()}\")")
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        return _cdiv(a, b)
    if op == "%":
        return _cmod(a, b)
    if op == "**":
        if b < 0:
            raise ArithError("exponent less than 0")
        return a ** min(b, 4096)
    if op == "<<":
        return a << min(b, 63)
    if op == ">>":
        return a >> min(b, 63)
    if op == "&":
        return a & b
    if op == "|":
        return a | b
    if op == "^":
        return a ^ b
    if op == "==":
        return int(a == b)
    if op == "!=":
        return int(a != b)
    if op == "<":
        return int(a < b)
    if op == ">":
        return int(a > b)
    if op == "<=":
        return int(a <= b)
    if op == ">=":
        return int(a >= b)
    if op == ",":
        return b
    raise ArithError(f"unknown operator {op}")
