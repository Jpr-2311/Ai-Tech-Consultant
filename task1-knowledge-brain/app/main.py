"""The Knowledge Brain API. Tasks 2 and 3 call this; they never import our code.

Run:  uvicorn app.main:app --port 8000     then open http://localhost:8000/docs
"""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse

from app import escalations as esc
from app.answer import PROMPT_VERSION, LLMCall, answer_question
from app.llm import LLMError, complete
from app.schemas import (EscalationCreate, EscalationOut, EscalationResolve, ImageOut,
                         QueryRequest, QueryResponse, SourceOut)
from retrieval.embeddings import Embedder, make_embedder
from retrieval.indexer import embed_missing, init_index, rebuild_chunks
from retrieval.search import Searcher

LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS query_log (
    request_id TEXT PRIMARY KEY, ts TEXT, question TEXT, status TEXT, model TEXT,
    prompt_version TEXT, latency_ms INTEGER, llm_ms INTEGER, input_tokens INTEGER,
    output_tokens INTEGER, sources TEXT
);
"""


def create_app(db: sqlite3.Connection | None = None, embedder: Embedder | None = None,
               llm: LLMCall | None = None) -> FastAPI:
    """Build the app. Tests pass fakes; production leaves them None."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if db is None:
            from dotenv import find_dotenv, load_dotenv
            load_dotenv(find_dotenv(usecwd=True), override=True)
            conn = sqlite3.connect(os.environ.get("DB_PATH", "data/knowledge.sqlite3"),
                                   check_same_thread=False)
        else:
            conn = db
        conn.row_factory = sqlite3.Row
        init_index(conn)
        esc.init_escalations(conn)
        conn.executescript(LOG_SCHEMA)
        emb = embedder or make_embedder()
        app.state.db = conn
        app.state.embedder = emb
        app.state.searcher = Searcher(conn, emb)
        app.state.llm = llm or (lambda prompt, system: complete(prompt, system))
        yield

    app = FastAPI(title="Knowledge Brain API", version="0.1.0", lifespan=lifespan,
                  description="Answers product questions from a help center with citations, "
                              "and escalates what it cannot answer to a human expert.")

    def check_key(x_api_key: str | None = Header(default=None)) -> None:
        required = os.environ.get("KB_API_KEY")
        if required and x_api_key != required:
            raise HTTPException(401, "Missing or wrong X-API-Key header.")

    def state(request: Request):
        return request.app.state

    # ------------------------------------------------------------ chat screen
    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def chat_page():
        return (Path(__file__).parent / "static" / "chat.html").read_text(encoding="utf-8")

    # ---------------------------------------------------------------- health
    @app.get("/health")
    async def health(s=Depends(state)):
        d = s.db
        one = lambda q: d.execute(q).fetchone()[0]  # noqa: E731
        return {"status": "ok",
                "articles": one("SELECT COUNT(*) FROM articles WHERE active=1"),
                "chunks": one("SELECT COUNT(*) FROM chunks"),
                "vectors": one("SELECT COUNT(*) FROM chunk_vectors"),
                "open_escalations": one("SELECT COUNT(*) FROM escalations WHERE status='open'")}

    # ----------------------------------------------------------------- query
    @app.post("/query", response_model=QueryResponse, dependencies=[Depends(check_key)])
    async def query(req: QueryRequest, request: Request, s=Depends(state)):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        started = time.perf_counter()
        esc.expire_old_answers(s.db)
        try:
            res = await answer_question(req.question, s.searcher, s.llm, top_k=req.top_k,
                                        mode=req.mode, context=req.context)
        except LLMError as exc:
            raise HTTPException(503, f"The language model is unavailable: {exc}") from exc

        escalation_id = None
        if res.status != "answered" and req.escalate:
            evidence = [{"url": h.url, "title": h.title, "section": h.heading, "score": round(h.score, 4)}
                        for h in res.retrieved[:5]]
            escalation_id = esc.create(s.db, req.question, res.reason or "Unanswered", evidence, req.context)

        total_ms = int((time.perf_counter() - started) * 1000)
        with s.db:
            s.db.execute(
                "INSERT OR REPLACE INTO query_log VALUES (?,datetime('now'),?,?,?,?,?,?,?,?,?)",
                (request_id, req.question, res.status, res.model, PROMPT_VERSION, total_ms,
                 res.latency_ms, res.input_tokens, res.output_tokens,
                 ",".join(h.url for _, h in res.sources)))
        return QueryResponse(
            request_id=request_id, status=res.status, answer=res.answer,
            sources=[SourceOut(n=n, title=h.title, url=h.url, section=h.heading, relevance=round(h.score, 4))
                     for n, h in res.sources],
            images=[ImageOut(**i) for i in res.images], uncertainty=res.uncertainty,
            needs_human=res.status != "answered", reason=res.reason, escalation_id=escalation_id,
            model=res.model, prompt_version=PROMPT_VERSION, latency_ms=total_ms)

    # ----------------------------------------------------------- escalations
    @app.post("/escalations", response_model=EscalationOut, dependencies=[Depends(check_key)])
    async def create_escalation(body: EscalationCreate, s=Depends(state)):
        new_id = esc.create(s.db, body.question, body.reason, [], body.context)
        return dict(esc.get(s.db, new_id))

    @app.get("/escalations", response_model=list[EscalationOut], dependencies=[Depends(check_key)])
    async def list_escalations(status: str | None = "open", s=Depends(state)):
        return [dict(r) for r in esc.list_open(s.db, status)]

    @app.get("/escalations/{esc_id}", response_model=EscalationOut, dependencies=[Depends(check_key)])
    async def get_escalation(esc_id: int, s=Depends(state)):
        row = esc.get(s.db, esc_id)
        if row is None:
            raise HTTPException(404, "No such escalation.")
        return dict(row)

    @app.post("/escalations/{esc_id}/resolve", response_model=EscalationOut,
              dependencies=[Depends(check_key)])
    async def resolve_escalation(esc_id: int, body: EscalationResolve, s=Depends(state)):
        try:
            row = esc.resolve(s.db, esc_id, body.answer, body.reviewer, body.approved, body.expires_in_days)
        except KeyError:
            raise HTTPException(404, "No such escalation.") from None
        rebuild_chunks(s.db)                       # make the approved answer searchable
        await embed_missing(s.db, s.embedder, pause=0)
        s.searcher.reload_vectors()
        return dict(row)

    # ------------------------------------------------------------- ingestion
    @app.get("/ingestion/status", dependencies=[Depends(check_key)])
    async def ingestion_status(s=Depends(state)):
        rows = s.db.execute("SELECT status, COUNT(*) n FROM pages GROUP BY status").fetchall() \
            if s.db.execute("SELECT name FROM sqlite_master WHERE name='pages'").fetchone() else []
        last = s.db.execute("SELECT MAX(ingested_at) FROM articles").fetchone()[0]
        return {"pages_by_status": {r["status"]: r["n"] for r in rows}, "last_article_ingested_at": last}

    return app


app = create_app()
