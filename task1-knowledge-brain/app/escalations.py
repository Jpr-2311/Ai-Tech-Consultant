"""Human escalation: unanswered questions become tasks for an expert.

When an expert answers and a reviewer approves, the answer becomes a normal
(versioned) knowledge record that the same search pipeline can find. We store
it as a pseudo-article with the address expert://<id>, so chunking, keyword
index and embeddings all work unchanged.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from ingestion.parser import Article, Section
from ingestion.store import ArticleStore

SCHEMA = """
CREATE TABLE IF NOT EXISTS escalations (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    question       TEXT NOT NULL,
    context        TEXT,
    reason         TEXT NOT NULL,
    evidence       TEXT NOT NULL,            -- JSON: what retrieval found
    status         TEXT NOT NULL DEFAULT 'open',   -- open | resolved | rejected
    expert_answer  TEXT,
    reviewer       TEXT,
    answer_version INTEGER NOT NULL DEFAULT 0,
    expires_at     TEXT,
    created_at     TEXT NOT NULL,
    resolved_at    TEXT
);
CREATE TABLE IF NOT EXISTS eval_candidates (   -- questions to add to the evaluation set
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    escalation_id INTEGER NOT NULL,
    question      TEXT NOT NULL,
    expert_answer TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def init_escalations(db: sqlite3.Connection) -> None:
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)


def create(db: sqlite3.Connection, question: str, reason: str, evidence: list[dict],
           context: str | None = None) -> int:
    # The same open question must not create a second task for the expert.
    existing = db.execute(
        "SELECT id FROM escalations WHERE status='open' AND lower(trim(question))=lower(trim(?))",
        (question,)).fetchone()
    if existing:
        return int(existing["id"])
    with db:
        cur = db.execute(
            "INSERT INTO escalations(question,context,reason,evidence,created_at) VALUES (?,?,?,?,?)",
            (question, context, reason, json.dumps(evidence), _now().isoformat(timespec="seconds")))
    return int(cur.lastrowid)


def get(db: sqlite3.Connection, esc_id: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM escalations WHERE id=?", (esc_id,)).fetchone()


def list_open(db: sqlite3.Connection, status: str | None = "open") -> list[sqlite3.Row]:
    if status:
        return db.execute("SELECT * FROM escalations WHERE status=? ORDER BY id", (status,)).fetchall()
    return db.execute("SELECT * FROM escalations ORDER BY id").fetchall()


def resolve(db: sqlite3.Connection, esc_id: int, answer: str, reviewer: str, approved: bool,
            expires_in_days: int | None = None) -> sqlite3.Row:
    """Record the expert's answer. Only approved answers become searchable."""
    row = get(db, esc_id)
    if row is None:
        raise KeyError(esc_id)
    version = row["answer_version"] + 1
    expires = (_now() + timedelta(days=expires_in_days)).isoformat(timespec="seconds") \
        if expires_in_days else None
    url = f"expert://{esc_id}"
    with db:
        db.execute(
            "UPDATE escalations SET status=?, expert_answer=?, reviewer=?, answer_version=?,"
            " expires_at=?, resolved_at=? WHERE id=?",
            ("resolved" if approved else "rejected", answer, reviewer, version, expires,
             _now().isoformat(timespec="seconds"), esc_id))
        if approved:
            db.execute("INSERT INTO eval_candidates(escalation_id,question,expert_answer,created_at)"
                       " VALUES (?,?,?,?)", (esc_id, row["question"], answer,
                                             _now().isoformat(timespec="seconds")))
    if approved:
        body = f"Question: {row['question']}\nApproved expert answer (v{version}): {answer}"
        ArticleStore(db).upsert(Article(
            url=url, title=f"Expert answer: {row['question'][:80]}",
            sections=[Section("Expert answer", 2, body)], images=[], body_text=body,
            content_hash=hashlib.sha256(body.encode()).hexdigest()))
    else:
        ArticleStore(db).deactivate([url])  # a rejected re-answer must not stay searchable
    return get(db, esc_id)


def expire_old_answers(db: sqlite3.Connection) -> int:
    """Switch off expert answers past their expiry date. Returns how many."""
    rows = db.execute("SELECT id FROM escalations WHERE status='resolved' AND expires_at IS NOT NULL"
                      " AND expires_at < ?", (_now().isoformat(timespec="seconds"),)).fetchall()
    if rows:
        ArticleStore(db).deactivate([f"expert://{r['id']}" for r in rows])
        with db:
            db.executemany("UPDATE escalations SET status='expired' WHERE id=?", [(r["id"],) for r in rows])
    return len(rows)
