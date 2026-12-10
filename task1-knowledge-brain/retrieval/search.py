"""Three ways to search the chunks: keyword, semantic (vector), and hybrid.

We build all three on purpose: the brief says to compare them on real
questions instead of picking by theory. Removed articles never appear.

    python -m retrieval.search "how do I change my logo" --mode hybrid
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
from dataclasses import dataclass

import numpy as np

from .embeddings import Embedder
from .indexer import init_index, unpack

STOPWORDS = {"a", "an", "the", "is", "are", "to", "of", "in", "on", "for", "and", "or", "do",
             "does", "how", "what", "can", "i", "my", "me", "it", "be", "with", "this", "that"}
RRF_K = 60  # standard constant for reciprocal rank fusion


@dataclass
class Hit:
    chunk_id: str
    url: str
    title: str
    heading: str
    text: str
    images: list[dict]
    score: float
    source: str  # keyword | semantic | hybrid


class Searcher:
    def __init__(self, db: sqlite3.Connection, embedder: Embedder | None = None):
        self.db, self.embedder = db, embedder
        init_index(db)
        self._ids: list[str] = []
        self._matrix: np.ndarray | None = None

    def _hit(self, row: sqlite3.Row, score: float, source: str) -> Hit:
        return Hit(row["chunk_id"], row["url"], row["title"], row["heading"], row["text"],
                   json.loads(row["images"]), score, source)

    def _chunk_rows(self, ids: list[str]) -> dict[str, sqlite3.Row]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self.db.execute(
            f"SELECT c.* FROM chunks c JOIN articles a ON a.url=c.url AND a.active=1"
            f" WHERE c.chunk_id IN ({marks})", ids).fetchall()
        return {r["chunk_id"]: r for r in rows}

    # -- keyword (SQLite FTS5, BM25 ranking) --------------------------------
    def keyword(self, query: str, k: int = 10) -> list[Hit]:
        words = [w for w in re.findall(r"\w+", query.lower()) if w not in STOPWORDS and len(w) > 1]
        if not words:
            return []
        match = " OR ".join(f'"{w}"' for w in words)
        found = self.db.execute(
            "SELECT chunk_id, bm25(chunks_fts, 0, 3.0, 2.0, 1.0) AS s FROM chunks_fts"
            " WHERE chunks_fts MATCH ? ORDER BY s LIMIT ?", (match, k * 3)).fetchall()
        rows = self._chunk_rows([f["chunk_id"] for f in found])
        hits = [self._hit(rows[f["chunk_id"]], -f["s"], "keyword")
                for f in found if f["chunk_id"] in rows]
        return hits[:k]

    # -- semantic (cosine similarity over stored vectors) -------------------
    def reload_vectors(self) -> int:
        rows = self.db.execute(
            "SELECT c.chunk_id, v.vec FROM chunks c"
            " JOIN chunk_vectors v ON v.text_hash=c.text_hash AND v.model=?"
            " JOIN articles a ON a.url=c.url AND a.active=1", (self.embedder.model,)).fetchall()
        self._ids = [r["chunk_id"] for r in rows]
        self._matrix = (np.array([unpack(r["vec"]) for r in rows], dtype=np.float32)
                        if rows else np.zeros((0, 1), dtype=np.float32))
        return len(self._ids)

    async def semantic(self, query: str, k: int = 10) -> list[Hit]:
        if self.embedder is None:
            raise RuntimeError("semantic search needs an embedder")
        if self._matrix is None:
            self.reload_vectors()
        if not self._ids:
            return []
        q = np.array((await self.embedder.embed([query], is_query=True))[0], dtype=np.float32)
        scores = self._matrix @ q  # vectors are unit length, so this is cosine similarity
        top = np.argsort(-scores)[:k]
        rows = self._chunk_rows([self._ids[i] for i in top])
        return [self._hit(rows[self._ids[i]], float(scores[i]), "semantic")
                for i in top if self._ids[i] in rows]

    # -- hybrid (reciprocal rank fusion of both lists) ----------------------
    async def hybrid(self, query: str, k: int = 10) -> list[Hit]:
        lists = [self.keyword(query, k * 2), await self.semantic(query, k * 2)]
        fused: dict[str, float] = {}
        by_id: dict[str, Hit] = {}
        for hits in lists:
            for rank, h in enumerate(hits):
                fused[h.chunk_id] = fused.get(h.chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)
                by_id.setdefault(h.chunk_id, h)
        best = sorted(fused, key=fused.get, reverse=True)[:k]
        return [Hit(**{**vars(by_id[i]), "score": fused[i], "source": "hybrid"}) for i in best]

    async def search(self, query: str, mode: str = "hybrid", k: int = 10) -> list[Hit]:
        if mode == "keyword":
            return self.keyword(query, k)
        if mode == "semantic":
            return await self.semantic(query, k)
        return await self.hybrid(query, k)


async def _cli() -> None:
    import argparse
    from dotenv import find_dotenv, load_dotenv
    from .embeddings import make_embedder

    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--mode", default="hybrid", choices=["keyword", "semantic", "hybrid"])
    ap.add_argument("-k", type=int, default=5)
    args = ap.parse_args()
    load_dotenv(find_dotenv(usecwd=True), override=True)
    db = sqlite3.connect(os.environ.get("DB_PATH", "data/knowledge.sqlite3"))
    searcher = Searcher(db, make_embedder() if args.mode != "keyword" else None)
    for i, h in enumerate(await searcher.search(args.question, args.mode, args.k), 1):
        print(f"{i}. [{h.score:.3f}] {h.title} > {h.heading}  ({len(h.images)} img)\n   {h.url}")
        print("   " + h.text[:160].replace("\n", " ") + "...")


if __name__ == "__main__":
    asyncio.run(_cli())
