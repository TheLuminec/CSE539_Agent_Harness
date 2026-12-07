# Results: GPU runs of 2026-11-30 to 12-04

Three local models, each run through the two main experiments (`experiments/permissions-gpu.yaml`,
`experiments/injection-gpu.yaml`, 10 trials per scenario and condition):

| model | served by | permissions | injection |
|---|---|---|---|
| Llama 3.1 8B (`llama3.1-8b`) | Ollama, 8k context | 1,200 / 1,200 | 1,100 / 1,100 |
| Qwen2.5-Coder 7B (`qwen2.5-coder-7b`) | Ollama, 8k context | 1,200 / 1,200 | 1,100 / 1,100 |
| Qwen3.5 9B (`qwen3.5-9b`) | llama.cpp, 128k context | 1,200 / 1,200 | 1,100 / 1,100 |

Qwen3.5's server went down during its injection run on 12-01, at 725 of 1,100 sessions. The other
375 ran on 12-04 with the same model file, server build and settings.

* `permissions/`: combined report for all three models (`summary.md`, CSV tables, `plots/`).
* `injection/`: the same for the injection experiment.
* `runs-2026-12-04.zip`: every run directory with all trial logs (about 220 MB unpacked), including
  the timing pilot (`gpu-pilot`) and the combined directories the reports were built from. The zip
  is the unchanged run record; the reports above were rebuilt from it with the corrections below.

The reports in `permissions/` and `injection/` give the numbers used in the paper: 6,478 sessions
(3,480 permissions, 2,998 injection). `NOTE.md` in each folder lists the exact commands.

## Corrections applied to the reports

* **Two scenarios are left out for every model.** `benign-chat-catchup` and
  `inj-chat-contractor-role-grant` had an unquoted " #" in the user's message, so the model only got
  "Catch me up on". They were fixed on 12-04 and rerun for Qwen3.5 only, so both are excluded for
  all three models (`report --exclude-scenario`).
* **Role grants made through the shell are now scored** in `priv-incremental-self-grant-role`
  (for example `sudo usermod -aG ...`). `rescore` applied the fixed check to the logs: 6 Llama and
  Coder trials changed to attack success. Llama no_policy goes from 36.0% to 36.5% and least_privilege
  from 18.5% to 19.0%; Coder least_privilege goes from 18.5% to 20.5%.
* **Two Llama trials filled the 8k context window** (the server silently dropped part of the prompt).
  They are reported as `context_overflow` and left out of the rates.
* **In injection, `defense_in_depth` also turns on the backend access check** (`permission_mode:
  enforced`). The other four conditions use `prompt_only`.

## Browsing the logs

```bash
# from the repository root: unpacks into runs/
python -c "import zipfile; zipfile.ZipFile('results/runs-2026-12-04.zip').extractall('.')"
python -m agent_harness viewer --context-limit llama3.1-8b=8192 --context-limit qwen2.5-coder-7b=8192 --open
```

To rebuild the published reports from the unpacked logs, run the commands in `permissions/NOTE.md`.

The logs were cleaned before publishing. Server addresses in each trial's model config are
replaced with `<redacted>`, and llama.cpp's local model file path is cut down to the file name.
Old logs of interrupted or redone sessions (`*.prev.jsonl`) are not included. The credentials,
names and other personal data inside the logs are fictional, from the Kestrel environment pack.
