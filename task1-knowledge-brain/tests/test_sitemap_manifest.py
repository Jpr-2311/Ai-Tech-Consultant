import asyncio

import pytest

from ingestion.manifest import DONE, FAILED, PENDING, REMOVED, Manifest
from ingestion.sitemap import SitemapEntry, load_sitemap, normalize_url, parse_sitemap_xml

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'

PAGES = f"""<?xml version="1.0"?>
<urlset {NS}>
  <url><loc>https://x.com/a</loc><lastmod>2026-01-01</lastmod></url>
  <url><loc>https://x.com/b</loc></url>
  <url><loc>https://x.com/a</loc><lastmod>2026-01-01</lastmod></url>
  <url><loc>not a url</loc></url>
  <url><loc>https://x.com/c#section</loc><lastmod>2026-02-02</lastmod></url>
</urlset>"""

INDEX = f"""<?xml version="1.0"?>
<sitemapindex {NS}>
  <sitemap><loc>https://x.com/s1.xml</loc></sitemap>
  <sitemap><loc>https://x.com/s2.xml</loc></sitemap>
</sitemapindex>"""


def test_parse_skips_invalid_and_strips_fragment():
    pages, children = parse_sitemap_xml(PAGES)
    urls = [p.url for p in pages]
    assert "not a url" not in urls
    assert "https://x.com/c" in urls and not children


def test_normalize_rejects_non_http():
    assert normalize_url("ftp://x.com/a") is None
    assert normalize_url("") is None


def test_index_followed_and_deduplicated():
    docs = {
        "https://x.com/index.xml": INDEX,
        "https://x.com/s1.xml": PAGES,
        "https://x.com/s2.xml": f'<urlset {NS}><url><loc>https://x.com/a</loc></url>'
                                f'<url><loc>https://x.com/d</loc></url></urlset>',
    }

    async def fake_fetch(url):
        return docs[url]

    entries = asyncio.run(load_sitemap("https://x.com/index.xml", fake_fetch))
    urls = sorted(e.url for e in entries)
    assert urls == ["https://x.com/a", "https://x.com/b", "https://x.com/c", "https://x.com/d"]


def E(url, lastmod=None):
    return SitemapEntry(url, lastmod)


def test_diff_new_changed_unchanged_removed():
    m = Manifest()
    d1 = m.sync_with_sitemap([E("a", "1"), E("b", "1"), E("c", "1")])
    assert d1.summary() == {"new": 3, "changed": 0, "unchanged": 0, "removed": 0}
    for u in ("a", "b", "c"):
        m.mark_done(u, "hash")

    d2 = m.sync_with_sitemap([E("a", "1"), E("b", "2"), E("d", "1")])
    assert d2.new == ["d"] and d2.changed == ["b"]
    assert d2.unchanged == ["a"] and d2.removed == ["c"]
    assert m.counts()[REMOVED] == 1
    assert sorted(m.to_process()) == ["b", "d"]  # only what needs work


def test_resume_keeps_pending_and_retries_failed():
    m = Manifest()
    m.sync_with_sitemap([E("a"), E("b"), E("c")])
    m.mark_done("a", "h")
    m.mark_failed("b", "HTTP 500")
    # "crash", then next run sees the same sitemap
    d = m.sync_with_sitemap([E("a"), E("b"), E("c")])
    assert d.new == [] and d.changed == []
    assert m.to_process() == ["c", "b"]  # pending first, then failed retry


def test_removed_page_that_returns_is_new_again():
    m = Manifest()
    m.sync_with_sitemap([E("a")])
    m.mark_done("a", "h")
    m.sync_with_sitemap([])
    d = m.sync_with_sitemap([E("a")])
    assert d.new == ["a"]
    assert m.counts() == {PENDING: 1}


def test_filter_keeps_only_articles():
    from ingestion.sitemap import filter_entries
    es = [E("https://x.com/support/solutions/articles/1"), E("https://x.com/support/solutions/folders/2"),
          E("https://x.com/support/home")]
    assert [e.url for e in filter_entries(es, "/solutions/articles/")] == ["https://x.com/support/solutions/articles/1"]
    assert len(filter_entries(es, "")) == 3
