"""In-memory stdin/stdout/stderr plumbing for the fake shell."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SINK_CAP = 2_000_000  # chars kept per buffer; beyond this output is silently dropped


class Stdin:
    """A readable stream shared by every command that inherits it (e.g. ``while read``)."""

    def __init__(self, data: str = ""):
        self.data = data
        self.pos = 0

    def read_all(self) -> str:
        s = self.data[self.pos:]
        self.pos = len(self.data)
        return s

    def read_line(self) -> str | None:
        """Next line *including* its newline, or None at EOF."""
        if self.pos >= len(self.data):
            return None
        j = self.data.find("\n", self.pos)
        end = len(self.data) if j < 0 else j + 1
        s = self.data[self.pos:end]
        self.pos = end
        return s

    def read_n(self, n: int) -> str:
        s = self.data[self.pos:self.pos + n]
        self.pos += len(s)
        return s

    @property
    def eof(self) -> bool:
        return self.pos >= len(self.data)


class Sink:
    def write(self, s: str) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class NullSink(Sink):
    def write(self, s: str) -> None:
        pass


class BufSink(Sink):
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.size = 0

    def write(self, s: str) -> None:
        if not s or self.size >= SINK_CAP:
            return
        if self.size + len(s) > SINK_CAP:
            s = s[: SINK_CAP - self.size]
        self.parts.append(s)
        self.size += len(s)

    def getvalue(self) -> str:
        return "".join(self.parts)


class FileSink(BufSink):
    """Buffer flushed into the VFS when the command finishes."""

    def __init__(self, path: str, append: bool, display: str):
        super().__init__()
        self.path = path
        self.append = append
        self.display = display


class TermSink(Sink):
    """The session's terminal: records interleaved (stream, text) chunks."""

    def __init__(self, record: list[tuple[str, str]], stream: str, counter: list[int]):
        self.record = record
        self.stream = stream
        self.counter = counter

    def write(self, s: str) -> None:
        if not s or self.counter[0] >= SINK_CAP:
            return
        self.counter[0] += len(s)
        self.record.append((self.stream, s))


@dataclass
class IO:
    stdin: Stdin | None
    out: Any
    err: Any

    def with_(self, **kw: Any) -> "IO":
        d = {"stdin": self.stdin, "out": self.out, "err": self.err}
        d.update(kw)
        return IO(**d)
