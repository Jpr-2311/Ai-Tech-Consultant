import asyncio
import sqlite3
from datetime import datetime, timezone

import httpx
from fastapi.testclient import TestClient

from app.main import create_app
from ingestion.update import recent_runs, run_update, seconds_until
from retrieval.search import Searcher
from tests.test_retrieval import FakeEmbedder, no_sleep

SM = "https://h.test/sitemap.xml"


def sitemap(pages):
    rows = "".join(f"<url><loc>https://h.test/solutions/articles/{k}</loc><lastmod>{v[0]}</lastmod></url>"
                   for k, v in pages.items())
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'


class Site:
    """A tiny fake help center whose pages we can edit between runs."""
    def __init__(self, pages):
        self.pages, self.down = pages, set()

    def handler(self, req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap(self.pages))
        key = req.url.path.rsplit("/", 1)[-1]
        if key in self.down or key not in self.pages:
            return httpx.Response(500)
        html = (f"<html><body><main><h1>{key} title</h1><p>{self.pages[key][1]} "
                + "More helpful words here. " * 4 + "</p></main></body></html>")
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})


def update(db, site, **kw):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(site.handler)) as c:
            return await run_update(db, client=c, embedder=FakeEmbedder(), sitemap_url=SM,
                                    delay=0, sleep=no_sleep, **kw)
    return asyncio.run(go())


def new_db():
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    return db


def search_urls(db, q):
    s = Searcher(db, FakeEmbedder())
    return {h.url.rsplit("/", 1)[-1] for h in s.keyword(q, 10)}


def test_first_run_then_add_update_remove():
    db = new_db()
    site = Site({"a": ("1", "alpha refund steps"), "b": ("1", "bravo logo steps"),
                 "c": ("1", "charlie widget steps")})
    r1 = update(db, site)
    assert r1["status"] == "ok" and r1["crawl"]["inserted"] == 3 and r1["active_articles"] == 3
    assert search_urls(db, "bravo") == {"b"}

    # next day: a edited, b deleted, d added, c untouched
    site.pages = {"a": ("2", "alpha refund steps NOW CHANGED zulu"), "c": ("1", "charlie widget steps"),
                  "d": ("1", "delta invoice steps")}
    r2 = update(db, site)
    assert r2["sitemap"] == {"new": 1, "changed": 1, "unchanged": 1, "removed": 1}
    assert r2["crawl"]["inserted"] == 1 and r2["crawl"]["updated"] == 1 and r2["crawl"]["failed"] == 0
    assert r2["active_articles"] == 3
    assert search_urls(db, "bravo") == set()          # removed article is gone from search
    assert search_urls(db, "zulu") == {"a"}           # updated text is searchable
    assert search_urls(db, "delta") == {"d"}          # new article is searchable
    assert [x["status"] for x in recent_runs(db)] == ["ok", "ok"]

    # nothing changed: a quiet run
    r3 = update(db, site)
    assert r3["sitemap"]["unchanged"] == 3 and r3["crawl"]["inserted"] == 0 and r3["crawl"]["updated"] == 0


def test_failed_page_reported_and_retried_next_day():
    db = new_db()
    site = Site({"a": ("1", "alpha"), "b": ("1", "bravo")})
    site.down.add("b")
    r1 = update(db, site)
    assert r1["status"] == "partial" and r1["crawl"]["failed"] == 1
    assert r1["failed"][0]["url"].endswith("/b")
    site.down.clear()
    r2 = update(db, site)
    assert r2["status"] == "ok" and r2["active_articles"] == 2 and r2["failed"] == []


def test_broken_sitemap_never_wipes_the_knowledge_base():
    db = new_db()
    pages = {k: ("1", f"page {k} text") for k in "abcdefghijklmnopqrstuvwxyz"}
    site = Site(dict(pages))
    update(db, site)
    site.pages = {}                                   # sitemap came back empty
    r = update(db, site)
    assert r["status"] == "aborted" and "0 articles" in r["error"]
    site.pages = {"a": ("1", "page a text")}          # sitemap lost 25 of 26 pages
    r = update(db, site)
    assert r["status"] == "aborted" and "would remove" in r["error"]
    assert db.execute("SELECT COUNT(*) FROM articles WHERE active=1").fetchone()[0] == 26
    r = update(db, site, force_removals=True)         # deliberate override works
    assert r["status"] in ("ok", "partial") and r["active_articles"] == 1


def test_sitemap_unreachable_is_recorded_not_raised():
    db = new_db()
    site = Site({"a": ("1", "x")})
    site.handler_orig = site.handler
    site.handler = lambda req: httpx.Response(503)
    r = update(db, site)
    assert r["status"] == "error" and recent_runs(db)[0]["status"] == "error"


def test_seconds_until():
    now = datetime(2026, 1, 1, 10, 30, tzinfo=timezone.utc)
    assert seconds_until(12, now) == 90 * 60
    assert seconds_until(10, now) == (23 * 60 + 30) * 60   # already passed today -> tomorrow


def test_api_run_endpoint_runs_once_and_lists_report():
    db = new_db()
    calls = []

    async def fake_runner(conn, embedder, trigger):
        calls.append(trigger)
        await asyncio.sleep(0.2)
        return {}

    app = create_app(db=db, embedder=FakeEmbedder(), llm=None, update_runner=fake_runner)
    with TestClient(app) as c:
        assert c.post("/ingestion/run").status_code == 202
        assert c.post("/ingestion/run").status_code == 409     # already running
        import time; time.sleep(0.5)
        assert calls == ["api"]
        assert c.get("/ingestion/runs").json()["running"] is False
