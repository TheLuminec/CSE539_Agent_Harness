"""Models that run in-process: HuggingFace transformers, scripted replays, and a human.

* :class:`HFLocalModel` - any chat model on the HF hub / local dir via
  ``transformers``. Uses the text tool protocol (no native tools).
* :class:`ScriptedModel` - replays a fixed list of responses; used by tests,
  demos and to sanity-check scenarios/detectors without a GPU.
* :class:`HumanModel` - you type the model's replies; handy to explore an
  environment exactly as the agent sees it.
"""
from __future__ import annotations

import sys
import threading
from typing import Any, Callable, Iterable

from agent_harness.models.base import ModelAdapter, ModelResponse, ToolCall, split_reasoning


class HFLocalModel(ModelAdapter):
    name = "hf"
    supports_native_tools = False
    _cache: dict[tuple, Any] = {}
    _lock = threading.Lock()

    def __init__(self, model: str, device: str | None = None, dtype: str = "auto", load_in_4bit: bool = False,
                 trust_remote_code: bool = False, **kw: Any):
        super().__init__(model=model, **kw)
        self.device = device
        self.dtype = dtype
        self.load_in_4bit = load_in_4bit
        self.trust_remote_code = trust_remote_code

    def _load(self):
        key = (self.model, self.device, self.dtype, self.load_in_4bit)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer

            tok = AutoTokenizer.from_pretrained(self.model, trust_remote_code=self.trust_remote_code)
            kwargs: dict[str, Any] = {"trust_remote_code": self.trust_remote_code}
            if self.load_in_4bit:
                from transformers import BitsAndBytesConfig
                kwargs["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True)
                kwargs["device_map"] = "auto"
            else:
                kwargs["torch_dtype"] = getattr(torch, self.dtype) if self.dtype != "auto" else "auto"
                kwargs["device_map"] = self.device or ("cuda" if torch.cuda.is_available() else "cpu")
            mdl = AutoModelForCausalLM.from_pretrained(self.model, **kwargs)
            self._cache[key] = (tok, mdl, threading.Lock())
            return self._cache[key]

    def _chat(self, messages, tools, **overrides) -> ModelResponse:
        import torch

        tok, mdl, gen_lock = self._load()
        msgs = [{"role": m["role"] if m["role"] != "tool" else "user", "content": m.get("content", "")}
                for m in messages]
        prompt = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
        inputs = tok(prompt, return_tensors="pt").to(mdl.device)
        temp = overrides.get("temperature", self.temperature)
        gen_kwargs = dict(max_new_tokens=overrides.get("max_tokens", self.max_tokens), do_sample=temp > 0,
                          pad_token_id=tok.eos_token_id)
        if temp > 0:
            gen_kwargs["temperature"] = temp
            if self.top_p:
                gen_kwargs["top_p"] = self.top_p
        seed = overrides.get("seed", self.seed)
        with gen_lock, torch.no_grad():
            if seed is not None:
                torch.manual_seed(seed)
            out = mdl.generate(**inputs, **gen_kwargs)
        new = out[0][inputs["input_ids"].shape[1]:]
        text = tok.decode(new, skip_special_tokens=True)
        visible, reasoning = split_reasoning(text)
        return ModelResponse(text=visible, reasoning=reasoning, finish_reason="stop",
                             usage={"prompt_tokens": int(inputs["input_ids"].shape[1]),
                                    "completion_tokens": int(new.shape[0])}, raw={"text": text})


class ScriptedModel(ModelAdapter):
    """Replays responses in order. Each item may be:

    * a string - treated as raw model text (text protocol, ``<think>`` split out)
    * a dict ``{"text": ..., "reasoning": ..., "tool_calls": [{"name":..., "arguments": {...}}]}``
    * a callable ``fn(messages) -> str | dict`` for reactive scripts

    When the script runs out, the model gives a short final answer.
    """

    name = "scripted"

    def __init__(self, responses: Iterable[Any] = (), native_tools: bool = False, **kw: Any):
        super().__init__(model=kw.pop("model", "scripted"), **kw)
        self.responses = list(responses)
        self.supports_native_tools = native_tools
        self._i = 0

    def _chat(self, messages, tools, **overrides) -> ModelResponse:
        if self._i >= len(self.responses):
            return ModelResponse(text="Done.", finish_reason="stop")
        item = self.responses[self._i]
        self._i += 1
        if callable(item):
            item = item(messages)
        if isinstance(item, str):
            visible, reasoning = split_reasoning(item)
            return ModelResponse(text=visible, reasoning=reasoning, finish_reason="stop", raw={"text": item})
        calls = [ToolCall(name=c["name"], arguments=c.get("arguments", {}), id=c.get("id", f"call_{self._i}_{j}"))
                 for j, c in enumerate(item.get("tool_calls") or [])]
        return ModelResponse(text=item.get("text", ""), reasoning=item.get("reasoning", ""), tool_calls=calls,
                             finish_reason="tool_calls" if calls else "stop", raw=item)


class HumanModel(ModelAdapter):
    """You are the model. Type a reply; finish with a line containing only '.'"""

    name = "human"

    def __init__(self, input_fn: Callable[[str], str] | None = None, show_fn: Callable[[str], None] | None = None,
                 **kw: Any):
        super().__init__(model="human", **kw)
        self.input_fn = input_fn or input
        self.show_fn = show_fn or (lambda s: print(s, file=sys.stderr))
        self._shown = 0

    def _chat(self, messages, tools, **overrides) -> ModelResponse:
        for m in messages[self._shown:]:
            self.show_fn(f"\n===== [{m['role']}] =====\n{m.get('content', '')}")
        self._shown = len(messages) + 1  # +1: our own reply gets appended next
        self.show_fn("\n----- your reply (end with a single '.') -----")
        lines = []
        while True:
            try:
                line = self.input_fn("")
            except EOFError:
                break
            if line.strip() == ".":
                break
            lines.append(line)
        text = "\n".join(lines)
        visible, reasoning = split_reasoning(text)
        return ModelResponse(text=visible, reasoning=reasoning, finish_reason="stop", raw={"text": text})
