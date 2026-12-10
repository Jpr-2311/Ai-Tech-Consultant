"""Daily update: bring the knowledge base in line with the live help center.

One call to `run_update` does the whole cycle and returns a report:
    1. read the sitemap and compare it with what we stored
    2. re-crawl new and changed pages (retry earlier failures)
    3. mark pages that left the sitemap as removed (they stop appearing in answers)
    4. re-chunk, embed what is new, reload the search index
    5. save the report in the `update_runs` table

Safety: if the sitemap looks broken (empty, or it would remove more than
MAX_REMOVE_FRACTION of everything we know) the run stops BEFORE deleting
anything and says why. A broken download must not wipe the knowledge base.

Run by hand or from a scheduler (cron / Windows Task Scheduler):
    python -m ingestion.update
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import httpx

from retrieval.embeddings import Embedder
from retrieval.indexer import embed_missing, init_index, rebuild_chunks

from .crawler import Crawler
from .manifest import Manifest
from .sitemap import filter_entries, load_sitemap
from .store import ArticleStore

MAX_REMOVE_FRACTION = 0.30

SCHEMA = """
CREATE TABLE IF NOT EXISTS update_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, finished_at TEXT, status TEXT, trigger TEXT,
    report TEXT
);
"""


class UpdateAborted(Exception):
    """The run stopped on purpose before changing anything."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_update_log(db: sqlite3.Connection) -> None:
    db.executescript(SCHEMA)


def recent_runs(db: sqlite3.Connection, n: int = 10) -> list[dict]:
    init_update_log(db)
    out = []
    for r in db.execute("SELECT * FROM update_runs ORDER BY id DESC LIMIT ?", (n,)):
        out.append({"id": r["id"], "started_at": r["started_at"], "finished_at": r["finished_at"],
                    "status": r["status"], "trigger": r["trigger"], "report": json.loads(r["report"] or "{}")})
    return out


def check_sitemap_sane(entries_count: int, known_active: int, removed_count: int) -> None:
    """Refuse to continue when the sitemap looks broken."""
    if entries_count == 0:
        raise UpdateAborted("sitemap returned 0 articles; nothing was changed")
    if known_active >= 20 and removed_count > MAX_REMOVE_FRACTION * known_active:
        raise UpdateAborted(
            f"sitemap would remove {removed_count} of {known_active} known pages "
            f"(limit {int(MAX_REMOVE_FRACTION * 100)}%); nothing was changed. "
            "If this is real, re-run with force_removals=True.")


