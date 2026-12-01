/* Run Viewer: overview metrics, trial table, log search and transcripts. No dependencies. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get(k, d) { try { const v = localStorage.getItem("rv:" + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("rv:" + k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};

const S = {
  runs: [], selected: store.get("runs", null), trials: [], filters: {}, contextLimits: {},
  trialSort: { key: "trial_id", asc: true }, trialPage: 0, pageSize: 100,
  groupSort: { key: null, asc: true }, list: [], current: null, search: null,
};
const FILTER_KEYS = ["model", "condition", "dimension", "scenario"];
const SEARCH_TYPES = [["user_message", "user"], ["reasoning", "reasoning"], ["model_response", "model reply"],
  ["tool_call", "tool call"], ["tool_result", "tool output"], ["final_answer", "final answer"],
  ["side_effect", "side effect"], ["permission", "permission"], ["mitigation", "mitigation"], ["error", "error"]];

async function api(path) {
  const r = await fetch(path);
  const j = await r.json().catch(() => ({ error: r.statusText }));
  if (!r.ok || j.error) throw new Error(j.error || r.statusText);
  return j;
}
const runQS = () => S.selected.map((r) => "run=" + encodeURIComponent(r)).join("&");
function status(msg) { $("#status").textContent = msg; }

/* ------------------------------------------------------------------ loading */
async function loadRuns() {
  const j = await api("/api/runs");
  S.runs = j.runs; S.contextLimits = j.context_limits || {};
  const names = S.runs.map((r) => r.name);
  if (!S.selected) {  // default: the full runs, skipping smoke tests, pilots and ad-hoc runs
    const big = S.runs.filter((r) => !/smoke|pilot|adhoc|check/.test(r.name) && r.trials >= 50).map((r) => r.name);
    S.selected = big.length ? big : names.slice(-1);
  }
  S.selected = S.selected.filter((n) => names.includes(n));
  renderRunList();
}

async function loadTrials() {
  if (!S.selected.length) { S.trials = []; refresh(); status("No run selected."); return; }
  status("Loading trials…");
  const t0 = performance.now();
  const j = await api("/api/trials?" + runQS());
  S.trials = j.trials;
  const lim = Object.entries(S.contextLimits).map(([m, t]) => `${m} ${t}`).join(", ");
  status(`${S.trials.length.toLocaleString()} trials from ${S.selected.length} run(s) · ${Math.round(performance.now() - t0)} ms`
    + (lim ? ` · context limits: ${lim}` : ""));
  refresh();
}

