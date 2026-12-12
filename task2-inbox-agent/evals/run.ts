/**
 * Runs the labelled emails through the real pipeline and writes a CSV + JSON summary.
 *
 *   npm run eval -- --split dev                 # 45 development emails
 *   npm run eval -- --split holdout             # 15 emails never used for learning
 *   npm run eval -- --provider claude --model claude-haiku-5-5
 *
 * Needs the Task 1 server running (KB_URL, default http://localhost:8000) and a model key in ../.env.
 * Each run uses a fresh in-memory store, so results never depend on earlier reviews.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../src/config.ts";
import { KbClient } from "../src/kbClient.ts";
import { complete, type LlmCall } from "../src/llm.ts";
import { processEmail } from "../src/pipeline.ts";
import { Store } from "../src/store.ts";
import { scoreEmail, summarize, type LabelledEmail, type RowLike } from "../src/evalScoring.ts";
import { DRAFT_PROMPT_VERSION, TRIAGE_PROMPT_VERSION } from "../src/prompts.ts";

const here = path.dirname(fileURLToPath(import.meta.url));
const arg = (name: string, d?: string) => { const i = process.argv.indexOf(`--${name}`); return i > -1 ? process.argv[i + 1] : d; };

const cfg = loadConfig();
const provider = (arg("provider", cfg.provider) ?? "gemini") as "gemini" | "claude" | "nvidia";
const model = arg("model") ?? (provider === "gemini" ? cfg.geminiModel : provider === "nvidia" ? cfg.nvidiaModel : cfg.claudeModel);
const split = arg("split", "dev") ?? "dev";
const limit = Number(arg("limit", "999"));
const delayMs = Number(arg("delay", "4000"));
const prices = JSON.parse(fs.readFileSync(path.join(here, "../../task1-knowledge-brain/evaluation/prices.json"), "utf-8")) as Record<string, { input: number; output: number }>;

const all = JSON.parse(fs.readFileSync(path.join(here, "../data/emails.json"), "utf-8")) as LabelledEmail[];
const emails = all.filter((e) => split === "all" || e.split === split).slice(0, limit);
const kb = new KbClient({ baseUrl: cfg.kbUrl, apiKey: cfg.kbApiKey });
const llm = (c: LlmCall) => complete({ ...c, provider, model });
const store = new Store(":memory:");

const csv: string[] = [];
const esc = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""').replace(/\s+/g, " ")}"`;
const COLS = ["task", "case_id", "model", "split", "expected", "actual", "quality", "latency_ms", "cost", "passed", "failure_reason", "input_tokens", "output_tokens", "reply"];
csv.push(COLS.join(","));

console.log(`${emails.length} emails (${split}) | ${provider}:${model} | ${TRIAGE_PROMPT_VERSION}/${DRAFT_PROMPT_VERSION} | knowledge base ${cfg.kbUrl}`);
const rows: RowLike[] = [];
let rateLimited = 0;
for (const [i, e] of emails.entries()) {
  const t = performance.now();
  const d = await processEmail({ id: e.id, from: e.from, subject: e.subject, body: e.body }, { store, kb, llm });
  const ms = Math.round(performance.now() - t);
  const s = scoreEmail(e.expect, { status: d.status, category: d.category, riskFlags: d.riskFlags, reply: d.reply, guardPassed: d.guard.passed, guardViolations: d.guard.violations, kbStatus: d.kb?.status ?? null, failure: d.failure });
  const p = prices[model];
  const cost = p && d.inputTokens !== null && d.outputTokens !== null ? (d.inputTokens * p.input + d.outputTokens * p.output) / 1e6 : null;
  rows.push({ split: e.split, category: e.expect.category, passed: s.passed, categoryCorrect: s.categoryCorrect, riskRecall: s.riskRecall, extraRisk: s.extraRisk.length, factsOk: s.factsOk, guardOk: s.guardOk, failed: d.status === "failed", latencyMs: ms, cost });
  csv.push([ "task2-inbox", e.id, `${provider}:${model}`, e.split, `${e.expect.category}|${e.expect.risk.join("+")}`, `${d.category}|${d.riskFlags.join("+")}`, s.quality, ms, cost?.toFixed(6) ?? "", s.passed, s.failureReason, d.inputTokens ?? "", d.outputTokens ?? "", d.reply ].map(esc).join(","));
  console.log(`[${String(i + 1).padStart(2)}/${emails.length}] ${s.passed ? "PASS" : "FAIL"} ${e.id} ${d.category.padEnd(16)} ${String(ms).padStart(6)} ms  ${s.failureReason.slice(0, 90)}`);
  rateLimited = d.status === "failed" && /HTTP 429/.test(d.failure ?? "") ? rateLimited + 1 : 0;
  if (rateLimited >= 2) {
    console.log("\nSTOPPED: the model service keeps answering HTTP 429 (rate or daily quota used up). This run is NOT a valid result and was not saved. Wait for the quota to reset or use --model / --provider with another quota, then run again.");
    process.exit(2);
  }
  if (delayMs) await new Promise((r) => setTimeout(r, delayMs));
}

const summary = { model: `${provider}:${model}`, split, prompts: { triage: TRIAGE_PROMPT_VERSION, draft: DRAFT_PROMPT_VERSION }, note: "cost counts this agent's model calls only; Task 1 answers are costed in Task 1's own evals", ...summarize(rows) };
console.log(JSON.stringify({ ...summary, byCategory: undefined, bySplit: undefined }, null, 1));
console.log("by category:", JSON.stringify(summary.byCategory));
const out = path.join(here, "results");
fs.mkdirSync(out, { recursive: true });
const stamp = new Date().toISOString().replace(/[-:T]/g, "").slice(0, 12);
const name = `emails_${model}_${split}_${stamp}`;
fs.writeFileSync(path.join(out, `${name}.csv`), csv.join("\n"), "utf-8");
fs.writeFileSync(path.join(out, `${name}.json`), JSON.stringify(summary, null, 1), "utf-8");
console.log(`\nWrote evals/results/${name}.csv and .json`);
