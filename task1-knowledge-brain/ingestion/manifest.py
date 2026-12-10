"""The ingestion manifest: a small SQLite table that remembers every page.

Why: if the crawl stops halfway we resume from here, and each day we compare
today's sitemap against it to find new / changed / removed pages.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .sitemap import SitemapEntry

# Page status values
PENDING = "pending"    # known, not yet fetched (or needs re-fetching)
DONE = "done"          # fetched and processed
FAILED = "failed"      # gave up after retries; will be retried on the next run
REMOVED = "removed"    # no longer in the sitemap; must not appear in answers

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    url          TEXT PRIMARY KEY,
    lastmod      TEXT,
    status       TEXT NOT NULL DEFAULT 'pending',
    attempts     INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    last_error   TEXT,
    first_seen   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
"""


@dataclass
class Diff:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        return {k: len(v) for k, v in vars(self).items()}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Manifest:
    def __init__(self, path: str = ":memory:", db: sqlite3.Connection | None = None):
        """Open `path`, or reuse an existing connection (the API shares its own)."""
        self.db = db if db is not None else sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # --- compare today's sitemap with what we stored -----------------------
    def sync_with_sitemap(self, entries: list[SitemapEntry]) -> Diff:
        """Update the manifest to match the sitemap and report what changed.

        Pages whose status is 'pending' or 'failed' keep that status, so an
        interrupted run simply continues where it stopped.
        """
        diff = Diff()
        now = _now()
        current = {e.url: e for e in entries}
        stored = {r["url"]: r for r in self.db.execute("SELECT * FROM pages")}

        with self.db:  # one transaction: all-or-nothing
            for url, entry in current.items():
                row = stored.get(url)
                if row is None:
                    diff.new.append(url)
                    self.db.execute(
                        "INSERT INTO pages(url,lastmod,status,first_seen,updated_at)"
                        " VALUES (?,?,?,?,?)",
                        (url, entry.lastmod, PENDING, now, now),
                    )
                elif row["status"] == REMOVED:
                    # page came back after being removed: treat as new again
                    diff.new.append(url)
                    self.db.execute(
                        "UPDATE pages SET lastmod=?, status=?, attempts=0, updated_at=? WHERE url=?",
                        (entry.lastmod, PENDING, now, url),
                    )
                elif entry.lastmod != row["lastmod"]:
                    diff.changed.append(url)
                    self.db.execute(
                        "UPDATE pages SET lastmod=?, status=?, attempts=0, updated_at=? WHERE url=?",
                        (entry.lastmod, PENDING, now, url),
                    )
                else:
                    diff.unchanged.append(url)

            for url, row in stored.items():
                if url not in current and row["status"] != REMOVED:
                    diff.removed.append(url)
                    self.db.execute(
                        "UPDATE pages SET status=?, updated_at=? WHERE url=?",
                        (REMOVED, now, url),
                    )
        return diff

    # --- progress tracking used by the crawler -----------------------------
    def to_process(self, limit: int | None = None, max_attempts: int = 5) -> list[str]:
        """URLs still needing work (pending first, then failed ones to retry).

        A page that failed `max_attempts` times is left alone so one broken URL
        is not retried forever.
        """
        sql = (
            "SELECT url FROM pages WHERE status IN ('pending','failed') AND attempts < ?"
            " ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, url"
        )
        params: list = [max_attempts]
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [r["url"] for r in self.db.execute(sql, params)]

    def mark_done(self, url: str, content_hash: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE pages SET status=?, content_hash=?, last_error=NULL,"
                " attempts=attempts+1, updated_at=? WHERE url=?",
                (DONE, content_hash, _now(), url),
            )

    def mark_failed(self, url: str, error: str) -> None:
        with self.db:
            self.db.execute(
                "UPDATE pages SET status=?, last_error=?, attempts=attempts+1,"
                " updated_at=? WHERE url=?",
                (FAILED, error[:500], _now(), url),
            )

    def counts(self) -> dict[str, int]:
        rows = self.db.execute("SELECT status, COUNT(*) n FROM pages GROUP BY status")
        return {r["status"]: r["n"] for r in rows}
