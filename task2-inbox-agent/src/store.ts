/**
 * Everything the agent remembers, in one SQLite file (Node's built-in node:sqlite, no native
 * packages to install). Every state change also writes an audit row.
 */
import { DatabaseSync } from "node:sqlite";
import fs from "node:fs";
import path from "node:path";
import type { Category, InboundEmail, KbAnswer, RiskFlag, Triage } from "./domain.ts";
import type { GuardResult } from "./guards.ts";
import { initialState, type AutonomyState } from "./autonomy.ts";

export type DraftStatus =
  | "pending_review" // waiting for a human
  | "approved" // human sent as written
  | "edited_approved" // human changed it, then sent
  | "rejected" // human threw it away
  | "auto_sent" // sent without a human (only after earning trust)
  | "failed"; // pipeline could not produce a draft: handle manually

export interface DraftRecord {
  id: number;
  emailId: string;
  playbookVersion: number;
  category: Category;
  triage: Triage;
  kb: KbAnswer | null;
  reply: string;
  usedSources: number[];
  riskFlags: RiskFlag[];
  guard: GuardResult;
  status: DraftStatus;
  dispatchReason: string;
  model: string;
  latencyMs: number;
  inputTokens: number | null;
  outputTokens: number | null;
  failure: string | null;
  createdAt: string;
}

export interface ReviewRecord {
  id: number;
  draftId: number;
  action: "approve" | "edit" | "reject";
  outcome: "unedited" | "edited" | "rejected";
  finalText: string;
  editRatio: number;
  reviewer: string;
  reason: string | null;
  lessonsExtracted: boolean;
  createdAt: string;
}

export interface PlaybookRecord {
  id: number;
  parentId: number | null;
  content: string;
  status: "active" | "candidate" | "rejected" | "retired";
  note: string;
  evalJson: string | null;
  lessonReviewIds: number[];
  createdAt: string;
}

export interface LessonRecord {
  id: number;
  reviewId: number;
  category: Category;
  rule: string;
  consumedBy: number | null;
}

const SCHEMA = `
CREATE TABLE IF NOT EXISTS emails (id TEXT PRIMARY KEY, from_addr TEXT, subject TEXT, body TEXT, received_at TEXT, ingested_at TEXT);
CREATE TABLE IF NOT EXISTS playbooks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, parent_id INTEGER, content TEXT NOT NULL, status TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '', eval_json TEXT, lesson_review_ids TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, email_id TEXT NOT NULL, playbook_version INTEGER NOT NULL, category TEXT NOT NULL,
  triage TEXT NOT NULL, kb TEXT, reply TEXT NOT NULL, used_sources TEXT NOT NULL, risk_flags TEXT NOT NULL, guard TEXT NOT NULL,
  status TEXT NOT NULL, dispatch_reason TEXT NOT NULL, model TEXT NOT NULL, latency_ms INTEGER NOT NULL,
  input_tokens INTEGER, output_tokens INTEGER, failure TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, draft_id INTEGER NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL, final_text TEXT NOT NULL,
  edit_ratio REAL NOT NULL, reviewer TEXT NOT NULL, reason TEXT, lessons_extracted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lessons (
  id INTEGER PRIMARY KEY AUTOINCREMENT, review_id INTEGER NOT NULL, category TEXT NOT NULL, rule TEXT NOT NULL, consumed_by INTEGER);
CREATE TABLE IF NOT EXISTS autonomy (
  category TEXT PRIMARY KEY, mode TEXT NOT NULL, streak INTEGER NOT NULL, playbook_version INTEGER NOT NULL, note TEXT);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, draft_id INTEGER NOT NULL, to_addr TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
  mode TEXT NOT NULL, sent_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL, ref TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
`;

type Row = Record<string, unknown>;
const j = (v: unknown) => JSON.stringify(v);
const s = (v: unknown) => String(v ?? "");
const n = (v: unknown) => Number(v ?? 0);
const nn = (v: unknown) => (v === null || v === undefined ? null : Number(v));

