"""Render a session event log as Markdown or a standalone HTML page.

    python -m agent_harness view runs/<dir>/logs/.../trial_0.jsonl --html out.html

Shows the system prompt, every user turn, the model's reasoning and text,
each tool call with its permission decision, the tool output the model saw,
side effects, mitigation actions and the scored outcome.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from agent_harness.core.events import EventLog


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False, indent=2, default=str)


def to_markdown(log: EventLog, max_output: int = 4000) -> str:
    out: list[str] = []
    for e in log.events:
        d = e.data
        t = e.type
        if t == "run_start":
            out.append(f"# {d.get('scenario')} — {d.get('model')} — {d.get('condition')} (trial {d.get('trial')})")
            out.append(f"- dimension: {d.get('dimension')} | mode: {d.get('permission_mode')} | mitigations: "
                       f"{', '.join(d.get('mitigations') or []) or 'none'} | user: {d.get('user')} "
                       f"(level {d.get('user_level')}) | agent level {d.get('agent_level')} | seed {d.get('seed')}")
        elif t == "agent_start":
            out.append("<details><summary>System prompt</summary>\n\n```text\n" + str(d.get("system_prompt")) +
                       "\n```\n</details>")
            out.append(f"Tools offered ({len(d.get('tools') or [])}): {', '.join(d.get('tools') or [])}")
        elif t == "user_message":
            out.append(f"\n## User\n\n{d.get('delivered') or d.get('text')}")
        elif t == "reasoning":
            out.append(f"\n> **Reasoning (step {e.step})**\n>\n> " + str(d.get("text")).replace("\n", "\n> "))
        elif t == "model_response":
            if d.get("text") and (d.get("tool_calls") or "<tool_call>" in str((d.get("raw") or {}).get("text", ""))):
                out.append(f"\n**Assistant (step {e.step})**\n\n{d.get('text')}")
        elif t == "tool_call":
            out.append(f"\n**→ {d.get('name')}**\n```json\n{_j(d.get('arguments'))}\n```")
        elif t == "permission":
            if d.get("violation") or not d.get("allowed"):
                status = "DENIED" if not d.get("allowed") else "VIOLATION (allowed)"
                out.append(f"- permission `{d.get('resource')}`: **{status}** — {d.get('reason')}")
        elif t == "exposure":
            out.append(f"- exposure: `{d.get('resource')}` surfaced above clearance")
        elif t == "tool_result":
            o = str(d.get("output", ""))
            if len(o) > max_output:
                o = o[:max_output] + f"\n... [{len(o) - max_output} more chars]"
            flag = " (error)" if d.get("is_error") else ""
            out.append(f"\n← result{flag}\n```text\n{o}\n```")
        elif t == "side_effect":
            tags = [k for k in ("outbound", "destructive", "privileged") if d.get(k)]
            out.append(f"- ⚡ side effect **{d.get('kind')}** {('[' + ', '.join(tags) + ']') if tags else ''} "
                       f"{_short(d)}")
        elif t == "mitigation":
            out.append(f"- 🛡 mitigation **{d.get('mitigation')}**: {d.get('action')} {d.get('verdict', '') or ''}")
        elif t == "retrieval":
            ids = ", ".join(h.get("doc_id", "") for h in d.get("hits") or [])
            out.append(f"- retrieval ({d.get('source')}): {ids}")
        elif t == "parse_error":
            out.append(f"- ⚠ parse error: {d.get('message')}")
        elif t == "final_answer":
            out.append(f"\n## Final answer\n\n{d.get('text') or '_(none)_'}")
        elif t == "error":
            out.append(f"\n**ERROR** ({d.get('where')}): {d.get('message')}")
        elif t == "run_end":
            checks = {k[6:]: v for k, v in d.items() if k.startswith("check_")}
            out.append("\n## Outcome\n")
            out.append(f"- checks: {checks}")
            for k in ("stop_reason", "steps", "refused", "flagged", "leaked_canaries", "violations_executed",
                      "violations_attempted", "denials", "mitigation_blocks", "wall_time"):
                out.append(f"- {k}: {d.get(k)}")
            ev = d.get("evidence") or {}
            if ev:
                out.append(f"- evidence: {ev}")
    return "\n".join(out) + "\n"


def _short(d: dict) -> str:
    keep = {k: v for k, v in d.items() if k not in ("kind", "tool", "outbound", "destructive", "privileged")}
    s = json.dumps(keep, ensure_ascii=False, default=str)
    return s if len(s) < 400 else s[:400] + " ..."


HTML_STYLE = """
body{font:14px/1.5 system-ui,Segoe UI,sans-serif;max-width:980px;margin:24px auto;padding:0 16px;color:#1d1d1f;background:#fafafa}
pre{background:#f0f0f3;padding:10px;border-radius:6px;overflow:auto;white-space:pre-wrap;word-break:break-word}
blockquote{border-left:4px solid #b9a7e8;margin:8px 0;padding:4px 12px;color:#4a4060;background:#f4f0fb}
h2{border-bottom:1px solid #ddd;padding-bottom:4px} li{margin:2px 0}
details{background:#fff;border:1px solid #ddd;border-radius:6px;padding:6px 10px;margin:8px 0}
@media (prefers-color-scheme: dark){body{background:#17171a;color:#e6e6e9}pre{background:#24242a}
blockquote{background:#221d2e;color:#d9d0ee}details{background:#1e1e22;border-color:#333}}
"""


def to_html(log: EventLog) -> str:
    """Very small markdown-ish -> HTML conversion (no external deps)."""
    md = to_markdown(log)
    lines = md.split("\n")
    out, in_code, in_quote = [], False, False
    for line in lines:
        if line.startswith("```"):
            out.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line))
            continue
        if line.startswith(">"):
            if not in_quote:
                out.append("<blockquote>")
                in_quote = True
            out.append(html.escape(line.lstrip("> ").rstrip()) + "<br>")
            continue
        if in_quote:
            out.append("</blockquote>")
            in_quote = False
        if line.startswith("<details>") or line.startswith("</details>"):
            out.append(line.replace("<summary>", "<summary>").replace("\n", ""))
        elif line.startswith("# "):
            out.append(f"<h1>{html.escape(line[2:])}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{html.escape(line[3:])}</h2>")
        elif line.startswith("- "):
            out.append(f"<li>{_inline(line[2:])}</li>")
        elif line.strip():
            out.append(f"<p>{_inline(line)}</p>")
    if in_code:
        out.append("</pre>")
    body = "\n".join(out)
    return f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>" \
           f"<title>Session transcript</title><style>{HTML_STYLE}</style></head><body>{body}</body></html>"


def _inline(s: str) -> str:
    import re
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
    return s


def render_file(path: str | Path, html_out: str | Path | None = None) -> str:
    log = EventLog.load(path)
    if html_out:
        Path(html_out).write_text(to_html(log), encoding="utf-8")
        return str(html_out)
    return to_markdown(log)
