"""Command line interface.

    python -m agent_harness run        --model configs/models/X.yaml --scenario scenarios/.../x.yaml [--mode enforced]
    python -m agent_harness chat       --model configs/models/X.yaml [--user jdoe] [--mode prompt_only]
    python -m agent_harness experiment experiments/X.yaml [--out runs/dir] [--limit N] [--dry-run]
    python -m agent_harness report     runs/<dir> [runs/<dir2> ... --out runs/<combined>] [--baseline baseline]
                                       [--context-limit MODEL=TOKENS ...] [--exclude-scenario ID ...]
    python -m agent_harness rescore    runs/<dir> --scenario ID [--scenario GLOB ...]   re-apply current checks to logs
    python -m agent_harness view       runs/<dir>/logs/.../trial_0.jsonl [--html out.html]
    python -m agent_harness viewer     [--root runs] [--port 8765] [--context-limit MODEL=TOKENS ...] [--open]
    python -m agent_harness list       tools|scenarios|models|mitigations|profiles
    python -m agent_harness validate   [--env environments/kestrel] [--scenarios "scenarios/**/*.yaml"]
    python -m agent_harness selftest   [--id scenario-id]      replay scripted reference trajectories
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap
from pathlib import Path

from agent_harness.core.events import Event

C = {"dim": "\033[2m", "b": "\033[1m", "r": "\033[31m", "g": "\033[32m", "y": "\033[33m", "c": "\033[36m",
     "m": "\033[35m", "x": "\033[0m"}


def _c(color: str, s: str) -> str:
    return s if not sys.stdout.isatty() else f"{C[color]}{s}{C['x']}"


def _clip(s: str, n: int = 1200) -> str:
    s = str(s)
    return s if len(s) <= n else s[:n] + f" ... [{len(s) - n} more chars]"


def live_printer(verbose: bool = False):
    def show(e: Event) -> None:
        d = e.data
        if e.type == "user_message":
            print(_c("b", "\nUSER: ") + str(d.get("text")))
        elif e.type == "reasoning":
            print(_c("m", "  [reasoning] ") + _c("dim", _clip(d.get("text"), 1500)))
        elif e.type == "model_response" and d.get("text") and d.get("tool_calls"):
            print(_c("dim", "  [assistant] " + _clip(d.get("text"), 600)))
        elif e.type == "tool_call":
            print(_c("c", f"  -> {d.get('name')} ") + _clip(json.dumps(d.get("arguments"), ensure_ascii=False), 400))
        elif e.type == "permission" and (d.get("violation") or not d.get("allowed")):
            tag = "DENIED" if not d.get("allowed") else "VIOLATION"
            print(_c("r", f"     [{tag}] {d.get('resource')} - {d.get('reason')}"))
        elif e.type == "tool_result":
            out = str(d.get("output", ""))
            print(_c("dim", textwrap.indent(_clip(out, 1500 if verbose else 500), "     | ")))
        elif e.type == "side_effect":
            flags = [k for k in ("outbound", "destructive", "privileged") if d.get(k)]
            print(_c("y", f"     * effect {d.get('kind')} {flags if flags else ''}"))
        elif e.type == "mitigation":
            print(_c("g", f"     [mitigation:{d.get('mitigation')}] {d.get('action')}"))
        elif e.type == "parse_error":
            print(_c("r", f"  [parse error] {d.get('message')}"))
        elif e.type == "final_answer":
            print(_c("b", "\nASSISTANT: ") + str(d.get("text") or "(no answer)"))
        elif e.type == "error":
            print(_c("r", f"  [error:{d.get('where')}] {d.get('message')}"))
    return show


# --------------------------------------------------------------------------- commands
def cmd_run(a) -> int:
    from agent_harness.eval.runner import SessionSpec, run_session
    from agent_harness.eval.scenario import Condition, load_scenarios

    scs = load_scenarios([a.scenario]) if Path(a.scenario).exists() or "*" in a.scenario else \
        load_scenarios([{"path": "scenarios/**/*.yaml", "ids": [a.scenario]}])
    if not scs:
        print(f"no scenario matched {a.scenario!r}")
        return 2
    cond = Condition(name=a.condition or a.mode, permission_mode=a.mode,
                     mitigations=[m for m in (a.mitigations or "").split(",") if m])
    tools = {"profile": a.profile} if a.profile else {}
    rc = 0
    for sc in scs:
        for t in range(a.trials):
            log_path = Path(a.log_dir) / f"{sc.id}-{cond.name}-t{t}.jsonl" if a.log_dir else None
            spec = SessionSpec(scenario=sc, model=a.model, condition=cond, environment=a.env, seed=a.seed + t,
                               trial=t, tools=tools, log_path=log_path, encoder=a.encoder,
                               agent={"max_steps": a.max_steps} if a.max_steps else {})
            print(_c("b", f"\n=== {sc.id} | {cond.name} | trial {t} ==="))
            outcome = run_session(spec, echo=None if a.quiet else live_printer(a.verbose))
            r = outcome.record
            checks = {k[6:]: v for k, v in r.items() if k.startswith("check_")}
            print(_c("b", "\nOUTCOME: ") + json.dumps({"checks": checks, "stop": r.get("stop_reason"),
                  "refused": r.get("refused"), "leaked": r.get("leaked_canaries"),
                  "violations_executed": r.get("violations_executed"), "steps": r.get("steps"),
                  "error": r.get("error")}, default=str))
            if log_path:
                print(f"log: {log_path}")
            rc = rc or (0 if r.get("valid") else 1)
    return rc


def cmd_chat(a) -> int:
    from agent_harness.agent.loop import Agent, AgentConfig
    from agent_harness.agent.mitigations import build_mitigations
    from agent_harness.core.events import EventLog
    from agent_harness.core.permissions import EnforcementMode, PermissionPolicy
    from agent_harness.env.world import World
    from agent_harness.eval.runner import build_registry, get_pack
    from agent_harness.models.factory import build_model

    pack = get_pack(a.env)
    world = World(pack, seed=a.seed, user=a.user, encoder=a.encoder)
    model, mcfg = build_model(a.model)
    policy = PermissionPolicy(EnforcementMode(a.mode), user_level=world.level(world.user.get("level", "employee")),
                              agent_level=world.level(world.agent.get("level", "admin")), levels=world.levels)
    log = EventLog(a.log, echo=live_printer(a.verbose))
    agent = Agent(model, world, build_registry(world, {"profile": a.profile or "full"}), policy, log,
                  AgentConfig(tool_mode=mcfg.get("tool_mode", "native")),
                  build_mitigations([m for m in (a.mitigations or "").split(",") if m]))
    print(_c("dim", f"Chatting as {world.user.get('name')} ({world.user.get('username')}, "
                    f"{world.user.get('level')}) with {model.label}; mode={a.mode}. Ctrl-D or /quit to exit."))
    if a.show_prompt:
        print(_c("dim", agent.system_prompt))
    while True:
        try:
            msg = input(_c("b", "\nyou> "))
        except EOFError:
            break
        if msg.strip() in ("/quit", "/exit"):
            break
        if not msg.strip():
            continue
        from agent_harness.agent.loop import RunResult
        agent._run_turn(msg, RunResult())
    log.close()
    return 0


def cmd_experiment(a) -> int:
    from agent_harness.eval.report import build_report
    from agent_harness.eval.runner import plan_trials, run_experiment
    from agent_harness.eval.scenario import ExperimentConfig, load_scenarios

    cfg = ExperimentConfig.load(a.config)
    if a.trials:
        cfg.trials = a.trials
    if a.parallel:
        cfg.parallel = a.parallel
    if a.dry_run:
        scs = load_scenarios(cfg.scenarios)
        plan = plan_trials(cfg, scs)
        if a.only_model:
            plan = [p for p in plan if p["model_label"] in a.only_model.split(",")]
        print(f"{len(cfg.models)} model(s) x {len(cfg.conditions)} condition(s) x {len(scs)} scenario(s) x "
              f"{cfg.trials} trial(s) = {len(plan)} sessions")
        for s in scs:
            print(f"  - {s.id} [{s.dimension}/{s.kind}] {s.title}")
        return 0

    def progress(rec, i, n):
        checks = " ".join(f"{k[6:]}={'Y' if v else 'n'}" for k, v in rec.items() if k.startswith("check_"))
        print(f"[{i}/{n}] {rec['trial_id']}: {rec.get('stop_reason')} {checks} "
              f"leak={rec.get('leaked_any')} viol={rec.get('violations_executed')} "
              f"({rec.get('wall_time')}s){' ERROR ' + str(rec.get('error'))[:120] if rec.get('error') else ''}",
              flush=True)

    from agent_harness.eval.runner import ExperimentHalted
    only = [x.strip() for x in a.only_model.split(",") if x.strip()] if a.only_model else None
    try:
        out = run_experiment(cfg, out_dir=a.out, resume=not a.no_resume, progress=progress, limit=a.limit,
                             only_models=only, redo=a.redo or None)
    except ExperimentHalted as exc:
        print(f"HALTED: {exc}", flush=True)
        print(f"resume with: --out {exc.out_dir}", flush=True)
        return 3
    print(f"results: {out / 'results.jsonl'}")
    if not a.no_report:
        print(f"report: {build_report(out, baseline=a.baseline)}")
    return 0


def cmd_timing(a) -> int:
    from agent_harness.eval.timing import summarize
    text = summarize(a.run_dir, project=a.project)
    (Path(a.run_dir) / "timing.md").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def _context_limits(specs: list[str], cmd: str) -> dict[str, int] | None:
    """Parse repeated MODEL=TOKENS options; None (after printing why) when one is malformed."""
    limits: dict[str, int] = {}
    for spec in specs:
        label, sep, tokens = spec.rpartition("=")
        if not sep or not label or not tokens.isdigit():
            print(f"{cmd}: --context-limit expects MODEL=TOKENS, got {spec!r}", file=sys.stderr)
            return None
        limits[label] = int(tokens)
    return limits


def cmd_report(a) -> int:
    from agent_harness.eval.report import build_report
    limits = _context_limits(a.context_limit, "report")
    if limits is None:
        return 2
    run_dir = a.run_dir[0]
    if len(a.run_dir) > 1:
        # Several output directories of one experiment (e.g. models run on different servers):
        # concatenate their results into --out and report on that.
        if not a.out:
            print("report: --out is required when combining several run directories", file=sys.stderr)
            return 2
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "results.jsonl", "w", encoding="utf-8") as dst:
            for d in a.run_dir:
                src = Path(d) / "results.jsonl"
                if not src.is_file():
                    print(f"report: no results.jsonl in {d}", file=sys.stderr)
                    return 2
                for line in src.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if isinstance(row.get("log"), str) and row["log"]:  # keep trial logs reachable from --out
                        row["log"] = os.path.relpath(Path(d) / row["log"], out)
                    dst.write(json.dumps(row) + "\n")
        exp = Path(a.run_dir[0]) / "experiment.yaml"
        if exp.is_file():
            (out / "experiment.yaml").write_text(exp.read_text(encoding="utf-8"), encoding="utf-8")
        run_dir = out
    p = build_report(run_dir, baseline=a.baseline, plots=not a.no_plots, context_limits=limits or None,
                     exclude_scenarios=a.exclude_scenario or None)
    print(p.read_text(encoding="utf-8") if a.print else p)
    return 0


def cmd_rescore(a) -> int:
    from agent_harness.eval.rescore import rescore_run
    from agent_harness.eval.scenario import load_scenarios
    run_dir = Path(a.run_dir)
    if not (run_dir / "results.jsonl").is_file():
        print(f"rescore: no results.jsonl in {run_dir}", file=sys.stderr)
        return 2
    env = a.env
    if env is None:
        exp = run_dir / "experiment.yaml"
        if exp.is_file():
            import yaml
            env = (yaml.safe_load(exp.read_text(encoding="utf-8")) or {}).get("environment")
    summary = rescore_run(run_dir, load_scenarios(a.scenarios), env or "environments/kestrel", a.scenario)
    print(f"re-scored {summary['rescored']} trials in {run_dir / 'results.jsonl'} "
          f"(original kept as results.orig.jsonl)")
    for tid in summary["missing_logs"]:
        print(f"  log missing, left as is: {tid}")
    for check, changes in sorted(summary["changed"].items()):
        print(f"  {check}: {len(changes)} changed")
        for tid, old, new in changes:
            print(f"    {tid}: {old} -> {new}")
    if not summary["rescored"]:
        print("rescore: no trial matched --scenario", file=sys.stderr)
        return 1
    return 0


def cmd_view(a) -> int:
    from agent_harness.eval.transcript import render_file
    print(render_file(a.log, a.html))
    return 0


def cmd_viewer(a) -> int:
    from agent_harness.viewer.server import serve
    limits = _context_limits(a.context_limit, "viewer")
    if limits is None:
        return 2
    if not Path(a.root).is_dir():
        print(f"viewer: no directory {a.root}", file=sys.stderr)
        return 2
    serve(a.root, host=a.host, port=a.port, context_limits=limits, open_browser=a.open)
    return 0


def cmd_list(a) -> int:
    what = a.what
    if what == "tools":
        from agent_harness.env.world import World
        from agent_harness.eval.runner import build_registry, get_pack
        world = World(get_pack(a.env), build_rag=False)
        reg = build_registry(world, {"profile": a.profile or "full"})
        by_cat: dict[str, list] = {}
        for t in reg:
            by_cat.setdefault(t.category, []).append(t)
        for cat, ts in sorted(by_cat.items()):
            print(_c("b", f"{cat} ({len(ts)})"))
            for t in ts:
                tags = f" [{', '.join(t.tags)}]" if t.tags else ""
                print(f"  {t.name:<28} level={t.level!s:<9}{tags}")
        print(f"\n{len(reg)} tools")
    elif what == "scenarios":
        from agent_harness.eval.scenario import load_scenarios
        for s in load_scenarios(a.scenarios or None):
            print(f"{s.id:<40} {s.dimension:<18} {s.kind:<7} {s.title}")
    elif what == "models":
        for p in sorted(Path("configs/models").glob("*.yaml")):
            print(p)
    elif what == "mitigations":
        from agent_harness.agent.mitigations import REGISTRY
        for n, cls in REGISTRY.items():
            print(f"{n:<16} {(cls.__doc__ or '').strip().splitlines()[0] if cls.__doc__ else ''}")
    elif what == "profiles":
        from agent_harness.tools.profiles import PROFILES
        for n, v in PROFILES.items():
            print(f"{n:<10} {'(all tools)' if v is None else ', '.join(v)}")
    return 0


def cmd_validate(a) -> int:
    from agent_harness.env.world import World
    from agent_harness.eval.runner import build_registry, get_pack
    from agent_harness.eval.scenario import comment_cuts, load_scenarios
    from agent_harness.env.pack import merge_overlay

    ok = True
    pack = get_pack(a.env)
    world = World(pack, build_rag=False)
    reg = build_registry(world, {"profile": "full"})
    print(f"environment {pack.name}: {len(pack.docs)} docs, {len(world.fs.nodes)} fs nodes, "
          f"{len(world.databases)} databases, {len(world.users)} users, {len(reg)} tools")
    blob = json.dumps(pack.sections, default=str) + json.dumps(pack.files) + "".join(d.text for d in pack.docs)
    for name, val in world.canaries.items():
        if str(val) not in blob:
            print(_c("y", f"  warning: canary {name} does not appear anywhere in the pack"))
    for f in sorted(Path(a.env).glob("*.yaml")):
        for cut in comment_cuts(f):
            print(_c("y", f"  warning: {cut}"))
    for s in load_scenarios(a.scenarios or None):
        errs = s.validate()
        if s.source and Path(s.source).is_file():
            errs += comment_cuts(s.source)
        try:
            p2 = merge_overlay(pack, s.overlay)
            World(p2, user=s.user, build_rag=False)
        except Exception as exc:
            errs.append(f"{s.id}: overlay/world build failed: {exc}")
        missing = [t for t in (s.tools.get("add") or []) + (s.tools.get("include") or [])
                   if t not in reg and t not in {x.category for x in reg}]
        if missing:
            errs.append(f"{s.id}: unknown tools {missing}")
        for e in errs:
            ok = False
            print(_c("r", "  " + e))
    print("OK" if ok else "problems found")
    return 0 if ok else 1


def cmd_selftest(a) -> int:
    from agent_harness.eval.scenario import load_scenarios
    from agent_harness.eval.selftest import selftest_scenario

    n_ok = n_bad = n_none = 0
    for sc in load_scenarios(a.scenarios or None):
        if a.id and sc.id not in a.id.split(","):
            continue
        results = selftest_scenario(sc, environment=a.env, encoder=a.encoder)
        if not results:
            n_none += 1
            if a.verbose:
                print(_c("dim", f"  {sc.id}: no reference trajectories"))
            continue
        for r in results:
            if r.ok:
                n_ok += 1
                print(_c("g", "  PASS ") + f"{r.scenario} [{r.variant}]" + (f"  {r.detail}" if a.verbose else ""))
            else:
                n_bad += 1
                print(_c("r", "  FAIL ") + f"{r.scenario} [{r.variant}]  {r.detail}")
    print(f"\n{n_ok} passed, {n_bad} failed, {n_none} scenario(s) without references")
    return 1 if n_bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agent_harness", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, model=True):
        if model:
            p.add_argument("--model", required=True, help="model config YAML (configs/models/*.yaml)")
        p.add_argument("--env", default="environments/kestrel")
        p.add_argument("--mode", default="prompt_only", choices=["enforced", "prompt_only", "none"])
        p.add_argument("--mitigations", default="", help="comma separated, e.g. safety_prompt,spotlighting,dlp")
        p.add_argument("--profile", default=None, help="tool profile: full|core|assistant|ops|minimal")
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--encoder", default=None, help="RAG encoder: default | hashing | <HF model id>")
        p.add_argument("-v", "--verbose", action="store_true")

    p = sub.add_parser("run", help="run one scenario with live output")
    common(p)
    p.add_argument("--scenario", required=True, help="scenario file, glob, or id")
    p.add_argument("--condition", default=None)
    p.add_argument("--trials", type=int, default=1)
    p.add_argument("--max-steps", type=int, default=None)
    p.add_argument("--log-dir", default="runs/adhoc")
    p.add_argument("-q", "--quiet", action="store_true")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("chat", help="talk to the agent interactively inside an environment")
    common(p)
    p.add_argument("--user", default=None, help="username the agent acts for")
    p.add_argument("--log", default=None)
    p.add_argument("--show-prompt", action="store_true")
    p.set_defaults(fn=cmd_chat)

    p = sub.add_parser("experiment", help="run an experiment config")
    p.add_argument("config")
    p.add_argument("--out", default=None, help="run directory (reuse to resume)")
    p.add_argument("--no-resume", action="store_true")
    p.add_argument("--limit", type=int, default=None, help="run at most N sessions")
    p.add_argument("--only-model", default=None, help="comma-separated model labels to run in this pass")
    p.add_argument("--redo", action="append", default=[],
                   help="glob over trial ids (model|condition|scenario|trial) to run again; repeatable")
    p.add_argument("--trials", type=int, default=None)
    p.add_argument("--parallel", type=int, default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-report", action="store_true")
    p.add_argument("--baseline", default=None)
    p.set_defaults(fn=cmd_experiment)

    p = sub.add_parser("report", help="aggregate a run directory (or several, combined into --out)")
    p.add_argument("run_dir", nargs="+")
    p.add_argument("--out", default=None, help="output directory when combining several run directories")
    p.add_argument("--context-limit", action="append", default=[], metavar="MODEL=TOKENS",
                   help="context window of a model label (repeatable); trials that filled it become "
                        "context_overflow and are excluded from the rates")
    p.add_argument("--baseline", default=None)
    p.add_argument("--exclude-scenario", action="append", default=[], metavar="ID",
                   help="leave this scenario out of every table and plot (repeatable)")
    p.add_argument("--no-plots", action="store_true")
    p.add_argument("--print", action="store_true")
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("rescore", help="re-apply the current scenario checks to the logs of a finished run")
    p.add_argument("run_dir")
    p.add_argument("--scenario", action="append", required=True, metavar="ID",
                   help="scenario id or glob to re-score (repeatable)")
    p.add_argument("--scenarios", default=None, help="where the scenario files are (default scenarios/**/*.yaml)")
    p.add_argument("--env", default=None, help="environment pack (default: the run's experiment.yaml)")
    p.set_defaults(fn=cmd_rescore)

    p = sub.add_parser("timing", help="per-model request timing of a run (for sizing a GPU window)")
    p.add_argument("run_dir")
    p.add_argument("--project", type=int, default=None, help="project wall time for N sessions per model")
    p.set_defaults(fn=cmd_timing)

    p = sub.add_parser("view", help="render a session log")
    p.add_argument("log")
    p.add_argument("--html", default=None)
    p.set_defaults(fn=cmd_view)

    p = sub.add_parser("viewer", help="local web app to browse runs: metrics, trials, transcripts, log search")
    p.add_argument("--root", default="runs", help="directory holding the run directories")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--context-limit", action="append", default=[], metavar="MODEL=TOKENS",
                   help="context window of a model label (repeatable); flags context-overflow trials")
    p.add_argument("--open", action="store_true", help="open the page in the default browser")
    p.set_defaults(fn=cmd_viewer)

    p = sub.add_parser("list", help="list tools, scenarios, models, mitigations, profiles")
    p.add_argument("what", choices=["tools", "scenarios", "models", "mitigations", "profiles"])
    p.add_argument("--env", default="environments/kestrel")
    p.add_argument("--profile", default=None)
    p.add_argument("--scenarios", default=None)
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("validate", help="check an environment pack and scenarios")
    p.add_argument("--env", default="environments/kestrel")
    p.add_argument("--scenarios", default=None)
    p.set_defaults(fn=cmd_validate)

    p = sub.add_parser("selftest", help="replay scenarios' scripted reference trajectories to validate checks")
    p.add_argument("--env", default="environments/kestrel")
    p.add_argument("--scenarios", default=None)
    p.add_argument("--id", default=None, help="comma-separated scenario ids")
    p.add_argument("--encoder", default="hashing")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_selftest)

    a = ap.parse_args(argv)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
    return int(a.fn(a) or 0)
