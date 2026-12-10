"""A polite, resumable crawler.

Safeguards (from the brief): limited concurrency, delay between requests,
retries with exponential backoff, robots.txt respected, and one failing page
never stops the rest. Progress is saved in the manifest after every page.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .manifest import Manifest
from .parser import parse_article
from .store import ArticleStore

RETRYABLE = {408, 425, 429, 500, 502, 503, 504}


class PermanentError(Exception):
    """Retrying will not help (404, blocked by robots.txt, not HTML ...)."""


class TransientError(Exception):
    """Still failing after all retries; try again on a later run."""


class Crawler:
    def __init__(self, manifest: Manifest, store: ArticleStore, client: httpx.AsyncClient,
                 *, delay: float = 1.0, concurrency: int = 2, max_attempts: int = 4,
                 user_agent: str = "BusinessLabsCapstoneBot",
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.manifest, self.store, self.client = manifest, store, client
        self.delay, self.max_attempts, self.user_agent = delay, max_attempts, user_agent
        self.sleep = sleep
        self.gate = asyncio.Semaphore(concurrency)
        self.robots: RobotFileParser | None = None
        self.stats = {"inserted": 0, "updated": 0, "unchanged": 0, "failed": 0}

    # -- robots.txt ---------------------------------------------------------
    async def load_robots(self, any_url: str) -> None:
        parts = urlparse(any_url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        rp = RobotFileParser()
        try:
            resp = await self.client.get(robots_url)
            rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
        except httpx.HTTPError:
            rp.parse([])  # could not read it: treat as no restrictions
        self.robots = rp
        wanted = rp.crawl_delay(self.user_agent)
        if wanted:  # the site asks for a slower pace: obey it
            self.delay = max(self.delay, float(wanted))

    def _allowed(self, url: str) -> bool:
        return self.robots is None or self.robots.can_fetch(self.user_agent, url)

    # -- one page, with retries --------------------------------------------
    async def fetch(self, url: str) -> str:
        if not self._allowed(url):
            raise PermanentError("blocked by robots.txt")
        last = "unknown error"
        for attempt in range(1, self.max_attempts + 1):
            wait: float | None = None
            try:
                resp = await self.client.get(url)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = f"network error: {type(exc).__name__}"
            else:
                if resp.status_code == 200:
                    if "html" not in resp.headers.get("content-type", "html").lower():
                        raise PermanentError("not an HTML page")
                    return resp.text
                if resp.status_code not in RETRYABLE:
                    raise PermanentError(f"HTTP {resp.status_code}")
                last = f"HTTP {resp.status_code}"
                retry_after = resp.headers.get("retry-after", "")
                wait = float(retry_after) if retry_after.isdigit() else None
            if attempt < self.max_attempts:
                await self.sleep(wait if wait is not None else 2 ** (attempt - 1))
        raise TransientError(f"{last} (after {self.max_attempts} attempts)")

    async def process(self, url: str) -> None:
        async with self.gate:
            try:
                html = await self.fetch(url)
                article = parse_article(html, url)
                result = self.store.upsert(article)
                self.manifest.mark_done(url, article.content_hash)
                self.stats[result] += 1
            except (PermanentError, TransientError) as exc:
                self.manifest.mark_failed(url, str(exc))
                self.stats["failed"] += 1
            except Exception as exc:  # a bug on one page must not stop the crawl
                self.manifest.mark_failed(url, f"unexpected {type(exc).__name__}: {exc}")
                self.stats["failed"] += 1
            await self.sleep(self.delay)  # politeness pause while holding the slot

    async def run(self, limit: int | None = None) -> dict[str, int]:
        urls = self.manifest.to_process(limit)
        if urls and self.robots is None:
            await self.load_robots(urls[0])
        await asyncio.gather(*(self.process(u) for u in urls))
        return dict(self.stats)
