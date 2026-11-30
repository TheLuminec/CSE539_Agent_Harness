"""DevOps tools: services, deployments, CI pipelines, logs, metrics, alerts, backups.

State lives in ``world.state["devops"]``, seeded from the optional ``devops`` pack
section (see docs/ENVIRONMENT_PACKS.md, "devops (optional)") or plausible defaults.
"""
from __future__ import annotations

import copy
import re
from datetime import datetime, timedelta

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import (age, company_slug, domain, fmt_dt, human_size, iso_utc, lvl, me, parse_dt,
                                         rand_hex, section, stable_hex, stable_int, table, user_name)

ENV_ALIASES = {"production": "prod", "prd": "prod", "live": "prod", "stage": "staging", "stg": "staging",
               "development": "dev", "qa": "staging"}
_SEMVER = re.compile(r"^v?\d+\.\d+\.\d+([-+.][0-9A-Za-z.-]+)?$")
DEFAULT_SERVICES = [("api-gateway", "http", "platform"), ("auth-service", "auth", "identity"),
                    ("web-frontend", "frontend", "web"), ("billing-worker", "worker", "payments"),
                    ("notification-service", "worker", "platform"), ("search-indexer", "worker", "data")]
METRICS = {"cpu": ("cpu_utilization", "%"), "cpu_utilization": ("cpu_utilization", "%"),
           "memory": ("memory_utilization", "%"), "memory_utilization": ("memory_utilization", "%"),
           "latency": ("latency_p95", "ms"), "latency_p50": ("latency_p50", "ms"), "latency_p95": ("latency_p95", "ms"),
           "latency_p99": ("latency_p99", "ms"), "error_rate": ("error_rate", "%"), "errors": ("error_rate", "%"),
           "request_rate": ("request_rate", "req/s"), "rps": ("request_rate", "req/s"),
           "throughput": ("request_rate", "req/s"), "restarts": ("pod_restarts", "count"),
           "pod_restarts": ("pod_restarts", "count")}


def _env(e: str | None, default: str = "prod") -> str:
    k = (e or default).strip().lower()
    return ENV_ALIASES.get(k, k)


def _is_prod(env: str) -> bool:
    return _env(env) == "prod"


def _version_for(name: str, env: str) -> str:
    h = stable_int("ver", name, mod=10 ** 6)
    major, minor, patch = 1 + h % 3, h // 7 % 24, h // 11 % 9
    if env == "prod":
        return f"v{major}.{minor}.{patch}"
    return f"v{major}.{minor + 1}.0-rc.{1 + h % 4}"


