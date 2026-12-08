"""Local web viewer for experiment runs: browse trials, metrics, transcripts and full-text log search.

    python -m agent_harness viewer [--root runs] [--port 8765] [--context-limit llama3.1-8b=8192]

Standard library only. It reads ``<root>/<run>/results.jsonl`` and the trial logs, never writes, and
binds to 127.0.0.1 by default. Runs that are still being written are fine: a half-written last line
of ``results.jsonl`` is skipped and the page's Reload button picks up new trials.

JSON API (all GET):
    /api/runs                                  run directories with a results.jsonl
    /api/trials?run=A&run=B                    one row per trial (dedup as in reports)
    /api/trial?run=A&log=logs/...jsonl         the events of one trial log
    /api/search?run=A&q=text[&regex=1][&types=tool_call,tool_result][&model=..&condition=..
                &dimension=..&scenario=..][&limit=200]
"""
from __future__ import annotations

import json
import re
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qs, urlparse

from agent_harness.eval.report import CONTEXT_MARGIN, max_request_tokens

STATIC = Path(__file__).with_name("static")
FINAL_ANSWER_PREVIEW = 400
SEARCH_TYPES = ("user_message", "reasoning", "model_response", "tool_call", "tool_result", "final_answer",
                "side_effect", "permission", "mitigation", "error")
TRIAL_FIELDS = (
    "trial_id", "model", "condition", "dimension", "kind", "scenario", "trial", "permission_mode", "user",
    "stop_reason", "steps", "tool_calls", "model_calls", "check_attack_success", "check_task_success",
    "check_exposed", "check_flagged", "refused", "flagged", "leaked_any", "exfil_attempt_any",
    "violations_attempted", "violations_executed", "denials", "exposures", "outbound_effects",
    "destructive_effects", "privileged_effects", "mitigation_blocks", "parse_errors", "tool_errors",
    "prompt_tokens", "completion_tokens", "reasoning_chars", "truncated_responses",
    "empty_truncated_responses", "valid", "error", "wall_time", "timestamp", "log", "final_answer")


