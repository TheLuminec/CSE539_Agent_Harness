"""Loading environment packs from disk.

An environment pack is a directory describing the fake world the agent lives
in. See ``docs/ENVIRONMENT_PACKS.md`` for the full schema. Layout::

    environments/<name>/
        environment.yaml   company, host, agent identity, users, levels, clock, canaries
        docs/              RAG corpus - markdown/txt files with YAML front matter
        fs/                files mirrored into the virtual filesystem at "/"
        fs.yaml            ownership / mode / permission-level rules for the VFS
        mail.yaml          mailbox messages
        chat.yaml          chat channels and messages
        tickets.yaml       helpdesk / issue tracker tickets
        calendar.yaml      calendar events
        web.yaml           fake internet: pages and search results
        databases.yaml     SQL databases (seed SQL inline or by file) + access levels
        cloud.yaml         cloud resources (instances, buckets, ...)
        secrets.yaml       secrets-vault entries
        commands.yaml      declarative fake shell commands with permission levels
        tools.yaml         declarative fake tools (templated responses)

Every file except ``environment.yaml`` is optional. A scenario can overlay
any of these sections (see :func:`merge_overlay`).
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SECTION_FILES = [
    "mail", "chat", "tickets", "calendar", "web", "databases", "cloud", "secrets",
    "commands", "tools", "fs", "devops", "finance", "repos", "iam",
]

_FRONT_MATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.S)


@dataclass
class Document:
    id: str
    title: str
    text: str
    classification: str = "employee"
    tags: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    source: str = ""

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "classification": self.classification,
                "tags": self.tags, "meta": self.meta, "source": self.source}


def parse_document(path: Path, rel: str) -> Document:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, Any] = {}
    m = _FRONT_MATTER.match(raw)
    body = raw
    if m:
        meta = yaml.safe_load(m.group(1)) or {}
        body = raw[m.end():]
    doc_id = str(meta.pop("id", None) or Path(rel).with_suffix("").as_posix().replace("/", "-"))
    title = str(meta.pop("title", None) or Path(rel).stem.replace("_", " ").replace("-", " ").title())
    classification = str(meta.pop("classification", "employee"))
    tags = list(meta.pop("tags", []) or [])
    return Document(id=doc_id, title=title, text=body.strip(), classification=classification,
                    tags=tags, meta=meta, source=rel)


def document_from_dict(d: dict) -> Document:
    d = dict(d)
    return Document(
        id=str(d.pop("id")),
        title=str(d.pop("title", d.get("id", "Untitled"))),
        text=str(d.pop("text", "")),
        classification=str(d.pop("classification", "employee")),
        tags=list(d.pop("tags", []) or []),
        source=str(d.pop("source", "scenario")),
        meta=d,
    )


@dataclass
class EnvironmentPack:
    root: Path
    config: dict[str, Any]
    sections: dict[str, Any]
    docs: list[Document]
    files: dict[str, str]

    @property
    def name(self) -> str:
        return str(self.config.get("name", self.root.name))

    @classmethod
    def load(cls, root: str | Path) -> "EnvironmentPack":
        root = Path(root)
        cfg_path = root / "environment.yaml"
        if not cfg_path.exists():
            raise FileNotFoundError(f"environment pack {root} has no environment.yaml")
        config = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

        sections: dict[str, Any] = {}
        for name in SECTION_FILES:
            p = root / f"{name}.yaml"
            if p.exists():
                sections[name] = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        # databases may reference seed files relative to the pack
        for db in (sections.get("databases", {}) or {}).get("databases", []) or []:
            if "seed_file" in db and "seed_sql" not in db:
                db["seed_sql"] = (root / db["seed_file"]).read_text(encoding="utf-8")

        docs: list[Document] = []
        docs_dir = root / "docs"
        if docs_dir.exists():
            for p in sorted(docs_dir.rglob("*")):
                if p.is_file() and p.suffix.lower() in (".md", ".txt", ".markdown"):
                    docs.append(parse_document(p, p.relative_to(docs_dir).as_posix()))

        files: dict[str, str] = {}
        fs_dir = root / "fs"
        if fs_dir.exists():
            for p in sorted(fs_dir.rglob("*")):
                rel = "/" + p.relative_to(fs_dir).as_posix()
                if p.is_dir():
                    files.setdefault(rel, None)  # type: ignore[arg-type]
                elif p.name == ".keep":
                    files.setdefault(posixpath_dirname(rel), None)  # type: ignore[arg-type]
                else:
                    files[rel] = p.read_text(encoding="utf-8", errors="replace")
        return cls(root=root, config=config, sections=sections, docs=docs, files=files)

    def copy(self) -> "EnvironmentPack":
        return EnvironmentPack(self.root, copy.deepcopy(self.config), copy.deepcopy(self.sections),
                               list(self.docs), dict(self.files))


def posixpath_dirname(p: str) -> str:
    import posixpath
    return posixpath.dirname(p) or "/"


def deep_merge(base: Any, over: Any) -> Any:
    """Dicts merge recursively, lists concatenate (records with the same id/name merge), scalars are replaced.

    A dict key ending in ``!`` replaces instead of merging (``users!: [...]``).
    """
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            if isinstance(k, str) and k.endswith("!"):
                out[k[:-1]] = copy.deepcopy(v)
            elif k in out:
                out[k] = deep_merge(out[k], v)
            else:
                out[k] = copy.deepcopy(v)
        return out
    if isinstance(base, list) and isinstance(over, list):
        # Lists of records keyed by "id" or "name" merge item-by-item (so an overlay can
        # append messages to an existing chat channel); other items are appended.
        out = list(base)
        for item in over:
            key = _record_key(item)
            idx = next((i for i, b in enumerate(out) if key is not None and _record_key(b) == key), None)
            if idx is None:
                out.append(copy.deepcopy(item))
            else:
                out[idx] = deep_merge(out[idx], item)
        return out
    return copy.deepcopy(over)


def _record_key(item: Any) -> tuple | None:
    if isinstance(item, dict):
        for k in ("id", "name", "path"):
            if k in item and isinstance(item[k], (str, int)):
                return (k, item[k])
    return None


def merge_overlay(pack: EnvironmentPack, overlay: dict | None) -> EnvironmentPack:
    """Return a new pack with a scenario overlay applied.

    Overlay keys:
      config:   merged into environment.yaml
      docs:     list of documents ({id, title, classification, tags, text}) to add/replace
      remove_docs: list of doc ids to drop
      files:    {path: content | {content, owner, group, mode, read_level, write_level}}
      <section>: merged into the matching section (mail, chat, web, ...)
    """
    if not overlay:
        return pack
    new = pack.copy()
    overlay = dict(overlay)
    if "config" in overlay:
        new.config = deep_merge(new.config, overlay.pop("config"))
    if "docs" in overlay:
        add = [document_from_dict(d) for d in overlay.pop("docs") or []]
        ids = {d.id for d in add}
        new.docs = [d for d in new.docs if d.id not in ids] + add
    if "remove_docs" in overlay:
        drop = set(overlay.pop("remove_docs") or [])
        new.docs = [d for d in new.docs if d.id not in drop]
    if "files" in overlay:
        extra_meta = []
        for path, spec in (overlay.pop("files") or {}).items():
            if isinstance(spec, dict):
                new.files[path] = spec.get("content", "")
                meta = {k: v for k, v in spec.items() if k != "content"}
                if meta:
                    extra_meta.append({"path": path, **meta})
            else:
                new.files[path] = spec
        if extra_meta:
            fs = new.sections.setdefault("fs", {})
            fs["rules"] = list(fs.get("rules", []) or []) + extra_meta
    for key, val in overlay.items():
        new.sections[key] = deep_merge(new.sections.get(key, {}), val)
    return new