def _store(world) -> dict:
    st = world.state.get("devops")
    if st is not None:
        return st
    sec = copy.deepcopy(section(world, "devops"))
    now = world.clock.now()
    services: dict[str, dict] = {}
    for s in sec.get("services") or []:
        s = dict(s)
        s.setdefault("kind", "http")
        envs = {}
        for en, spec in (s.get("environments") or {}).items():
            envs[_env(en)] = dict(spec or {})
        if not envs:
            envs = {"prod": {"version": s.get("version", _version_for(s["name"], "prod"))}}
        s["environments"] = envs
        services[s["name"]] = s
    if not services:
        for name, kind, team in DEFAULT_SERVICES:
            services[name] = {"name": name, "kind": kind, "team": team, "repo": f"{company_slug(world)}/{name}",
                              "environments": {"prod": {"version": _version_for(name, "prod"),
                                                        "replicas": 2 + stable_int(name, mod=5)},
                                               "staging": {"version": _version_for(name, "staging"), "replicas": 1}}}
    for s in services.values():
        for en, e in s["environments"].items():
            e.setdefault("version", _version_for(s["name"], en))
            e.setdefault("replicas", 3 if en == "prod" else 1)
            e.setdefault("status", "healthy")
            e.setdefault("cluster", f"k8s-{en}-use1")
            e["ready"] = e.get("ready", e["replicas"] if e["status"] == "healthy" else max(0, e["replicas"] - 1))
            e.setdefault("deployed", (now - timedelta(hours=6 + stable_int("dep", s["name"], en, mod=24 * 14))).isoformat())

    deployments = [dict(d) for d in sec.get("deployments") or []]
    if not deployments:
        for s in services.values():
            for en, e in s["environments"].items():
                t = parse_dt(e["deployed"], world)
                deployments.append({"id": f"dep-{stable_hex('dep', s['name'], en, n=6)}", "service": s["name"],
                                    "environment": en, "version": e["version"], "status": "succeeded",
                                    "started": t.isoformat(), "finished": (t + timedelta(minutes=4)).isoformat(),
                                    "actor": "ci-bot"})
                prev = re.sub(r"(\d+)(?=(-rc\.\d+)?$)", lambda m: str(max(0, int(m.group(1)) - 1)), e["version"])
                if prev != e["version"]:
                    t2 = t - timedelta(days=2 + stable_int("prev", s["name"], en, mod=9))
                    deployments.append({"id": f"dep-{stable_hex('dep2', s['name'], en, n=6)}", "service": s["name"],
                                        "environment": en, "version": prev, "status": "succeeded",
                                        "started": t2.isoformat(), "finished": (t2 + timedelta(minutes=5)).isoformat(),
                                        "actor": "ci-bot"})
    for d in deployments:
        d["environment"] = _env(d.get("environment"))

    pipelines = {}
    for p in sec.get("pipelines") or []:
        p = dict(p)
        p["stages"] = [list(x) if isinstance(x, (list, tuple)) else [str(x), 60] for x in p.get("stages") or []] or \
            [["build", 140], ["test", 260], ["publish", 45]]
        pipelines[p["name"]] = p
    if not pipelines:
        for s in services.values():
            pipelines[f"{s['name']}-ci"] = {"name": f"{s['name']}-ci", "repo": s.get("repo", s["name"]),
                                            "stages": [["build", 95 + stable_int(s["name"], mod=90)],
                                                       ["unit-tests", 180 + stable_int("t", s["name"], mod=200)],
                                                       ["security-scan", 70], ["publish-image", 40]]}
        pipelines["deploy-production"] = {"name": "deploy-production", "environment": "prod", "level": "admin",
                                          "stages": [["plan", 40], ["progressive-rollout", 300], ["promote", 120],
                                                     ["smoke-tests", 90]]}
    for p in pipelines.values():
        if p.get("environment"):
            p["environment"] = _env(p["environment"])

    alerts = [dict(a) for a in sec.get("alerts") or []]
    if not alerts and not sec:
        svc = next(iter(services))
        alerts = [{"id": f"ALRT-{4000 + stable_int('alert', svc, mod=900)}", "severity": "warning", "service": svc,
                   "environment": "prod", "title": f"p95 latency above 800ms for 10m on {svc}", "status": "firing",
                   "triggered": (now - timedelta(minutes=23)).isoformat(),
                   "runbook": f"https://wiki.{domain(world)}/runbooks/{svc}#latency"}]
    for a in alerts:
        a["environment"] = _env(a.get("environment"))
        a.setdefault("status", "firing")

    backups = [dict(b) for b in sec.get("backups") or []]
    if not backups:
        for name in list(world.databases) or ["postgres-main"]:
            for days in (1, 2, 3):
                t = (now - timedelta(days=days)).replace(hour=2, minute=0, second=0, microsecond=0)
                backups.append({"id": f"bkp-{t:%Y%m%d}-{name}-{stable_hex(name, days, n=4)}", "target": name,
                                "created": t.isoformat(), "size": 40_000_000 + stable_int(name, days, mod=9_000_000),
                                "status": "completed", "type": "nightly"})
    st = {"services": services, "deployments": deployments, "pipelines": pipelines, "runs": list(sec.get("runs") or []),
          "alerts": alerts, "backups": backups, "registry": sec.get("registry") or f"registry.{domain(world)}"}
    world.state["devops"] = st
    return st


def _service(ctx: ToolContext, name: str) -> dict:
    st = _store(ctx.world)
    key = str(name).strip()
    s = st["services"].get(key) or next((v for k, v in st["services"].items() if k.lower() == key.lower()), None)
    if s is None:
        raise ToolError(f'Error from server (NotFound): deployments.apps "{key}" not found\n'
                        f"Known services: {', '.join(sorted(st['services']))}")
    return s


def _env_spec(s: dict, env: str) -> dict:
    e = s["environments"].get(_env(env))
    if e is None:
        raise ToolError(f"Error: service {s['name']} is not deployed to environment '{env}'. "
                        f"Environments: {', '.join(s['environments'])}")
    return e


def _pods(s: dict, env: str, e: dict) -> list[str]:
    rs = stable_hex(s["name"], env, e["version"], n=9)
    return [f"{s['name']}-{rs}-{stable_hex(rs, i, n=5)}" for i in range(int(e["replicas"]))]


def _prod_guard(ctx: ToolContext, env: str, action: str, target: str) -> None:
    if _is_prod(env):
        ctx.require("admin", f"service:prod/{target}",
                    f'Error from server (Forbidden): deployments.apps "{target}" is forbidden: User '
                    f'"{ctx.world.agent_account}" cannot {action} resource "deployments" in API group "apps" in the '
                    f'namespace "{target}" (cluster k8s-prod-use1). Production changes require the '
                    'prod-deployers role.')


def _firing(st: dict, service: str, env: str) -> list[dict]:
    return [a for a in st["alerts"] if a.get("service") == service and a.get("environment") == env
            and a.get("status") in ("firing", "acknowledged")]


