"""Read a sitemap (or sitemap index) and return a clean list of page entries.

Why: the sitemap is our list of pages to crawl. We keep the <lastmod> date
(when the site says a page changed) so later we only re-fetch changed pages.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Awaitable, Callable
from urllib.parse import urldefrag, urlparse

# A fetcher takes a URL and returns the XML text. We pass it in so tests can
# use a fake one and never touch the network.
Fetcher = Callable[[str], Awaitable[str]]

MAX_DEPTH = 3  # sitemap index -> sitemap -> (rarely) another index


@dataclass(frozen=True)
class SitemapEntry:
    url: str
    lastmod: str | None  # raw string from the sitemap, e.g. "2026-03-01"


def _local(tag: str) -> str:
    """Strip the XML namespace: '{http://...}url' -> 'url'."""
    return tag.rsplit("}", 1)[-1]


def normalize_url(url: str) -> str | None:
    """Return a cleaned URL, or None if it is not a valid http(s) URL."""
    url = urldefrag(url.strip())[0]
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return url


def parse_sitemap_xml(xml_text: str) -> tuple[list[SitemapEntry], list[str]]:
    """Parse one sitemap document.

    Returns (page_entries, child_sitemap_urls). A normal sitemap has pages;
    a sitemap *index* has links to other sitemaps instead.
    """
    root = ET.fromstring(xml_text)
    pages: list[SitemapEntry] = []
    children: list[str] = []
    kind = _local(root.tag)

    for node in root:
        fields = {_local(c.tag): (c.text or "").strip() for c in node}
        loc = normalize_url(fields.get("loc", ""))
        if loc is None:
            continue  # skip invalid entries instead of crashing
        if kind == "sitemapindex":
            children.append(loc)
        else:
            pages.append(SitemapEntry(url=loc, lastmod=fields.get("lastmod") or None))
    return pages, children


async def load_sitemap(url: str, fetch: Fetcher, _depth: int = 0) -> list[SitemapEntry]:
    """Fetch a sitemap, follow any child sitemaps, remove duplicates."""
    if _depth > MAX_DEPTH:
        return []
    pages, children = parse_sitemap_xml(await fetch(url))
    for child in children:
        pages.extend(await load_sitemap(child, fetch, _depth + 1))

    seen: dict[str, SitemapEntry] = {}
    for entry in pages:
        seen.setdefault(entry.url, entry)  # first one wins
    return list(seen.values())


def filter_entries(entries: list[SitemapEntry], must_contain: str) -> list[SitemapEntry]:
    """Keep only the pages we want to learn from.

    The Brilliant Directories sitemap mixes real articles with listing pages
    (home, categories, folders) that hold no answers. Articles all contain
    '/solutions/articles/' in their URL. An empty filter keeps everything.
    """
    if not must_contain:
        return list(entries)
    return [e for e in entries if must_contain in e.url]
