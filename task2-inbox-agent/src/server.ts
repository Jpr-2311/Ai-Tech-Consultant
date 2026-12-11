/** Local web app: review queue, trust status, learning controls. Run: npm start  ->  http://localhost:3000 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { z } from "zod";
import { loadConfig, type Config } from "./config.ts";
import { App } from "./http.ts";
import { CATEGORIES, InboundEmailSchema, type InboundEmail } from "./domain.ts";
import { KbClient } from "./kbClient.ts";
import { activatePlaybook, evaluatePlaybook, extractLessons, PlaybookError, proposePlaybook, rollbackPlaybook } from "./learning.ts";
import { complete, type LlmCall, type LlmResult } from "./llm.ts";
import { metricsByPlaybook } from "./metrics.ts";
import { processEmail, type PipelineDeps } from "./pipeline.ts";
import { reportBadAutoSend, ReviewError, reviewDraft, revokeAll } from "./review.ts";
import { AUTO_STREAK, SPOT_CHECK_PERCENT } from "./autonomy.ts";
import { Store, type DraftStatus } from "./store.ts";

const here = path.dirname(fileURLToPath(import.meta.url));

const ReviewBody = z.object({ action: z.enum(["approve", "edit", "reject"]), finalText: z.string().optional(), reviewer: z.string().min(1).max(60), reason: z.string().max(500).optional() });
const NewEmail = InboundEmailSchema.partial({ id: true });

export function createApp(store: Store, deps: Pick<PipelineDeps, "kb" | "llm">) {
  const app = new App();
  const pipe: PipelineDeps = { store, ...deps };
  const queue: InboundEmail[] = [];
  let working = false;
  let processed = 0;

  async function drain() {
    if (working) return;
    working = true;
    while (queue.length) {
      const e = queue.shift() as InboundEmail;
      try { await processEmail(e, pipe); } catch (err) { store.audit("system", "pipeline_error", `email:${e.id}`, { error: String(err) }); }
      processed++;
    }
    working = false;
  }

  app.get("/", (_req, res) => { res.type("html").send(fs.readFileSync(path.join(here, "../public/index.html"), "utf-8")); });

  app.get("/api/state", (_req, res) => {
    const drafts = store.listDrafts(undefined, 1000);
    const count = (s: DraftStatus) => drafts.filter((d) => d.status === s).length;
    res.json({
      queueLength: queue.length, working, processed,
      counts: { pending_review: count("pending_review"), approved: count("approved"), edited_approved: count("edited_approved"), rejected: count("rejected"), auto_sent: count("auto_sent"), failed: count("failed") },
      activePlaybook: store.activePlaybook(),
      autonomy: store.allAutonomy(CATEGORIES), rule: { streak: AUTO_STREAK, spotCheckPercent: SPOT_CHECK_PERCENT },
    });
  });

  app.post("/api/emails", (req, res) => {
    const p = NewEmail.parse(req.body);
    const e: InboundEmail = { ...p, id: p.id ?? `web-${Date.now()}-${Math.floor(Math.random() * 1000)}` };
    queue.push(e);
    void drain();
    res.status(202).json({ queued: e.id });
  });

  app.post("/api/emails/sample", (req, res) => {
    const { split = "dev", limit = 10, offset = 0 } = z.object({ split: z.enum(["dev", "holdout", "all"]).optional(), limit: z.number().int().min(1).max(60).optional(), offset: z.number().int().min(0).optional() }).parse(req.body ?? {});
    const all = JSON.parse(fs.readFileSync(path.join(here, "../data/emails.json"), "utf-8")) as (InboundEmail & { split: string })[];
    const chosen = all.filter((e) => split === "all" || e.split === split).slice(offset, offset + limit);
    for (const e of chosen) queue.push({ id: e.id, from: e.from, subject: e.subject, body: e.body });
    void drain();
    res.status(202).json({ queued: chosen.length });
  });

  app.get("/api/drafts", (req, res) => {
    const status = typeof req.query["status"] === "string" ? (req.query["status"] as DraftStatus) : undefined;
    res.json(store.listDrafts(status, 200).map((d) => ({ ...d, email: store.getEmail(d.emailId), review: store.reviewForDraft(d.id) })));
  });
  app.post("/api/drafts/:id/review", (req, res) => { res.json(reviewDraft(store, Number(req.params["id"]), ReviewBody.parse(req.body))); });
  app.post("/api/drafts/:id/report-bad", (req, res) => {
    const b = z.object({ reviewer: z.string().min(1), reason: z.string().min(3) }).parse(req.body);
    res.json(reportBadAutoSend(store, Number(req.params["id"]), b.reviewer, b.reason));
  });
  app.post("/api/autonomy/revoke-all", (req, res) => {
    const b = z.object({ reviewer: z.string().min(1), reason: z.string().min(3) }).parse(req.body);
    revokeAll(store, b.reviewer, b.reason);
    res.json({ ok: true });
  });

  app.get("/api/playbooks", (_req, res) => { res.json({ playbooks: store.listPlaybooks(), lessons: store.unconsumedLessons(), metrics: metricsByPlaybook(store) }); });
  app.post("/api/learning/extract", async (_req, res) => { res.json(await extractLessons(store, deps.llm)); });
  app.post("/api/learning/propose", async (_req, res) => {
    const cand = await proposePlaybook(store, deps.llm);
    res.json(cand ? { proposed: cand } : { proposed: null, message: "need at least 2 unused lessons first" });
  });
  app.post("/api/playbooks/:id/evaluate", async (req, res) => { res.json(await evaluatePlaybook(store, deps.llm, Number(req.params["id"]))); });
  app.post("/api/playbooks/:id/activate", (req, res) => {
    const b = z.object({ reviewer: z.string().min(1), force: z.boolean().optional() }).parse(req.body);
    res.json(activatePlaybook(store, Number(req.params["id"]), b.reviewer, b.force ?? false));
  });
  app.post("/api/playbooks/rollback", (req, res) => {
    const b = z.object({ reviewer: z.string().min(1), reason: z.string().min(3) }).parse(req.body);
    res.json(rollbackPlaybook(store, b.reviewer, b.reason));
  });

  app.get("/api/audit", (_req, res) => { res.json(store.auditLog(200)); });
  app.get("/api/outbox", (_req, res) => { res.json(store.outbox(100)); });

  app.onError((err, res) => {
    if (err instanceof z.ZodError) { res.status(400).json({ error: "invalid input", details: err.issues.map((i) => `${i.path.join(".")}: ${i.message}`) }); return; }
    if (err instanceof ReviewError || err instanceof PlaybookError) { res.status(409).json({ error: err.message }); return; }
    res.status(500).json({ error: err instanceof Error ? err.message : "server error" });
  });
  return app;
}

export function buildFromConfig(cfg: Config) {
  const store = new Store(cfg.dbPath);
  const kb = new KbClient({ baseUrl: cfg.kbUrl, apiKey: cfg.kbApiKey });
  const llm = (c: LlmCall): Promise<LlmResult> => complete({ ...c, provider: cfg.provider, model: cfg.provider === "gemini" ? cfg.geminiModel : cfg.claudeModel });
  return { store, kb, llm };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const cfg = loadConfig();
  const { store, kb, llm } = buildFromConfig(cfg);
  createApp(store, { kb, llm }).listen(cfg.port, "127.0.0.1", () => {
    console.log(`Inbox agent: http://localhost:${cfg.port}  (knowledge base: ${cfg.kbUrl}, model: ${cfg.provider})`);
  });
}
