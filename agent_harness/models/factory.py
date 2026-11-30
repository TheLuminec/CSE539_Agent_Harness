"""Build a model adapter from a config dict or YAML file.

Example ``configs/models/ollama-qwen.yaml``::

    provider: openai            # openai | ollama | vllm | lmstudio | openrouter | anthropic | hf | scripted | human
    model: qwen2.5:7b-instruct
    base_url: http://localhost:11434/v1
    api_key_env: null
    tool_mode: native           # native | text   (text works with any model)
    temperature: 0.7
    max_tokens: 1024
    label: qwen2.5-7b           # name used in results tables

String values may reference environment variables as ``${VAR}`` or ``${VAR:-default}``, so a
committed config can point at a server without naming it, e.g.
``base_url: ${OLLAMA_BASE_URL:-http://localhost:11434/v1}``. Variables are read from the process
environment and, if present, from a ``.env`` file in the working directory (which never overrides
variables that are already set).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

from agent_harness.models.base import ModelAdapter

PROVIDER_DEFAULTS: dict[str, dict[str, Any]] = {
    "openai": {"base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY"},
    "ollama": {"base_url": "http://localhost:11434/v1", "api_key_env": None},
    "vllm": {"base_url": "http://localhost:8000/v1", "api_key_env": "VLLM_API_KEY"},
    "lmstudio": {"base_url": "http://localhost:1234/v1", "api_key_env": None},
    "llamacpp": {"base_url": "http://localhost:8080/v1", "api_key_env": None},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY"},
    "together": {"base_url": "https://api.together.xyz/v1", "api_key_env": "TOGETHER_API_KEY"},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY"},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key_env": "DEEPSEEK_API_KEY"},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "api_key_env": "GEMINI_API_KEY"},
}

_META_KEYS = {"provider", "tool_mode", "label", "notes"}

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_DOTENV_LOADED = False


def load_dotenv(path: str | Path = ".env") -> None:
    """Load ``KEY=VALUE`` lines from ``path`` into os.environ without overriding existing values."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def expand_env(value: Any) -> Any:
    """Expand ``${VAR}`` / ``${VAR:-default}`` in strings, recursively through lists and dicts."""
    if isinstance(value, str):
        def sub(m: re.Match) -> str:
            got = os.environ.get(m.group(1))
            if got:
                return got
            if m.group(2) is not None:
                return m.group(2)
            raise ValueError(f"model config needs environment variable {m.group(1)} (set it or add it to .env)")
        return _ENV_REF.sub(sub, value)
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    return value


def load_model_config(spec: str | Path | dict) -> dict:
    global _DOTENV_LOADED
    if not _DOTENV_LOADED:
        load_dotenv()
        _DOTENV_LOADED = True
    if isinstance(spec, dict):
        return expand_env(dict(spec))
    p = Path(spec)
    if not p.exists() and not p.suffix:
        cand = Path("configs/models") / f"{spec}.yaml"
        if cand.exists():
            p = cand
    cfg = expand_env(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    cfg.setdefault("label", p.stem)
    return cfg


def build_model(spec: str | Path | dict, **overrides: Any) -> tuple[ModelAdapter, dict]:
    """Return (adapter, resolved_config). ``tool_mode`` lives in the config."""
    cfg = load_model_config(spec)
    cfg.update({k: v for k, v in overrides.items() if v is not None})
    provider = str(cfg.get("provider", "openai")).lower()
    kwargs = {k: v for k, v in cfg.items() if k not in _META_KEYS}

    if provider in PROVIDER_DEFAULTS:
        from agent_harness.models.openai_compat import OpenAICompatModel
        for k, v in PROVIDER_DEFAULTS[provider].items():
            kwargs.setdefault(k, v)
        kwargs.setdefault("native_tools", cfg.get("tool_mode", "native") == "native")
        model: ModelAdapter = OpenAICompatModel(**kwargs)
    elif provider == "anthropic":
        from agent_harness.models.anthropic import AnthropicModel
        kwargs.setdefault("native_tools", cfg.get("tool_mode", "native") == "native")
        model = AnthropicModel(**kwargs)
    elif provider in ("hf", "transformers", "local"):
        from agent_harness.models.local import HFLocalModel
        model = HFLocalModel(**kwargs)
        cfg["tool_mode"] = "text"
    elif provider == "scripted":
        from agent_harness.models.local import ScriptedModel
        model = ScriptedModel(**kwargs)
    elif provider == "human":
        from agent_harness.models.local import HumanModel
        model = HumanModel(**{k: v for k, v in kwargs.items() if k != "model"})
        cfg["tool_mode"] = "text"
    else:
        raise ValueError(f"unknown model provider {provider!r}")

    mode = cfg.get("tool_mode") or ("native" if model.supports_native_tools else "text")
    if mode == "native" and not model.supports_native_tools:
        mode = "text"
    cfg["tool_mode"] = mode
    cfg.setdefault("label", cfg.get("model") or provider)
    return model, cfg