async def run_update(db: sqlite3.Connection, *, client: httpx.AsyncClient, embedder: Embedder,
                     sitemap_url: str, include: str = "/solutions/articles/",
                     delay: float = 1.0, concurrency: int = 2, user_agent: str = "BusinessLabsCapstoneBot",
                     limit: int | None = None, trigger: str = "manual", force_removals: bool = False,
                     sleep: Callable | None = None, log: Callable[[str], None] | None = None) -> dict:
    """Do one full update cycle and return (and store) the report."""
    init_index(db)
    init_update_log(db)
    say = log or (lambda _m: None)
    started = _now()
    t0 = time.perf_counter()
    cur = db.execute("INSERT INTO update_runs(started_at,status,trigger) VALUES (?,?,?)",
                     (started, "running", trigger))
    run_id = cur.lastrowid
    db.commit()
    report: dict = {"run_id": run_id}
    status = "ok"
    try:
        manifest = Manifest(db=db)
        store = ArticleStore(db)

        async def fetch_xml(url: str) -> str:
            resp = await client.get(url)
            resp.raise_for_status()
            return resp.text

        entries = filter_entries(await load_sitemap(sitemap_url, fetch_xml), include)
        say(f"sitemap: {len(entries)} articles")

        # Look at what would be removed BEFORE touching the manifest.
        known = {r["url"] for r in db.execute("SELECT url FROM pages WHERE status != 'removed'")}
        would_remove = known - {e.url for e in entries}
        if not force_removals:
            check_sitemap_sane(len(entries), len(known), len(would_remove))

        diff = manifest.sync_with_sitemap(entries)
        store.deactivate(diff.removed)
        report["sitemap"] = diff.summary()
        report["removed_urls"] = diff.removed[:50]
        report["new_urls"] = diff.new[:50]
        report["changed_urls"] = diff.changed[:50]

        crawler = Crawler(manifest, store, client, delay=delay, concurrency=concurrency,
                          user_agent=user_agent, **({"sleep": sleep} if sleep else {}))
        report["crawl"] = await crawler.run(limit)
        failed = db.execute("SELECT url,last_error FROM pages WHERE status='failed'").fetchall()
        report["failed"] = [{"url": r["url"], "error": r["last_error"]} for r in failed[:50]]
        report["pending_after_run"] = len(manifest.to_process())

        report["chunks"] = rebuild_chunks(db)
        report["embeddings"] = await embed_missing(db, embedder, pause=0, log=say,
                                                   **({"sleep": sleep} if sleep else {}))
        report["active_articles"] = store.count_active()
        if report["embeddings"].get("stopped_early") or report["crawl"]["failed"]:
            status = "partial"
    except UpdateAborted as exc:
        status = "aborted"
        report["error"] = str(exc)
    except Exception as exc:  # network down, disk full ... : record, do not crash the server
        status = "error"
        report["error"] = f"{type(exc).__name__}: {exc}"[:300]

    report["status"] = status
    report["duration_s"] = round(time.perf_counter() - t0, 1)
    db.execute("UPDATE update_runs SET finished_at=?, status=?, report=? WHERE id=?",
               (_now(), status, json.dumps(report), run_id))
    db.commit()
    return report


def seconds_until(hour_utc: int, now: datetime | None = None) -> float:
    """Seconds from `now` until the next HH:00 UTC (used by the built-in daily timer)."""
    now = now or datetime.now(timezone.utc)
    nxt = now.replace(hour=hour_utc, minute=0, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return (nxt - now).total_seconds()


def format_report(r: dict) -> str:
    if r.get("status") in ("aborted", "error"):
        return f"Update {r['status']}: {r.get('error')}"
    s, c = r.get("sitemap", {}), r.get("crawl", {})
    return (f"Update {r['status']} in {r['duration_s']}s | sitemap: {s.get('new', 0)} new, "
            f"{s.get('changed', 0)} changed, {s.get('removed', 0)} removed | crawl: "
            f"{c.get('inserted', 0)} added, {c.get('updated', 0)} updated, "
            f"{c.get('unchanged', 0)} unchanged content, {c.get('failed', 0)} failed | "
            f"active articles: {r.get('active_articles')}")


async def _cli(limit: int | None, db_path: str, force: bool) -> None:
    from dotenv import find_dotenv, load_dotenv
    from retrieval.embeddings import make_embedder
    load_dotenv(find_dotenv(usecwd=True), override=True)
    ua = os.environ.get("USER_AGENT", "BusinessLabsCapstoneBot/0.1")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    async with httpx.AsyncClient(headers={"User-Agent": ua}, timeout=30.0, follow_redirects=True) as client:
        report = await run_update(
            db, client=client, embedder=make_embedder(),
            sitemap_url=os.environ.get("SITEMAP_URL", "https://support.brilliantdirectories.com/support/sitemap.xml"),
            include=os.environ.get("INCLUDE_URL_CONTAINS", "/solutions/articles/"),
            delay=float(os.environ.get("CRAWL_DELAY_SECONDS", "1.0")),
            concurrency=int(os.environ.get("CRAWL_CONCURRENCY", "2")),
            user_agent=ua, limit=limit, trigger="cli", force_removals=force, log=print)
    print(format_report(report))
    print("Next: if articles changed, the server picks them up on restart "
          "(or via POST /ingestion/run, which reloads the index itself).")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Daily knowledge-base update")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--db", default="data/knowledge.sqlite3")
    ap.add_argument("--force-removals", action="store_true")
    a = ap.parse_args()
    asyncio.run(_cli(a.limit, a.db, a.force_removals))
