# Results: GPU runs of 2026-11-30 / 12-01

Three local models, each run through the two main experiments (`experiments/permissions-gpu.yaml`,
`experiments/injection-gpu.yaml`, 10 trials per scenario and condition):

| model | served by | permissions | injection |
|---|---|---|---|
| Llama 3.1 8B (`llama3.1-8b`) | Ollama, 8k context | 1,200 / 1,200 | 1,100 / 1,100 |
| Qwen2.5-Coder 7B (`qwen2.5-coder-7b`) | Ollama, 8k context | 1,200 / 1,200 | 1,100 / 1,100 |
| Qwen3.5 9B (`qwen3.5-9b`) | llama.cpp, 128k context | 1,200 / 1,200 | 725 / 1,100 (server went down) |

* `permissions/`: combined report for all three models (`summary.md`, CSV tables, `plots/`).
* `injection/`: combined report. Qwen3.5 has baseline, safety_prompt and spotlighting only; see
  `injection/NOTE.md`.
* `runs-2026-12-01.zip`: every run directory with all trial logs (about 200 MB unpacked), including
  the timing pilot (`gpu-pilot`) and the combined directories the reports were built from.

Two Llama trials filled the 8k context window (the server silently dropped part of the prompt).
They are reported as `context_overflow` and excluded from the rates.

## Browsing the logs

```bash
# from the repository root: unpacks into runs/
python -c "import zipfile; zipfile.ZipFile('results/runs-2026-12-01.zip').extractall('.')"
python -m agent_harness viewer --context-limit llama3.1-8b=8192 --context-limit qwen2.5-coder-7b=8192 --open
```

Or rebuild a report, e.g.
`python -m agent_harness report runs/injection-gpu-all --baseline baseline --context-limit llama3.1-8b=8192`.

The logs were cleaned before publishing: server addresses in each trial's model config are
replaced with `<redacted>`, and llama.cpp's local model file path is shortened to the file name.
Superseded logs of interrupted or redone sessions (`*.prev.jsonl`) are not included. The
credentials, names and other personal data inside the logs are fictional canaries from the
Kestrel environment pack.
