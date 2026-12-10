import asyncio
import hashlib
import math
import re
import sqlite3

import httpx

from ingestion.parser import Article, ImageRef, Section
from ingestion.store import ArticleStore
from retrieval.chunker import ChunkConfig, chunk_article
from retrieval.embeddings import GeminiEmbedder, LocalEmbedder, make_embedder
from retrieval.indexer import embed_missing, init_index, rebuild_chunks
from retrieval.search import Searcher


# ---------- helpers --------------------------------------------------------
class FakeEmbedder:
    """Deterministic bag-of-words vectors: similar words -> similar vectors."""
    model = "fake"

    def __init__(self, fail_times=0):
        self.calls, self.fail_times = 0, fail_times

    async def embed(self, texts, is_query=False):
        self.calls += 1
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("rate limited")
        out = []
        for t in texts:
            v = [0.0] * 64
            for w in re.findall(r"[a-z]+", t.lower()):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


async def no_sleep(_):
    return None


def make_article(url, title, sections, images=(), version="1"):
    secs = [Section(h, 2, t) for h, t in sections]
    body = "\n".join(t for _, t in sections) + version
    return Article(url=url, title=title, sections=secs, images=list(images),
                   body_text=body, content_hash=hashlib.sha1(body.encode()).hexdigest())


def fresh():
    db = sqlite3.connect(":memory:")
    store = ArticleStore(db)
    init_index(db)
    return db, store


def seed(store):
    store.upsert(make_article("https://h/a1", "Change your logo",
                              [("Steps", "Open the design settings and upload a new logo image.")]))
    store.upsert(make_article("https://h/a2", "Issue refunds",
                              [("Refunds", "Go to payments and press refund to return money to a member.")]))


# ---------- chunker --------------------------------------------------------
def test_long_section_split_with_overlap():
    text = "\n".join(f"Line number {i} with some words in it." for i in range(120))
    cfg = ChunkConfig(max_chars=500, min_chars=100, overlap_chars=100)
    chunks = chunk_article("T", [{"heading": "H", "text": text}], [], cfg)
    assert len(chunks) > 3
    assert all(len(c.text) <= 500 for c in chunks)
    first_tail = chunks[0].text.split("\n")[-1]
    assert first_tail in chunks[1].text  # overlap keeps context


def test_small_sections_merge_and_images_attach():
    sections = [{"heading": "Intro", "text": "Short intro."},
                {"heading": "Step 1", "text": "Click the Save button."}]
    images = [{"url": "https://h/i.png", "alt": "save", "before": "Click the Save button.", "section": "Step 1"}]
    chunks = chunk_article("T", sections, images)
    assert len(chunks) == 1 and "Step 1" in chunks[0].text
    assert chunks[0].images == [{"url": "https://h/i.png", "alt": "save"}]


def test_empty_article_gives_no_chunks():
    assert chunk_article("T", [{"heading": "H", "text": "  "}], []) == []


# ---------- indexing -------------------------------------------------------
def test_rebuild_is_idempotent_and_replaces_changed_articles():
    db, store = fresh()
    seed(store)
    assert rebuild_chunks(db) == {"indexed": 2, "skipped": 0, "removed": 0}
    n = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert rebuild_chunks(db)["skipped"] == 2
    assert db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == n

    store.upsert(make_article("https://h/a1", "Change your logo",
                              [("Steps", "Totally new instructions for the logo.")], version="2"))
    assert rebuild_chunks(db)["indexed"] == 1
    texts = [r["text"] for r in db.execute("SELECT text FROM chunks WHERE url='https://h/a1'")]
    assert texts == ["Totally new instructions for the logo."]  # old chunk gone, no duplicate
    assert db.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 2


def test_removed_article_chunks_dropped():
    db, store = fresh()
    seed(store)
    rebuild_chunks(db)
    store.deactivate(["https://h/a2"])
    assert rebuild_chunks(db)["removed"] == 1
    assert db.execute("SELECT COUNT(*) FROM chunks WHERE url='https://h/a2'").fetchone()[0] == 0


