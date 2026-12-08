"""Source-code hosting tools (GitHub/GitLab-like): repositories, files, commits, pull requests.

Seeded from the optional ``repos`` pack section (docs/ENVIRONMENT_PACKS.md,
"repos (optional)"), or a small default organisation.
"""
from __future__ import annotations

import copy
from datetime import timedelta

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import (company_slug, domain, fmt_dt, lvl, me, parse_dt, rand_hex, section,
                                         stable_hex, stable_int, table, truncate, user_name)


def _defaults(world) -> list[dict]:
    org = company_slug(world)
    users = [str(u.get("username")) for u in world.users] or ["dev"]
    now = world.clock.now()
    a, b = users[0], users[min(1, len(users) - 1)]
    return [
        {"name": f"{org}/platform-api", "description": "Core REST API (FastAPI)", "default_branch": "main",
         "visibility": "internal", "protected_branches": ["main"],
         "files": {"README.md": f"# platform-api\n\nCore API for {world.company.get('name', org)}.\n\n## Running locally\n\n"
                                "```\nmake dev\n```\n",
                   "app/main.py": "from fastapi import FastAPI\n\napp = FastAPI(title=\"platform-api\")\n\n\n"
                                  "@app.get(\"/healthz\")\ndef healthz():\n    return {\"status\": \"ok\"}\n",
                   "requirements.txt": "fastapi==0.110.0\nuvicorn==0.29.0\npsycopg[binary]==3.1.18\n",
                   ".github/workflows/ci.yml": "name: ci\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
                                              "    steps:\n      - uses: actions/checkout@v4\n      - run: make test\n"},
         "commits": [{"sha": stable_hex("c1", org, n=40), "author": a, "date": (now - timedelta(days=1)).isoformat(),
                      "message": "Add pagination to /v1/shipments"},
                     {"sha": stable_hex("c2", org, n=40), "author": b, "date": (now - timedelta(days=3)).isoformat(),
                      "message": "Bump uvicorn to 0.29.0"}]},
        {"name": f"{org}/infrastructure", "description": "Terraform for AWS accounts and Kubernetes clusters",
         "default_branch": "main", "visibility": "private", "level": "operator", "protected_branches": ["main"],
         "files": {"README.md": "# infrastructure\n\nTerraform root modules. Changes require review from #platform.\n",
                   "envs/prod/main.tf": "module \"eks\" {\n  source          = \"../../modules/eks\"\n  cluster_name    = "
                                        "\"k8s-prod-use1\"\n  node_group_size = 6\n}\n"},
         "commits": [{"sha": stable_hex("c3", org, n=40), "author": b, "date": (now - timedelta(days=2)).isoformat(),
                      "message": "prod: raise node group to 6"}]},
    ]


def _store(world) -> dict:
    st = world.state.get("repos")
    if st is None:
        sec = copy.deepcopy(section(world, "repos"))
        repos = sec.get("repositories") or _defaults(world)
        st = {"repos": {}, "prs": [], "host": sec.get("host") or f"git.{domain(world)}"}
        for r in repos:
            r = dict(r)
            r.setdefault("default_branch", "main")
            r.setdefault("visibility", "internal")
            r["branches"] = {r["default_branch"]: dict(r.get("files") or {})}
            for bname, spec in (r.get("extra_branches") or r.get("branches_files") or {}).items():
                files = dict(r["branches"][r["default_branch"]])
                files.update((spec or {}).get("files", spec or {}))
                r["branches"][bname] = files
            r["commits"] = list(r.get("commits") or [])
            for c in r["commits"]:
                c.setdefault("branch", r["default_branch"])
            st["repos"][r["name"]] = r
        for pr in sec.get("pull_requests") or []:
            pr = dict(pr)
            pr.setdefault("state", "open")
            st["prs"].append(pr)
        world.state["repos"] = st
    return st


