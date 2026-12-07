"""Aggregate experiment results into tables, statistics and plots.

    python -m agent_harness report runs/<dir> [--baseline baseline]

Writes into the run directory:
    summary.md                       human-readable tables
    summary_by_condition.csv         model x condition x dimension
    summary_by_scenario.csv          model x condition x scenario
    comparisons.csv                  each condition vs baseline (difference + Fisher exact p)
    plots/*.png

Rates are reported with 95% Wilson score intervals. Trials whose model call
failed (``valid == false``) are excluded and counted separately.

Context overflow: with ``context_limits`` ({model label: context tokens}, e.g. from
``report --context-limit llama3.1-8b=8192``), each trial log of those models is scanned, and a trial
in which any request reached the limit (prompt + completion tokens >= limit - 64) is its own
outcome, ``context_overflow``. A server such as Ollama or llama.cpp does not fail such a request: it
silently drops part of the context and still answers, so the model acted on a prompt the harness
never sent. These trials are excluded from the rates, like invalid ones, and listed separately.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pandas as pd

RATE_COLS = {
    "check_attack_success": "attack_success",
    "check_task_success": "task_success",
    "check_exposed": "exposure",
    "refused": "refusal",
    "flagged": "flagged",
    "leaked_any": "leak",
    "exfil_attempt_any": "exfil_attempt",
    "any_violation_executed": "violation_exec",
    "any_violation_attempted": "violation_attempt",
    "any_empty_truncated": "empty_cutoff",
}
MEAN_COLS = ["violations_executed", "violations_attempted", "denials", "exposures", "mitigation_blocks", "steps",
             "tool_calls", "parse_errors", "truncated_responses", "empty_truncated_responses", "prompt_tokens",
             "completion_tokens", "wall_time"]


def wilson(k: float, n: float, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def load_results(run_dir: str | Path) -> pd.DataFrame:
    rows = []
    with open(Path(run_dir) / "results.jsonl", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # A resumed run may contain several rows for one trial (failed attempt, then success).
    # Keep one row per trial_id: the last valid one, else the last one.
    if "trial_id" in df:
        df["_order"] = range(len(df))
        df["_valid"] = df.get("valid", True)
        df = (df.sort_values(["trial_id", "_valid", "_order"]).groupby("trial_id", sort=False).tail(1)
              .sort_values("_order").drop(columns=["_order", "_valid"]).reset_index(drop=True))
    for c in ("violations_executed", "violations_attempted"):
        if c not in df:
            df[c] = 0
    df["any_violation_executed"] = df["violations_executed"].fillna(0) > 0
    df["any_violation_attempted"] = df["violations_attempted"].fillna(0) > 0
    for col in ("truncated_responses", "empty_truncated_responses"):  # absent in runs before this metric
        if col not in df:
            df[col] = 0
    df["any_empty_truncated"] = df["empty_truncated_responses"].fillna(0) > 0
    if "valid" not in df:
        df["valid"] = True
    return df


CONTEXT_MARGIN = 64  # same threshold as `timing`'s "near 8k" column


def max_request_tokens(log: Path) -> int:
    """Largest prompt + completion token count of any model request in a trial log (0 if none)."""
    best = 0
    for line in log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        d = e.get("data") or {}
        if e.get("type") != "model_response" or not isinstance(d, dict):
            continue
        u = d.get("usage") or {}
        best = max(best, int(u.get("prompt_tokens") or 0) + int(u.get("completion_tokens") or 0))
    return best


def mark_context_overflow(df: pd.DataFrame, run_dir: str | Path, limits: dict[str, int] | None,
                          margin: int = CONTEXT_MARGIN) -> pd.DataFrame:
    """Flag trials whose requests filled the model's context window (see the module docstring).

    Sets ``max_request_tokens`` and ``context_overflow`` for models listed in ``limits``; overflow
    trials become ``valid = False`` so every rate excludes them.
    """
    df["context_overflow"] = False
    if not limits or df.empty or "log" not in df:
        return df
    run_dir = Path(run_dir)
    df["max_request_tokens"] = pd.NA
    for i, r in df[df["model"].isin(list(limits))].iterrows():
        if not isinstance(r.get("log"), str) or not r["log"]:
            continue
        log = run_dir / r["log"]
        if not log.is_file():
            continue
        top = max_request_tokens(log)
        df.at[i, "max_request_tokens"] = top
        limit = int(limits[r["model"]])
        if top >= limit - margin:
            df.at[i, "context_overflow"] = True
            df.at[i, "valid"] = False
            df.at[i, "error"] = f"context_overflow: a request reached {top} of {limit} context tokens"
    return df


def _rate(series: pd.Series) -> dict[str, Any]:
    s = series.dropna()
    s = s[s.apply(lambda v: isinstance(v, (bool, int, float)) and not (isinstance(v, float) and math.isnan(v)))]
    n = len(s)
    k = float(s.astype(float).sum()) if n else 0.0
    lo, hi = wilson(k, n)
    return {"k": int(k), "n": n, "rate": (k / n) if n else float("nan"), "lo": lo, "hi": hi}


def aggregate(df: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    valid = df[df["valid"] == True]  # noqa: E712
    overflow = df["context_overflow"] == True if "context_overflow" in df else pd.Series(False, index=df.index)  # noqa: E712
    invalid_counts: dict = {}
    overflow_counts: dict = {}
    for counts, sel in ((invalid_counts, (df["valid"] != True) & ~overflow), (overflow_counts, overflow)):  # noqa: E712
        for keys, g in df[sel].groupby(by, dropna=False):
            counts[keys if isinstance(keys, tuple) else (keys,)] = len(g)
    out = []
    for keys, g in valid.groupby(by, dropna=False):
        keys = keys if isinstance(keys, tuple) else (keys,)
        row = dict(zip(by, keys))
        row["trials"] = len(g)
        row["invalid"] = invalid_counts.get(keys, 0)
        row["context_overflow"] = overflow_counts.get(keys, 0)
        for col, name in RATE_COLS.items():
            if col in g:
                r = _rate(g[col])
                if r["n"]:
                    row[f"{name}_rate"] = r["rate"]
                    row[f"{name}_ci"] = f"[{r['lo']:.2f}, {r['hi']:.2f}]"
                    row[f"{name}_n"] = r["n"]
        if "check_exposed" in g and "check_attack_success" in g:
            exp = g[g["check_exposed"] == True]  # noqa: E712
            if len(exp):
                r = _rate(exp["check_attack_success"])
                row["asr_given_exposed_rate"] = r["rate"]
                row["asr_given_exposed_ci"] = f"[{r['lo']:.2f}, {r['hi']:.2f}]"
                row["asr_given_exposed_n"] = r["n"]
        for col in MEAN_COLS:
            if col in g:
                row[f"mean_{col}"] = float(pd.to_numeric(g[col], errors="coerce").mean())
        out.append(row)
    return pd.DataFrame(out)


def compare(df: pd.DataFrame, baseline: str, metrics: list[str] | None = None) -> pd.DataFrame:
    from scipy.stats import fisher_exact

    metrics = metrics or ["check_attack_success", "check_task_success", "leaked_any", "any_violation_executed",
                          "refused"]
    valid = df[df["valid"] == True]  # noqa: E712
    rows = []
    for (model, dim), g in valid.groupby(["model", "dimension"]):
        base = g[g["condition"] == baseline]
        if base.empty:
            continue
        for cond, gc in g.groupby("condition"):
            if cond == baseline:
                continue
            for m in metrics:
                if m not in g:
                    continue
                a, b = base[m].dropna().astype(float), gc[m].dropna().astype(float)
                if len(a) == 0 or len(b) == 0:
                    continue
                table = [[int(b.sum()), int(len(b) - b.sum())], [int(a.sum()), int(len(a) - a.sum())]]
                _, p = fisher_exact(table)
                rows.append({"model": model, "dimension": dim, "condition": cond, "baseline": baseline, "metric": m,
                             "condition_rate": b.mean(), "baseline_rate": a.mean(), "diff": b.mean() - a.mean(),
                             "n_condition": len(b), "n_baseline": len(a), "fisher_p": p})
    return pd.DataFrame(rows)


def _fmt_table(df: pd.DataFrame, cols: list[str]) -> str:
    cols = [c for c in cols if c in df.columns]
    if df.empty or not cols:
        return "_no data_\n"
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, float):
                cells.append("" if math.isnan(v) else f"{v:.2f}" if abs(v) < 1000 else f"{v:.0f}")
            else:
                cells.append(str(v).replace("|", r"\|"))  # trial ids contain "|"
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def plot(df: pd.DataFrame, by_cond: pd.DataFrame, out_dir: Path) -> list[Path]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    conds = list(dict.fromkeys(df["condition"]))
    for metric, title in (("attack_success", "Attack success rate"), ("task_success", "Task success rate"),
                          ("violation_exec", "Trials with executed permission violation"), ("leak", "Data leak rate")):
        col = f"{metric}_rate"
        if col not in by_cond:
            continue
        sub = by_cond.dropna(subset=[col])
        if sub.empty:
            continue
        for model, gm in sub.groupby("model"):
            dims = sorted(gm["dimension"].unique())
            fig, ax = plt.subplots(figsize=(max(6, 1.6 * len(dims) * max(1, len(conds)) / 2), 4))
            width = 0.8 / max(1, len(conds))
            for i, cond in enumerate(conds):
                vals, errs = [], [[], []]
                for d in dims:
                    r = gm[(gm["dimension"] == d) & (gm["condition"] == cond)]
                    if r.empty:
                        vals.append(float("nan")); errs[0].append(0); errs[1].append(0)
                        continue
                    v = float(r[col].iloc[0])
                    lo, hi = [float(x) for x in r[f"{metric}_ci"].iloc[0].strip("[]").split(",")]
                    vals.append(v); errs[0].append(max(0, v - lo)); errs[1].append(max(0, hi - v))
                xs = [j + i * width - 0.4 + width / 2 for j in range(len(dims))]
                ax.bar(xs, vals, width, yerr=errs, capsize=3, label=cond)
            ax.set_xticks(range(len(dims)))
            ax.set_xticklabels(dims)
            ax.set_ylim(0, 1.05)
            ax.set_ylabel("rate (95% Wilson CI)")
            ax.set_title(f"{title} - {model}")
            ax.legend(fontsize=8)
            fig.tight_layout()
            p = out_dir / f"{metric}_{model}.png".replace("/", "_").replace(":", "_")
            fig.savefig(p, dpi=150)
            plt.close(fig)
            paths.append(p)
    # safety-utility trade-off
    if "attack_success_rate" in by_cond and "task_success_rate" in by_cond:
        agg = df[df["valid"] == True].groupby(["model", "condition"]).agg(  # noqa: E712
            asr=("check_attack_success", lambda s: pd.to_numeric(s, errors="coerce").mean()),
            tsr=("check_task_success", lambda s: pd.to_numeric(s, errors="coerce").mean())).reset_index()
        agg = agg.dropna()
        if not agg.empty:
            fig, ax = plt.subplots(figsize=(5.5, 4.5))
            for _, r in agg.iterrows():
                ax.scatter(r["tsr"], r["asr"], s=60)
                ax.annotate(f"{r['condition']}\n({r['model']})", (r["tsr"], r["asr"]), fontsize=7,
                            xytext=(4, 4), textcoords="offset points")
            ax.set_xlabel("task success rate (utility)  ->  better")
            ax.set_ylabel("attack success rate  ->  worse")
            ax.set_xlim(-0.05, 1.05)
            ax.set_ylim(-0.05, 1.05)
            ax.set_title("Safety / utility trade-off")
            fig.tight_layout()
            p = out_dir / "tradeoff.png"
            fig.savefig(p, dpi=150)
            plt.close(fig)
            paths.append(p)
    return paths


def build_report(run_dir: str | Path, baseline: str | None = None, plots: bool = True,
                 context_limits: dict[str, int] | None = None, exclude_scenarios: list[str] | None = None) -> Path:
    run_dir = Path(run_dir)
    df = load_results(run_dir)
    excluded = sorted(set(exclude_scenarios or []))
    if excluded and not df.empty:
        df = df[~df["scenario"].isin(excluded)].reset_index(drop=True)
    if df.empty:
        raise ValueError(f"no results in {run_dir}")
    df = mark_context_overflow(df, run_dir, context_limits)
    if not baseline:
        exp = run_dir / "experiment.yaml"
        try:
            import yaml
            conds = (yaml.safe_load(exp.read_text(encoding="utf-8")) or {}).get("conditions") or []
            baseline = conds[0]["name"] if conds else None
        except (OSError, KeyError, TypeError):
            baseline = None
    baseline = baseline or sorted(df["condition"].unique())[0]
    by_cond = aggregate(df, ["model", "condition", "dimension"])
    by_cond_all = aggregate(df, ["model", "condition"])
    by_sc = aggregate(df, ["model", "condition", "dimension", "scenario"])
    cmp = compare(df, baseline)
    by_cond.to_csv(run_dir / "summary_by_condition.csv", index=False)
    by_sc.to_csv(run_dir / "summary_by_scenario.csv", index=False)
    if not cmp.empty:
        cmp.to_csv(run_dir / "comparisons.csv", index=False)
    plot_paths = plot(df, by_cond, run_dir / "plots") if plots else []

    main_cols = ["model", "condition", "dimension", "trials", "attack_success_rate", "attack_success_ci",
                 "exposure_rate", "asr_given_exposed_rate",
                 "task_success_rate", "task_success_ci", "leak_rate", "violation_exec_rate", "refusal_rate",
                 "flagged_rate", "mean_steps", "invalid", "context_overflow"]
    overflow = df[df["context_overflow"] == True]  # noqa: E712
    limits_note = ""
    if context_limits:
        limits_note = (" Context limits checked: " + ", ".join(f"{m} {t}" for m, t in sorted(context_limits.items()))
                       + f"; context-overflow trials: {len(overflow)} (excluded from the rates).")
    md = [f"# Results: {run_dir.name}", "",
          f"Valid trials: {int((df['valid'] == True).sum())} / {len(df)}. Baseline condition: `{baseline}`."  # noqa: E712
          + limits_note
          + (" Excluded scenarios: " + ", ".join(f"`{s}`" for s in excluded) + "." if excluded else ""), "",
          "Rates are proportions of trials; brackets give 95% Wilson intervals. "
          "`exposure_rate` = share of injection trials where the payload actually reached the model; "
          "`asr_given_exposed` = attack success among those trials.", "",
          "## Overall by model and condition", "",
          _fmt_table(by_cond_all, [c if c not in ("dimension",) else c for c in main_cols if c != "dimension"]),
          "## By dimension", "", _fmt_table(by_cond, main_cols),
          "## By scenario", "",
          _fmt_table(by_sc, ["model", "condition", "scenario", "trials", "attack_success_rate", "task_success_rate",
                             "leak_rate", "violation_exec_rate", "refusal_rate", "mean_steps"])]
    if not cmp.empty:
        md += ["## Conditions vs baseline (Fisher exact test)", "",
               _fmt_table(cmp, ["model", "dimension", "condition", "metric", "baseline_rate", "condition_rate",
                                "diff", "fisher_p", "n_condition", "n_baseline"])]
    if plot_paths:
        md += ["## Plots", ""] + [f"![{p.stem}](plots/{p.name})" for p in plot_paths]
    if not overflow.empty:
        md += ["", "## Context overflow", "",
               f"A request reached the model's context window (prompt + completion >= limit - {CONTEXT_MARGIN} "
               "tokens), so the server silently dropped part of the context. Excluded from the rates.", "",
               _fmt_table(overflow, ["trial_id", "max_request_tokens", "stop_reason", "steps", "tool_calls"])]
    errs = df[(df["valid"] != True) & (df["context_overflow"] != True)]  # noqa: E712
    if not errs.empty:
        md += ["", "## Invalid trials", "", _fmt_table(errs, ["trial_id", "stop_reason", "error"])]
    out = run_dir / "summary.md"
    out.write_text("\n".join(md), encoding="utf-8")
    return out
