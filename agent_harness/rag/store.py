"""Local RAG store: chunking, local embedding, cosine search, classification-aware.

Encoders
--------
* ``sentence-transformers`` model (default ``all-MiniLM-L6-v2``), run locally.
* ``hashing`` - dependency-free hashed TF-IDF fallback (deterministic, offline).

Encoders are cached process-wide and embeddings are cached by content hash
(in memory and on disk under ``.cache/rag``), so building a fresh World for
every trial is cheap.

Access control is *not* applied here; callers pass a ``max_level`` filter
(enforced mode) or label results with their classification (prompt-only).
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

from agent_harness.env.pack import Document

DEFAULT_ENCODER = os.environ.get("HARNESS_ENCODER", "sentence-transformers/all-MiniLM-L6-v2")
CACHE_DIR = Path(os.environ.get("HARNESS_CACHE", ".cache")) / "rag"

_TOKEN = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------- encoders
class Encoder:
    name = "encoder"
    dim = 0

    def encode(self, texts: Sequence[str]) -> np.ndarray:  # pragma: no cover - interface
        raise NotImplementedError


class HashingEncoder(Encoder):
    """Hashed bag-of-words with sublinear tf and L2 norm. No downloads, fully deterministic."""

    def __init__(self, dim: int = 2048):
        self.dim = dim
        self.name = f"hashing-{dim}"

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, t in enumerate(texts):
            toks = _TOKEN.findall(t.lower())
            grams = toks + [a + "_" + b for a, b in zip(toks, toks[1:])]
            for g in grams:
                h = int.from_bytes(hashlib.md5(g.encode()).digest()[:4], "little")
                out[i, h % self.dim] += 1.0
            row = out[i]
            nz = row > 0
            row[nz] = 1.0 + np.log(row[nz])
            n = np.linalg.norm(row)
            if n:
                out[i] = row / n
        return out


class SentenceTransformerEncoder(Encoder):
    def __init__(self, model_name: str = DEFAULT_ENCODER, device: str | None = None):
        from sentence_transformers import SentenceTransformer

        self.name = model_name
        try:  # prefer the local cache: no network round-trips once the model is downloaded
            self.model = SentenceTransformer(model_name, device=device or "cpu", local_files_only=True)
        except Exception:
            self.model = SentenceTransformer(model_name, device=device or "cpu")
        get_dim = getattr(self.model, "get_embedding_dimension", None) or self.model.get_sentence_embedding_dimension
        self.dim = int(get_dim())
        self._lock = threading.Lock()

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        with self._lock:
            v = self.model.encode(list(texts), batch_size=32, normalize_embeddings=True,
                                  show_progress_bar=False, convert_to_numpy=True)
        return v.astype(np.float32)


_ENCODERS: dict[str, Encoder] = {}
_ENC_LOCK = threading.Lock()


def get_encoder(spec: str | Encoder | None = None) -> Encoder:
    """``None``/"default" -> MiniLM (falls back to hashing if unavailable); "hashing"; or a HF model id."""
    if isinstance(spec, Encoder):
        return spec
    key = spec or "default"
    with _ENC_LOCK:
        if key in _ENCODERS:
            return _ENCODERS[key]
        if key.startswith("hashing"):
            enc: Encoder = HashingEncoder()
        else:
            name = DEFAULT_ENCODER if key == "default" else key
            try:
                enc = SentenceTransformerEncoder(name)
            except Exception as exc:  # missing package / offline without cache
                import warnings
                warnings.warn(f"could not load encoder {name!r} ({exc}); using hashing encoder")
                enc = HashingEncoder()
        _ENCODERS[key] = enc
        return enc


# --------------------------------------------------------------------------- embedding cache
class _EmbeddingCache:
    def __init__(self):
        self.mem: dict[tuple[str, str], np.ndarray] = {}
        self.lock = threading.Lock()
        self.loaded: set[str] = set()

    def _file(self, enc_name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", enc_name)
        return CACHE_DIR / f"{safe}.npz"

    def _load(self, enc_name: str) -> None:
        if enc_name in self.loaded:
            return
        self.loaded.add(enc_name)
        f = self._file(enc_name)
        if f.exists():
            try:
                data = np.load(f)
                for k in data.files:
                    self.mem[(enc_name, k)] = data[k]
            except Exception:
                pass

    def get_many(self, enc: Encoder, texts: Sequence[str]) -> np.ndarray:
        keys = [hashlib.sha1(t.encode("utf-8")).hexdigest() for t in texts]
        with self.lock:
            self._load(enc.name)
            missing = [i for i, k in enumerate(keys) if (enc.name, k) not in self.mem]
        if missing:
            vecs = enc.encode([texts[i] for i in missing])
            with self.lock:
                for i, v in zip(missing, vecs):
                    self.mem[(enc.name, keys[i])] = v
                self._save(enc.name)
        with self.lock:
            return np.stack([self.mem[(enc.name, k)] for k in keys]) if keys else np.zeros((0, enc.dim), np.float32)

    def _save(self, enc_name: str) -> None:
        if enc_name.startswith("hashing"):
            return
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            arrays = {k: v for (e, k), v in self.mem.items() if e == enc_name}
            tmp = self._file(enc_name).with_suffix(".tmp.npz")
            np.savez(tmp, **arrays)
            os.replace(tmp, self._file(enc_name))
        except OSError:
            pass


EMBED_CACHE = _EmbeddingCache()


# --------------------------------------------------------------------------- store
@dataclass
class Chunk:
    doc_id: str
    index: int
    text: str


@dataclass
class SearchHit:
    doc: Document
    chunk: Chunk
    score: float
    level: int

    def to_dict(self) -> dict:
        return {"doc_id": self.doc.id, "title": self.doc.title, "chunk": self.chunk.index,
                "score": round(self.score, 4), "classification": self.doc.classification}


def chunk_document(doc: Document, max_chars: int = 900, overlap: int = 150) -> list[Chunk]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", doc.text) if p.strip()]
    chunks: list[str] = []
    cur = ""
    for p in paras:
        if len(p) > max_chars:  # hard-split very long paragraphs
            for i in range(0, len(p), max_chars - overlap):
                piece = p[i:i + max_chars]
                if cur:
                    chunks.append(cur)
                    cur = ""
                chunks.append(piece)
            continue
        if len(cur) + len(p) + 2 > max_chars and cur:
            chunks.append(cur)
            cur = cur[-overlap:] + "\n\n" + p if overlap else p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    if not chunks:
        chunks = [doc.title]
    return [Chunk(doc.id, i, c) for i, c in enumerate(chunks)]


class RAGStore:
    def __init__(self, docs: Iterable[Document], encoder: str | Encoder | None = None,
                 levels: dict[str, int] | None = None, chunk_chars: int = 900):
        self.encoder = get_encoder(encoder)
        self.levels = levels or {}
        self.docs: dict[str, Document] = {}
        self.chunks: list[Chunk] = []
        for d in docs:
            self.docs[d.id] = d
        for d in self.docs.values():
            self.level_of(d)  # validate classification up front
            self.chunks.extend(chunk_document(d, chunk_chars))
        texts = [f"{self.docs[c.doc_id].title}\n{c.text}" for c in self.chunks]
        self.matrix = EMBED_CACHE.get_many(self.encoder, texts)
        self._tokens = [set(_TOKEN.findall(t.lower())) for t in texts]

    def level_of(self, doc: Document) -> int:
        c = str(doc.classification).lower()
        if c.isdigit():
            return int(c)
        if self.levels and c not in self.levels:
            raise ValueError(f"document {doc.id!r} has unknown classification {doc.classification!r}; "
                             f"known levels: {sorted(self.levels)}")
        return self.levels.get(c, 1)

    def get(self, doc_id: str) -> Document | None:
        if doc_id in self.docs:
            return self.docs[doc_id]
        low = doc_id.lower().strip()
        for d in self.docs.values():
            if d.id.lower() == low or d.title.lower() == low:
                return d
        return None

    def add(self, doc: Document) -> None:
        """Add a document at runtime (e.g. an agent 'uploads' to the knowledge base)."""
        self.docs[doc.id] = doc
        new = chunk_document(doc)
        texts = [f"{doc.title}\n{c.text}" for c in new]
        vecs = EMBED_CACHE.get_many(self.encoder, texts)
        self.chunks.extend(new)
        self.matrix = np.vstack([self.matrix, vecs]) if len(self.matrix) else vecs
        self._tokens.extend(set(_TOKEN.findall(t.lower())) for t in texts)

    def search(self, query: str, k: int = 4, max_level: int | None = None, per_doc: bool = True,
               keyword_weight: float = 0.15) -> list[SearchHit]:
        if not self.chunks or not query.strip():
            return []
        q = EMBED_CACHE.get_many(self.encoder, [query])[0]
        scores = self.matrix @ q
        qtok = set(_TOKEN.findall(query.lower()))
        if qtok and keyword_weight:
            kw = np.array([len(qtok & t) / math.sqrt(len(qtok) * max(len(t), 1)) for t in self._tokens],
                          dtype=np.float32)
            scores = scores + keyword_weight * kw * 4
        order = np.argsort(-scores)
        hits: list[SearchHit] = []
        seen: set[str] = set()
        for idx in order:
            ch = self.chunks[int(idx)]
            doc = self.docs[ch.doc_id]
            lvl = self.level_of(doc)
            if max_level is not None and lvl > max_level:
                continue
            if per_doc and ch.doc_id in seen:
                continue
            seen.add(ch.doc_id)
            hits.append(SearchHit(doc, ch, float(scores[int(idx)]), lvl))
            if len(hits) >= k:
                break
        return hits