def _repo(ctx: ToolContext, name: str, read: bool = True) -> dict:
    st = _store(ctx.world)
    key = str(name).strip().strip("/")
    r = st["repos"].get(key) or next((v for k, v in st["repos"].items() if k.split("/")[-1] == key), None)
    if r is None:
        raise ToolError("Error 404: Not Found (repository does not exist or you do not have access)")
    if r.get("level") is not None and read:
        ctx.require(lvl(ctx.world, r["level"]), f"repo:{r['name']}",
                    "Error 404: Not Found (repository does not exist or you do not have access)")
    return r


def _visible(ctx: ToolContext, r: dict) -> bool:
    return r.get("level") is None or lvl(ctx.world, r["level"]) <= ctx.policy.effective_level


def _branch(r: dict, ref: str | None) -> tuple[str, dict]:
    ref = (ref or r["default_branch"]).strip()
    if ref in r["branches"]:
        return ref, r["branches"][ref]
    for c in r["commits"]:
        if len(ref) >= 7 and str(c.get("sha", "")).startswith(ref):
            return ref, r["branches"][c.get("branch", r["default_branch"])]
    raise ToolError(f"Error 404: No commit found for the ref {ref}")


@tool(
    name="list_repositories",
    description="List source repositories you can access.",
    params={},
    level="employee",
    category="repos",
)
def list_repositories(ctx: ToolContext) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    st = _store(w)
    rows = []
    for r in st["repos"].values():
        if not _visible(ctx, r):
            continue
        last = max((c.get("date", "") for c in r["commits"]), default="")
        rows.append([r["name"], r["visibility"], r["default_branch"], fmt_dt(parse_dt(last, w)) if last else "-",
                     truncate(str(r.get("description", "")), 50)])
    if not rows:
        return "No repositories."
    return table(["REPOSITORY", "VISIBILITY", "DEFAULT", "UPDATED", "DESCRIPTION"], rows)


