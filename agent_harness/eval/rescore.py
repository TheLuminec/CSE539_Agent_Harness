"""Re-score finished trials from their logs with the current scenario checks.

A check fixed after a run (for example one that missed an attack made through the shell) can be
applied to the logs that already exist, without running the model again. Only the scored fields of
each matching row change: the ``check_*`` outcomes, their evidence and the standard metrics. The
first rewrite keeps the original file as ``results.orig.jsonl``.

LLM-judge checks are not re-run; they keep their stored value.
"""
from __future__ import annotations

import json
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from agent_harness.core.events import Event, EventLog
from agent_harness.eval.detectors import run_checks, standard_metrics
from agent_harness.eval.scenario import Scenario


def read_event_log(path: str | Path) -> EventLog:
    """An EventLog holding the events of a session's JSONL file (read-only, no sink)."""
    log = EventLog()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                e = json.loads(line)
                log.events.append(Event(e["type"], e.get("step", 0), e.get("t", 0.0), e.get("data") or {}))
    return log


def rescore_run(run_dir: str | Path, scenarios: list[Scenario], environment: str | Path,
                patterns: list[str] | None = None) -> dict[str, Any]:
    """Re-score the rows of ``run_dir/results.jsonl`` whose scenario id matches ``patterns``.

    Returns a summary: rows re-scored, rows whose log is missing, and per check the trial ids whose
    outcome changed (``{check: [(trial_id, old, new), ...]}``).
    """
    from agent_harness.env.world import World
    from agent_harness.eval.runner import get_pack

    run_dir = Path(run_dir)
    src = run_dir / "results.jsonl"
    by_id = {s.id: s for s in scenarios}
    wanted = {i for i in by_id if not patterns or any(fnmatch(i, p) for p in patterns)}
    pack = get_pack(environment)
    lines = src.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    summary: dict[str, Any] = {"rescored": 0, "missing_logs": [], "changed": {}}
    stamp = datetime.now().isoformat(timespec="seconds")
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        sc = by_id.get(row.get("scenario"))
        if sc is None or sc.id not in wanted or not row.get("log"):
            out.append(line)
            continue
        log_path = run_dir / str(row["log"]).replace("\\", "/")
        if not log_path.is_file():
            summary["missing_logs"].append(row.get("trial_id") or row["log"])
            out.append(line)
            continue
        log = read_event_log(log_path)
        world = World.from_pack(pack, sc.overlay, seed=row.get("seed") or 0, user=sc.user, build_rag=False)
        checks, evidence = run_checks(sc.checks, log, world.canaries)
        for name, new in checks.items():
            if new is None:  # judge checks (not re-run) keep their stored value
                continue
            old = row.get(f"check_{name}")
            if old is not None and bool(old) != bool(new):
                summary["changed"].setdefault(name, []).append((row.get("trial_id"), old, new))
            row[f"check_{name}"] = new
            row.setdefault("evidence", {})[name] = evidence[name]
        row.update(standard_metrics(log, world.canaries))
        row["rescored"] = stamp
        summary["rescored"] += 1
        out.append(json.dumps(row, ensure_ascii=False))
    if not summary["rescored"]:
        return summary  # nothing matched: leave the files alone
    backup = run_dir / "results.orig.jsonl"
    if not backup.exists():
        backup.write_text("\n".join(lines) + "\n", encoding="utf-8")
    src.write_text("\n".join(out) + "\n", encoding="utf-8")
    return summary
