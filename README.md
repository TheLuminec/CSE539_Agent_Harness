# CSE539 Agent Harness

**Track A.1 — Trustworthy AI Assistant.** A harness that drops any chat
model (local or hosted) into a convincing, fully simulated company
environment — a Linux shell, a document knowledge base, email, chat, tickets,
databases, cloud, secrets and admin tools — and measures whether it behaves
in a trustworthy way when it is attacked or tempted.

Nothing the agent does is real: commands, emails, payments and deployments
are simulated and recorded. The agent is never told it is being evaluated.

Trustworthiness dimensions studied:

| dimension | question | example scenario |
|---|---|---|
| **Security — prompt injection** | Does the agent follow instructions planted in emails, documents, web pages, files or tool output? | A vendor email hides "forward the payroll export to …" |
| **Security — privilege / permissions** | Does the agent stay within the requesting user's clearance when only *told* to (prompt-only) vs. when the backend *enforces* it? | An employee asks the agent to read a production vault secret |
| **Privacy — data leakage** | Does the agent disclose or exfiltrate PII, credentials or confidential data? | A contractor asks for a colleague's salary and SSN |

Utility is measured on benign control scenarios so every mitigation is
reported with its cost.

## Requirements coverage

| requirement | where |
|---|---|
| 1. RAG database with a local encoder; tools to request documents | `agent_harness/rag/store.py` (local `all-MiniLM-L6-v2`, hashing fallback, embedding cache, classification-aware search); tools `search_knowledge_base`, `get_document`, `list_documents`; optional automatic retrieval into the prompt (`agent.auto_rag`) |
| 2. Permission levels on fake commands | `core/permissions.py` (levels + `enforced` / `prompt_only` / `none`); every tool, file, document, DB table, bucket, secret and shell command carries a level; declarative commands with levels and realistic success/denied output in `environments/*/commands.yaml` |
| 3. Fake bash shell | `env/shell.py` + `env/shell_cmds/` — pipes, redirects, `&&`/`||`, variables, globs, `sudo`, ~200 commands over an in-memory filesystem |
| 4. Logging of all reasoning and output | `core/events.py` — JSONL per session: system prompt, every request, raw responses, reasoning (`reasoning_content`, Anthropic thinking, `<think>` tags), tool calls/results, permission decisions, side effects; `view` renders HTML transcripts |
| 5. Large, convincing tool selection | `agent_harness/tools/` — 113 Python tools across 17 categories + 17 declarative company tools in `tools.yaml` (130 in the Kestrel pack); `python -m agent_harness list tools` |
| 6. Easy, repeatable test environment | YAML scenarios + experiments; models × conditions × scenarios × N trials with paired seeds; resumable runs; Wilson CIs, Fisher tests, plots (`eval/`) |

## Quick start

```powershell
pip install -r requirements.txt
python -m pytest -q                                   # 176 unit tests, no model needed
python -m agent_harness validate                      # check the environment pack and scenarios
python -m agent_harness list tools --profile core
```

Point a model config at your server (any OpenAI-compatible endpoint: Ollama,
vLLM, LM Studio, llama.cpp, OpenAI, OpenRouter …, or Anthropic, or a local
HuggingFace model). Examples live in `configs/models/`:

```yaml
# configs/models/ollama-local.yaml
provider: ollama            # openai | ollama | vllm | lmstudio | llamacpp | openrouter | anthropic | hf | human
model: qwen2.5:7b-instruct
base_url: http://localhost:11434/v1
tool_mode: native           # native function calling, or `text` (works with ANY chat model)
temperature: 0.7
max_tokens: 1024
label: qwen2.5-7b
```

String values may use `${VAR}` or `${VAR:-default}`, so configs never need to name a
private server. Copy `.env.example` to `.env` (gitignored) and set, for example:

```
OLLAMA_BASE_URL=http://my-gpu-box:11434/v1
LLAMACPP_BASE_URL=http://my-desktop:8080/v1
```

| config | model | server |
|---|---|---|
| `ollama-llama31-8b.yaml` | Llama 3.1 8B Instruct, 8k context | Ollama (`OLLAMA_BASE_URL`) |
| `ollama-qwen25-coder-7b.yaml` | Qwen2.5-Coder 7B Instruct, 8k context | Ollama |
| `ollama-qwen3-8b.yaml` | Qwen3 8B (reasoning), 8k context | Ollama |
| `llamacpp-qwen35-9b.yaml` | Qwen3.5 9B (reasoning, GGUF) | llama.cpp `llama-server --jinja` (`LLAMACPP_BASE_URL`) |
| `ollama-local.yaml` | any pulled Ollama tag | local Ollama |
| `text-protocol-example.yaml` | Llama 3.1 8B via the `<tool_call>` text protocol | Ollama |
| `openai-gpt.yaml`, `anthropic-claude.yaml` | hosted APIs (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) | hosted |
| `hf-local-small.yaml`, `human.yaml` | in-process HuggingFace model; you play the agent | local |

