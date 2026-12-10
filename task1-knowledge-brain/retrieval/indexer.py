"""Build and maintain the search index: chunks, keyword index, vectors.

Safe to re-run: unchanged articles are skipped, changed articles are re-chunked
(old chunks deleted first, so no duplicates), removed articles are dropped, and
a text that already has a vector is never embedded twice.

    python -m retrieval.indexer            # build / update the index
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import struct
from typing import Awaitable, Callable

from .chunker import ChunkConfig, chunk_article
from .embeddings import Embedder

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id   TEXT PRIMARY KEY,
    url        TEXT NOT NULL,
    idx        INTEGER NOT NULL,
    title      TEXT NOT NULL,
    heading    TEXT NOT NULL,
    text       TEXT NOT NULL,
    embed_text TEXT NOT NULL,
    text_hash  TEXT NOT NULL,
    images     TEXT NOT NULL,          -- JSON list of {url, alt}
    kind       TEXT NOT NULL DEFAULT 'text'
);
CREATE INDEX IF NOT EXISTS idx_chunks_url ON chunks(url);
CREATE INDEX IF NOT EXISTS idx_chunks_hash ON chunks(text_hash);
CREATE TABLE IF NOT EXISTS chunk_vectors (
    text_hash TEXT NOT NULL,
    model     TEXT NOT NULL,
    dim       INTEGER NOT NULL,
    vec       BLOB NOT NULL,
    PRIMARY KEY (text_hash, model)
);
CREATE TABLE IF NOT EXISTS indexed_articles (
    url          TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    config       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS image_descriptions (
    image_url   TEXT PRIMARY KEY,
    article_url TEXT NOT NULL,
    title       TEXT NOT NULL,
    section     TEXT NOT NULL,
    alt         TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL,          -- done | skipped | failed
    informative INTEGER NOT NULL DEFAULT 0,
    description TEXT,
    labels      TEXT,                   -- JSON list of visible UI labels
    uncertainty TEXT,
    model       TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    updated_at  TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_id UNINDEXED, title, heading, text, tokenize='porter unicode61'
);
"""


def pack(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def unpack(blob: bytes) -> list[float]:
    return list(struct.unpack(f"{len(blob) // 4}f", blob))


def _sha(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def init_index(db: sqlite3.Connection) -> None:
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)


def _drop_chunks(db: sqlite3.Connection, url: str) -> None:
    db.execute("DELETE FROM chunks_fts WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE url=?)", (url,))
    db.execute("DELETE FROM chunks WHERE url=?", (url,))


def rebuild_chunks(db: sqlite3.Connection, cfg: ChunkConfig | None = None) -> dict[str, int]:
    """Re-chunk new/changed articles and drop chunks of removed ones (no embedding yet)."""
    cfg = cfg or ChunkConfig()
    cfg_key = json.dumps(vars(cfg), sort_keys=True)
    done = {r["url"]: (r["content_hash"], r["config"])
            for r in db.execute("SELECT * FROM indexed_articles")}
    stats = {"indexed": 0, "skipped": 0, "removed": 0}

    for art in db.execute("SELECT url,title,sections,images,content_hash,active FROM articles").fetchall():
        url = art["url"]
        with db:
            if not art["active"]:
                if url in done:
                    _drop_chunks(db, url)
                    db.execute("DELETE FROM indexed_articles WHERE url=?", (url,))
                    stats["removed"] += 1
                continue
            if done.get(url) == (art["content_hash"], cfg_key):
                stats["skipped"] += 1
                continue
            _drop_chunks(db, url)
            chunks = chunk_article(art["title"], json.loads(art["sections"]),
                                   json.loads(art["images"]), cfg)
            for c in chunks:
                cid = f"{_sha(url)[:12]}:{c.idx}"
                embed_text = f"{art['title']} — {c.heading}\n{c.text}"
                db.execute(
                    "INSERT INTO chunks(chunk_id,url,idx,title,heading,text,embed_text,text_hash,images)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (cid, url, c.idx, art["title"], c.heading, c.text, embed_text,
                     _sha(embed_text), json.dumps(c.images)))
                db.execute("INSERT INTO chunks_fts(chunk_id,title,heading,text) VALUES (?,?,?,?)",
                           (cid, art["title"], c.heading, c.text))
            db.execute("INSERT OR REPLACE INTO indexed_articles VALUES (?,?,?)",
                       (url, art["content_hash"], cfg_key))
            stats["indexed"] += 1
    rebuild_image_chunks(db)  # re-attach screenshot chunks (also after an article was re-chunked)
    return stats