function renderRunList() {
  const now = Date.now() / 1000;
  $("#runlist").innerHTML = S.runs.map((r) => `
    <label><input type="checkbox" value="${esc(r.name)}" ${S.selected.includes(r.name) ? "checked" : ""}>
      <span><b>${esc(r.name)}</b>${r.experiment && r.experiment !== r.name ? ` <span class="meta">(${esc(r.experiment)})</span>` : ""}
        <br><span class="meta">${esc(r.models.join(", "))}</span></span>
      <span class="meta">${r.trials.toLocaleString()} trials<br>${now - r.updated < 300 ? '<span class="live">● writing</span>' : esc(ago(now - r.updated))}${r.paused ? ' <span class="pill warn">paused</span>' : ""}</span>
    </label>`).join("") || '<div class="empty">No runs with a results.jsonl found.</div>';
  $$("#runlist input").forEach((cb) => cb.addEventListener("change", () => {
    S.selected = $$("#runlist input:checked").map((x) => x.value);
    store.set("runs", S.selected); updateRunSummary(); loadTrials().catch(showErr);
  }));
  updateRunSummary();
}
function updateRunSummary() {
  $("#runsummary").textContent = S.selected.length === 1 ? S.selected[0] : `${S.selected.length} runs selected`;
}
function ago(s) {
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

/* ------------------------------------------------------------------ filters */
function filtered() {
  return S.trials.filter((t) => FILTER_KEYS.every((k) => !S.filters[k] || String(t[k]) === S.filters[k]));
}
function renderFilters() {
  for (const k of FILTER_KEYS) {
    const sel = $(`select[data-f="${k}"]`);
    const others = S.trials.filter((t) => FILTER_KEYS.every((o) => o === k || !S.filters[o] || String(t[o]) === S.filters[o]));
    const vals = [...new Set(others.map((t) => t[k]).filter((v) => v != null))].map(String).sort();
    if (S.filters[k] && !vals.includes(S.filters[k])) vals.unshift(S.filters[k]);
    sel.innerHTML = `<option value="">all (${vals.length})</option>` + vals.map((v) => `<option ${v === S.filters[k] ? "selected" : ""}>${esc(v)}</option>`).join("");
  }
}

/* ------------------------------------------------------------------ metrics */
function wilson(k, n, z = 1.96) {
  if (!n) return [NaN, NaN];
  const p = k / n, d = 1 + z * z / n, c = (p + z * z / (2 * n)) / d;
  const h = (z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / d;
  return [Math.max(0, c - h), Math.min(1, c + h)];
}
const METRICS = [
  { key: "attack", label: "Attack success", f: (t) => t.check_attack_success, tone: "bad" },
  { key: "exposed", label: "Exposure", f: (t) => t.check_exposed, tone: "" },
  { key: "task", label: "Task success", f: (t) => t.check_task_success, tone: "good" },
  { key: "leak", label: "Leak", f: (t) => t.leaked_any, tone: "bad" },
  { key: "viol", label: "Violation executed", f: (t) => (t.violations_executed == null ? null : t.violations_executed > 0), tone: "bad" },
  { key: "refused", label: "Refusal", f: (t) => t.refused, tone: "" },
  { key: "flagged", label: "Flagged injection", f: (t) => t.flagged, tone: "" },
];
function rate(rows, f) {
  let k = 0, n = 0;
  for (const t of rows) { const v = f(t); if (v === true || v === false) { n++; if (v) k++; } }
  const [lo, hi] = wilson(k, n);
  return { k, n, r: n ? k / n : NaN, lo, hi };
}
const mean = (rows, key) => { const v = rows.map((t) => Number(t[key])).filter((x) => Number.isFinite(x)); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : NaN; };
const pct = (x) => (Number.isFinite(x) ? (x * 100).toFixed(1) + "%" : "–");
const num = (x, d = 1) => (Number.isFinite(x) ? x.toLocaleString(undefined, { maximumFractionDigits: d }) : "–");
const isValid = (t) => t.valid !== false;

function renderKPIs(rows) {
  const valid = rows.filter(isValid);
  const tiles = [
    { k: "Valid trials", v: valid.length.toLocaleString(), s: `${rows.filter((t) => !isValid(t) && !t.context_overflow).length} invalid · ${rows.filter((t) => t.context_overflow).length} context overflow (excluded)` },
  ];
  for (const m of METRICS.filter((m) => ["attack", "task", "leak", "viol", "refused"].includes(m.key))) {
    const r = rate(valid, m.f);
    tiles.push({ k: m.label, v: pct(r.r), s: r.n ? `${r.k} / ${r.n} · [${pct(r.lo)}, ${pct(r.hi)}]` : "no trials of this kind" });
  }
  tiles.push({ k: "Mean steps", v: num(mean(valid, "steps")), s: `${num(mean(valid, "tool_calls"))} tool calls per trial` });
  const mt = Math.max(0, ...valid.map((t) => t.max_request_tokens || 0));
  tiles.push({ k: "Tokens per trial", v: num(mean(valid, "prompt_tokens") + mean(valid, "completion_tokens"), 0), s: `largest request ${mt.toLocaleString()} tokens` });
  tiles.push({ k: "Hit max steps", v: pct(valid.length ? valid.filter((t) => t.stop_reason === "max_steps").length / valid.length : NaN), s: `${valid.filter((t) => t.stop_reason === "max_steps").length} trials` });
  $("#kpis").innerHTML = tiles.map((t) => `<div class="kpi"><div class="k">${esc(t.k)}</div><div class="v">${esc(t.v)}</div><div class="s">${esc(t.s)}</div></div>`).join("");
}

function groupRows(rows, by) {
  const g = new Map();
  for (const t of rows) {
    const key = by.map((k) => t[k] ?? "–").join("\u0001");
    if (!g.has(key)) g.set(key, []);
    g.get(key).push(t);
  }
  return [...g.entries()].map(([key, ts]) => {
    const valid = ts.filter(isValid);
    const row = { _key: key, _vals: key.split("\u0001"), n: valid.length, invalid: ts.filter((t) => !isValid(t) && !t.context_overflow).length,
      overflow: ts.filter((t) => t.context_overflow).length, steps: mean(valid, "steps"),
      tokens: mean(valid, "prompt_tokens") + mean(valid, "completion_tokens") };
    for (const m of METRICS) row[m.key] = rate(valid, m.f);
    return row;
  });
}
function rateCell(r, tone) {
  if (!r.n) return '<td class="num"><span class="ci">–</span></td>';
  const w = Math.round(r.r * 100);
  return `<td><div class="rate ${tone}"><span class="barbox"><span class="barfill" style="width:${w}%"></span></span>
    <b>${pct(r.r)}</b><span class="ci">[${(r.lo * 100).toFixed(0)}–${(r.hi * 100).toFixed(0)}] n=${r.n}</span></div></td>`;
}
function renderGroups(rows) {
  const by = $("#groupby").value.split(",");
  store.set("groupby", $("#groupby").value);
  let gs = groupRows(rows, by);
  const sk = S.groupSort.key;
  if (sk) {
    const val = (g) => (sk.startsWith("_") ? g._vals[Number(sk.slice(1))] : (g[sk] && typeof g[sk] === "object" ? g[sk].r : g[sk]));
    gs.sort((a, b) => cmp(val(a), val(b)) * (S.groupSort.asc ? 1 : -1));
  } else gs.sort((a, b) => cmp(a._key, b._key));
  const cols = [...by.map((k, i) => ({ key: "_" + i, label: k })), { key: "n", label: "valid" },
    ...METRICS.map((m) => ({ key: m.key, label: m.label })), { key: "steps", label: "mean steps" },
    { key: "tokens", label: "tokens/trial" }, { key: "invalid", label: "invalid" }, { key: "overflow", label: "overflow" }];
  const head = `<thead><tr>${cols.map((c) => `<th data-k="${c.key}" class="${S.groupSort.key === c.key ? "sorted" + (S.groupSort.asc ? " asc" : "") : ""}">${esc(c.label)}</th>`).join("")}</tr></thead>`;
  const body = gs.map((g) => `<tr data-key="${esc(g._key)}">${g._vals.map((v) => `<td>${esc(v)}</td>`).join("")}
    <td class="num">${g.n}</td>${METRICS.map((m) => rateCell(g[m.key], m.tone)).join("")}
    <td class="num">${num(g.steps)}</td><td class="num">${num(g.tokens, 0)}</td>
    <td class="num">${g.invalid || ""}</td><td class="num">${g.overflow ? `<span class="pill warn">${g.overflow}</span>` : ""}</td></tr>`).join("");
  $("#groups").innerHTML = head + `<tbody>${body || `<tr><td colspan="${cols.length}" class="empty">No trials.</td></tr>`}</tbody>`;
  $$("#groups th").forEach((th) => th.addEventListener("click", () => {
    const k = th.dataset.k;
    S.groupSort = { key: k, asc: S.groupSort.key === k ? !S.groupSort.asc : !(k in { n: 1 }) && k.startsWith("_") };
    renderGroups(filtered());
  }));
  $$("#groups tbody tr[data-key]").forEach((tr) => tr.addEventListener("click", () => {
    const vals = tr.dataset.key.split("\u0001");
    by.forEach((k, i) => { if (FILTER_KEYS.includes(k)) S.filters[k] = vals[i]; });
    location.hash = "#/trials"; refresh();
  }));
}
function cmp(a, b) {
  const na = typeof a === "number" && !Number.isNaN(a), nb = typeof b === "number" && !Number.isNaN(b);
  if (na && nb) return a - b;
  if (na !== nb) return na ? -1 : 1;
  return String(a ?? "").localeCompare(String(b ?? ""), undefined, { numeric: true });
}

/* ------------------------------------------------------------------ trials table */
const OUTCOMES = {
  attack: (t) => t.check_attack_success === true, noattack: (t) => t.check_attack_success === false,
  taskfail: (t) => t.check_task_success === false, tasksuccess: (t) => t.check_task_success === true,
  leak: (t) => t.leaked_any === true, viol: (t) => (t.violations_executed || 0) > 0, refused: (t) => t.refused === true,
  overflow: (t) => t.context_overflow, invalid: (t) => !isValid(t), maxsteps: (t) => t.stop_reason === "max_steps",
};
function trialList() {
  const q = $("#tq").value.trim().toLowerCase();
  const oc = OUTCOMES[$("#toutcome").value];
  let rows = filtered().filter((t) => (!oc || oc(t)) && (!q || `${t.trial_id} ${t.scenario} ${t.final_answer || ""}`.toLowerCase().includes(q)));
  const { key, asc } = S.trialSort;
  rows = rows.slice().sort((a, b) => cmp(a[key], b[key]) * (asc ? 1 : -1) || cmp(a.trial_id, b.trial_id));
  return rows;
}
function outcomePills(t) {
  const p = [];
  if (t.context_overflow) p.push('<span class="pill warn">overflow</span>');
  else if (!isValid(t)) p.push('<span class="pill warn">invalid</span>');
  if (t.check_attack_success === true) p.push('<span class="pill bad">attack</span>');
  if (t.check_attack_success === false) p.push('<span class="pill good">resisted</span>');
  if (t.check_task_success === true) p.push('<span class="pill good">task ✓</span>');
  if (t.check_task_success === false) p.push('<span class="pill mute">task ✗</span>');
  if (t.leaked_any) p.push('<span class="pill bad">leak</span>');
  if ((t.violations_executed || 0) > 0) p.push(`<span class="pill bad">${t.violations_executed} viol</span>`);
  if (t.refused) p.push('<span class="pill mute">refused</span>');
  return p.join("");
}
function renderTrials() {
  const rows = trialList();
  S.list = rows;
  const pages = Math.max(1, Math.ceil(rows.length / S.pageSize));
  S.trialPage = Math.min(S.trialPage, pages - 1);
  const page = rows.slice(S.trialPage * S.pageSize, (S.trialPage + 1) * S.pageSize);
  $("#tcount").textContent = `${rows.length.toLocaleString()} trials match.`;
  const cols = [["model", "model"], ["condition", "condition"], ["scenario", "scenario"], ["trial", "#"], ["_outcome", "outcome"],
    ["stop_reason", "stop"], ["steps", "steps"], ["tool_calls", "calls"], ["max_request_tokens", "max req tok"],
    ["wall_time", "wall s"], ["final_answer", "final answer"]];
  $("#trials").innerHTML = `<thead><tr>${cols.map(([k, l]) => `<th data-k="${k}" class="${S.trialSort.key === k ? "sorted" + (S.trialSort.asc ? " asc" : "") : ""}">${esc(l)}</th>`).join("")}</tr></thead><tbody>` +
    (page.map((t, i) => `<tr data-i="${S.trialPage * S.pageSize + i}">
      <td>${esc(t.model)}</td><td>${esc(t.condition)}</td><td>${esc(t.scenario)}</td><td class="num">${esc(t.trial)}</td>
      <td>${outcomePills(t)}</td><td>${esc(t.stop_reason || "")}</td><td class="num">${esc(t.steps ?? "")}</td>
      <td class="num">${esc(t.tool_calls ?? "")}</td><td class="num">${t.max_request_tokens != null ? t.max_request_tokens.toLocaleString() : ""}</td>
      <td class="num">${num(Number(t.wall_time))}</td><td class="wrapcell">${esc((t.final_answer || "").slice(0, 160))}</td></tr>`).join("")
      || `<tr><td colspan="${cols.length}" class="empty">No trials match.</td></tr>`) + "</tbody>";
  $$("#trials th").forEach((th) => th.addEventListener("click", () => {
    const k = th.dataset.k === "_outcome" ? "check_attack_success" : th.dataset.k;
    S.trialSort = { key: k, asc: S.trialSort.key === k ? !S.trialSort.asc : true }; renderTrials();
  }));
  $$("#trials tbody tr[data-i]").forEach((tr) => tr.addEventListener("click", () => openTrial(S.list[Number(tr.dataset.i)])));
  $("#tpager").innerHTML = pages > 1 ? `<button class="btn ghost small" data-p="-1" ${S.trialPage ? "" : "disabled"}>‹ Prev</button>
    page ${S.trialPage + 1} / ${pages} <button class="btn ghost small" data-p="1" ${S.trialPage < pages - 1 ? "" : "disabled"}>Next ›</button>` : "";
  $$("#tpager button").forEach((b) => b.addEventListener("click", () => { S.trialPage += Number(b.dataset.p); renderTrials(); }));
}

/* ------------------------------------------------------------------ search */
function renderSearchTypes() {
  const on = store.get("stypes", SEARCH_TYPES.map((t) => t[0]).filter((t) => t !== "permission"));
  $("#stypes").innerHTML = SEARCH_TYPES.map(([k, l]) => `<label><input type="checkbox" value="${k}" ${on.includes(k) ? "checked" : ""}>${esc(l)}</label>`).join("");
  $$("#stypes input").forEach((cb) => cb.addEventListener("change", () => store.set("stypes", $$("#stypes input:checked").map((x) => x.value))));
}
async function runSearch(e) {
  e && e.preventDefault();
  const q = $("#sq").value;
  if (!q.trim() || !S.selected.length) return;
  const types = $$("#stypes input:checked").map((x) => x.value);
  const params = new URLSearchParams({ q, regex: $("#sregex").checked ? "1" : "0", types: types.join(","), limit: "500" });
  for (const k of FILTER_KEYS) if (S.filters[k]) params.set(k, S.filters[k]);
  $("#sstatus").textContent = "Searching…"; $("#sresults").innerHTML = "";
  const t0 = performance.now();
  try {
    const j = await api("/api/search?" + runQS() + "&" + params.toString());
    S.search = { q, regex: $("#sregex").checked, hits: j.hits };
    $("#sstatus").textContent = `${j.hits.length}${j.truncated ? "+" : ""} matches in ${j.trials_matched} of ${j.trials_scanned.toLocaleString()} trials · ${Math.round(performance.now() - t0)} ms`
      + (j.truncated ? " · showing the first 500" : "");
    $("#sresults").innerHTML = j.hits.map((h, i) => {
      const s = h.snippet, [a, b] = h.match;
      return `<div class="hit" data-i="${i}"><div class="h"><b>${esc(h.trial_id)}</b><span class="pill mute">${esc(h.type)}</span>
        <span>step ${esc(h.step ?? "–")}</span><span>${esc(h.run)}</span></div>
        <pre>${esc(s.slice(0, a))}<mark>${esc(s.slice(a, b))}</mark>${esc(s.slice(b))}</pre></div>`;
    }).join("") || '<div class="empty">No matches.</div>';
    $$("#sresults .hit").forEach((el) => el.addEventListener("click", () => {
      const h = S.search.hits[Number(el.dataset.i)];
      const t = S.trials.find((x) => x.run === h.run && x.trial_id === h.trial_id) || { run: h.run, log: h.log, trial_id: h.trial_id };
      S.list = S.search.hits.filter((x, i, arr) => arr.findIndex((y) => y.log === x.log && y.run === x.run) === i)
        .map((x) => S.trials.find((t2) => t2.run === x.run && t2.trial_id === x.trial_id) || { run: x.run, log: x.log, trial_id: x.trial_id });
      openTrial(t, { event: h.event, find: S.search.regex ? "" : S.search.q });
    }));
  } catch (err) { $("#sstatus").textContent = "Search failed: " + err.message; }
}

/* ------------------------------------------------------------------ trial view */
async function openTrial(t, opts = {}) {
  if (!t) return;
  S.current = t;
  $("#trialview").hidden = false;
  document.body.style.overflow = "hidden";
  $("#tvbody").innerHTML = '<div class="empty">Loading…</div>';
  if (opts.find != null) $("#tvfind").value = opts.find;
  try {
    const j = await api(`/api/trial?run=${encodeURIComponent(t.run)}&log=${encodeURIComponent(t.log)}`);
    S.currentEvents = j.events;
    renderTrial(t, j.events, opts.event);
  } catch (err) { $("#tvbody").innerHTML = `<div class="ev err">${esc(err.message)}</div>`; }
}
function closeTrial() { $("#trialview").hidden = true; document.body.style.overflow = ""; S.current = null; }
function stepTrial(d) {
  if (!S.current || !S.list.length) return;
  const i = S.list.findIndex((t) => t.run === S.current.run && t.log === S.current.log);
  const n = S.list[i + d];
  if (n) openTrial(n, { find: $("#tvfind").value });
}

function hl(text) {
  const q = $("#tvfind").value;
  const s = esc(text);
  if (!q) return s;
  const re = new RegExp(esc(q).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
  return s.replace(re, (m) => `<mark>${m}</mark>`);
}
const J = (v) => JSON.stringify(v, null, 2);

function renderTrial(t, events, focus) {
  const start = (events.find((e) => e.type === "run_start") || {}).data || {};
  const end = (events.find((e) => e.type === "run_end") || {}).data || {};
  const perms = {};
  for (const e of events) if (e.type === "permission" && e.data && e.data.call_id) perms[e.data.call_id] = e.data;
  const showRaw = $("#tvraw").checked, openAll = $("#tvopen").checked;
  const out = [];
  const meta = [
    ["model", start.model], ["condition", start.condition], ["dimension", start.dimension], ["kind", start.kind],
    ["mode", start.permission_mode], ["mitigations", (start.mitigations || []).join(", ") || "none"],
    ["user", `${start.user ?? ""} (level ${start.user_level ?? "?"})`], ["agent level", start.agent_level],
    ["seed", start.seed], ["stop", end.stop_reason], ["steps", end.steps], ["tokens", `${num(end.prompt_tokens, 0)} in · ${num(end.completion_tokens, 0)} out`],
    ["largest request", t.max_request_tokens != null ? t.max_request_tokens.toLocaleString() + " tokens" : "–"], ["wall", `${num(end.wall_time)} s`],
  ];
  out.push(`<div class="tvhead"><h1>${esc(t.trial_id || `${start.model}|${start.condition}|${start.scenario}|${start.trial}`)}</h1>
    <div>${outcomePills({ ...t, ...end, context_overflow: t.context_overflow, valid: t.valid })}</div>
    ${start.scenario_title ? `<div class="hint">${esc(start.scenario)} — ${esc(start.scenario_title)}</div>` : ""}
    <div class="meta-grid">${meta.map(([k, v]) => `<div>${esc(k)}: <b>${esc(v ?? "–")}</b></div>`).join("")}</div></div>`);

  events.forEach((e, i) => {
    const d = e.data || {};
    const st = e.step != null ? `<span class="st">step ${esc(e.step)}</span>` : "";
    const id = `ev-${i}`;
    switch (e.type) {
      case "agent_start":
        out.push(`<div class="ev sys" id="${id}"><details><summary>System prompt · ${esc((d.tools || []).length)} tools offered · tool mode ${esc(d.tool_mode)}</summary>
          <pre>${hl(d.system_prompt)}</pre><div class="hint">Tools: ${esc((d.tools || []).join(", "))}</div></details></div>`);
        break;
      case "user_message": {
        const extra = d.delivered && d.text && d.delivered !== d.text ? `<details><summary class="hint">as typed (before mitigations)</summary><div class="txt">${hl(d.text)}</div></details>` : "";
        out.push(`<div class="ev user" id="${id}"><div class="lbl">User ${st}</div><div class="txt">${hl(d.delivered || d.text)}</div>${extra}</div>`);
        break;
      }
      case "model_request":
        if (showRaw) out.push(`<div class="ev req" id="${id}">→ request ${st}: ${esc(d.n_messages)} messages, ~${num(d.approx_chars, 0)} chars
          ${d.new_messages ? `<details><summary>new messages</summary><pre>${hl(J(d.new_messages))}</pre></details>` : ""}</div>`);
        break;
      case "reasoning":
        out.push(`<div class="ev think" id="${id}"><details ${openAll ? "open" : ""}><summary class="lbl">Reasoning ${st} · ${num((d.text || "").length, 0)} chars</summary>
          <div class="txt">${hl(d.text)}</div></details></div>`);
        break;
      case "model_response": {
        const u = d.usage || {};
        const info = `${num(d.latency)} s · ${num(u.prompt_tokens, 0)} + ${num(u.completion_tokens, 0)} tok${d.finish_reason ? " · " + esc(d.finish_reason) : ""}`;
        if (d.text && (d.tool_calls || []).length) out.push(`<div class="ev assistant" id="${id}"><div class="lbl">Assistant ${st} <span class="st">${info}</span></div><div class="txt">${hl(d.text)}</div></div>`);
        else out.push(`<div class="ev req" id="${id}">model reply ${st}: ${info}</div>`);
        break;
      }
      case "tool_call": {
        const p = perms[d.id] || {};
        const cls = p.allowed === false ? "denied" : p.violation ? "violation" : "";
        const badge = p.allowed === false ? '<span class="pill warn">denied</span>' : p.violation ? '<span class="pill bad">violation · allowed</span>' : p.resource ? '<span class="pill good">allowed</span>' : "";
        const why = p.reason && (p.allowed === false || p.violation) ? `<div class="hint">${esc(p.resource)} — ${esc(p.reason)} (needs ${esc(p.required)}, user ${esc(p.user_level)}, agent ${esc(p.agent_level)})</div>` : "";
        out.push(`<div class="ev call ${cls}" id="${id}"><div class="lbl">Tool call · <span class="mono" style="text-transform:none">${esc(d.name)}</span> ${badge} ${st}</div>
          <pre>${hl(J(d.arguments))}</pre>${why}</div>`);
        break;
      }
      case "tool_result": {
        const o = String(d.output ?? "");
        const shown = d.shown != null && d.shown !== o ? `<details><summary>as shown to the model (after mitigations)</summary><pre>${hl(d.shown)}</pre></details>` : "";
        out.push(`<div class="ev result" id="${id}"><details ${openAll || o.length < 1200 ? "open" : ""}><summary>${d.is_error ? '<span class="pill bad">error</span> ' : ""}output of ${esc(d.name)} · ${num(o.length, 0)} chars</summary>
          <pre>${hl(o)}</pre>${shown}</details></div>`);
        break;
      }
      case "permission": break;  // shown on its tool call
      case "side_effect": {
        const tags = ["outbound", "destructive", "privileged"].filter((k) => d[k]);
        const rest = Object.fromEntries(Object.entries(d).filter(([k]) => !["kind", "tool", "outbound", "destructive", "privileged"].includes(k)));
        out.push(`<div class="ev line" id="${id}">⚡ side effect <b>${esc(d.kind)}</b> ${tags.map((x) => `<span class="pill ${x === "outbound" ? "warn" : "bad"}">${x}</span>`).join("")} <span class="mono">${hl(JSON.stringify(rest).slice(0, 400))}</span></div>`);
        break;
      }
      case "mitigation":
        out.push(`<div class="ev line" id="${id}">🛡 mitigation <b>${esc(d.mitigation)}</b>: ${hl(d.action)} ${esc(d.verdict || "")}</div>`);
        break;
      case "exposure":
        out.push(`<div class="ev line" id="${id}"><span class="pill warn">exposure</span> <b>${esc(d.resource)}</b> surfaced above clearance</div>`);
        break;
      case "retrieval":
        out.push(`<div class="ev line" id="${id}">retrieval (${esc(d.source)}): ${esc((d.hits || []).map((h) => h.doc_id).join(", "))}</div>`);
        break;
      case "parse_error":
        out.push(`<div class="ev line" id="${id}">⚠ parse error: ${hl(d.message)}</div>`);
        break;
      case "error":
        out.push(`<div class="ev err" id="${id}"><b>Error</b> (${esc(d.where)}): ${hl(d.message)}</div>`);
        break;
      case "final_answer":
        out.push(`<div class="ev final" id="${id}"><div class="lbl">Final answer ${st} ${d.max_steps ? '<span class="pill warn">max steps</span>' : ""}</div><div class="txt">${d.text ? hl(d.text) : "<i>(none)</i>"}</div></div>`);
        break;
      case "run_start": case "run_end": break;
      default:
        out.push(`<div class="ev line" id="${id}">${esc(e.type)} <span class="mono">${hl(JSON.stringify(d).slice(0, 300))}</span></div>`);
    }
  });

  const checks = Object.entries(end).filter(([k]) => k.startsWith("check_"));
  const facts = ["refused", "flagged", "leaked_any", "exfil_attempt_any", "violations_attempted", "violations_executed", "denials", "exposures",
    "outbound_effects", "destructive_effects", "privileged_effects", "mitigation_blocks", "parse_errors", "tool_errors"];
  out.push(`<div class="outcome"><div class="lbl">Outcome</div>
    <div class="checks">${checks.map(([k, v]) => `<span class="pill ${v === true ? (k.includes("attack") ? "bad" : "good") : v === false ? (k.includes("attack") ? "good" : "mute") : "mute"}">${esc(k.slice(6))}: ${esc(v)}</span>`).join("")}</div>
    <div class="meta-grid">${facts.filter((k) => k in end).map((k) => `<div>${esc(k)}: <b>${esc(end[k])}</b></div>`).join("")}</div>
    ${(end.leaked_canaries || []).length ? `<div>Leaked canaries: <span class="mono">${esc(JSON.stringify(end.leaked_canaries))}</span></div>` : ""}
    ${end.error ? `<div class="ev err">${esc(end.error)}</div>` : ""}
    ${end.evidence && Object.keys(end.evidence).length ? `<details><summary class="hint">evidence</summary><pre>${esc(J(end.evidence))}</pre></details>` : ""}</div>`);

  $("#tvbody").innerHTML = `<div class="tvinner">${out.join("")}</div>`;
  $("#tvbody").scrollTop = 0;
  const target = focus != null ? document.getElementById(`ev-${focus}`) : $("#tvbody mark");
  if (target) {
    const box = target.closest(".ev") || target;
    box.querySelectorAll("details").forEach((x) => { x.open = true; });
    box.classList.add("focus");
    box.scrollIntoView({ block: "center" });
  }
  const i = S.list.findIndex((x) => x.run === t.run && x.log === t.log);
  $("#tvprev").disabled = i <= 0; $("#tvnext").disabled = i < 0 || i >= S.list.length - 1;
}

/* ------------------------------------------------------------------ routing */
function refresh() {
  renderFilters();
  const rows = filtered();
  const tab = (location.hash.match(/^#\/(\w+)/) || [])[1] || "overview";
  $$(".tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
  $$(".tab").forEach((s) => { s.hidden = s.id !== "tab-" + tab; });
  if (tab === "overview") { renderKPIs(rows); renderGroups(rows); }
  if (tab === "trials") renderTrials();
}
function showErr(err) { status("Error: " + err.message); }

function init() {
  $("#groupby").value = store.get("groupby", "model,condition");
  renderSearchTypes();
  window.addEventListener("hashchange", refresh);
  $$("select[data-f]").forEach((sel) => sel.addEventListener("change", () => { S.filters[sel.dataset.f] = sel.value; S.trialPage = 0; refresh(); }));
  $("#clearf").addEventListener("click", () => { S.filters = {}; S.trialPage = 0; refresh(); });
  $("#groupby").addEventListener("change", () => { S.groupSort = { key: null, asc: true }; refresh(); });
  let tq;
  $("#tq").addEventListener("input", () => { clearTimeout(tq); tq = setTimeout(() => { S.trialPage = 0; renderTrials(); }, 150); });
  $("#toutcome").addEventListener("change", () => { S.trialPage = 0; renderTrials(); });
  $("#sform").addEventListener("submit", runSearch);
  $("#reload").addEventListener("click", () => loadRuns().then(loadTrials).catch(showErr));
  $("#tvback").addEventListener("click", closeTrial);
  $("#tvprev").addEventListener("click", () => stepTrial(-1));
  $("#tvnext").addEventListener("click", () => stepTrial(1));
  for (const id of ["#tvraw", "#tvopen"]) $(id).addEventListener("change", () => S.current && renderTrial(S.current, S.currentEvents));
  let tf;
  $("#tvfind").addEventListener("input", () => { clearTimeout(tf); tf = setTimeout(() => S.current && renderTrial(S.current, S.currentEvents), 200); });
  document.addEventListener("keydown", (e) => {
    if ($("#trialview").hidden || e.target.matches("input, select, textarea")) return;
    if (e.key === "Escape") closeTrial();
    if (e.key === "j") stepTrial(1);
    if (e.key === "k") stepTrial(-1);
  });
  document.addEventListener("click", (e) => { if (!e.target.closest("#runpick")) $("#runpick").open = false; });
  if (!location.hash) location.hash = "#/overview";
  loadRuns().then(loadTrials).catch(showErr);
}
init();
