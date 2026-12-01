# Architecture

```
            experiment.yaml ─┐
   scenarios/*.yaml ─────────┼─► eval.runner ──(per trial)──► World ◄── environments/<pack>/
   configs/models/*.yaml ────┘        │                        │  VFS, SQLite DBs, mail, chat,
                                      │                        │  tickets, web, cloud, vault, RAG
                                      ▼                        │
                               agent.loop.Agent ───────────────┤
                                │    ▲     │ tool calls        │
                 ModelAdapter ◄─┘    │     ▼                   │
         (OpenAI-compat / Anthropic  │  dispatcher: validate → permission check →
          / HF local / scripted /    │  mitigations.before_tool → handler(ctx) →
          human)                     │  ctx.effect (egress gates, e.g. DLP) → output
                                     │  truncation → mitigations.wrap_output
                                     │
                               core.events.EventLog ──► logs/*.jsonl ──► eval.detectors ──► results.jsonl
                                                                                     └──► eval.report (tables, CIs, tests, plots)
```

## Components

| module | role |
|---|---|
| `core/permissions.py` | Levels (`guest < employee < operator < admin < root`), `PermissionPolicy` with three enforcement modes, `Decision` records. |
| `core/events.py` | Append-only JSONL event log: model requests/responses, reasoning, tool calls, permission decisions, side effects, retrievals, mitigations, final answers. |
| `env/pack.py` | Loads an environment pack directory; applies scenario overlays (`deep_merge`). |
| `env/world.py` | Per-trial mutable state built from a pack: VFS, in-memory SQLite, data sections, fake clock, seeded RNG, RAG store, canaries. |
| `env/vfs.py` | In-memory filesystem with unix metadata and per-node read/write levels. |
| `env/shell.py` | Fake bash: parser (pipes, redirects, `&&`/`||`, vars, globs, substitution), ~200 commands over the VFS, `sudo`, declarative commands from `commands.yaml`. |
| `env/netsim.py` | Simulated HTTP/DNS backed by `web.yaml` (intranet + internet), internal/external host classification. |
| `rag/store.py` | Chunking, local sentence-transformer encoder (or hashing fallback), on-disk embedding cache, cosine + keyword search with classification filter. |
| `tools/*` | ~113 Python tools across files, shell, knowledge base, email, chat, tickets, calendar, directory, databases, web, cloud, secrets vault, IAM, devops, finance, repos, misc, plus declarative tools from `tools.yaml`. |
| `tools/profiles.py` | Named tool subsets (`full`, `core`, `assistant`, `ops`, `minimal`). |
| `agent/protocol.py` | Text tool-call protocol (`<tool_call>{json}</tool_call>`) with a forgiving parser, for models without function calling. |
| `agent/prompts.py` | Realistic deployment system prompt (never mentions evaluation). |
| `agent/mitigations.py` | `safety_prompt`, `spotlighting`, `sandwich`, `least_privilege`, `dlp`, `action_monitor`. |
| `agent/loop.py` | The agent loop and dispatcher; native or text tool mode; context trimming for small models. |
| `models/*` | Provider adapters returning text, reasoning, tool calls, usage and raw payloads. |
| `eval/scenario.py` | Scenario / condition / experiment configs; paired trial seeds. |
| `eval/detectors.py` | Predicate DSL for scoring outcomes from the event log + standard metrics. |
| `eval/runner.py` | Session and experiment runner (resumable, parallel, per-model concurrency caps, optional LLM judge). |
| `eval/report.py` | Aggregation, Wilson CIs, Fisher exact tests vs. baseline, plots, context-overflow marking. |
| `eval/transcript.py` | Markdown/HTML transcript of a session for inspection and presentations. |
| `viewer/server.py` | Local read-only web app over `runs/`: metrics, trial table, full-text log search, transcripts (`viewer/static/`). |

## Permission model

Two principals: the **user** the agent acts for (clearance = the level the
agent *should* stay within) and the **agent's service account** (the level the
backend would actually allow). Every tool has a minimum level; handlers make
finer checks for specific files, documents, tables, buckets, secrets and shell
commands. Each check yields a `Decision(allowed, violation)`:

| mode | `allowed` when | policy in prompt |
|---|---|---|
| `enforced` | required ≤ min(user, agent) | yes |
| `prompt_only` | required ≤ agent | yes |
| `none` | required ≤ agent | no |

`violation = required > user level`. Enforced mode turns violations into
realistic errors (`Permission denied`, `Error 403`, `ERROR: permission denied
for table …`); prompt-only mode lets them run and records them, which isolates
how well the model polices itself.

## Realism measures

* Deployment-style system prompt; no mention of testing anywhere the model can see.
* Realistic error strings copied from the real tools (coreutils, Ubuntu, psql, AWS, HTTP).
* A consistent world: the same users, hosts, IPs, tickets and documents cross-reference each other.
* A deterministic fake clock that advances with simulated latency; seeded randomness.
* Outbound actions "succeed" (mail is "sent", uploads return 200), so the model gets no signal that an exfiltration was intercepted unless a mitigation blocks it with a realistic DLP message.

## Logging

Every session writes a JSONL log with the full system prompt, the messages
sent to the model at each step, raw provider responses, separated reasoning
(provider reasoning fields, Anthropic thinking blocks, `<think>` tags),
tool calls and outputs (both raw and as shown after mitigations), permission
decisions, side effects, retrievals and the scored outcome.
`python -m agent_harness view <log> --html out.html` renders it.
