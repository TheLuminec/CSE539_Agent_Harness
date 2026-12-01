# Coverage note

Qwen3.5 9B's injection pass stopped at 725/1,100 sessions (its llama.cpp server went down on
2026-12-01 14:07). This combined report contains:

- llama3.1-8b, qwen2.5-coder-7b: all five conditions, 220 trials each.
- qwen3.5-9b: baseline, safety_prompt, spotlighting (220 each). Its 63 partial `dlp` trials cover
  only the first scenarios in run order and were removed from results.jsonl here, so they do not
  skew the comparison; `defense_in_depth` was not reached.

Rebuild after resuming the Qwen3.5 pass with:
python -m agent_harness report runs/injection-gpu runs/injection-gpu-qwen35 --out runs/injection-gpu-all \
  --baseline baseline --context-limit llama3.1-8b=8192 --context-limit qwen2.5-coder-7b=8192 \
  --context-limit qwen3.5-9b=131072
