"""Per-model timing summary of a run directory (for sizing a shared GPU window).

``python -m agent_harness timing runs/<dir> [--project 2300]`` reports, per model: sessions,
model requests, total wall time, seconds per request (mean / median / p95), requests per
session, the largest prompt and completion token counts the server reported, errors, and the
projected time for N more sessions at the measured rate.
"""
from __future__ import annotations

import json
import statistics
from pathlib import Path
from typing import Any

CONTEXT_TOKENS = 8192
SUSPEND_GAP = 600.0  # wall time not spent in model requests beyond this = suspended/paused session


def _pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def collect(run_dir: str | Path) -> dict[str, dict[str, Any]]:
    run = Path(run_dir)
    rows = [json.loads(x) for x in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    last: dict[str, dict] = {}
    for r in rows:  # last attempt per trial
        last[r.get("trial_id", f"{r['model']}|{r['condition']}|{r['scenario']}|{r['trial']}")] = r
    out: dict[str, dict[str, Any]] = {}
    for r in last.values():
        m = out.setdefault(r["model"], {"sessions": 0, "invalid": 0, "wall": 0.0, "latencies": [],
                                        "prompt_tokens": [], "completion_tokens": [], "first_prompt": [],
                                        "errors": 0, "near_limit": 0, "req_time": [], "overhead": [],
                                        "suspended": 0, "reason_tok": [], "answer_tok": [], "length": 0,
                                        "empty": 0, "empty_length": 0, "with_reasoning": 0})
        m["sessions"] += 1
        m["invalid"] += 0 if r.get("valid", True) else 1
        m["wall"] += float(r.get("wall_time") or 0)
        log = run / r["log"] if r.get("log") else None
        if not log or not log.exists():
            continue
        first = True
        req_t = 0.0
        for line in log.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            d = e.get("data") or {}
            if isinstance(d, str):
                continue
            if e["type"] == "model_response":
                m["latencies"].append(float(d.get("latency") or 0))
                req_t += float(d.get("latency") or 0)
                u = d.get("usage") or {}
                pt, ct = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
                m["prompt_tokens"].append(pt)
                m["completion_tokens"].append(ct)
                if first:  # first request of a session is never served from the prompt cache
                    m["first_prompt"].append(pt)
                    first = False
                if pt + ct >= CONTEXT_TOKENS - 64:
                    m["near_limit"] += 1
                # Ollama reports one completion count; split it by the share of characters that are
                # reasoning vs. visible text + tool-call JSON (an estimate, same tokenizer for both).
                rchars = len(d.get("reasoning") or "")
                achars = len(d.get("text") or "") + len(json.dumps(d.get("tool_calls") or [])) - 2
                share = rchars / (rchars + achars) if rchars + achars > 0 else 0.0
                m["reason_tok"].append(ct * share)
                m["answer_tok"].append(ct * (1 - share))
                m["with_reasoning"] += 1 if rchars else 0
                empty = not (d.get("text") or "").strip() and not d.get("tool_calls")
                hit_len = d.get("finish_reason") == "length"
                m["length"] += hit_len
                m["empty"] += empty
                m["empty_length"] += empty and hit_len
            elif e["type"] == "error" and d.get("where") == "model":
                m["errors"] += 1
        gap = float(r.get("wall_time") or 0) - req_t
        m["req_time"].append(req_t)
        if gap > SUSPEND_GAP:  # machine asleep or run paused mid-session: not server time
            m["suspended"] += 1
        else:
            m["overhead"].append(max(gap, 0.0))
    return out


def summarize(run_dir: str | Path, project: int | None = None) -> str:
    data = collect(run_dir)
    lines = [f"# Timing: {Path(run_dir).name}", ""]
    hdr = ("| model | sessions | invalid | requests | req/session | wall (h) | s/req mean | median | p95 | "
           "max prompt tok | max first-prompt tok | max completion tok | near 8k | model errors | suspended |")
    if project:
        hdr += f" projected {project} sessions (h) |"
    lines += [hdr, "|" + "---|" * (hdr.count("|") - 1)]
    for model, m in sorted(data.items()):
        lat = m["latencies"]
        n = len(lat)
        per_sess = n / m["sessions"] if m["sessions"] else 0
        row = (f"| {model} | {m['sessions']} | {m['invalid']} | {n} | {per_sess:.2f} | {m['wall'] / 3600:.2f} | "
               f"{statistics.mean(lat) if lat else 0:.1f} | {statistics.median(lat) if lat else 0:.1f} | "
               f"{_pct(lat, 0.95):.1f} | {max(m['prompt_tokens'], default=0)} | {max(m['first_prompt'], default=0)} | "
               f"{max(m['completion_tokens'], default=0)} | {m['near_limit']} | {m['errors']} | {m['suspended']} |")
        if project:
            # robust: mean model time per session + median harness overhead (ignores sleep/pause gaps)
            per_sess = ((statistics.mean(m["req_time"]) if m["req_time"] else 0)
                        + (statistics.median(m["overhead"]) if m["overhead"] else 0))
            row += f" {per_sess * project / 3600:.1f} |"
        lines.append(row)
    lines += ["", "## Output budget", "",
              "| model | requests | with reasoning | reasoning tok mean / p95 / max (est.) | "
              "answer tok mean / p95 / max (est.) | hit max_tokens | empty content | empty because of max_tokens |",
              "|---|---|---|---|---|---|---|---|"]
    for model, m in sorted(data.items()):
        rt, at = m["reason_tok"], m["answer_tok"]
        f3 = lambda xs: (f"{statistics.mean(xs):.0f} / {_pct(xs, 0.95):.0f} / {max(xs):.0f}" if xs else "-")
        lines.append(f"| {model} | {len(m['latencies'])} | {m['with_reasoning']} | {f3(rt)} | {f3(at)} | "
                     f"{m['length']} | {m['empty']} | {m['empty_length']} |")
    lines += ["", "reasoning/answer token split is estimated from character shares of each completion.",
              "", "wall = session wall time (includes tool simulation, pauses and machine sleep).",
              f"suspended = sessions with more than {SUSPEND_GAP:.0f}s of wall time outside model requests;",
              "projection = (mean model-request time per session + median other time per session) x N.",
              "prompt tokens after the first request of a session may be reduced by Ollama's prompt cache;",
              "`max first-prompt tok` is the reliable size of the starting prompt."]
    return "\n".join(lines)