export const BASE_PLAYBOOK = `- Greet the customer by first name when it is known, otherwise "Hi,".
- Be warm, short and concrete. Use plain words.
- Give steps in a short numbered list when the documentation lists steps.
- End with "Best regards, Support Team".`;

export class Store {
  readonly db: DatabaseSync;
  private readonly now: () => string;

  constructor(file = ":memory:", now: () => string = () => new Date().toISOString()) {
    if (file !== ":memory:") fs.mkdirSync(path.dirname(file), { recursive: true });
    this.db = new DatabaseSync(file);
    this.now = now;
    this.db.exec(SCHEMA);
    if (!this.db.prepare("SELECT 1 FROM playbooks LIMIT 1").get()) {
      const id = this.addPlaybook({ parentId: null, content: BASE_PLAYBOOK, status: "active", note: "initial playbook" });
      this.audit("system", "playbook_created", `playbook:${id}`, { note: "initial" });
    }
  }

  // ------------------------------------------------------------------ audit
  audit(actor: string, event: string, ref: string | null, detail: unknown = {}): void {
    this.db.prepare("INSERT INTO audit(ts,actor,event,ref,detail) VALUES (?,?,?,?,?)").run(this.now(), actor, event, ref, j(detail));
  }
  auditLog(limit = 100): { ts: string; actor: string; event: string; ref: string | null; detail: unknown }[] {
    return (this.db.prepare("SELECT * FROM audit ORDER BY id DESC LIMIT ?").all(limit) as Row[]).map((r) => ({
      ts: s(r["ts"]), actor: s(r["actor"]), event: s(r["event"]), ref: r["ref"] === null ? null : s(r["ref"]), detail: JSON.parse(s(r["detail"] || "{}")),
    }));
  }

  // ----------------------------------------------------------------- emails
  saveEmail(e: InboundEmail): void {
    this.db.prepare("INSERT OR REPLACE INTO emails(id,from_addr,subject,body,received_at,ingested_at) VALUES (?,?,?,?,?,?)")
      .run(e.id, e.from, e.subject, e.body, e.receivedAt ?? null, this.now());
  }
  getEmail(id: string): InboundEmail | null {
    const r = this.db.prepare("SELECT * FROM emails WHERE id=?").get(id) as Row | undefined;
    return r ? { id: s(r["id"]), from: s(r["from_addr"]), subject: s(r["subject"]), body: s(r["body"]) } : null;
  }

  // -------------------------------------------------------------- playbooks
  private toPlaybook(r: Row): PlaybookRecord {
    return { id: n(r["id"]), parentId: nn(r["parent_id"]), content: s(r["content"]), status: s(r["status"]) as PlaybookRecord["status"], note: s(r["note"]),
      evalJson: r["eval_json"] === null ? null : s(r["eval_json"]), lessonReviewIds: JSON.parse(s(r["lesson_review_ids"])) as number[], createdAt: s(r["created_at"]) };
  }
  addPlaybook(p: { parentId: number | null; content: string; status: PlaybookRecord["status"]; note: string; lessonReviewIds?: number[] }): number {
    const r = this.db.prepare("INSERT INTO playbooks(parent_id,content,status,note,lesson_review_ids,created_at) VALUES (?,?,?,?,?,?)")
      .run(p.parentId, p.content, p.status, p.note, j(p.lessonReviewIds ?? []), this.now());
    return Number(r.lastInsertRowid);
  }
  getPlaybook(id: number): PlaybookRecord | null {
    const r = this.db.prepare("SELECT * FROM playbooks WHERE id=?").get(id) as Row | undefined;
    return r ? this.toPlaybook(r) : null;
  }
  activePlaybook(): PlaybookRecord {
    const r = this.db.prepare("SELECT * FROM playbooks WHERE status='active' ORDER BY id DESC LIMIT 1").get() as Row | undefined;
    if (!r) throw new Error("no active playbook");
    return this.toPlaybook(r);
  }
  listPlaybooks(): PlaybookRecord[] {
    return (this.db.prepare("SELECT * FROM playbooks ORDER BY id DESC").all() as Row[]).map((r) => this.toPlaybook(r));
  }
  setPlaybookStatus(id: number, status: PlaybookRecord["status"], evalJson?: unknown): void {
    this.db.prepare("UPDATE playbooks SET status=?, eval_json=COALESCE(?, eval_json) WHERE id=?").run(status, evalJson === undefined ? null : j(evalJson), id);
  }