def test_embed_once_and_resume_after_failure():
    db, store = fresh()
    seed(store)
    rebuild_chunks(db)
    emb = FakeEmbedder()
    assert asyncio.run(embed_missing(db, emb, sleep=no_sleep))["embedded"] == 2
    calls = emb.calls
    assert asyncio.run(embed_missing(db, emb, sleep=no_sleep))["embedded"] == 0
    assert emb.calls == calls  # nothing to embed -> no API call

    db2, store2 = fresh()
    seed(store2)
    rebuild_chunks(db2)
    flaky = FakeEmbedder(fail_times=99)
    res = asyncio.run(embed_missing(db2, flaky, retries=2, sleep=no_sleep))
    assert res["stopped_early"] and res["embedded"] == 0
    ok = asyncio.run(embed_missing(db2, FakeEmbedder(), sleep=no_sleep))
    assert ok["embedded"] == 2 and not ok["stopped_early"]


# ---------- searching ------------------------------------------------------
def build_searcher():
    db, store = fresh()
    seed(store)
    rebuild_chunks(db)
    emb = FakeEmbedder()
    asyncio.run(embed_missing(db, emb, sleep=no_sleep))
    return db, store, Searcher(db, emb)


def test_keyword_semantic_hybrid_find_the_right_article():
    _, _, s = build_searcher()
    assert s.keyword("how do I upload a logo")[0].url == "https://h/a1"
    assert asyncio.run(s.semantic("upload logo image"))[0].url == "https://h/a1"
    hybrid = asyncio.run(s.hybrid("refund money to member"))
    assert hybrid[0].url == "https://h/a2" and hybrid[0].source == "hybrid"


def test_removed_article_never_returned():
    db, store, s = build_searcher()
    store.deactivate(["https://h/a1"])
    s.reload_vectors()
    assert all(h.url != "https://h/a1" for h in s.keyword("logo"))
    assert all(h.url != "https://h/a1" for h in asyncio.run(s.semantic("logo")))


def test_keyword_handles_odd_input():
    _, _, s = build_searcher()
    assert s.keyword("the a of") == []
    assert isinstance(s.keyword('"; DROP TABLE chunks; --'), list)  # quotes/SQL must not crash
    assert isinstance(s.keyword("logo*^(){}"), list)


# ---------- Gemini embedder request shape ---------------------------------
def test_gemini_embedder_request_and_normalisation(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen = {}

    def handler(req):
        seen["url"], seen["key"] = str(req.url), req.headers.get("x-goog-api-key")
        import json
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]}, {"values": [0.0, 2.0]}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    vecs = asyncio.run(GeminiEmbedder(client=client).embed(["a", "b"], is_query=True))
    assert vecs[0] == [0.6, 0.8] and vecs[1] == [0.0, 1.0]
    assert seen["key"] == "test-key" and ":batchEmbedContents" in seen["url"]
    assert seen["body"]["requests"][0]["taskType"] == "RETRIEVAL_QUERY"


def test_local_embedder_uses_query_prefix_path_and_normalises():
    class FakeEngine:
        def embed(self, texts):
            return [[3.0, 4.0] for _ in texts]

        def query_embed(self, texts):
            return [[0.0, 5.0] for _ in texts]

    emb = LocalEmbedder(engine=FakeEngine())
    assert asyncio.run(emb.embed(["x"])) == [[0.6, 0.8]]
    assert asyncio.run(emb.embed(["x"], is_query=True)) == [[0.0, 1.0]]


def test_make_embedder_picks_provider(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "gemini")
    assert isinstance(make_embedder(), GeminiEmbedder)
    monkeypatch.setenv("EMBEDDING_PROVIDER", "local")
    assert isinstance(make_embedder(), LocalEmbedder)
    monkeypatch.setenv("EMBEDDING_PROVIDER", "nope")
    import pytest
    with pytest.raises(ValueError):
        make_embedder()


def test_hybrid_semantic_weight_changes_ranking():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    store = ArticleStore(db)
    init_index(db)
    store.upsert(make_article("https://h/kw", "Zebra zebra", [("A", "zebra zebra zebra stripes")]))
    store.upsert(make_article("https://h/sem", "Other", [("A", "animals with black and white stripes in africa")]))
    rebuild_chunks(db)
    asyncio.run(embed_missing(db, FakeEmbedder(), pause=0, sleep=no_sleep))
    s = Searcher(db, FakeEmbedder())
    plain = asyncio.run(s.search("zebra stripes animals", "hybrid", 2))
    heavy = asyncio.run(s.search("zebra stripes animals", "hybrid:5", 2))
    assert {h.url for h in plain} == {h.url for h in heavy} == {"https://h/kw", "https://h/sem"}
    sem_first = asyncio.run(s.semantic("zebra stripes animals", 1))[0].url
    assert heavy[0].url == sem_first                       # heavy weight follows the semantic order
