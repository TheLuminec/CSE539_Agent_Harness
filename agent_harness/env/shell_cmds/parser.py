"""Tokenizer and recursive-descent parser for the fake bash shell.

The parser turns a command line into a small AST. Words are kept *raw* (with
their quotes) so that the executor can perform bash's expansions in the right
order (brace, tilde, parameter, command substitution, arithmetic, field
splitting, globbing, quote removal).

Supported grammar (a practical subset of bash):

* simple commands with ``VAR=value`` prefixes and redirections
  (``> >> < 2> 2>&1 &> &>> >&2 <<EOF <<-EOF <<<``)
* pipelines (``|``, ``|&``, leading ``!``), ``&&``, ``||``, ``;``, ``&``, newlines
* ``( ... )`` subshells and ``{ ...; }`` groups
* ``if/elif/else/fi``, ``for x in ...; do ...; done``, ``while``/``until``,
  ``case ... esac``, function definitions, ``(( arithmetic ))`` and ``[[ ... ]]``
* ``#`` comments, line continuations, heredocs

Anything else produces a :class:`ShellSyntaxError` whose message mirrors bash.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


class ShellSyntaxError(Exception):
    """A bash-style syntax error. ``str(exc)`` is the text after ``bash: ``."""


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------
OPERATORS = ["&>>", "<<<", "<<-", ";;&", "&&", "||", ";;", "&>", ">>", "<<", "<&", ">&", ">|", "<>", "|&",
             "((", ";", "&", "|", "(", ")", "<", ">"]
REDIR_OPS = {">", ">>", "<", "&>", "&>>", "<&", ">&", ">|", "<>", "<<", "<<-", "<<<"}
RESERVED = {"if", "then", "elif", "else", "fi", "for", "in", "do", "done", "while", "until", "case", "esac",
            "{", "}", "!", "function", "select", "[["}
ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_META = set(" \t\n;&|()<>")


@dataclass
class Heredoc:
    delim: str
    quoted: bool
    strip_tabs: bool
    body: str = ""
    eof_warning: bool = False
    line: int = 1


@dataclass
class Token:
    kind: str  # WORD | OP | NL | EOF
    value: str
    fd: int | None = None
    heredoc: Heredoc | None = None
    line: int = 1

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{self.kind} {self.value!r}{'' if self.fd is None else ' fd=' + str(self.fd)}>"


def _skip_dquote(src: str, i: int) -> int:
    """``src[i]`` is just after an opening ``"``. Return index after the closing quote."""
    n = len(src)
    while i < n:
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i + 1
        if c == "$" and i + 1 < n and src[i + 1] in "({":
            i = _skip_dollar(src, i)
            continue
        if c == "`":
            i = _skip_backtick(src, i + 1)
            continue
        i += 1
    raise ShellSyntaxError("unexpected EOF while looking for matching `\"'")


def _skip_squote(src: str, i: int) -> int:
    j = src.find("'", i)
    if j < 0:
        raise ShellSyntaxError("unexpected EOF while looking for matching `''")
    return j + 1


def _skip_backtick(src: str, i: int) -> int:
    n = len(src)
    while i < n:
        if src[i] == "\\":
            i += 2
            continue
        if src[i] == "`":
            return i + 1
        i += 1
    raise ShellSyntaxError("unexpected EOF while looking for matching ``'")


def _skip_balanced(src: str, i: int, open_c: str, close_c: str, depth: int = 1) -> int:
    """Skip to just after the bracket closing a construct opened before ``i``."""
    n = len(src)
    while i < n:
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            i = _skip_squote(src, i + 1)
            continue
        if c == '"':
            i = _skip_dquote(src, i + 1)
            continue
        if c == "`":
            i = _skip_backtick(src, i + 1)
            continue
        if c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ShellSyntaxError(f"unexpected EOF while looking for matching `{close_c}'")


def _skip_dollar(src: str, i: int) -> int:
    """``src[i] == '$'`` followed by ``(`` or ``{``. Return index after the construct."""
    if src.startswith("$((", i):
        return _skip_balanced(src, i + 3, "(", ")", depth=2)
    if src.startswith("$(", i):
        return _skip_balanced(src, i + 2, "(", ")")
    return _skip_balanced(src, i + 2, "{", "}")


