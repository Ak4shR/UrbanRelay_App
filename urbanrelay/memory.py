"""Vector memory of past incidents and how they turned out.

Embeddings are hashed character n-gram TF vectors (scikit-learn ``HashingVectorizer``):
deterministic, dependency-light and free, so the memory works with or without an API key.
Vectors live in SQLite with an in-process numpy matrix for cosine search.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from typing import Any

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer

DIM = 2**12


@dataclass
class MemoryHit:
    key: str
    text: str
    meta: dict[str, Any]
    similarity: float


class VectorMemory:
    def __init__(self, path: str = ":memory:"):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS memory (key TEXT PRIMARY KEY, text TEXT NOT NULL, meta TEXT NOT NULL,"
            " vec BLOB NOT NULL)"
        )
        self._vectorizer = HashingVectorizer(
            n_features=DIM, analyzer="char_wb", ngram_range=(3, 5), alternate_sign=False, norm="l2"
        )
        self._keys: list[str] = []
        self._texts: list[str] = []
        self._metas: list[dict[str, Any]] = []
        self._matrix = np.zeros((0, DIM), dtype=np.float32)
        self._load()

    def _embed(self, texts: list[str]) -> np.ndarray:
        cleaned = [t.lower().strip() or "empty" for t in texts]
        return self._vectorizer.transform(cleaned).toarray().astype(np.float32)

    def _load(self) -> None:
        rows = self._db.execute("SELECT key, text, meta, vec FROM memory").fetchall()
        if not rows:
            return
        self._keys = [r[0] for r in rows]
        self._texts = [r[1] for r in rows]
        self._metas = [json.loads(r[2]) for r in rows]
        self._matrix = np.vstack([np.frombuffer(r[3], dtype=np.float32) for r in rows])

    def __len__(self) -> int:
        return len(self._keys)

    def add(self, key: str, text: str, meta: dict[str, Any] | None = None) -> None:
        self.add_many([(key, text, meta or {})])

    def add_many(self, items: list[tuple[str, str, dict[str, Any]]]) -> None:
        if not items:
            return
        with self._lock:
            vecs = self._embed([t for _, t, _ in items])
            for (key, text, meta), vec in zip(items, vecs, strict=True):
                self._db.execute(
                    "INSERT OR REPLACE INTO memory (key, text, meta, vec) VALUES (?, ?, ?, ?)",
                    (key, text, json.dumps(meta, default=str), vec.tobytes()),
                )
                if key in self._keys:
                    idx = self._keys.index(key)
                    self._texts[idx], self._metas[idx] = text, meta
                    self._matrix[idx] = vec
                else:
                    self._keys.append(key)
                    self._texts.append(text)
                    self._metas.append(meta)
                    self._matrix = np.vstack([self._matrix, vec[None, :]])
            self._db.commit()

    def search(
        self, text: str, k: int = 3, min_similarity: float = 0.25, where: dict[str, Any] | None = None
    ) -> list[MemoryHit]:
        with self._lock:
            if not self._keys or k <= 0:
                return []
            q = self._embed([text])[0]
            sims = self._matrix @ q
            order = np.argsort(-sims)
            hits: list[MemoryHit] = []
            for idx in order:
                sim = float(sims[idx])
                if sim < min_similarity:
                    break
                meta = self._metas[idx]
                if where and any(meta.get(f) != v for f, v in where.items()):
                    continue
                hits.append(MemoryHit(self._keys[idx], self._texts[idx], meta, round(sim, 3)))
                if len(hits) >= k:
                    break
            return hits