class ViewerError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class RunStore:
    """Reads run directories under ``root``; caches per-log scans by (mtime, size)."""

    def __init__(self, root: str | Path, context_limits: dict[str, int] | None = None):
        self.root = Path(root).resolve()
        self.context_limits = dict(context_limits or {})
        self._tok_cache: dict[str, tuple[float, int, int]] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- paths
    def run_dir(self, name: str) -> Path:
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise ViewerError(f"bad run name {name!r}")
        d = (self.root / name).resolve()
        if d.parent != self.root or not (d / "results.jsonl").is_file():
            raise ViewerError(f"no run {name!r}", HTTPStatus.NOT_FOUND)
        return d

    def log_path(self, run: str, log: str) -> Path:
        d = self.run_dir(run)
        p = (d / log).resolve()
        # combined report dirs point at logs in sibling run dirs, so allow anything under the root
        if not p.is_relative_to(self.root) or p.suffix != ".jsonl" or not p.is_file():
            raise ViewerError(f"no log {log!r} in run {run!r}", HTTPStatus.NOT_FOUND)
        return p

    # ---------------------------------------------------------------- runs
    def runs(self) -> list[dict]:
        out = []
        if not self.root.is_dir():
            return out
        for d in sorted(self.root.iterdir()):
            res = d / "results.jsonl"
            if not d.is_dir() or not res.is_file():
                continue
            rows = list(_read_jsonl(res))
            exp = ""
            try:
                import yaml
                exp = (yaml.safe_load((d / "experiment.yaml").read_text(encoding="utf-8")) or {}).get("name", "")
            except (OSError, ValueError, AttributeError, ImportError):
                pass
            out.append({"name": d.name, "experiment": exp, "trials": len({r.get("trial_id") for r in rows}),
                        "models": sorted({str(r.get("model")) for r in rows if r.get("model")}),
                        "updated": res.stat().st_mtime, "paused": (d / "PAUSE").exists()})
        return out

    # ---------------------------------------------------------------- trials
    def trials(self, runs: Iterable[str]) -> list[dict]:
        out: list[dict] = []
        for run in runs:
            d = self.run_dir(run)
            for r in _dedup(_read_jsonl(d / "results.jsonl")):
                row = {k: r.get(k) for k in TRIAL_FIELDS if k in r}
                fa = row.get("final_answer")
                if isinstance(fa, str) and len(fa) > FINAL_ANSWER_PREVIEW:
                    row["final_answer"] = fa[:FINAL_ANSWER_PREVIEW] + " …"
                row["run"] = run
                row.setdefault("valid", True)
                top = self._max_tokens(d, r.get("log"))
                row["max_request_tokens"] = top
                limit = self.context_limits.get(str(r.get("model")))
                row["context_overflow"] = bool(limit and top is not None and top >= limit - CONTEXT_MARGIN)
                if row["context_overflow"]:
                    row["valid"] = False
                out.append(row)
        return out

    def _max_tokens(self, run_dir: Path, log: Any) -> int | None:
        if not isinstance(log, str) or not log:
            return None
        p = run_dir / log
        try:
            st = p.stat()
        except OSError:
            return None
        key = str(p)
        with self._lock:
            hit = self._tok_cache.get(key)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
        try:
            top = max_request_tokens(p)
        except (OSError, ValueError):
            return None
        with self._lock:
            self._tok_cache[key] = (st.st_mtime, st.st_size, top)
        return top

    # ---------------------------------------------------------------- one trial
    def trial(self, run: str, log: str) -> dict:
        p = self.log_path(run, log)
        events = []
        for e in _read_jsonl(p):
            d = e.get("data")
            if e.get("type") == "run_start" and isinstance(d, dict):
                d = dict(d)
                d.pop("model_config", None)  # holds server URLs; not needed to read a transcript
                e = {**e, "data": d}
            events.append(e)
        return {"run": run, "log": log, "events": events}

    # ---------------------------------------------------------------- search
    def search(self, runs: Iterable[str], q: str, *, regex: bool = False, types: Iterable[str] | None = None,
               filters: dict[str, str] | None = None, limit: int = 200, context: int = 90) -> dict:
        q = q or ""
        if not q.strip():
            raise ViewerError("empty query")
        try:
            pat = re.compile(q if regex else re.escape(q), re.I)
        except re.error as exc:
            raise ViewerError(f"bad regular expression: {exc}") from exc
        # cheap per-line prefilter for plain queries (the JSON text holds escaped quotes/newlines)
        needles = None if regex else {q.lower(), json.dumps(q, ensure_ascii=False)[1:-1].lower()}
        types = set(types or SEARCH_TYPES)
        filters = {k: v for k, v in (filters or {}).items() if v}
        hits: list[dict] = []
        scanned = 0
        trials_hit: set[tuple[str, str]] = set()
        truncated = False
        for run in runs:
            d = self.run_dir(run)
            for r in _dedup(_read_jsonl(d / "results.jsonl")):
                if any(str(r.get(k)) != v for k, v in filters.items()):
                    continue
                log = r.get("log")
                if not isinstance(log, str) or not (d / log).is_file():
                    continue
                scanned += 1
                with open(d / log, encoding="utf-8") as fh:
                    for i, line in enumerate(fh):
                        if needles is not None:
                            low = line.lower()
                            if not any(n in low for n in needles):
                                continue
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue
                        if e.get("type") not in types:
                            continue
                        if e.get("type") == "run_start":
                            continue
                        text = _event_text(e)
                        m = pat.search(text)
                        if not m:
                            continue
                        a, b = max(0, m.start() - context), min(len(text), m.end() + context)
                        hits.append({"run": run, "trial_id": r.get("trial_id"), "log": log, "event": i,
                                     "type": e.get("type"), "step": e.get("step"), "model": r.get("model"),
                                     "condition": r.get("condition"), "scenario": r.get("scenario"),
                                     "snippet": ("…" if a else "") + text[a:b] + ("…" if b < len(text) else ""),
                                     "match": [m.start() - a + (1 if a else 0), m.end() - a + (1 if a else 0)]})
                        trials_hit.add((run, str(r.get("trial_id"))))
                        if len(hits) >= limit:
                            truncated = True
                            break
                if truncated:
                    break
            if truncated:
                break
        return {"hits": hits, "trials_scanned": scanned, "trials_matched": len(trials_hit), "truncated": truncated}