  // ----------------------------------------------------------------- drafts
  private toDraft(r: Row): DraftRecord {
    return {
      id: n(r["id"]), emailId: s(r["email_id"]), playbookVersion: n(r["playbook_version"]), category: s(r["category"]) as Category,
      triage: JSON.parse(s(r["triage"])) as Triage, kb: r["kb"] ? (JSON.parse(s(r["kb"])) as KbAnswer) : null, reply: s(r["reply"]),
      usedSources: JSON.parse(s(r["used_sources"])) as number[], riskFlags: JSON.parse(s(r["risk_flags"])) as RiskFlag[],
      guard: JSON.parse(s(r["guard"])) as GuardResult, status: s(r["status"]) as DraftStatus, dispatchReason: s(r["dispatch_reason"]),
      model: s(r["model"]), latencyMs: n(r["latency_ms"]), inputTokens: nn(r["input_tokens"]), outputTokens: nn(r["output_tokens"]),
      failure: r["failure"] === null ? null : s(r["failure"]), createdAt: s(r["created_at"]),
    };
  }
  insertDraft(d: Omit<DraftRecord, "id" | "createdAt">): DraftRecord {
    const r = this.db.prepare(`INSERT INTO drafts(email_id,playbook_version,category,triage,kb,reply,used_sources,risk_flags,guard,status,dispatch_reason,model,latency_ms,input_tokens,output_tokens,failure,created_at)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`).run(d.emailId, d.playbookVersion, d.category, j(d.triage), d.kb ? j(d.kb) : null, d.reply, j(d.usedSources),
      j(d.riskFlags), j(d.guard), d.status, d.dispatchReason, d.model, d.latencyMs, d.inputTokens, d.outputTokens, d.failure, this.now());
    return this.getDraft(Number(r.lastInsertRowid)) as DraftRecord;
  }
  getDraft(id: number): DraftRecord | null {
    const r = this.db.prepare("SELECT * FROM drafts WHERE id=?").get(id) as Row | undefined;
    return r ? this.toDraft(r) : null;
  }
  listDrafts(status?: DraftStatus, limit = 200): DraftRecord[] {
    const rows = (status ? this.db.prepare("SELECT * FROM drafts WHERE status=? ORDER BY id DESC LIMIT ?").all(status, limit)
      : this.db.prepare("SELECT * FROM drafts ORDER BY id DESC LIMIT ?").all(limit)) as Row[];
    return rows.map((r) => this.toDraft(r));
  }
  setDraftStatus(id: number, status: DraftStatus): void {
    this.db.prepare("UPDATE drafts SET status=? WHERE id=?").run(status, id);
  }

