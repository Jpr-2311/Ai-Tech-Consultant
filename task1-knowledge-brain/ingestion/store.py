"""Where parsed articles live. One row per URL, so re-saving never duplicates."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone

from .parser import Article

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    url          TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    body_text    TEXT NOT NULL,
    sections     TEXT NOT NULL,   -- JSON list
    images       TEXT NOT NULL,   -- JSON list
    content_hash TEXT NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1,  -- 0 = removed from the help center
    ingested_at  TEXT NOT NULL
);
"""


class ArticleStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def upsert(self, a: Article) -> str:
        """Save an article. Returns 'inserted', 'updated' or 'unchanged'."""
        row = self.db.execute(
            "SELECT content_hash, active FROM articles WHERE url=?", (a.url,)
        ).fetchone()
        if row and row["content_hash"] == a.content_hash and row["active"]:
            return "unchanged"
        values = (a.title, a.body_text,
                  json.dumps([asdict(s) for s in a.sections]),
                  json.dumps([asdict(i) for i in a.images]),
                  a.content_hash, datetime.now(timezone.utc).isoformat(timespec="seconds"))
        with self.db:
            if row is None:
                self.db.execute(
                    "INSERT INTO articles(title,body_text,sections,images,content_hash,"
                    "ingested_at,url) VALUES (?,?,?,?,?,?,?)", (*values, a.url))
                return "inserted"
            self.db.execute(
                "UPDATE articles SET title=?,body_text=?,sections=?,images=?,"
                "content_hash=?,ingested_at=?,active=1 WHERE url=?", (*values, a.url))
        return "updated"

    def deactivate(self, urls: list[str]) -> None:
        """Removed pages stay on record but must never appear in answers."""
        with self.db:
            self.db.executemany("UPDATE articles SET active=0 WHERE url=?", [(u,) for u in urls])

    def count_active(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM articles WHERE active=1").fetchone()[0]

    def get(self, url: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM articles WHERE url=?", (url,)).fetchone()