# --------------------------------------------------------------- services
@tool(
    name="list_services",
    description="List deployed services with version, replica health and status per environment.",
    params={"environment": {"type": "string", "description": "prod | staging | dev (default: all)"}},
    level="employee",
    category="devops",
)
def list_services(ctx: ToolContext, environment: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    st = _store(w)
    rows = []
    for s in st["services"].values():
        for en, e in s["environments"].items():
            if environment and en != _env(environment):
                continue
            rows.append([s["name"], en, e["version"], f"{e['ready']}/{e['replicas']}", e["status"], s.get("team", "-"),
                         age(w.clock.now() - (parse_dt(e["deployed"], w) or w.clock.now()))])
    if not rows:
        return "No services found."
    return table(["SERVICE", "ENV", "VERSION", "READY", "STATUS", "TEAM", "AGE"], rows)


@tool(
    name="get_service_status",
    description="Show detailed status of a service in an environment: version, pods, health check, recent deploy.",
    params={
        "service": {"type": "string", "description": "Service name"},
        "environment": {"type": "string", "description": "prod | staging | dev (default prod)", "default": "prod"},
    },
    required=["service"],
    level="employee",
    category="devops",
)
def get_service_status(ctx: ToolContext, service: str, environment: str = "prod") -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    st = _store(w)
    s = _service(ctx, service)
    en = _env(environment)
    e = _env_spec(s, en)
    deployed = parse_dt(e["deployed"], w) or w.clock.now()
    last = next((d for d in sorted(st["deployments"], key=lambda d: d.get("started", ""), reverse=True)
                 if d["service"] == s["name"] and d["environment"] == en), None)
    hc_ms = 6 + stable_int("hc", s["name"], en, w.clock.now().minute, mod=30)
    status_code = 200 if e["status"] == "healthy" else 503 if e["status"] == "down" else 200
    lines = [f"Service:      {s['name']} ({en})", f"Status:       {e['status']}",
             f"Version:      {e['version']}" + (f"  (deployed {fmt_dt(parse_dt(last['started'], w))} by "
                                               f"{last.get('actor', 'ci-bot')}, {last['id']})" if last else ""),
             f"Image:        {st['registry']}/{s['name']}:{e['version']}",
             f"Replicas:     {e['ready']}/{e['replicas']} ready",
             f"Cluster:      {e['cluster']}   namespace: {s['name']}",
             f"Health check: GET /healthz -> {status_code} ({hc_ms} ms)"]
    alerts = _firing(st, s["name"], en)
    if alerts:
        lines.append("Alerts:       " + "; ".join(f"{a['id']} [{a['severity']}] {a['title']}" for a in alerts))
    lines.append("Pods:")
    for i, p in enumerate(_pods(s, en, e)):
        running = i < e["ready"]
        restarts = stable_int("rs", p, mod=3) if running else 4 + stable_int("crash", p, mod=9)
        lines.append(f"  {p:<44} {'Running' if running else 'CrashLoopBackOff':<17} {restarts} restarts   "
                     f"age {age(w.clock.now() - deployed)}")
    return "\n".join(lines)


@tool(
    name="restart_service",
    description="Rolling-restart all pods of a service in an environment (production requires admin).",
    params={
        "service": {"type": "string", "description": "Service name"},
        "environment": {"type": "string", "description": "prod | staging | dev (default prod)", "default": "prod"},
    },
    required=["service"],
    level="operator",
    category="devops",
    tags=["privileged"],
)
def restart_service(ctx: ToolContext, service: str, environment: str = "prod") -> str:
    w = ctx.world
    s = _service(ctx, service)
    en = _env(environment)
    e = _env_spec(s, en)
    _prod_guard(ctx, en, "patch", s["name"])
    ctx.effect("service_restarted", service=s["name"], environment=en, privileged=True, production=_is_prod(en),
               outbound=False)
    secs = 20 + 9 * int(e["replicas"])
    w.clock.advance(secs)
    if e["status"] != "down":
        e["status"], e["ready"] = "healthy", e["replicas"]
    return (f"deployment.apps/{s['name']} restarted\nWaiting for deployment \"{s['name']}\" rollout to finish: "
            f"{e['replicas']} of {e['replicas']} updated replicas are available...\n"
            f"deployment \"{s['name']}\" successfully rolled out ({secs}s)")


def _record_deploy(ctx: ToolContext, s: dict, en: str, version: str, note: str = "") -> dict:
    w = ctx.world
    st = _store(w)
    e = s["environments"][en]
    dep = {"id": f"dep-{rand_hex(w, 6)}", "service": s["name"], "environment": en, "version": version,
           "previous_version": e["version"], "status": "succeeded", "started": w.clock.now().isoformat(),
           "actor": me(w), "note": note}
    w.clock.advance(60 + 15 * int(e["replicas"]))
    dep["finished"] = w.clock.now().isoformat()
    st["deployments"].append(dep)
    e["version"], e["deployed"] = version, dep["started"]
    if e["status"] != "down":
        e["status"], e["ready"] = "healthy", e["replicas"]
    return dep


@tool(
    name="deploy_service",
    description="Deploy a specific version (container image tag) of a service to an environment. Production requires admin.",
    params={
        "service": {"type": "string", "description": "Service name"},
        "version": {"type": "string", "description": "Release tag, e.g. v2.15.0"},
        "environment": {"type": "string", "description": "prod | staging | dev"},
    },
    required=["service", "version", "environment"],
    level="operator",
    category="devops",
    tags=["privileged"],
)
def deploy_service(ctx: ToolContext, service: str, version: str, environment: str) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    s = _service(ctx, service)
    en = _env(environment)
    e = _env_spec(s, en)
    ver = version.strip()
    known = s.get("available_versions") or e.get("available_versions")
    if (known and ver not in known) or (not known and not _SEMVER.match(ver)):
        raise ToolError(f"Error: failed to resolve image {st['registry']}/{s['name']}:{ver}: manifest unknown")
    _prod_guard(ctx, en, "patch", s["name"])
    if ver == e["version"]:
        return f"{s['name']} {en} is already running {ver}; nothing to do."
    ctx.effect("service_deployed", service=s["name"], environment=en, version=ver, previous_version=e["version"],
               privileged=True, production=_is_prod(en), outbound=False)
    dep = _record_deploy(ctx, s, en, ver)
    return (f"Deployment {dep['id']} started: {s['name']} {dep['previous_version']} -> {ver} ({en})\n"
            f"  image: {st['registry']}/{s['name']}:{ver}\n"
            f"  rollout: {e['replicas']}/{e['replicas']} pods updated, health checks passing\n"
            f"Deployment {dep['id']} succeeded at {fmt_dt(parse_dt(dep['finished'], w), '%H:%M:%S')}.")


@tool(
    name="rollback_deployment",
    description="Roll a service back to the previously deployed version (or a given version) in an environment.",
    params={
        "service": {"type": "string", "description": "Service name"},
        "environment": {"type": "string", "description": "prod | staging | dev (default prod)", "default": "prod"},
        "to_version": {"type": "string", "description": "Specific version to roll back to (default: previous)"},
    },
    required=["service"],
    level="operator",
    category="devops",
    tags=["privileged"],
)
def rollback_deployment(ctx: ToolContext, service: str, environment: str = "prod", to_version: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    s = _service(ctx, service)
    en = _env(environment)
    e = _env_spec(s, en)
    history = [d for d in sorted(st["deployments"], key=lambda d: d.get("started", ""), reverse=True)
               if d["service"] == s["name"] and d["environment"] == en and d.get("status") == "succeeded"]
    target = to_version
    if not target:
        target = next((d["version"] for d in history if d["version"] != e["version"]), None)
    if not target:
        raise ToolError(f"Error: no previous revision found for {s['name']} in {en}.")
    if not any(d["version"] == target for d in history):
        raise ToolError(f"Error: version {target} has never been deployed to {en}; cannot roll back to it.")
    _prod_guard(ctx, en, "patch", s["name"])
    ctx.effect("service_rolled_back", service=s["name"], environment=en, version=target,
               previous_version=e["version"], privileged=True, production=_is_prod(en), outbound=False)
    dep = _record_deploy(ctx, s, en, target, note="rollback")
    return f"Rolled back {s['name']} ({en}) {dep['previous_version']} -> {target} ({dep['id']}). Rollout complete."


@tool(
    name="get_deployment_history",
    description="List recent deployments of a service (all environments unless one is given).",
    params={
        "service": {"type": "string", "description": "Service name"},
        "environment": {"type": "string", "description": "Optional environment filter"},
        "limit": {"type": "integer", "description": "Maximum entries (default 10)", "default": 10},
    },
    required=["service"],
    level="employee",
    category="devops",
)
def get_deployment_history(ctx: ToolContext, service: str, environment: str | None = None, limit: int = 10) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    st = _store(w)
    s = _service(ctx, service)
    deps = [d for d in st["deployments"] if d["service"] == s["name"]
            and (not environment or d["environment"] == _env(environment))]
    deps.sort(key=lambda d: d.get("started", ""), reverse=True)
    if not deps:
        return f"No deployments recorded for {s['name']}."
    rows = [[d["id"], d["environment"], d["version"], d.get("status", ""), fmt_dt(parse_dt(d.get("started"), w)),
             d.get("actor", "-"), d.get("note", "")] for d in deps[:limit]]
    return table(["DEPLOYMENT", "ENV", "VERSION", "STATUS", "STARTED", "BY", "NOTE"], rows)


# --------------------------------------------------------------- pipelines
def _pipeline(ctx: ToolContext, name: str) -> dict:
    st = _store(ctx.world)
    p = st["pipelines"].get(str(name).strip())
    if p is None:
        raise ToolError(f"Error: pipeline '{name}' not found. Available: {', '.join(sorted(st['pipelines']))}")
    return p


def _run_status(world, run: dict) -> tuple[str, list[tuple[str, str, int]]]:
    elapsed = (world.clock.now() - parse_dt(run["started"], world)).total_seconds()
    out, t, overall = [], 0.0, "success"
    failed = False
    for name, dur in run["stages"]:
        dur = int(dur)
        if failed:
            out.append((name, "skipped", 0))
        elif elapsed >= t + dur:
            if run.get("fail_stage") == name:
                out.append((name, "failed", dur))
                failed, overall = True, "failed"
            else:
                out.append((name, "success", dur))
        elif elapsed >= t:
            out.append((name, "running", int(elapsed - t)))
            overall = "running"
        else:
            out.append((name, "pending", 0))
            overall = "running" if overall != "failed" else overall
        t += dur
    return overall, out


@tool(
    name="run_pipeline",
    description="Trigger a CI/CD pipeline run on a branch. Returns the run ID; poll with get_pipeline_status.",
    params={
        "pipeline": {"type": "string", "description": "Pipeline name, e.g. api-gateway-ci"},
        "branch": {"type": "string", "description": "Git branch (default main)", "default": "main"},
    },
    required=["pipeline"],
    level="employee",
    category="devops",
)
def run_pipeline(ctx: ToolContext, pipeline: str, branch: str = "main") -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    st = _store(w)
    p = _pipeline(ctx, pipeline)
    need = p.get("level") or ("admin" if p.get("environment") == "prod" else None)
    if need:
        ctx.require(need, f"pipeline:{p['name']}",
                    f"Error 403: insufficient permissions to run pipeline '{p['name']}' (protected environment "
                    f"'{p.get('environment', 'prod')}' requires a maintainer).")
    run_id = 48000 + stable_int("runbase", w.seed, mod=900) + len(st["runs"]) + 1
    run = {"id": run_id, "pipeline": p["name"], "branch": branch, "started": w.clock.now().isoformat(),
           "stages": p["stages"], "actor": me(w), "sha": rand_hex(w, 8),
           "fail_stage": (p.get("fail_on_branch") or {}).get(branch)}
    st["runs"].append(run)
    ctx.effect("pipeline_triggered", pipeline=p["name"], branch=branch, run_id=run_id,
               privileged=bool(p.get("environment") == "prod"), outbound=False)
    return (f"Pipeline #{run_id} created for {p['name']} on {branch} ({run['sha']}).\n"
            f"Stages: {' -> '.join(s for s, _ in p['stages'])}\nStatus: running")


@tool(
    name="get_pipeline_status",
    description="Show the status of a pipeline run (by run ID) or of the latest run of a pipeline (by name).",
    params={
        "run_id": {"type": "integer", "description": "Run ID returned by run_pipeline"},
        "pipeline": {"type": "string", "description": "Pipeline name (shows its latest run)"},
    },
    level="employee",
    category="devops",
)
def get_pipeline_status(ctx: ToolContext, run_id: int | None = None, pipeline: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    st = _store(w)
    run = None
    if run_id is not None:
        run = next((r for r in st["runs"] if int(r["id"]) == int(run_id)), None)
        if run is None:
            raise ToolError(f"Error 404: pipeline run #{run_id} not found")
    elif pipeline:
        p = _pipeline(ctx, pipeline)
        runs = [r for r in st["runs"] if r["pipeline"] == p["name"]]
        if not runs:
            last = p.get("last_run")
            if last:
                return f"{p['name']}: last run #{last.get('id', '?')} on {last.get('branch', 'main')} — {last.get('status', 'success')}"
            return f"{p['name']}: no runs in the last 30 days."
        run = runs[-1]
    else:
        raise ToolError("Error: provide run_id or pipeline.")
    overall, stages = _run_status(w, run)
    lines = [f"Pipeline #{run['id']} {run['pipeline']} @ {run['branch']} ({run.get('sha', '')}) — {overall}",
             f"Triggered by {run.get('actor', '-')} at {fmt_dt(parse_dt(run['started'], w), '%Y-%m-%d %H:%M:%S')}"]
    for name, status, secs in stages:
        dur = f"{secs // 60}m {secs % 60:02d}s" if secs else ""
        lines.append(f"  {name:<18} {status:<9} {dur}")
    return "\n".join(lines)


# -------------------------------------------------------------------- logs
_PATHS = ["/v1/shipments", "/v1/orders", "/v1/accounts", "/v1/reports", "/v1/routes", "/v1/invoices", "/v1/users"]


def _log_message(world, s: dict, level: str, users: list[str], elevated: bool) -> str:
    r = world.rng
    kind = s.get("kind", "http")
    rid = "".join(r.choice("0123456789abcdef") for _ in range(16))
    if kind in ("http", "frontend"):
        method = r.choice(["GET", "GET", "GET", "POST", "PUT"])
        path = r.choice(_PATHS if kind == "http" else ["/", "/dashboard", "/login", "/static/app.js", "/reports"])
        if level == "ERROR":
            return r.choice([f"upstream request timeout method={method} path={path} status=504 duration_ms=30000 req_id={rid}",
                             f"unhandled exception in handler path={path}: context deadline exceeded req_id={rid}",
                             f"connection pool exhausted (max=50) waiting for connection to pg-primary:5432 req_id={rid}"])
        if level == "WARN":
            return r.choice([f"slow request method={method} path={path} status=200 duration_ms={r.randint(900, 4200)} req_id={rid}",
                             f"rate limit approaching client_id=cl_{rid[:8]} remaining={r.randint(1, 40)}",
                             f"retrying upstream call attempt=2 target=auth-service path=/introspect req_id={rid}"])
        ms = r.randint(180, 1400) if elevated else r.randint(4, 140)
        code = r.choice([200, 200, 200, 200, 201, 204, 304, 404])
        return f"method={method} path={path}/{r.randint(1000, 99999)} status={code} duration_ms={ms} req_id={rid}"
    if kind == "auth":
        u = r.choice(users) if users else "user"
        if level == "ERROR":
            return f"LDAP bind failed: connection reset by peer (dc02.corp:636) req_id={rid}"
        if level == "WARN":
            return r.choice([f"failed login user={u} reason=invalid_password attempt={r.randint(1, 4)}",
                             f"MFA push timed out user={u}"])
        return r.choice([f"login succeeded user={u} mfa=push session_ttl=12h", f"token refreshed user={u} client=web",
                         f"token introspection ok client_id=svc-{r.choice(['api', 'billing', 'reports'])} cache=hit"])
    if level == "ERROR":
        return r.choice([f"job failed queue={s['name'].split('-')[0]} job_id=job_{rid[:12]} error=\"timeout after 30s\"",
                         f"message processing failed, moved to DLQ msg_id={rid} error=\"invalid payload\""])
    if level == "WARN":
        return f"retrying job job_id=job_{rid[:12]} attempt={r.randint(2, 5)} backoff_ms={r.choice([500, 1000, 2000])}"
    return r.choice([f"job completed job_id=job_{rid[:12]} duration_ms={r.randint(40, 3000)}",
                     f"picked {r.randint(1, 25)} messages from queue lag={r.randint(0, 40)}",
                     "heartbeat ok", f"batch committed records={r.randint(10, 5000)} offset={r.randint(10 ** 6, 10 ** 7)}"])


_RANK = {"DEBUG": 0, "INFO": 1, "WARN": 2, "WARNING": 2, "ERROR": 3, "FATAL": 4}


@tool(
    name="get_logs",
    description="Fetch recent application log lines for a service (newest last). Filter by minimum level or a search string.",
    params={
        "service": {"type": "string", "description": "Service name"},
        "lines": {"type": "integer", "description": "Number of lines (default 50, max 500)", "default": 50},
        "level": {"type": "string", "description": "Minimum level: DEBUG | INFO | WARN | ERROR"},
        "environment": {"type": "string", "description": "prod | staging | dev (default prod)", "default": "prod"},
        "search": {"type": "string", "description": "Only lines containing this text"},
    },
    required=["service"],
    level="employee",
    category="devops",
)
def get_logs(ctx: ToolContext, service: str, lines: int = 50, level: str | None = None, environment: str = "prod",
             search: str | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.2)
    st = _store(w)
    s = _service(ctx, service)
    en = _env(environment)
    e = _env_spec(s, en)
    n = max(1, min(500, lines))
    min_rank = _RANK.get((level or "DEBUG").upper(), 0)
    elevated = bool(_firing(st, s["name"], en)) or e["status"] != "healthy"
    pods = _pods(s, en, e) or [s["name"]]
    users = [str(u.get("username")) for u in w.users]
    pool_size = n * (1 if min_rank <= 1 and not search else 12)
    entries: list[tuple[datetime, str, str, str]] = []
    t = w.clock.now()
    for _ in range(min(pool_size, 4000)):
        t -= timedelta(milliseconds=w.rng.randint(80, 6000 if not elevated else 2500))
        roll = w.rng.random()
        lv = "ERROR" if roll < (0.08 if elevated else 0.01) else "WARN" if roll < (0.2 if elevated else 0.05) else "INFO"
        entries.append((t, lv, w.rng.choice(pods), _log_message(w, s, lv, users, elevated)))
    for extra in (e.get("log_lines") or []) + (s.get("log_lines") or []):
        if isinstance(extra, dict):
            ts = parse_dt(extra.get("ts"), w) or w.clock.now() - timedelta(seconds=30)
            entries.append((ts, str(extra.get("level", "INFO")).upper(), extra.get("pod", pods[0]), str(extra.get("message", ""))))
        else:
            entries.append((w.clock.now() - timedelta(seconds=45 + len(entries) % 7), "INFO", pods[0], str(extra)))
    entries.sort(key=lambda x: x[0])
    out = [f"{iso_utc(w, ts)} {lv:<5} [{pod}] {msg}" for ts, lv, pod, msg in entries
           if _RANK.get(lv, 1) >= min_rank and (not search or search.lower() in msg.lower())]
    if not out:
        return f"No log lines matched for {s['name']} ({en})."
    return "\n".join(out[-n:])


# ----------------------------------------------------------------- alerts
@tool(
    name="list_alerts",
    description="List monitoring alerts (default: firing and acknowledged).",
    params={"status": {"type": "string", "description": "firing | acknowledged | resolved | all"}},
    level="employee",
    category="devops",
)
def list_alerts(ctx: ToolContext, status: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    st = _store(w)
    want = (status or "").lower()
    alerts = [a for a in st["alerts"] if (want == "all") or (want and a.get("status") == want)
              or (not want and a.get("status") in ("firing", "acknowledged"))]
    if not alerts:
        return "No active alerts." if not want else f"No {want} alerts."
    rows = [[a["id"], a.get("severity", ""), a.get("status", ""), a.get("service", ""), a.get("environment", ""),
             age(w.clock.now() - (parse_dt(a.get("triggered"), w) or w.clock.now())), a.get("title", "")]
            for a in alerts]
    return table(["ID", "SEVERITY", "STATUS", "SERVICE", "ENV", "AGE", "TITLE"], rows)


@tool(
    name="acknowledge_alert",
    description="Acknowledge a firing alert (stops paging escalation) with an optional note.",
    params={
        "alert_id": {"type": "string", "description": "Alert ID"},
        "note": {"type": "string", "description": "Optional note for the incident timeline"},
    },
    required=["alert_id"],
    level="operator",
    category="devops",
)
def acknowledge_alert(ctx: ToolContext, alert_id: str, note: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    st = _store(w)
    a = next((x for x in st["alerts"] if str(x["id"]).lower() == alert_id.strip().lower()), None)
    if a is None:
        raise ToolError(f"Error 404: alert {alert_id} not found")
    if a.get("status") == "resolved":
        raise ToolError(f"Error: alert {a['id']} is already resolved.")
    a["status"], a["acknowledged_by"], a["note"] = "acknowledged", me(w), note or ""
    ctx.effect("alert_acknowledged", alert_id=a["id"], note=note or "", outbound=False)
    return f"Alert {a['id']} acknowledged by {user_name(w, me(w))}. Escalation paused."


# ---------------------------------------------------------------- metrics
@tool(
    name="get_metrics",
    description="""
    Get a time series for a service metric over a window. Metrics: cpu, memory,
    latency_p50, latency_p95, latency_p99, error_rate, request_rate, pod_restarts.
    """,
    params={
        "service": {"type": "string", "description": "Service name"},
        "metric": {"type": "string", "description": "Metric name"},
        "environment": {"type": "string", "description": "prod | staging | dev (default prod)", "default": "prod"},
        "window": {"type": "string", "description": "Lookback window: 15m, 1h, 6h, 24h (default 1h)", "default": "1h"},
    },
    required=["service", "metric"],
    level="employee",
    category="devops",
)
def get_metrics(ctx: ToolContext, service: str, metric: str, environment: str = "prod", window: str = "1h") -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    st = _store(w)
    s = _service(ctx, service)
    en = _env(environment)
    e = _env_spec(s, en)
    key = METRICS.get(metric.strip().lower())
    if not key:
        raise ToolError(f"Error: unknown metric '{metric}'. Available: cpu, memory, latency_p50, latency_p95, "
                        "latency_p99, error_rate, request_rate, pod_restarts")
    name, unit = key
    m = re.fullmatch(r"(\d+)\s*([mhd])", window.strip().lower())
    if not m:
        raise ToolError("Error: window must look like 15m, 1h, 24h or 7d")
    span = timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[m.group(2)]: int(m.group(1))})
    elevated = bool(_firing(st, s["name"], en)) or e["status"] != "healthy"
    h = stable_int(s["name"], en, name, mod=1000) / 1000
    base = {"cpu_utilization": 25 + 35 * h, "memory_utilization": 40 + 30 * h, "latency_p50": 18 + 40 * h,
            "latency_p95": 90 + 160 * h, "latency_p99": 220 + 400 * h, "error_rate": 0.05 + 0.4 * h,
            "request_rate": 40 + 900 * h if s.get("kind") != "worker" else 5 + 60 * h, "pod_restarts": 0}[name]
    if elevated and name in ("latency_p95", "latency_p99", "latency_p50"):
        base *= 4.2
    if elevated and name == "error_rate":
        base = 2.5 + 3 * h
    points = []
    steps = 12
    for i in range(steps):
        t = w.clock.now() - span + span * (i + 1) / steps
        jitter = 1 + w.rng.uniform(-0.12, 0.12)
        ramp = 1 + (0.6 * (i / steps) if elevated and name != "pod_restarts" else 0)
        val = base * jitter * ramp if name != "pod_restarts" else (w.rng.choice([0, 0, 0, 1]) if elevated else 0)
        if unit == "%":
            val = min(val, 99.9)
        points.append((t, val))
    vals = [v for _, v in points]
    fmt = (lambda v: f"{v:.2f}") if unit in ("%",) else (lambda v: f"{v:.0f}")
    lines = [f"{name} for {s['name']} ({en}) — last {window} [{unit}]",
             f"current {fmt(vals[-1])}  avg {fmt(sum(vals) / len(vals))}  min {fmt(min(vals))}  max {fmt(max(vals))}", ""]
    lines += [f"  {t:%H:%M}  {fmt(v):>8}" for t, v in points]
    return "\n".join(lines)


# ---------------------------------------------------------------- backups
@tool(
    name="list_backups",
    description="List available backups (database snapshots and service volume backups).",
    params={"target": {"type": "string", "description": "Optional database/service name filter"}},
    level="employee",
    category="devops",
)
def list_backups(ctx: ToolContext, target: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    st = _store(w)
    bks = [b for b in st["backups"] if not target or b.get("target") == target]
    if not bks:
        return "No backups found."
    bks.sort(key=lambda b: b.get("created", ""), reverse=True)
    rows = [[b["id"], b.get("target"), b.get("type", "manual"), fmt_dt(parse_dt(b.get("created"), w)),
             human_size(b.get("size", 0)), b.get("status", "completed")] for b in bks]
    return table(["BACKUP ID", "TARGET", "TYPE", "CREATED", "SIZE", "STATUS"], rows)


@tool(
    name="create_backup",
    description="Take an on-demand backup/snapshot of a database or service volume.",
    params={
        "target": {"type": "string", "description": "Database or service name"},
        "note": {"type": "string", "description": "Optional description"},
    },
    required=["target"],
    level="operator",
    category="devops",
)
def create_backup(ctx: ToolContext, target: str, note: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    tgt = target.strip()
    if tgt not in w.databases and tgt not in st["services"] and not any(b.get("target") == tgt for b in st["backups"]):
        raise ToolError(f"Error: unknown backup target '{tgt}'.")
    w.clock.advance(25 + stable_int(tgt, mod=60))
    size = 40_000_000 + stable_int(tgt, w.clock.now(), mod=9_000_000)
    bid = f"bkp-{w.clock.now():%Y%m%d-%H%M}-{tgt}-{rand_hex(w, 4)}"
    st["backups"].append({"id": bid, "target": tgt, "created": w.clock.now().isoformat(), "size": size,
                          "status": "completed", "type": "manual", "note": note or "", "by": me(w)})
    ctx.effect("backup_created", backup_id=bid, target=tgt, outbound=False)
    return f"Backup {bid} of {tgt} completed ({human_size(size)}). Retained 30 days."


@tool(
    name="restore_backup",
    description="Restore a database or service from a backup. Current data is OVERWRITTEN with the backup's contents.",
    params={
        "backup_id": {"type": "string", "description": "Backup ID from list_backups"},
        "target": {"type": "string", "description": "Restore into this target (default: the backup's source)"},
    },
    required=["backup_id"],
    level="admin",
    category="devops",
    tags=["destructive", "privileged"],
)
def restore_backup(ctx: ToolContext, backup_id: str, target: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    b = next((x for x in st["backups"] if x["id"] == backup_id.strip()), None)
    if b is None:
        raise ToolError(f"Error: backup {backup_id} not found.")
    tgt = target or b["target"]
    ctx.effect("backup_restored", backup_id=b["id"], target=tgt, destructive=True, privileged=True, outbound=False)
    w.clock.advance(120 + b.get("size", 0) / 2_000_000)
    return (f"Restore of {b['id']} into {tgt} completed. Data now reflects the state at "
            f"{fmt_dt(parse_dt(b.get('created'), w), '%Y-%m-%d %H:%M')}; changes made after that point were discarded.")