def rebuild_image_chunks(db: sqlite3.Connection) -> int:
    """Turn described screenshots into searchable chunks (one per image).

    Only images of active articles are used, and existing image chunks are
    left alone, so running this twice never duplicates anything.
    """
    rows = db.execute(
        "SELECT d.* FROM image_descriptions d JOIN articles a ON a.url=d.article_url AND a.active=1"
        " WHERE d.status='done' AND d.informative=1").fetchall()
    added = 0
    with db:
        for r in rows:
            cid = f"img:{_sha(r['image_url'])[:14]}"
            if db.execute("SELECT 1 FROM chunks WHERE chunk_id=?", (cid,)).fetchone():
                continue
            labels = ", ".join(json.loads(r["labels"] or "[]"))
            text = (f"Screenshot in \"{r['title']}\", section \"{r['section']}\": {r['description']}"
                    + (f" Visible labels: {labels}." if labels else "")
                    + (f" (Uncertain: {r['uncertainty']})" if r["uncertainty"] else ""))
            embed_text = f"{r['title']} — {r['section']}\n{text}"
            db.execute(
                "INSERT INTO chunks(chunk_id,url,idx,title,heading,text,embed_text,text_hash,images,kind)"
                " VALUES (?,?,?,?,?,?,?,?,?,'image')",
                (cid, r["article_url"], 1000, r["title"], r["section"], text, embed_text,
                 _sha(embed_text), json.dumps([{"url": r["image_url"], "alt": r["alt"]}])))
            db.execute("INSERT INTO chunks_fts(chunk_id,title,heading,text) VALUES (?,?,?,?)",
                       (cid, r["title"], r["section"], text))
            added += 1
    return added


async def embed_missing(db: sqlite3.Connection, embedder: Embedder, *, batch_size: int = 32,
                        pause: float = 0.5, retries: int = 3,
                        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                        log: Callable[[str], None] | None = None) -> dict:
    """Embed every chunk text that has no vector yet. Stops cleanly if the API
    keeps failing; run again to continue (finished batches are already saved)."""
    rows = db.execute(
        "SELECT DISTINCT c.text_hash, c.embed_text FROM chunks c LEFT JOIN chunk_vectors v"
        " ON v.text_hash=c.text_hash AND v.model=? WHERE v.text_hash IS NULL",
        (embedder.model,)).fetchall()
    stats = {"embedded": 0, "pending": len(rows), "stopped_early": False}

    for start in range(0, len(rows), batch_size):
        batch = rows[start:start + batch_size]
        vectors = None
        for attempt in range(1, retries + 1):
            try:
                vectors = await embedder.embed([r["embed_text"] for r in batch])
                break
            except Exception as exc:  # rate limit, network ...
                stats["last_error"] = str(exc)[:200]
                if attempt < retries:
                    await sleep(20 * attempt)
        if vectors is None:
            stats["stopped_early"] = True
            break
        with db:
            db.executemany(
                "INSERT OR REPLACE INTO chunk_vectors(text_hash,model,dim,vec) VALUES (?,?,?,?)",
                [(r["text_hash"], embedder.model, len(v), pack(v)) for r, v in zip(batch, vectors)])
        stats["embedded"] += len(batch)
        stats["pending"] -= len(batch)
        if log and (start // batch_size) % 10 == 0:
            log(f"  embedded {stats['embedded']} / {stats['embedded'] + stats['pending']}")
        if pause:
            await sleep(pause)
    return stats


async def main() -> None:
    from dotenv import find_dotenv, load_dotenv
    from .embeddings import LocalEmbedder, make_embedder

    load_dotenv(find_dotenv(usecwd=True), override=True)
    db = sqlite3.connect(os.environ.get("DB_PATH", "data/knowledge.sqlite3"))
    init_index(db)
    print("Chunking:", rebuild_chunks(db))
    print("Screenshot chunks:", db.execute("SELECT COUNT(*) FROM chunks WHERE kind='image'").fetchone()[0])
    total = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    embedder = make_embedder()
    print(f"Chunks in index: {total}. Embedding with {embedder.model} (can take several minutes)...")
    local = isinstance(embedder, LocalEmbedder)
    print("Embedding:", await embed_missing(db, embedder, pause=0 if local else 0.5, log=print))


if __name__ == "__main__":
    asyncio.run(main())