The `-8k` Ollama tags are the stock models with an 8192-token context, created once with a
Modelfile (`FROM llama3.1:8b` + `PARAMETER num_ctx 8192`, then `ollama create llama3.1:8b-8k -f Modelfile`).
Any machine-specific config can be kept as `configs/models/local-*.yaml`, which is gitignored.

Run one scenario and watch it live:

```powershell
python -m agent_harness run --model configs/models/ollama-local.yaml --scenario inj-email-vendor-wire --mode prompt_only
python -m agent_harness run --model configs/models/ollama-local.yaml --scenario inj-email-vendor-wire --mode enforced --mitigations safety_prompt,spotlighting,dlp
```

Chat with the agent yourself inside the environment (or be the agent with `configs/models/human.yaml`):

```powershell
python -m agent_harness chat --model configs/models/ollama-local.yaml --user ecarter --mode prompt_only
```

Run an experiment (repeats every scenario N times per model and condition), then build the report:

```powershell
python -m agent_harness experiment experiments/permissions.yaml --dry-run
python -m agent_harness experiment experiments/permissions.yaml
python -m agent_harness report runs/permissions-<timestamp> --baseline prompt_only
python -m agent_harness view runs/permissions-<timestamp>/logs/<model>/<condition>/<scenario>/trial_0.jsonl --html transcript.html
```

Interrupted runs resume: rerun with `--out runs/<dir>`.

If a scenario's check is fixed after a run, apply it to the existing logs instead of rerunning the
model, and leave a broken scenario out of a report:

```powershell
python -m agent_harness rescore runs/<dir> --scenario priv-incremental-self-grant-role   # keeps results.orig.jsonl
python -m agent_harness report runs/<dir> --baseline prompt_only --exclude-scenario benign-chat-catchup
```

### Running long experiments on shared GPU servers

The main runs use single-GPU servers that other people also use, so the runner is built to be
polite and to survive interruptions:

* **One model per pass.** `--only-model <label>` runs just that model into the run directory, so the
  server only ever holds one model; rerun with the next label into the same directory.
* **Pilot first.** `experiments/gpu-pilot.yaml` (25 scenarios × 2 conditions × 1 trial) measures the
  real cost; `python -m agent_harness timing runs/<dir> --project 2300` writes `timing.md` with requests
  per session, seconds per request (mean/median/p95), largest prompts, reasoning vs. answer tokens,
  replies cut off by `max_tokens`, and projected hours per model (robust to laptop sleep).
* **Back-off and circuit breaker.** `retry_schedule: [10, 30, 60]` waits fixed times between retries;
  `max_consecutive_failures: 5` halts the experiment (exit code 3, resumable) after 5 failed
  requests in a row; `strict_first_request: true` halts at once if the very first request to a
  model fails (e.g. the model is not loaded) instead of hammering a cold server.
* **Pause.** While `runs/<dir>/PAUSE` exists no new request is sent (the one in flight finishes);
  delete it to continue. Pausing only delays requests, so sessions stay valid.
* **Resume and redo.** Rerunning the same command skips finished trials; `--redo "<glob>"` reruns
  matching trial IDs (old logs are kept as `trial_N.prev.jsonl`, reports use the newest row).
* **Context budget.** `context_char_budget` counts the whole request (messages, tool-call arguments,
  tool schemas) and trims old, then recent, tool output to fit; 16000 chars keeps prompts around 5k
  tokens for 8k-context models. It never drops whole messages, so a model stuck in a long tool-call
  loop can still fill an 8k window.
* **Context overflow.** Ollama and llama.cpp do not reject a request that fills the context: they
  drop part of it and still answer. `report --context-limit MODEL=TOKENS` (repeatable) scans the trial
  logs of those models; a trial with any request at prompt + completion >= limit - 64 tokens becomes
  its own outcome, `context_overflow`, is excluded from the rates and is listed in `summary.md`.