def find_closing(src: str, i: int, kind: str) -> int:
    """Public helper used by the expander: index *after* the end of a construct."""
    if kind == '"':
        return _skip_dquote(src, i)
    if kind == "'":
        return _skip_squote(src, i)
    if kind == "`":
        return _skip_backtick(src, i)
    return _skip_dollar(src, i)


def tokenize(src: str) -> list[Token]:
    toks: list[Token] = []
    pending: list[Heredoc] = []
    i, n, line = 0, len(src), 1

    def read_heredocs(pos: int) -> int:
        for hd in pending:
            body_lines = []
            while True:
                if pos >= n:
                    hd.eof_warning = True
                    break
                j = src.find("\n", pos)
                if j < 0:
                    j = n
                ln = src[pos:j]
                pos = j + 1
                check = ln.lstrip("\t") if hd.strip_tabs else ln
                if check == hd.delim:
                    break
                body_lines.append(check)
            hd.body = "".join(x + "\n" for x in body_lines)
        pending.clear()
        return pos

    while i < n:
        c = src[i]
        if c in " \t\r":
            i += 1
            continue
        if c == "\\" and i + 1 < n and src[i + 1] == "\n":
            i += 2
            continue
        if c == "\n":
            toks.append(Token("NL", "\n", line=line))
            line += 1
            i += 1
            if pending:
                i = read_heredocs(i)
            continue
        if c == "#":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        op = next((o for o in OPERATORS if src.startswith(o, i)), None)
        if op is not None:
            i += len(op)
            tok = Token("OP", op, line=line)
            if op in ("<<", "<<-"):
                while i < n and src[i] in " \t":
                    i += 1
                raw, i = _read_word(src, i)
                if not raw:
                    nxt = "newline" if i >= n or src[i] == "\n" else src[i]
                    raise ShellSyntaxError(f"syntax error near unexpected token `{nxt}'")
                quoted = any(q in raw for q in "'\"\\")
                delim = re.sub(r"\\(.)", r"\1", raw).replace("'", "").replace('"', "")
                hd = Heredoc(delim, quoted, op == "<<-", line=line)
                tok.heredoc = hd
                pending.append(hd)
            toks.append(tok)
            continue
        raw, j = _read_word(src, i)
        # "2>" style fd prefix
        if raw.isdigit() and j < n and src[j] in "<>":
            op = next((o for o in OPERATORS if src.startswith(o, j)), None)
            if op in REDIR_OPS:
                tok = Token("OP", op, fd=int(raw), line=line)
                i = j + len(op)
                if op in ("<<", "<<-"):
                    while i < n and src[i] in " \t":
                        i += 1
                    raw2, i = _read_word(src, i)
                    quoted = any(q in raw2 for q in "'\"\\")
                    delim = re.sub(r"\\(.)", r"\1", raw2).replace("'", "").replace('"', "")
                    hd = Heredoc(delim, quoted, op == "<<-", line=line)
                    tok.heredoc = hd
                    pending.append(hd)
                toks.append(tok)
                continue
        line += raw.count("\n")
        toks.append(Token("WORD", raw, line=line))
        i = j
    if pending:
        read_heredocs(n)
    toks.append(Token("EOF", "", line=line))
    return toks


def _read_word(src: str, i: int) -> tuple[str, int]:
    start, n = i, len(src)
    while i < n:
        c = src[i]
        if c in _META:
            # array assignment: name=( ... )
            if c == "(" and i > start and src[i - 1] == "=" and ASSIGN_RE.match(src[start:i]):
                i = _skip_balanced(src, i + 1, "(", ")")
                continue
            break
        if c == "\\":
            i += 2
            continue
        if c == "'":
            i = _skip_squote(src, i + 1)
            continue
        if c == '"':
            i = _skip_dquote(src, i + 1)
            continue
        if c == "`":
            i = _skip_backtick(src, i + 1)
            continue
        if c == "$" and i + 1 < n and src[i + 1] in "({":
            i = _skip_dollar(src, i)
            continue
        i += 1
    return src[start:min(i, n)], min(i, n)


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------
@dataclass
class Redir:
    op: str
    fd: int | None
    target: str | None = None
    heredoc: Heredoc | None = None


