"""History index: ledger records + embeddings of each unique "payee | narration".

Stored under ``index_dir`` on the local disk only. Re-indexing reuses cached
vectors, so only new texts are sent to the (local) embedding model.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import numpy as np

from .ledger import Ledger, Record, normalize

EMBED_BATCH = 64


class Embedder(Protocol):
    def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...


@dataclass
class HistoryIndex:
    records: list[Record]
    accounts: list[str]
    texts: list[str]
    vectors: np.ndarray  # (n_texts, dim), L2-normalised; may be empty
    embed_model: str | None

    # ---- construction -------------------------------------------------
    @classmethod
    def build(
        cls,
        ledger: Ledger,
        embedder: Embedder | None,
        embed_model: str | None,
        fallback_model: str | None = None,
        cache: "HistoryIndex | None" = None,
        log=lambda *_: None,
    ) -> "HistoryIndex":
        records = ledger.records()
        texts = sorted({r.text for r in records})
        vectors = np.zeros((0, 0), dtype=np.float32)
        used_model = None
        if embedder is not None and embed_model:
            vectors, used_model = _embed_all(
                embedder, texts, embed_model, fallback_model, cache, log
            )
        return cls(records, ledger.open_accounts, texts, vectors, used_model)

    def filtered(self, before: dt.date) -> "HistoryIndex":
        """A view containing only history strictly before `before` (for eval)."""
        recs = [r for r in self.records if r.date < before]
        keep = {r.text for r in recs}
        idx = [i for i, t in enumerate(self.texts) if t in keep]
        vecs = self.vectors[idx] if self.vectors.size else self.vectors
        return HistoryIndex(recs, self.accounts, [self.texts[i] for i in idx], vecs, self.embed_model)

    # ---- persistence --------------------------------------------------
    def save(self, d: Path) -> None:
        d.mkdir(parents=True, exist_ok=True)
        meta = {"version": 1, "embed_model": self.embed_model, "accounts": self.accounts}
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")
        recs = [
            [r.date.isoformat(), r.payee, r.narration, [[a, str(n)] for a, n in r.postings]]
            for r in self.records
        ]
        (d / "records.json").write_text(json.dumps(recs, ensure_ascii=False), "utf-8")
        np.savez_compressed(
            d / "embeddings.npz", texts=np.array(self.texts, dtype=object), vectors=self.vectors
        )

    @classmethod
    def load(cls, d: Path) -> "HistoryIndex":
        meta = json.loads((d / "meta.json").read_text("utf-8"))
        recs = [
            Record(dt.date.fromisoformat(day), payee, narr, tuple((a, Decimal(n)) for a, n in posts))
            for day, payee, narr, posts in json.loads((d / "records.json").read_text("utf-8"))
        ]
        z = np.load(d / "embeddings.npz", allow_pickle=True)
        return cls(recs, meta["accounts"], list(z["texts"]), z["vectors"], meta["embed_model"])

    # ---- queries ------------------------------------------------------
    def payee_labels(self, source: str | None) -> dict[str, Counter]:
        """normalised payee (or narration if no payee) -> Counter(account)."""
        table: dict[str, Counter] = defaultdict(Counter)
        for r in self.records:
            key = normalize(r.payee) or normalize(r.narration)
            if not key:
                continue
            if source is not None and source not in (a for a, _ in r.postings):
                # only learn from txns seen from a funding side compatible with source
                if r.funding_account() is None:
                    continue
            label = r.label_for(source)
            if label:
                table[key][label] += 1
        return table

    def similar(self, query_vec: np.ndarray, k: int) -> list[tuple[str, float]]:
        if not self.vectors.size or not len(self.texts):
            return []
        sims = self.vectors @ query_vec
        top = np.argsort(-sims)[:k]
        return [(self.texts[i], float(sims[i])) for i in top]

    def records_by_text(self) -> dict[str, list[Record]]:
        m: dict[str, list[Record]] = defaultdict(list)
        for r in self.records:
            m[r.text].append(r)
        return m


def _normalise(v: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(v, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return (v / norms).astype(np.float32)


def embed_texts(embedder: Embedder, model: str, texts: list[str]) -> np.ndarray:
    chunks = []
    for i in range(0, len(texts), EMBED_BATCH):
        chunks.append(np.asarray(embedder.embed(model, texts[i : i + EMBED_BATCH]), dtype=np.float32))
    return _normalise(np.vstack(chunks)) if chunks else np.zeros((0, 0), np.float32)


def resolve_embed_model(embedder: Embedder, primary: str, fallback: str | None, log) -> str:
    from .ollama import ModelNotFound

    try:
        embedder.embed(primary, ["probe"])
        return primary
    except ModelNotFound:
        if not fallback:
            raise
        log(f"embedding model {primary!r} not available, falling back to {fallback!r} "
            f"(run `ollama pull {primary}` for better Chinese support)")
        embedder.embed(fallback, ["probe"])
        return fallback


def _embed_all(embedder, texts, primary, fallback, cache, log):
    model = resolve_embed_model(embedder, primary, fallback, log)
    cached: dict[str, np.ndarray] = {}
    if cache is not None and cache.embed_model == model and cache.vectors.size:
        cached = {t: cache.vectors[i] for i, t in enumerate(cache.texts)}
    todo = [t for t in texts if t not in cached]
    log(f"embedding {len(todo)} new texts with {model} ({len(texts) - len(todo)} cached)")
    new = embed_texts(embedder, model, todo) if todo else None
    if new is not None:
        cached.update(zip(todo, new))
    if not texts:
        return np.zeros((0, 0), np.float32), model
    return np.vstack([cached[t] for t in texts]).astype(np.float32), model
