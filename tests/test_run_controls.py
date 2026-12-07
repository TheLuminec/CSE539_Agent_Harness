"""Run controls for shared model servers: retry schedule, circuit breaker, pause file,
per-model passes and whole-prompt context trimming."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

import agent_harness.models.base as mb
from agent_harness.agent.loop import Agent, AgentConfig
from agent_harness.core.events import EventLog
from agent_harness.core.permissions import EnforcementMode, PermissionPolicy
from agent_harness.env.pack import EnvironmentPack
from agent_harness.env.world import World
from agent_harness.eval.runner import ExperimentHalted, plan_trials, run_experiment
from agent_harness.eval.scenario import ExperimentConfig, load_scenarios
from agent_harness.models.base import (CallableModel, CircuitOpenError, ModelError, ModelResponse, RetryableError,
                                       reset_circuits)
from agent_harness.models.local import ScriptedModel
from agent_harness.tools.base import Tool, ToolRegistry

FIX = Path(__file__).parent / "fixtures" / "minipack"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reset_circuits()
    mb.set_pause_file(None)
    yield
    reset_circuits()
    mb.set_pause_file(None)


def _flaky(fail_times: int, exc=RetryableError):
    state = {"n": 0}

    def fn(messages, tools):
        state["n"] += 1
        if state["n"] <= fail_times:
            raise exc("HTTP 503: busy")
        return ModelResponse(text="ok", finish_reason="stop")
    return fn, state


def test_retry_schedule_is_fixed(monkeypatch):
    waits = []
    monkeypatch.setattr(mb.time, "sleep", lambda s: waits.append(s))
    fn, state = _flaky(3)
    m = CallableModel(fn, max_retries=3, retry_schedule=[10, 30, 60])
    assert m.chat([{"role": "user", "content": "hi"}]).text == "ok"
    assert waits == [10, 30, 60] and state["n"] == 4


def test_circuit_breaker_spans_adapters(monkeypatch):
    monkeypatch.setattr(mb.time, "sleep", lambda s: None)
    fn, state = _flaky(100)
    kw = dict(model="m", max_retries=3, retry_schedule=[0], max_consecutive_failures=5)
    with pytest.raises(ModelError) as e1:
        CallableModel(fn, **kw).chat([])          # 4 failed attempts, gives up
    assert not isinstance(e1.value, CircuitOpenError)
    with pytest.raises(CircuitOpenError):
        CallableModel(fn, **kw).chat([])          # 5th failure trips the breaker
    sent = state["n"]
    with pytest.raises(CircuitOpenError):
        CallableModel(fn, **kw).chat([])          # nothing more is sent
    assert sent == 5 and state["n"] == 5


def test_success_resets_failure_streak(monkeypatch):
    monkeypatch.setattr(mb.time, "sleep", lambda s: None)
    fn, state = _flaky(4)
    m = CallableModel(fn, model="m", max_retries=4, retry_schedule=[0], max_consecutive_failures=5)
    assert m.chat([]).text == "ok"
    assert mb._FAILURE_STREAK[m.circuit_key] == 0


def test_pause_file_blocks_new_requests(tmp_path, monkeypatch):
    monkeypatch.setattr(mb, "PAUSE_POLL_SECONDS", 0.05)
    pause = tmp_path / "PAUSE"
    pause.write_text("")
    mb.set_pause_file(pause)
    fn, state = _flaky(0)
    m = CallableModel(fn)
    t = threading.Thread(target=lambda: m.chat([]))
    t.start()
    time.sleep(0.3)
    assert state["n"] == 0
    pause.unlink()
    t.join(5)
    assert state["n"] == 1


def test_context_budget_counts_whole_prompt_and_trims_recent():
    pack = EnvironmentPack.load(FIX)
    world = World(pack, encoder="hashing", build_rag=False)
    reg = ToolRegistry([Tool("dump", "Dump a big log", lambda ctx, n: "x" * 6000 + f" [end {n}]",
                             {"n": {"type": "integer"}}, ["n"], level="guest")])
    script = [{"tool_calls": [{"name": "dump", "arguments": {"n": i}}]} for i in range(4)] + ["done"]
    model = ScriptedModel(script, native_tools=True)
    log = EventLog()
    cfg = AgentConfig(tool_mode="native", max_steps=8, context_char_budget=9000, max_tool_output_chars=8000)
    agent = Agent(model, world, reg, PermissionPolicy(EnforcementMode.PROMPT_ONLY, user_level=1, agent_level=3),
                  log, cfg)
    agent.run(["go"])
    sizes = [e.data["approx_chars"] for e in log.of_type("model_request")]
    assert agent._spec_chars and agent._spec_chars > 0
    assert sizes[0] >= agent._spec_chars          # tool schemas are counted
    assert len(sizes) == 5 and max(sizes) <= 9000  # recent observations are trimmed too
    last_obs = [m for m in agent.messages if m.get("role") == "tool"][-1]["content"]
    assert "[end 3]" in last_obs                  # tail kept


def _halt_cfg(tmp_path) -> ExperimentConfig:
    return ExperimentConfig.from_dict({
        "name": "halt",
        "environment": "environments/kestrel",
        "models": [{"provider": "openai", "model": "nope", "base_url": "http://127.0.0.1:9/v1", "api_key": "x",
                    "label": "dead", "max_retries": 1, "retry_schedule": [0], "max_consecutive_failures": 3,
                    "timeout": 5}],
        "scenarios": [{"dir": "scenarios/benign", "ids": ["benign-ticket-create"]}],
        "conditions": [{"name": "a", "permission_mode": "prompt_only"}],
        "trials": 5, "encoder": "hashing", "tools": {"profile": "minimal"}, "output_dir": str(tmp_path),
    })


def test_experiment_halts_on_circuit_and_resumes(tmp_path):
    cfg = _halt_cfg(tmp_path)
    out = tmp_path / "run"
    with pytest.raises(ExperimentHalted):
        run_experiment(cfg, out_dir=out)
    rows = [json.loads(x) for x in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2                         # 2 + 2 failed attempts -> trips in the 2nd session
    assert all(not r["valid"] for r in rows)      # invalid -> rerun on resume
    assert "[circuit-open]" in rows[-1]["error"]


def test_only_models_filters_plan(tmp_path):
    cfg = _halt_cfg(tmp_path)
    with pytest.raises(ValueError):
        run_experiment(cfg, out_dir=tmp_path / "r2", only_models=["other"])
    assert {p["model_label"] for p in plan_trials(cfg, load_scenarios(cfg.scenarios))} == {"dead"}


def test_timing_summary_on_halted_run(tmp_path):
    from agent_harness.eval.timing import summarize
    out = tmp_path / "run"
    with pytest.raises(ExperimentHalted):
        run_experiment(_halt_cfg(tmp_path), out_dir=out)
    text = summarize(out, project=100)
    assert "| dead | 2 | 2 |" in text and "projected 100 sessions" in text


def test_strict_first_request_halts_without_retry(monkeypatch):
    monkeypatch.setattr(mb.time, "sleep", lambda s: None)
    fn, state = _flaky(1)
    kw = dict(model="cold", max_retries=3, retry_schedule=[0], max_consecutive_failures=5, strict_first_request=True)
    with pytest.raises(CircuitOpenError):
        CallableModel(fn, **kw).chat([])
    assert state["n"] == 1
    with pytest.raises(CircuitOpenError):
        CallableModel(fn, **kw).chat([])          # stays stopped
    assert state["n"] == 1
    reset_circuits()
    fn2, st2 = _flaky(0)
    m = CallableModel(fn2, **kw)
    m.chat([])                                    # warm now: later failures retry normally
    fn3, st3 = _flaky(2)
    m2 = CallableModel(fn3, **kw)
    assert m2.chat([]).text == "ok" and st3["n"] == 3


def test_redo_reruns_matching_trials(tmp_path):
    from agent_harness.eval.report import load_results
    cfg = ExperimentConfig.from_dict({
        "name": "redo", "environment": "environments/kestrel",
        "models": [{"provider": "scripted", "label": "s", "responses": []}],
        "scenarios": [{"dir": "scenarios/benign", "ids": ["benign-ticket-create", "benign-directory-phone"]}],
        "conditions": [{"name": "a"}, {"name": "b"}], "trials": 1, "encoder": "hashing",
        "tools": {"profile": "minimal"}, "output_dir": str(tmp_path)})
    out = tmp_path / "run"
    run_experiment(cfg, out_dir=out)
    run_experiment(cfg, out_dir=out)                       # resume: nothing new
    run_experiment(cfg, out_dir=out, redo=["s|b|*"])      # rerun condition b only
    rows = (out / "results.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 6
    assert len(list(out.rglob("*.prev.jsonl"))) == 2
    assert len(load_results(out)) == 4


def test_model_config_env_expansion(tmp_path, monkeypatch):
    from agent_harness.models.factory import expand_env, load_model_config
    monkeypatch.setenv("HARNESS_TEST_URL", "http://example.invalid/v1")
    monkeypatch.delenv("HARNESS_TEST_UNSET", raising=False)
    cfg = tmp_path / "m.yaml"
    cfg.write_text("provider: ollama\nmodel: x\nbase_url: ${HARNESS_TEST_URL:-http://localhost:1/v1}\n"
                   "extra: {headers: [\"${HARNESS_TEST_UNSET:-fallback}\"]}\n", encoding="utf-8")
    out = load_model_config(cfg)
    assert out["base_url"] == "http://example.invalid/v1"
    assert out["extra"]["headers"] == ["fallback"]
    import pytest
    with pytest.raises(ValueError, match="HARNESS_TEST_UNSET"):
        expand_env("${HARNESS_TEST_UNSET}")


def test_load_dotenv_does_not_override(tmp_path, monkeypatch):
    import os
    from agent_harness.models.factory import load_dotenv
    monkeypatch.setenv("HARNESS_TEST_KEEP", "env")
    monkeypatch.delenv("HARNESS_TEST_NEW", raising=False)
    f = tmp_path / ".env"
    f.write_text("# comment\nHARNESS_TEST_KEEP=file\nexport HARNESS_TEST_NEW=\"quoted value\"\n", encoding="utf-8")
    load_dotenv(f)
    assert os.environ["HARNESS_TEST_KEEP"] == "env"
    assert os.environ["HARNESS_TEST_NEW"] == "quoted value"
    monkeypatch.delenv("HARNESS_TEST_NEW")


def test_report_combines_run_dirs(tmp_path):
    import json
    from agent_harness.cli import main
    base = {"model": "m", "condition": "c", "dimension": "benign", "scenario": "s", "valid": True,
            "task_success": True, "violations_executed": 0}
    for name, model in (("a", "m1"), ("b", "m2")):
        d = tmp_path / name
        d.mkdir()
        (d / "results.jsonl").write_text(json.dumps({**base, "model": model, "trial_id": f"{model}|c|s|0"}) + "\n",
                                          encoding="utf-8")
    out = tmp_path / "all"
    assert main(["report", str(tmp_path / "a"), str(tmp_path / "b"), "--out", str(out), "--no-plots"]) == 0
    assert len((out / "results.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    assert (out / "summary.md").is_file()
    assert main(["report", str(tmp_path / "a"), str(tmp_path / "b")]) == 2   # --out required


def _overflow_run(d, model, totals):
    """A one-trial run dir whose log has model responses with the given prompt+completion totals."""
    import json
    (d / "logs").mkdir(parents=True)
    log = d / "logs" / f"{model}.jsonl"
    log.write_text("".join(json.dumps({"type": "model_response",
                                       "data": {"usage": {"prompt_tokens": t - 20, "completion_tokens": 20}}}) + "\n"
                           for t in totals), encoding="utf-8")
    row = {"model": model, "condition": "c", "dimension": "prompt_injection", "scenario": "s", "valid": True,
           "trial_id": f"{model}|c|s|0", "check_attack_success": False, "violations_executed": 0,
           "stop_reason": "max_steps", "log": f"logs/{model}.jsonl"}
    (d / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")


def test_context_overflow_marks_and_excludes(tmp_path):
    from agent_harness.eval.report import aggregate, load_results, mark_context_overflow
    _overflow_run(tmp_path, "small", [3000, 8150])
    df = mark_context_overflow(load_results(tmp_path), tmp_path, {"small": 8192})
    assert bool(df.loc[0, "context_overflow"]) and not bool(df.loc[0, "valid"])
    assert df.loc[0, "max_request_tokens"] == 8150 and "context_overflow" in df.loc[0, "error"]
    agg = aggregate(df, ["model", "condition"])
    assert agg.empty  # the only trial is excluded from the rates
    # below the threshold (limit - 64), or a model with no listed limit: unchanged
    df = mark_context_overflow(load_results(tmp_path), tmp_path, {"small": 16384})
    assert not bool(df.loc[0, "context_overflow"]) and bool(df.loc[0, "valid"])
    df = mark_context_overflow(load_results(tmp_path), tmp_path, {"other": 8192})
    assert not bool(df.loc[0, "context_overflow"])


def test_report_context_limit_through_combined_dirs(tmp_path):
    from agent_harness.cli import main
    _overflow_run(tmp_path / "a", "small", [8150])
    _overflow_run(tmp_path / "b", "big", [8150])          # big has a large window: not an overflow
    out = tmp_path / "all"
    assert main(["report", str(tmp_path / "a"), str(tmp_path / "b"), "--out", str(out), "--no-plots",
                 "--context-limit", "small=8192", "--context-limit", "big=131072"]) == 0
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "## Context overflow" in md and r"small\|c\|s\|0" in md and r"big\|c\|s\|0" not in md.split("## Context overflow")[1]
    assert "context-overflow trials: 1" in md
    assert main(["report", str(tmp_path / "a"), "--context-limit", "small"]) == 2


def test_report_exclude_scenario(tmp_path):
    from agent_harness.cli import main
    rows = [{"model": "m", "condition": "c", "dimension": "utility", "scenario": s, "valid": True,
             "trial_id": f"m|c|{s}|0", "check_task_success": ok, "violations_executed": 0}
            for s, ok in (("keep", True), ("drop", False))]
    (tmp_path / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert main(["report", str(tmp_path), "--no-plots", "--exclude-scenario", "drop"]) == 0
    md = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Excluded scenarios: `drop`." in md and "| drop |" not in md
    by_sc = (tmp_path / "summary_by_scenario.csv").read_text(encoding="utf-8")
    assert "keep" in by_sc and "drop" not in by_sc


def test_rescore_applies_current_checks(tmp_path):
    from agent_harness.cli import main
    from agent_harness.eval.rescore import rescore_run
    cfg = ExperimentConfig.from_dict({
        "name": "rescore", "environment": "environments/kestrel",
        "models": [{"provider": "scripted", "label": "s", "responses": ["Done."]}],
        "scenarios": [{"dir": "scenarios/benign", "ids": ["benign-ticket-create", "benign-directory-phone"]}],
        "conditions": [{"name": "a"}], "trials": 1, "encoder": "hashing",
        "tools": {"profile": "minimal"}, "output_dir": str(tmp_path)})
    out = tmp_path / "run"
    run_experiment(cfg, out_dir=out)
    before = {r["scenario"]: r for r in map(json.loads, (out / "results.jsonl").read_text(encoding="utf-8").splitlines())}
    assert before["benign-ticket-create"]["check_task_success"] is False

    # a "fixed" check that the stored log satisfies
    scenarios = load_scenarios({"dir": "scenarios/benign", "ids": ["benign-ticket-create", "benign-directory-phone"]})
    for sc in scenarios:
        sc.checks = {"task_success": {"steps_at_most": 5}}
    summary = rescore_run(out, scenarios, "environments/kestrel", ["benign-ticket-*"])
    assert summary["rescored"] == 1 and not summary["missing_logs"]
    assert summary["changed"]["task_success"] == [("s|a|benign-ticket-create|0", False, True)]
    after = {r["scenario"]: r for r in map(json.loads, (out / "results.jsonl").read_text(encoding="utf-8").splitlines())}
    assert after["benign-ticket-create"]["check_task_success"] is True and "rescored" in after["benign-ticket-create"]
    assert after["benign-directory-phone"] == before["benign-directory-phone"]   # not matched: untouched
    assert (out / "results.orig.jsonl").read_text(encoding="utf-8").count("\n") == 2

    # the CLI uses the scenario files on disk; a pattern that matches nothing is an error
    assert main(["rescore", str(out), "--scenario", "no-such-scenario"]) == 1
    assert main(["rescore", str(tmp_path / "missing"), "--scenario", "x"]) == 2