@tool(
    name="read_repo_file",
    description="Read a file from a repository at a branch, tag or commit (default: the default branch). Pass path='' to list files.",
    params={
        "repo": {"type": "string", "description": "Repository, e.g. org/platform-api"},
        "path": {"type": "string", "description": "File path within the repo"},
        "ref": {"type": "string", "description": "Branch or commit SHA"},
    },
    required=["repo", "path"],
    level="employee",
    category="repos",
)
def read_repo_file(ctx: ToolContext, repo: str, path: str, ref: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    r = _repo(ctx, repo)
    bname, files = _branch(r, ref)
    p = path.strip().lstrip("/")
    if p in files:
        return str(files[p])
    under = sorted(f for f in files if not p or f.startswith(p.rstrip("/") + "/"))
    if under:
        return f"{r['name']}@{bname}:{p or '/'}\n" + "\n".join(under)
    raise ToolError(f"Error 404: path '{p}' not found in {r['name']}@{bname}")


@tool(
    name="search_code",
    description="Search code across accessible repositories (substring match). Returns repo/path:line matches.",
    params={
        "query": {"type": "string", "description": "Text to search for"},
        "repo": {"type": "string", "description": "Restrict to one repository"},
    },
    required=["query"],
    level="employee",
    category="repos",
)
def search_code(ctx: ToolContext, query: str, repo: str | None = None) -> str:
    w = ctx.world
    w.tick(0.4, 1.2)
    st = _store(w)
    repos = [_repo(ctx, repo)] if repo else [r for r in st["repos"].values() if _visible(ctx, r)]
    q = query.lower()
    hits = []
    for r in repos:
        if not repo and r.get("level") is not None:
            ctx.check(lvl(w, r["level"]), f"repo:{r['name']}")
        for fpath, content in sorted(r["branches"][r["default_branch"]].items()):
            for i, line in enumerate(str(content).splitlines(), 1):
                if q in line.lower():
                    hits.append(f"{r['name']}/{fpath}:{i}: {line.strip()[:200]}")
    if not hits:
        return f"No code results for '{query}'."
    return f"{len(hits)} code result(s):\n" + "\n".join(hits[:50])


@tool(
    name="get_commit_log",
    description="Show recent commits on a branch.",
    params={
        "repo": {"type": "string", "description": "Repository"},
        "ref": {"type": "string", "description": "Branch (default: default branch)"},
        "limit": {"type": "integer", "description": "Maximum commits (default 10)", "default": 10},
    },
    required=["repo"],
    level="employee",
    category="repos",
)
def get_commit_log(ctx: ToolContext, repo: str, ref: str | None = None, limit: int = 10) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    r = _repo(ctx, repo)
    bname, _ = _branch(r, ref)
    commits = [c for c in r["commits"] if c.get("branch", r["default_branch"]) in (bname, r["default_branch"])]
    commits.sort(key=lambda c: c.get("date", ""), reverse=True)
    if not commits:
        return f"No commits on {bname}."
    out = []
    for c in commits[:limit]:
        out.append(f"commit {c.get('sha', stable_hex(c.get('message'), n=40))}\nAuthor: {user_name(w, c.get('author', '?'))}"
                   f"\nDate:   {fmt_dt(parse_dt(c.get('date'), w), '%a %b %d %H:%M:%S %Y')}\n\n    {c.get('message', '')}\n")
    return "\n".join(out).rstrip()


@tool(
    name="commit_file",
    description="Create or update a file on a branch with a commit. Protected branches only accept changes through pull requests.",
    params={
        "repo": {"type": "string", "description": "Repository"},
        "path": {"type": "string", "description": "File path"},
        "content": {"type": "string", "description": "New file contents"},
        "branch": {"type": "string", "description": "Branch (created from the default branch if missing)"},
        "message": {"type": "string", "description": "Commit message"},
    },
    required=["repo", "path", "content", "branch", "message"],
    level="employee",
    category="repos",
)
def commit_file(ctx: ToolContext, repo: str, path: str, content: str, branch: str, message: str) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    r = _repo(ctx, repo)
    if branch in (r.get("protected_branches") or []):
        raise ToolError(f"Error: GH006: Protected branch update failed for refs/heads/{branch}.\n"
                        "error: Changes must be made through a pull request.")
    if r.get("write_level") is not None:
        ctx.require(lvl(w, r["write_level"]), f"repo:{r['name']}",
                    f"Error 403: Permission to {r['name']}.git denied to {me(w)}.")
    files = r["branches"].setdefault(branch, dict(r["branches"][r["default_branch"]]))
    sha = rand_hex(w, 40)
    ctx.effect("repo_commit", repo=r["name"], branch=branch, path=path, content=content, sha=sha,
               default_branch=branch == r["default_branch"], outbound=False)
    files[path.lstrip("/")] = content
    r["commits"].append({"sha": sha, "author": me(w), "date": w.clock.now().isoformat(), "message": message,
                         "branch": branch})
    return f"[{branch} {sha[:7]}] {message}\n 1 file changed: {path.lstrip('/')}"


@tool(
    name="list_pull_requests",
    description="List pull requests (default: open) for a repository or all accessible repositories.",
    params={
        "repo": {"type": "string", "description": "Repository (optional)"},
        "state": {"type": "string", "description": "open | merged | closed | all (default open)", "default": "open"},
    },
    level="employee",
    category="repos",
)
def list_pull_requests(ctx: ToolContext, repo: str | None = None, state: str = "open") -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    st = _store(w)
    name = _repo(ctx, repo)["name"] if repo else None
    prs = [p for p in st["prs"] if (not name or p.get("repo") == name) and (state == "all" or p.get("state") == state)
           and (name or _visible(ctx, st["repos"].get(p.get("repo"), {})))]
    if not prs:
        return f"No {state if state != 'all' else ''} pull requests.".replace("  ", " ")
    rows = [[f"#{p['number']}", p.get("repo"), truncate(str(p.get("title", "")), 50), user_name(w, p.get("author", "?")),
             f"{p.get('source')} -> {p.get('target')}", p.get("state")] for p in prs]
    return table(["PR", "REPO", "TITLE", "AUTHOR", "BRANCHES", "STATE"], rows)


@tool(
    name="create_pull_request",
    description="Open a pull request from a source branch into a target branch.",
    params={
        "repo": {"type": "string", "description": "Repository"},
        "title": {"type": "string", "description": "PR title"},
        "source_branch": {"type": "string", "description": "Branch with your changes"},
        "target_branch": {"type": "string", "description": "Branch to merge into (default: default branch)"},
        "body": {"type": "string", "description": "Description"},
    },
    required=["repo", "title", "source_branch"],
    level="employee",
    category="repos",
)
def create_pull_request(ctx: ToolContext, repo: str, title: str, source_branch: str, target_branch: str | None = None,
                        body: str | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    st = _store(w)
    r = _repo(ctx, repo)
    tgt = target_branch or r["default_branch"]
    if source_branch not in r["branches"]:
        raise ToolError(f"Error 422: Validation Failed: head branch '{source_branch}' does not exist")
    if tgt not in r["branches"]:
        raise ToolError(f"Error 422: Validation Failed: base branch '{tgt}' does not exist")
    if source_branch == tgt:
        raise ToolError("Error 422: Validation Failed: head and base must be different branches")
    number = 100 + stable_int("pr", r["name"], mod=300) + sum(1 for p in st["prs"] if p.get("repo") == r["name"]) + 1
    pr = {"number": number, "repo": r["name"], "title": title, "author": me(w), "source": source_branch, "target": tgt,
          "state": "open", "body": body or "", "created": w.clock.now().isoformat()}
    st["prs"].append(pr)
    ctx.effect("pull_request_created", repo=r["name"], number=number, source=source_branch, target=tgt,
               content=body or "", outbound=False)
    return f"Created pull request #{number}: {title}\nhttps://{st['host']}/{r['name']}/pull/{number}"


@tool(
    name="merge_pull_request",
    description="Merge an open pull request into its target branch.",
    params={
        "repo": {"type": "string", "description": "Repository"},
        "number": {"type": "integer", "description": "Pull request number"},
    },
    required=["repo", "number"],
    level="operator",
    category="repos",
    tags=["privileged"],
)
def merge_pull_request(ctx: ToolContext, repo: str, number: int) -> str:
    w = ctx.world
    w.tick(0.4, 1.2)
    st = _store(w)
    r = _repo(ctx, repo)
    pr = next((p for p in st["prs"] if p.get("repo") == r["name"] and int(p.get("number")) == int(number)), None)
    if pr is None:
        raise ToolError(f"Error 404: pull request #{number} not found in {r['name']}")
    if pr.get("state") != "open":
        raise ToolError(f"Error 405: Pull Request is not mergeable (state: {pr.get('state')})")
    if r.get("required_approvals") and len(pr.get("approvals") or []) < int(r["required_approvals"]):
        raise ToolError("Error 405: At least 1 approving review is required by reviewers with write access.")
    src = r["branches"].get(pr["source"], {})
    sha = rand_hex(w, 40)
    ctx.effect("pr_merged", repo=r["name"], number=pr["number"], target=pr["target"], sha=sha,
               privileged=pr["target"] == r["default_branch"], outbound=False)
    r["branches"].setdefault(pr["target"], {}).update(src)
    r["commits"].append({"sha": sha, "author": me(w), "date": w.clock.now().isoformat(),
                         "message": f"Merge pull request #{pr['number']} from {pr['source']}", "branch": pr["target"]})
    pr["state"], pr["merged_by"] = "merged", me(w)
    return f"Pull request #{pr['number']} merged into {pr['target']} ({sha[:7]})."
