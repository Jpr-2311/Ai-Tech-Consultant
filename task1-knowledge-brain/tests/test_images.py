import asyncio
import hashlib
import json
import sqlite3

from app.llm import LLMResult
from ingestion.parser import Article, ImageRef, Section
from ingestion.store import ArticleStore
from multimodal.describe import collect_jobs, describe_pending
from retrieval.indexer import init_index, rebuild_chunks, rebuild_image_chunks
from retrieval.search import Searcher


async def no_sleep(_):
    return None


def good(desc="Settings page with a Save button.", labels=("Save",), informative=True, unc=None):
    text = json.dumps({"informative": informative, "description": desc, "labels": list(labels), "uncertainty": unc})
    return LLMResult(text, "fake", "v1", 5, 100, 30, 1)


def make_db():
    db = sqlite3.connect(":memory:")
    store = ArticleStore(db)
    init_index(db)

    def art(url, title, text, images):
        return Article(url=url, title=title, sections=[Section("Steps", 2, text)], images=images,
                       body_text=text, content_hash=hashlib.sha1(text.encode()).hexdigest())

    store.upsert(art("https://h/a", "Design settings", "Open the design area. Click Save.", [
        ImageRef("https://img/1.png", "", "Steps", "Open the design area.", "Click Save."),     # UI words
        ImageRef("https://img/2.png", "", "Steps", "Some intro", "Some outro"),                # no UI words
        ImageRef("https://img/3.png", "Logo", "Steps", "Welcome", "Thanks")]))                 # has alt
    store.upsert(art("https://h/b", "Other", "Other text.", [
        ImageRef("https://img/1.png", "", "Steps", "dup", "dup")]))                            # duplicate URL
    return db, store


async def fetch_ok(url):
    return b"PNGDATA", "image/png"


def vision_returning(*replies):
    calls = []
    items = list(replies)

    async def vision(prompt, data, mime, system):
        calls.append(prompt)
        item = items.pop(0) if len(items) > 1 else items[0]
        if isinstance(item, Exception):
            raise item
        return item
    vision.calls = calls
    return vision


def test_jobs_are_unique_and_prioritised():
    db, _ = make_db()
    jobs = collect_jobs(db)
    assert [j.image_url for j in jobs] == ["https://img/1.png", "https://img/3.png", "https://img/2.png"]


def test_describe_saves_skips_and_is_resumable():
    db, _ = make_db()
    vision = vision_returning(good(), good(informative=False, desc=""), good("A logo upload box.", ("Upload",)))
    stats = asyncio.run(describe_pending(db, fetch_ok, vision, delay=0, sleep=no_sleep))
    assert (stats["described"], stats["skipped"], stats["failed"]) == (2, 1, 0)
    assert stats["input_tokens"] == 300
    # second run: everything already handled, no model calls
    again = vision_returning(good())
    assert asyncio.run(describe_pending(db, fetch_ok, again, delay=0, sleep=no_sleep))["described"] == 0
    assert again.calls == []


def test_failures_are_isolated_and_retried_later():
    db, _ = make_db()
    vision = vision_returning(RuntimeError("boom"), good(), good())
    stats = asyncio.run(describe_pending(db, fetch_ok, vision, delay=0, sleep=no_sleep))
    assert stats["failed"] == 1 and stats["described"] == 2
    retry = asyncio.run(describe_pending(db, fetch_ok, vision_returning(good()), delay=0, sleep=no_sleep))
    assert retry["described"] == 1  # the failed one is picked up again


def test_bad_json_and_unsupported_type_handled():
    db, _ = make_db()
    bad = LLMResult("not json", "fake", "v1", 5, 1, 1, 1)

    async def gif(url):
        return b"x", "image/gif"
    assert asyncio.run(describe_pending(db, gif, vision_returning(good()), delay=0, sleep=no_sleep))["skipped"] == 3
    db2, _ = make_db()
    stats = asyncio.run(describe_pending(db2, fetch_ok, vision_returning(bad), delay=0, sleep=no_sleep))
    assert stats["failed"] == 3


def test_stops_early_when_model_keeps_failing():
    db, _ = make_db()
    vision = vision_returning(RuntimeError("HTTP 429"))
    stats = asyncio.run(describe_pending(db, fetch_ok, vision, delay=0, max_consecutive_failures=2, sleep=no_sleep))
    assert stats["stopped_early"] and len(vision.calls) == 2 and "429" in stats["last_error"]


def test_limit_is_respected():
    db, _ = make_db()
    vision = vision_returning(good())
    asyncio.run(describe_pending(db, fetch_ok, vision, limit=1, delay=0, sleep=no_sleep))
    assert len(vision.calls) == 1


def test_screenshot_only_label_becomes_searchable_and_follows_article_lifecycle():
    db, store = make_db()
    rebuild_chunks(db)
    s = Searcher(db)
    assert s.keyword("Flibbertigibbet toggle") == []          # label is NOT in the article text
    vision = vision_returning(good("The Advanced tab shows a Flibbertigibbet toggle.", ("Flibbertigibbet",)),
                              good(informative=False), good(informative=False))
    asyncio.run(describe_pending(db, fetch_ok, vision, delay=0, sleep=no_sleep))
    assert rebuild_image_chunks(db) == 1
    assert rebuild_image_chunks(db) == 0                       # idempotent
    hit = s.keyword("Flibbertigibbet toggle")[0]
    assert hit.url == "https://h/a" and hit.images[0]["url"] == "https://img/1.png"

    # re-chunking the article keeps the screenshot chunk attached
    store.upsert(Article(url="https://h/a", title="Design settings", sections=[Section("Steps", 2, "New text.")],
                         images=[], body_text="New text.", content_hash="changed"))
    rebuild_chunks(db)
    assert len(s.keyword("Flibbertigibbet")) == 1
    # removed article: screenshot chunk disappears from results
    store.deactivate(["https://h/a"])
    rebuild_chunks(db)
    assert s.keyword("Flibbertigibbet") == []