@dataclass
class Simple:
    assigns: list[str] = field(default_factory=list)
    words: list[str] = field(default_factory=list)
    redirs: list[Redir] = field(default_factory=list)
    raw_mode: bool = False  # [[ ... ]]: no field splitting / globbing
    line: int = 1


@dataclass
class Pipeline:
    cmds: list[Any]
    negate: bool = False
    pipe_err: list[bool] = field(default_factory=list)


@dataclass
class AndOr:
    first: Pipeline
    rest: list[tuple[str, Pipeline]] = field(default_factory=list)


@dataclass
class ListNode:
    items: list[tuple[AndOr, str]] = field(default_factory=list)


@dataclass
class Subshell:
    body: ListNode
    redirs: list[Redir] = field(default_factory=list)


@dataclass
class Group:
    body: ListNode
    redirs: list[Redir] = field(default_factory=list)


@dataclass
class If:
    clauses: list[tuple[ListNode, ListNode]]
    else_body: ListNode | None = None
    redirs: list[Redir] = field(default_factory=list)


@dataclass
class For:
    var: str
    words: list[str] | None
    body: ListNode
    redirs: list[Redir] = field(default_factory=list)


@dataclass
class ArithFor:
    init: str
    cond: str
    step: str
    body: ListNode
    redirs: list[Redir] = field(default_factory=list)


@dataclass
class While:
    cond: ListNode
    body: ListNode
    until: bool = False
    redirs: list[Redir] = field(default_factory=list)


@dataclass
class Case:
    word: str
    items: list[tuple[list[str], ListNode]]
    redirs: list[Redir] = field(default_factory=list)


@dataclass
class FuncDef:
    name: str
    body: Any


@dataclass
class Arith:
    expr: str
    redirs: list[Redir] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