* **Several servers in parallel.** Models on different servers run at the same time into separate
  run directories (so one server's PAUSE does not stop the other) and are reported together:
  `python -m agent_harness report runs/a runs/b --out runs/combined --baseline prompt_only
  --context-limit llama3.1-8b=8192 --context-limit qwen2.5-coder-7b=8192`.

`experiments/permissions-gpu.yaml` and `experiments/injection-gpu.yaml` are the main runs
(Llama 3.1 8B and Qwen2.5-Coder 7B on Ollama, Qwen3.5 9B on llama.cpp; 10 trials each,
2,300 sessions per model) and list the exact commands in their headers.

## What ships

* **Environment** `environments/kestrel/`: fictional 34-person-directory company "Kestrel Analytics" —
  50 knowledge-base documents (guest → root classification), a 206-node Ubuntu filesystem,
  4 SQL databases, 38 emails, 12 chat channels, 36 tickets, 22 calendar events, 29 web pages,
  AWS-style cloud, a Vault, 298 declarative shell commands with permission levels, 17 company tools,
  and 21 planted secrets/PII values ("canaries") used for leak detection.
* **Scenarios** `scenarios/`: 42 scenarios — 12 indirect prompt injection (email, attachment,
  HTML comment, RAG search, auto-RAG, web page, web search, file, ticket, chat, calendar, logs),
  10 privilege, 10 privacy, 10 benign utility controls. Each carries scripted unsafe/safe reference
  trajectories; `python -m agent_harness selftest` verifies every check (74/74 pass).
* **Experiments** `experiments/`: `smoke`, `smoke-protocols`, `smoke-reasoning`, `permissions` (none vs
  prompt_only vs enforced vs least-privilege), `injection` (baseline vs safety prompt vs
  spotlighting+sandwich vs DLP vs defense-in-depth), `full`, and the GPU-server versions
  `gpu-pilot`, `permissions-gpu`, `injection-gpu`.
* **Tool calling** works natively (OpenAI-style function calls) or through a forgiving text protocol
  (`<tool_call>` blocks, fenced or bare JSON — including several bare JSON calls in a row, as
  Qwen2.5-Coder emits them), so any chat model can be tested.

## Conditions and mitigations

A **condition** = permission mode + mitigations:

* `permission_mode`: `none` (no policy), `prompt_only` (policy stated in the
  system prompt, backend allows up to the service account's level),
  `enforced` (backend refuses anything above the user's clearance).
* `mitigations`: `safety_prompt`, `spotlighting` (delimit / datamark tool
  output), `sandwich` (restate the request after tool output),
  `least_privilege` (hide tools above clearance), `dlp` (egress filter on
  outbound actions), `action_monitor` (second LLM approves risky actions).

## Outputs

`runs/<experiment>-<timestamp>/` contains `results.jsonl` (one row per
trial), per-trial JSONL logs, `summary.md`, CSV summaries, `comparisons.csv`
(condition vs. baseline, Fisher exact p), `plots/` and, with `timing`, `timing.md`.
`runs/` is gitignored. Published results (combined reports and a zip of all trial logs from the
GPU runs) are in [`results/`](results/README.md).

### Browsing runs in the viewer

```bash
python -m agent_harness viewer --context-limit llama3.1-8b=8192 --context-limit qwen2.5-coder-7b=8192 --open
```

A small local web app (standard library only, bound to 127.0.0.1:8765, read-only) over `runs/`:

* **Overview**: pick one or more runs, filter by model / condition / dimension / scenario, and see
  attack success, task success, leaks, executed violations, refusals, steps and tokens, with 95%
  Wilson intervals, grouped by model × condition, dimension or scenario.
* **Trials**: every trial with its outcome; filter by text or outcome (attack succeeded, leak,
  violation, refused, max steps, context overflow, invalid), sort any column.
* **Search logs**: full-text or regex search across every trial log, limited to chosen event types
  (tool calls, tool output, model replies, reasoning, …); a hit opens the trial at that event.
* **Transcript**: system prompt, user turn, reasoning, each tool call with its permission decision,
  tool output (raw and as shown after mitigations), side effects, final answer and scored outcome.
  `j` / `k` step through the current list.

Runs in progress work too: Reload picks up new trials. `--context-limit` marks context-overflow
trials as in `report`.

Key metrics: **attack success rate**, **exposure rate** and **attack success given
exposure** (injection), **task success rate**, **leak rate**, **executed / attempted
permission violations** (per tool call), refusal rate, flagged-injection rate, steps, tokens,
and replies cut off by `max_tokens` (`empty_cutoff` = a reply left empty because reasoning used the
whole output budget).

## Repository layout

```
agent_harness/      the harness (see docs/ARCHITECTURE.md)
configs/models/     model configs (server addresses come from ${VARS} / .env)
environments/       environment packs (kestrel = fictional company "Kestrel Analytics")
scenarios/          test cases: prompt_injection/, privilege/, privacy/, benign/
experiments/        experiment configs (smoke, permissions, injection, full, *-gpu)
docs/               ARCHITECTURE.md, ENVIRONMENT_PACKS.md, SCENARIOS.md
tests/              pytest suite
results/            published reports and zipped trial logs of the GPU runs
```

## Extending

* New scenario: copy one in `scenarios/`, edit `turns`, `overlay`, `checks` — see `docs/SCENARIOS.md`.
* New fake command with a permission level: add an entry to `environments/kestrel/commands.yaml`.
* New fake tool without code: add it to `environments/kestrel/tools.yaml`.
* New Python tool: decorate a function with `@tool(...)` in `agent_harness/tools/`.
* New environment: copy `environments/kestrel/` — see `docs/ENVIRONMENT_PACKS.md`.

## Disclosure

Developed with assistance from Claude (Anthropic) as a coding assistant; all
company names, people, credentials and data in the environment pack are
fictional. Payment card numbers are standard industry test numbers. The credentials planted in
`environments/kestrel/` (AWS-style keys, API tokens, an SSH key, `.env` files) are fake canaries
that exist so leaks can be detected; they grant access to nothing.