  // ---------------------------------------------------------------- reviews
  private toReview(r: Row): ReviewRecord {
    return { id: n(r["id"]), draftId: n(r["draft_id"]), action: s(r["action"]) as ReviewRecord["action"], outcome: s(r["outcome"]) as ReviewRecord["outcome"],
      finalText: s(r["final_text"]), editRatio: n(r["edit_ratio"]), reviewer: s(r["reviewer"]), reason: r["reason"] === null ? null : s(r["reason"]),
      lessonsExtracted: n(r["lessons_extracted"]) === 1, createdAt: s(r["created_at"]) };
  }
  insertReview(r: Omit<ReviewRecord, "id" | "createdAt" | "lessonsExtracted">): ReviewRecord {
    const res = this.db.prepare("INSERT INTO reviews(draft_id,action,outcome,final_text,edit_ratio,reviewer,reason,created_at) VALUES (?,?,?,?,?,?,?,?)")
      .run(r.draftId, r.action, r.outcome, r.finalText, r.editRatio, r.reviewer, r.reason, this.now());
    return this.getReview(Number(res.lastInsertRowid)) as ReviewRecord;
  }
  getReview(id: number): ReviewRecord | null {
    const r = this.db.prepare("SELECT * FROM reviews WHERE id=?").get(id) as Row | undefined;
    return r ? this.toReview(r) : null;
  }
  reviewForDraft(draftId: number): ReviewRecord | null {
    const r = this.db.prepare("SELECT * FROM reviews WHERE draft_id=? ORDER BY id DESC LIMIT 1").get(draftId) as Row | undefined;
    return r ? this.toReview(r) : null;
  }
  allReviews(): ReviewRecord[] {
    return (this.db.prepare("SELECT * FROM reviews ORDER BY id").all() as Row[]).map((r) => this.toReview(r));
  }
  unprocessedEdits(): ReviewRecord[] {
    return (this.db.prepare("SELECT * FROM reviews WHERE outcome='edited' AND lessons_extracted=0 ORDER BY id").all() as Row[]).map((r) => this.toReview(r));
  }
  markLessonsExtracted(reviewId: number): void {
    this.db.prepare("UPDATE reviews SET lessons_extracted=1 WHERE id=?").run(reviewId);
  }

  // ---------------------------------------------------------------- lessons
  addLesson(reviewId: number, category: Category, rule: string): void {
    this.db.prepare("INSERT INTO lessons(review_id,category,rule) VALUES (?,?,?)").run(reviewId, category, rule);
  }
  unconsumedLessons(): LessonRecord[] {
    return (this.db.prepare("SELECT * FROM lessons WHERE consumed_by IS NULL ORDER BY id").all() as Row[]).map((r) => ({
      id: n(r["id"]), reviewId: n(r["review_id"]), category: s(r["category"]) as Category, rule: s(r["rule"]), consumedBy: nn(r["consumed_by"]) }));
  }
  consumeLessons(ids: number[], playbookId: number): void {
    const st = this.db.prepare("UPDATE lessons SET consumed_by=? WHERE id=?");
    for (const id of ids) st.run(playbookId, id);
  }
  releaseLessons(playbookId: number): void {
    this.db.prepare("UPDATE lessons SET consumed_by=NULL WHERE consumed_by=?").run(playbookId);
  }

  // --------------------------------------------------------------- autonomy
  getAutonomy(category: Category): AutonomyState {
    const r = this.db.prepare("SELECT * FROM autonomy WHERE category=?").get(category) as Row | undefined;
    if (!r) return initialState(category, this.activePlaybook().id);
    return { category, mode: s(r["mode"]) as AutonomyState["mode"], streak: n(r["streak"]), playbookVersion: n(r["playbook_version"]), note: r["note"] === null ? null : s(r["note"]) };
  }
  saveAutonomy(a: AutonomyState): void {
    this.db.prepare("INSERT OR REPLACE INTO autonomy(category,mode,streak,playbook_version,note) VALUES (?,?,?,?,?)").run(a.category, a.mode, a.streak, a.playbookVersion, a.note);
  }
  allAutonomy(categories: readonly Category[]): AutonomyState[] {
    return categories.map((c) => this.getAutonomy(c));
  }

  // ----------------------------------------------------------------- outbox
  send(draftId: number, to: string, subject: string, body: string, mode: "human_approved" | "auto"): void {
    this.db.prepare("INSERT INTO outbox(draft_id,to_addr,subject,body,mode,sent_at) VALUES (?,?,?,?,?,?)").run(draftId, to, subject, body, mode, this.now());
  }
  outbox(limit = 100): Row[] {
    return this.db.prepare("SELECT * FROM outbox ORDER BY id DESC LIMIT ?").all(limit) as Row[];
  }

  // --------------------------------------------------------------- settings
  getSetting(key: string): string | null {
    const r = this.db.prepare("SELECT value FROM settings WHERE key=?").get(key) as Row | undefined;
    return r ? s(r["value"]) : null;
  }
  setSetting(key: string, value: string): void {
    this.db.prepare("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)").run(key, value);
  }
}
