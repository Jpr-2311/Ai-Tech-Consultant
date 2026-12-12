"""SQLite: projects, versions (one per meeting), approvals, outbox and an audit trail of every decision."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, client TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS versions (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id), n INTEGER NOT NULL,
  meeting_id TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL,
  approved_by TEXT, approved_at TEXT, decision_note TEXT, UNIQUE(project_id, n));
CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY, version_id INTEGER NOT NULL, to_addr TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT NOT NULL);
"""
STATUSES = ("draft", "needs_changes", "approved", "rejected")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class StoreError(RuntimeError):
    pass


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---- projects
    def project(self, name: str, client: str | None = None) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
        if row is None:
            self.db.execute("INSERT INTO projects(name, client, created_at) VALUES (?,?,?)", (name, client or name, now()))
            self.db.commit()
            row = self.db.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
            self.audit("system", "project_created", name, {})
        return row

    # ---- versions
    def add_version(self, project_id: int, meeting_id: str, status: str, data: dict) -> int:
        n = (self.db.execute("SELECT COALESCE(MAX(n),0) FROM versions WHERE project_id=?", (project_id,)).fetchone()[0]) + 1
        self.db.execute("INSERT INTO versions(project_id,n,meeting_id,status,data,created_at) VALUES (?,?,?,?,?,?)",
                        (project_id, n, meeting_id, status, json.dumps(data), now()))
        self.db.commit()
        return n

    def version(self, project_id: int, n: int) -> dict:
        r = self.db.execute("SELECT * FROM versions WHERE project_id=? AND n=?", (project_id, n)).fetchone()
        if r is None:
            raise StoreError(f"version {n} does not exist")
        return {**dict(r), "data": json.loads(r["data"])}

    def latest(self, project_id: int) -> dict | None:
        r = self.db.execute("SELECT n FROM versions WHERE project_id=? ORDER BY n DESC LIMIT 1", (project_id,)).fetchone()
        return self.version(project_id, r["n"]) if r else None

    def baseline(self, project_id: int) -> dict | None:
        """The latest version a human approved. New meetings are compared against this, never against a draft."""
        r = self.db.execute("SELECT n FROM versions WHERE project_id=? AND status='approved' ORDER BY n DESC LIMIT 1", (project_id,)).fetchone()
        return self.version(project_id, r["n"]) if r else None

    def list_versions(self, project_id: int) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT n, meeting_id, status, created_at, approved_by, approved_at, decision_note FROM versions WHERE project_id=? ORDER BY n", (project_id,))]

    # ---- decisions by a human
    def decide(self, project_id: int, n: int, *, approve: bool, reviewer: str, note: str | None = None) -> None:
        v = self.version(project_id, n)
        if v["status"] in ("approved", "rejected"):
            raise StoreError(f"version {n} is already {v['status']}")
        if not reviewer.strip():
            raise StoreError("a reviewer name is required")
        blocking = [i for i in v["data"].get("review", {}).get("issues", []) if i["severity"] == "blocking"]
        if approve and blocking and not (note and note.strip()):
            raise StoreError(f"version {n} has {len(blocking)} blocking issue(s); approving needs a written reason (override note)")
        status = "approved" if approve else "rejected"
        self.db.execute("UPDATE versions SET status=?, approved_by=?, approved_at=?, decision_note=? WHERE project_id=? AND n=?",
                        (status, reviewer, now(), note, project_id, n))
        self.db.commit()
        self.audit(reviewer, "approved" if approve else "rejected", f"project:{project_id}/v{n}",
                   {"note": note, "blocking_issues": [b["message"] for b in blocking]})

    # ---- release to client (simulated: written to an outbox, nothing leaves the machine)
    def release(self, project_id: int, n: int, to_addr: str, actor: str) -> int:
        v = self.version(project_id, n)
        if v["status"] != "approved":
            raise StoreError(f"version {n} is '{v['status']}'; only an approved version can be sent to the client")
        if self.db.execute("SELECT 1 FROM outbox WHERE version_id=?", (v["id"],)).fetchone():
            raise StoreError(f"version {n} was already sent")
        p = self.db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        cur = self.db.execute("INSERT INTO outbox(version_id,to_addr,subject,body,created_at) VALUES (?,?,?,?,?)",
                              (v["id"], to_addr, f"Proposal for {p['client']} (version {n})", v["data"]["proposal_md"], now()))
        self.db.commit()
        self.audit(actor, "released", f"project:{project_id}/v{n}", {"to": to_addr})
        return cur.lastrowid

    def outbox(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM outbox ORDER BY id")]

    def audit(self, actor: str, action: str, target: str, detail: dict) -> None:
        self.db.execute("INSERT INTO audit(ts,actor,action,target,detail) VALUES (?,?,?,?,?)", (now(), actor, action, target, json.dumps(detail)))
        self.db.commit()

    def audit_log(self) -> list[dict]:
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in self.db.execute("SELECT * FROM audit ORDER BY id")]
