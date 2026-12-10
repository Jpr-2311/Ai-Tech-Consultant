import asyncio

import httpx

from ingestion.crawler import Crawler
from ingestion.manifest import FAILED, Manifest
from ingestion.sitemap import SitemapEntry
from ingestion.store import ArticleStore

PAGE = ("<html><body><main><h1>{t}</h1><p>" + "Some helpful text here. " * 5 +
        "</p></main></body></html>")


def html(text):
    return httpx.Response(200, text=text, headers={"content-type": "text/html"})


async def no_sleep(_):
    return None


def setup(handler, urls, **kw):
    manifest = Manifest()
    store = ArticleStore(manifest.db)
    manifest.sync_with_sitemap([SitemapEntry(u, "1") for u in urls])
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    crawler = Crawler(manifest, store, client, delay=0, sleep=no_sleep, **kw)
    return manifest, store, crawler


def run(crawler, limit=None):
    return asyncio.run(crawler.run(limit))


def test_happy_path_and_idempotency():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return html(PAGE.format(t=req.url.path))

    manifest, store, crawler = setup(handler, ["https://x.com/a", "https://x.com/b"])
    assert run(crawler)["inserted"] == 2
    assert store.count_active() == 2

    # Same sitemap again: nothing pending, nothing duplicated.
    manifest.sync_with_sitemap([SitemapEntry("https://x.com/a", "1"), SitemapEntry("https://x.com/b", "1")])
    again = Crawler(manifest, store, crawler.client, delay=0, sleep=no_sleep)
    assert run(again) == {"inserted": 0, "updated": 0, "unchanged": 0, "failed": 0}
    assert store.count_active() == 2


def test_retries_temporary_errors_then_succeeds():
    calls = {"n": 0}

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] < 3 else html(PAGE.format(t="ok"))

    manifest, store, crawler = setup(handler, ["https://x.com/a"])
    assert run(crawler)["inserted"] == 1
    assert calls["n"] == 3


def test_permanent_error_not_retried_and_other_pages_continue():
    seen = []

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        seen.append(req.url.path)
        return httpx.Response(404) if req.url.path == "/gone" else html(PAGE.format(t="ok"))

    manifest, store, crawler = setup(handler, ["https://x.com/gone", "https://x.com/fine"])
    stats = run(crawler)
    assert stats["failed"] == 1 and stats["inserted"] == 1
    assert seen.count("/gone") == 1  # a 404 is tried exactly once
    assert manifest.counts()[FAILED] == 1


def test_gives_up_after_max_attempts_but_does_not_crash():
    def handler(req):
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(500)

    manifest, store, crawler = setup(handler, ["https://x.com/a"], max_attempts=3)
    assert run(crawler)["failed"] == 1
    assert "after 3 attempts" in manifest.db.execute("SELECT last_error FROM pages").fetchone()[0]


def test_robots_txt_respected():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        return html(PAGE.format(t="ok"))

    manifest, store, crawler = setup(handler, ["https://x.com/private/a", "https://x.com/public"])
    stats = run(crawler)
    assert stats["inserted"] == 1 and stats["failed"] == 1
    row = manifest.db.execute("SELECT last_error FROM pages WHERE url LIKE '%private%'").fetchone()
    assert "robots" in row[0]


def test_changed_page_is_updated_and_removed_page_deactivated():
    version = {"v": "one"}

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return html(PAGE.format(t=version["v"]))

    manifest, store, crawler = setup(handler, ["https://x.com/a", "https://x.com/b"])
    run(crawler)
    version["v"] = "two"
    diff = manifest.sync_with_sitemap([SitemapEntry("https://x.com/a", "2")])
    store.deactivate(diff.removed)
    stats = run(Crawler(manifest, store, crawler.client, delay=0, sleep=no_sleep))
    assert stats["updated"] == 1
    assert store.count_active() == 1
    assert store.get("https://x.com/b")["active"] == 0