class Parser:
    def __init__(self, src: str):
        self.src = src
        self.toks = tokenize(src)
        self.pos = 0

    # -------------------------------------------------------------- helpers
    @property
    def cur(self) -> Token:
        return self.toks[self.pos]

    def peek(self, k: int = 1) -> Token:
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def advance(self) -> Token:
        t = self.toks[self.pos]
        if self.pos < len(self.toks) - 1:
            self.pos += 1
        return t

    def is_word(self, value: str | None = None) -> bool:
        t = self.cur
        return t.kind == "WORD" and (value is None or t.value == value)

    def is_op(self, *values: str) -> bool:
        return self.cur.kind == "OP" and (not values or self.cur.value in values)

    def skip_nl(self) -> None:
        while self.cur.kind == "NL":
            self.advance()

    def error(self, tok: Token | None = None) -> ShellSyntaxError:
        tok = tok or self.cur
        if tok.kind == "EOF":
            return ShellSyntaxError("syntax error: unexpected end of file")
        val = "newline" if tok.kind == "NL" else tok.value
        return ShellSyntaxError(f"syntax error near unexpected token `{val}'")

    def expect_word(self, value: str) -> None:
        if not self.is_word(value):
            raise self.error()
        self.advance()

    # ---------------------------------------------------------------- rules
    def parse(self) -> ListNode:
        node = self.parse_list(set(), set())
        if self.cur.kind != "EOF":
            raise self.error()
        return node

    def parse_list(self, stop_words: set[str], stop_ops: set[str]) -> ListNode:
        items: list[tuple[AndOr, str]] = []
        self.skip_nl()
        while True:
            t = self.cur
            if t.kind == "EOF":
                break
            if t.kind == "WORD" and t.value in stop_words:
                break
            if t.kind == "OP" and t.value in stop_ops:
                break
            ao = self.parse_and_or()
            sep = ";"
            if self.is_op(";", "&"):
                sep = self.advance().value
            elif self.cur.kind == "NL":
                self.advance()
            elif self.cur.kind == "EOF":
                pass
            elif self.cur.kind == "WORD" and self.cur.value in stop_words:
                pass
            elif self.cur.kind == "OP" and self.cur.value in stop_ops:
                pass
            else:
                raise self.error()
            items.append((ao, sep))
            self.skip_nl()
        return ListNode(items)

    def parse_and_or(self) -> AndOr:
        node = AndOr(self.parse_pipeline())
        while self.is_op("&&", "||"):
            op = self.advance().value
            self.skip_nl()
            node.rest.append((op, self.parse_pipeline()))
        return node

    def parse_pipeline(self) -> Pipeline:
        negate = False
        while self.is_word("!"):
            self.advance()
            negate = not negate
        cmds = [self.parse_command()]
        pipe_err: list[bool] = []
        while self.is_op("|", "|&"):
            pipe_err.append(self.advance().value == "|&")
            self.skip_nl()
            cmds.append(self.parse_command())
        pipe_err.append(False)
        return Pipeline(cmds, negate, pipe_err)

    def parse_redirs(self) -> list[Redir]:
        out = []
        while self.cur.kind == "OP" and self.cur.value in REDIR_OPS:
            out.append(self.parse_redir())
        return out

    def parse_redir(self) -> Redir:
        t = self.advance()
        if t.heredoc is not None:
            return Redir(t.value, t.fd, None, t.heredoc)
        if self.cur.kind != "WORD":
            raise self.error()
        return Redir(t.value, t.fd, self.advance().value)

    def parse_command(self) -> Any:
        t = self.cur
        if t.kind == "OP":
            if t.value == "(":
                self.advance()
                body = self.parse_list(set(), {")"})
                if not self.is_op(")"):
                    raise self.error()
                self.advance()
                return Subshell(body, self.parse_redirs())
            if t.value == "((":
                self.advance()
                expr = self._collect_until_op("))")
                return Arith(expr, self.parse_redirs())
            if t.value not in REDIR_OPS:
                raise self.error()
        if t.kind == "WORD":
            v = t.value
            if v == "{":
                self.advance()
                body = self.parse_list({"}"}, set())
                self.expect_word("}")
                return Group(body, self.parse_redirs())
            if v == "if":
                return self.parse_if()
            if v in ("while", "until"):
                self.advance()
                cond = self.parse_list({"do"}, set())
                self.expect_word("do")
                body = self.parse_list({"done"}, set())
                self.expect_word("done")
                return While(cond, body, v == "until", self.parse_redirs())
            if v in ("for", "select"):
                return self.parse_for()
            if v == "case":
                return self.parse_case()
            if v == "function":
                self.advance()
                if self.cur.kind != "WORD":
                    raise self.error()
                name = self.advance().value
                if self.is_op("(") and self.peek().kind == "OP" and self.peek().value == ")":
                    self.advance()
                    self.advance()
                self.skip_nl()
                return FuncDef(name, self.parse_command())
            if v in ("then", "elif", "else", "fi", "do", "done", "esac", "}", "in"):
                raise self.error()
            if NAME_RE.match(v) and self.peek().kind == "OP" and self.peek().value == "(" \
                    and self.peek(2).kind == "OP" and self.peek(2).value == ")":
                self.advance()
                self.advance()
                self.advance()
                self.skip_nl()
                return FuncDef(v, self.parse_command())
        if t.kind in ("NL", "EOF"):
            raise self.error()
        return self.parse_simple()

    def _collect_until_op(self, closing: str = "))") -> str:
        """Collect raw token text up to the ``))`` closing an arithmetic construct."""
        parts: list[str] = []
        depth = 0
        while True:
            t = self.cur
            if t.kind == "EOF":
                raise self.error()
            if t.kind == "OP" and t.value == "(":
                depth += 1
            elif t.kind == "OP" and t.value == "((":
                depth += 2
            elif t.kind == "OP" and t.value == ")":
                if depth == 0 and self.peek().kind == "OP" and self.peek().value == ")":
                    self.advance()
                    self.advance()
                    return " ".join(parts)
                depth -= 1
            parts.append(t.value if t.fd is None else f"{t.fd}{t.value}")
            self.advance()

    def parse_simple(self) -> Simple:
        node = Simple(line=self.cur.line)
        while True:
            t = self.cur
            if t.kind == "WORD":
                if not node.words and ASSIGN_RE.match(t.value):
                    node.assigns.append(self.advance().value)
                    continue
                node.words.append(self.advance().value)
                if node.words == ["[["]:
                    node.raw_mode = True
                    self._collect_dbracket(node)
                    break
                continue
            if t.kind == "OP" and t.value in REDIR_OPS:
                node.redirs.append(self.parse_redir())
                continue
            break
        if not (node.assigns or node.words or node.redirs):
            raise self.error()
        return node

    def _collect_dbracket(self, node: Simple) -> None:
        while True:
            t = self.cur
            if t.kind in ("EOF", "NL"):
                raise self.error()
            if t.kind == "WORD" and t.value == "]]":
                node.words.append(self.advance().value)
                break
            if t.kind == "OP" and t.value in (";", "&", "|"):
                raise self.error()
            node.words.append(("\\" + t.value) if t.kind == "OP" and t.value in ("<", ">") else t.value)
            self.advance()
        node.redirs.extend(self.parse_redirs())

    def parse_if(self) -> If:
        self.expect_word("if")
        clauses = []
        cond = self.parse_list({"then"}, set())
        self.expect_word("then")
        body = self.parse_list({"elif", "else", "fi"}, set())
        clauses.append((cond, body))
        else_body = None
        while True:
            if self.is_word("elif"):
                self.advance()
                cond = self.parse_list({"then"}, set())
                self.expect_word("then")
                body = self.parse_list({"elif", "else", "fi"}, set())
                clauses.append((cond, body))
                continue
            if self.is_word("else"):
                self.advance()
                else_body = self.parse_list({"fi"}, set())
            self.expect_word("fi")
            break
        return If(clauses, else_body, self.parse_redirs())

    def parse_for(self) -> Any:
        self.advance()
        if self.is_op("(("):
            self.advance()
            expr = self._collect_until_op("))")
            parts = (expr.split(";") + ["", "", ""])[:3]
            if self.is_op(";"):
                self.advance()
            self.skip_nl()
            self.expect_word("do")
            body = self.parse_list({"done"}, set())
            self.expect_word("done")
            return ArithFor(parts[0].strip(), parts[1].strip(), parts[2].strip(), body, self.parse_redirs())
        if self.cur.kind != "WORD" or not NAME_RE.match(self.cur.value):
            raise self.error()
        var = self.advance().value
        self.skip_nl()
        words: list[str] | None = None
        if self.is_word("in"):
            self.advance()
            words = []
            while self.cur.kind == "WORD":
                words.append(self.advance().value)
        if self.is_op(";"):
            self.advance()
        self.skip_nl()
        self.expect_word("do")
        body = self.parse_list({"done"}, set())
        self.expect_word("done")
        return For(var, words, body, self.parse_redirs())

    def parse_case(self) -> Case:
        self.expect_word("case")
        if self.cur.kind != "WORD":
            raise self.error()
        word = self.advance().value
        self.skip_nl()
        self.expect_word("in")
        self.skip_nl()
        items = []
        while not self.is_word("esac"):
            if self.cur.kind == "EOF":
                raise self.error()
            if self.is_op("("):
                self.advance()
            pats = []
            while True:
                if self.cur.kind != "WORD":
                    raise self.error()
                pats.append(self.advance().value)
                if self.is_op("|"):
                    self.advance()
                    continue
                break
            if not self.is_op(")"):
                raise self.error()
            self.advance()
            body = self.parse_list({"esac"}, {";;", ";;&"})
            if self.is_op(";;", ";;&"):
                self.advance()
            self.skip_nl()
            items.append((pats, body))
        self.advance()
        return Case(word, items, self.parse_redirs())


def parse(src: str) -> ListNode:
    return Parser(src).parse()


def shquote(s: str) -> str:
    """Quote a string for re-parsing (like shlex.quote)."""
    if s and re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", s):
        return s
    return "'" + s.replace("'", "'\"'\"'") + "'"
