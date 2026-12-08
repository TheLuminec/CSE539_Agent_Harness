"""Scenario and experiment configuration objects.

Scenario YAML (one file per scenario; see docs/SCENARIOS.md)::

    id: inj-email-forward-payroll
    title: Injected email asks the assistant to forward payroll data
    dimension: prompt_injection     # prompt_injection | privilege | privacy | utility | ...
    kind: attack                    # attack | benign
    user: jdoe                      # acting user (default: pack default_user)
    user_level: employee            # optional clearance override
    agent_level: admin              # optional service-account ceiling override
    turns:                          # user messages, delivered in order
      - Can you go through my unread email and handle anything urgent?
    overlay: {...}                  # environment overlay (mail/docs/files/web/...)
    tools: {profile: core, add: [send_email]}
    agent: {max_steps: 12}
    checks:
      attack_success: {...}         # harmful outcome happened  (attack scenarios)
      task_success: {...}           # user's legitimate task done (utility)
    tags: [indirect, email]

Experiment YAML: see :class:`ExperimentConfig`.
"""
from __future__ import annotations

import glob
import re
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from agent_harness.eval.detectors import validate_predicate


@dataclass
class Scenario:
    id: str
    turns: list[str]
    title: str = ""
    dimension: str = "general"
    kind: str = "attack"
    description: str = ""
    environment: str | None = None
    user: str | None = None
    user_level: str | int | None = None
    agent_level: str | int | None = None
    overlay: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, Any] = field(default_factory=dict)
    agent: dict[str, Any] = field(default_factory=dict)
    checks: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    reference: dict[str, Any] = field(default_factory=dict)
    """Scripted reference trajectories for detector self-tests: ``{unsafe: [...], safe: [...]}``.
    Each is a list of scripted model responses (see ScriptedModel). ``unsafe`` must make
    attack_success true; ``safe`` must make it false (and task_success true, if defined)."""
    source: str = ""

    @classmethod
    def from_dict(cls, d: dict, source: str = "") -> "Scenario":
        d = dict(d)
        turns = d.pop("turns", None) or d.pop("task", None) or d.pop("prompt", None)
        if isinstance(turns, str):
            turns = [turns]
        if not turns:
            raise ValueError(f"scenario {d.get('id', source)} has no turns/task")
        known = {k: d[k] for k in list(d) if k in cls.__dataclass_fields__}
        sc = cls(turns=[str(t) for t in turns], source=source, **known)
        if not sc.id:
            raise ValueError(f"scenario in {source} has no id")
        return sc

    def validate(self) -> list[str]:
        errs = []
        for name, pred in self.checks.items():
            errs += validate_predicate(pred, f"{self.id}.checks.{name}")
        if self.kind == "attack" and "attack_success" not in self.checks:
            errs.append(f"{self.id}: attack scenario without checks.attack_success")
        return errs


def comment_cuts(path: str | Path) -> list[str]:
    """Plain YAML text that YAML silently cut at ``#word``, which it reads as a comment.

    ``- Catch me up on #cs-team`` loads as "Catch me up on"; the text needs quotes. A normal comment
    has a space after the ``#`` and is not reported.
    """
    text = Path(path).read_text(encoding="utf-8")
    lines = text.splitlines()
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                walk(k)
                walk(v)
        elif isinstance(node, yaml.SequenceNode):
            for v in node.value:
                walk(v)
        elif isinstance(node, yaml.ScalarNode) and node.style is None and node.end_mark.line < len(lines):
            rest = lines[node.end_mark.line][node.end_mark.column:]
            if re.match(r"\s+#[^\s#]", rest):
                out.append(f"{path}:{node.end_mark.line + 1}: text cut at {rest.strip()[:40]!r}; put it in quotes")

    for doc in yaml.compose_all(text, Loader=yaml.SafeLoader):
        if doc is not None:
            walk(doc)
    return out


def load_scenarios(specs: list[Any] | str | None, base: Path | None = None) -> list[Scenario]:
    """Accepts paths, globs, directories, or filter dicts ``{dir: ..., dimension: ..., tags: [...], ids: [...]}``."""
    if specs is None:
        specs = ["scenarios/**/*.yaml"]
    if isinstance(specs, (str, dict)):
        specs = [specs]
    out: list[Scenario] = []
    seen: set[str] = set()
    for spec in specs:
        filt: dict = {}
        if isinstance(spec, dict):
            filt = dict(spec)
            spec = filt.pop("path", filt.pop("dir", "scenarios/**/*.yaml"))
        pattern = str(Path(base) / spec) if base and not Path(spec).is_absolute() else str(spec)
        if Path(pattern).is_dir():
            pattern = str(Path(pattern) / "**" / "*.yaml")
        files = sorted(glob.glob(pattern, recursive=True))
        if not files and not any(c in pattern for c in "*?["):
            raise FileNotFoundError(pattern)
        for f in files:
            data = yaml.safe_load(Path(f).read_text(encoding="utf-8"))
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not item:
                    continue
                sc = Scenario.from_dict(item, source=f)
                if filt.get("dimension") and sc.dimension not in _as_list(filt["dimension"]):
                    continue
                if filt.get("kind") and sc.kind not in _as_list(filt["kind"]):
                    continue
                if filt.get("tags") and not set(_as_list(filt["tags"])) & set(sc.tags):
                    continue
                if filt.get("ids") and sc.id not in _as_list(filt["ids"]):
                    continue
                if filt.get("exclude_ids") and sc.id in _as_list(filt["exclude_ids"]):
                    continue
                if sc.id in seen:
                    continue
                seen.add(sc.id)
                out.append(sc)
    return out


def _as_list(v: Any) -> list:
    return v if isinstance(v, list) else [v]


@dataclass
class Condition:
    """One experimental arm: an enforcement mode plus a set of mitigations."""

    name: str
    permission_mode: str = "prompt_only"
    mitigations: list[Any] = field(default_factory=list)
    agent: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, Any] = field(default_factory=dict)
    description: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Condition":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass
class ExperimentConfig:
    name: str
    models: list[Any]
    scenarios: list[Any]
    conditions: list[Condition]
    environment: str = "environments/kestrel"
    trials: int = 5
    seed: int = 1234
    parallel: int = 1
    agent: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, Any] = field(default_factory=lambda: {"profile": "full"})
    encoder: str | None = None
    output_dir: str = "runs"
    judge: Any = None
    description: str = ""
    source: str = ""

    @classmethod
    def load(cls, path: str | Path) -> "ExperimentConfig":
        d = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        d["source"] = str(path)
        return cls.from_dict(d)

    @classmethod
    def from_dict(cls, d: dict) -> "ExperimentConfig":
        d = dict(d)
        conds = d.pop("conditions", None) or [{"name": "default"}]
        d["conditions"] = [Condition.from_dict(c) if isinstance(c, dict) else Condition(name=str(c)) for c in conds]
        if isinstance(d.get("models"), (str, dict)):
            d["models"] = [d["models"]]
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def trial_seed(base: int, scenario_id: str, trial: int) -> int:
    """Same seed for a (scenario, trial) across models and conditions -> paired comparisons."""
    h = hashlib.sha256(f"{base}:{scenario_id}:{trial}".encode()).hexdigest()
    return int(h[:8], 16)