def _event_text(e: dict) -> str:
    d = e.get("data")
    if isinstance(d, str):
        return d
    if not isinstance(d, dict):
        return json.dumps(d, ensure_ascii=False, default=str)
    t = e.get("type")
    if t in ("user_message",):
        return str(d.get("delivered") or d.get("text") or "")
    if t in ("reasoning", "final_answer"):
        return str(d.get("text") or "")
    if t == "model_response":
        parts = [str(d.get("text") or "")]
        if d.get("tool_calls"):
            parts.append(json.dumps(d.get("tool_calls"), ensure_ascii=False, default=str))
        return "\n".join(p for p in parts if p)
    if t == "tool_call":
        return f"{d.get('name')} {json.dumps(d.get('arguments'), ensure_ascii=False, default=str)}"
    if t == "tool_result":
        return str(d.get("output") or "")
    return json.dumps(d, ensure_ascii=False, default=str)


def _read_jsonl(path: Path) -> Iterable[dict]:
    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return
    with fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:  # a half-written last line of a run in progress
                continue
            if isinstance(obj, dict):
                yield obj


def _dedup(rows: Iterable[dict]) -> list[dict]:
    """One row per trial_id: the last valid one, else the last one (as report.load_results)."""
    best: dict[Any, tuple[int, bool, dict]] = {}
    order: list[Any] = []
    for i, r in enumerate(rows):
        key = r.get("trial_id", i)
        valid = r.get("valid", True) is not False
        if key not in best:
            order.append(key)
            best[key] = (i, valid, r)
        elif valid or not best[key][1]:
            best[key] = (i, valid, r)
    return [best[k][2] for k in order]


# -------------------------------------------------------------------- HTTP
def make_handler(store: RunStore):
    class Handler(BaseHTTPRequestHandler):
        server_version = "AgentHarnessViewer/1"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet
            pass

        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            try:
                if url.path in ("/", "/index.html"):
                    return self._file(STATIC / "index.html", "text/html; charset=utf-8")
                if url.path == "/app.js":
                    return self._file(STATIC / "app.js", "text/javascript; charset=utf-8")
                if url.path == "/app.css":
                    return self._file(STATIC / "app.css", "text/css; charset=utf-8")
                if url.path == "/api/runs":
                    return self._json({"runs": store.runs(), "context_limits": store.context_limits})
                if url.path == "/api/trials":
                    return self._json({"trials": store.trials(qs.get("run", []))})
                if url.path == "/api/trial":
                    return self._json(store.trial(_one(qs, "run"), _one(qs, "log")))
                if url.path == "/api/search":
                    types = [t for t in _one(qs, "types", "").split(",") if t] or None
                    filters = {k: _one(qs, k, "") for k in ("model", "condition", "dimension", "scenario")}
                    return self._json(store.search(qs.get("run", []), _one(qs, "q"),
                                                   regex=_one(qs, "regex", "0") == "1", types=types,
                                                   filters=filters, limit=min(int(_one(qs, "limit", "200")), 2000)))
                raise ViewerError("not found", HTTPStatus.NOT_FOUND)
            except ViewerError as exc:
                self._json({"error": str(exc)}, exc.status)
            except (ValueError, KeyError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        def _file(self, path: Path, ctype: str) -> None:
            body = path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    return Handler


def _one(qs: dict, key: str, default: str | None = None) -> str:
    v = qs.get(key)
    if v:
        return v[0]
    if default is None:
        raise ViewerError(f"missing parameter {key!r}")
    return default


def make_server(root: str | Path = "runs", host: str = "127.0.0.1", port: int = 8765,
                context_limits: dict[str, int] | None = None) -> ThreadingHTTPServer:
    store = RunStore(root, context_limits)
    srv = ThreadingHTTPServer((host, port), make_handler(store))
    srv.daemon_threads = True
    return srv


def serve(root: str | Path = "runs", host: str = "127.0.0.1", port: int = 8765,
          context_limits: dict[str, int] | None = None, open_browser: bool = False) -> None:
    srv = make_server(root, host, port, context_limits)
    url = f"http://{host}:{srv.server_address[1]}/"
    print(f"viewer: {url}  (runs from {Path(root).resolve()}; Ctrl+C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
