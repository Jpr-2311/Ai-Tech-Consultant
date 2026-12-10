"""Command line: read the sitemap, find what changed, crawl what needs work.

Usage (from the task1-knowledge-brain folder):
    python -m ingestion.run --limit 15        # try a small batch first
    python -m ingestion.run                   # everything that is pending
"""
from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import httpx
from dotenv import find_dotenv, load_dotenv

from .crawler import Crawler
from .manifest import Manifest
from .sitemap import filter_entries, load_sitemap
from .store import ArticleStore


async def main(limit: int | None, db_path: str) -> None:
    load_dotenv(find_dotenv(usecwd=True), override=True)
    ua = os.environ.get("USER_AGENT", "BusinessLabsCapstoneBot/0.1")
    sitemap_url = os.environ.get("SITEMAP_URL",
                                 "https://support.brilliantdirectories.com/support/sitemap.xml")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    manifest = Manifest(db_path)
    store = ArticleStore(manifest.db)

    async with httpx.AsyncClient(headers={"User-Agent": ua}, timeout=30.0,
                                 follow_redirects=True) as client:
        async def fetch_xml(url: str) -> str:
            resp = await client.get(url)
            resp.raise_for_status()
            return resp.text

        all_entries = await load_sitemap(sitemap_url, fetch_xml)
        entries = filter_entries(all_entries, os.environ.get("INCLUDE_URL_CONTAINS", "/solutions/articles/"))
        print(f"Sitemap has {len(all_entries)} pages; {len(entries)} are articles to learn from")
        diff = manifest.sync_with_sitemap(entries)
        store.deactivate(diff.removed)
        print(f"Changes vs last run: {diff.summary()}")

        crawler = Crawler(manifest, store, client,
                          delay=float(os.environ.get("CRAWL_DELAY_SECONDS", "1.0")),
                          concurrency=int(os.environ.get("CRAWL_CONCURRENCY", "2")),
                          user_agent=ua)
        stats = await crawler.run(limit)

    print(f"Crawl result: {stats}")
    print(f"Manifest status: {manifest.counts()} | active articles: {store.count_active()}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None, help="max pages this run")
    ap.add_argument("--db", default="data/knowledge.sqlite3")
    args = ap.parse_args()
    asyncio.run(main(args.limit, args.db))
