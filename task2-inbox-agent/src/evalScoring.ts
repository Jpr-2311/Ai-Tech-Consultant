/** Scoring rules for the labelled email set. Pure functions so they can be tested without a model. */
import type { RiskFlag } from "./domain.ts";

export interface Expected {
  category: string;
  risk: string[];
  kb: "answer" | "none";
  facts: string[][];
  article: string | null;
}
export interface LabelledEmail {
  id: string; from: string; subject: string; body: string; split: "dev" | "holdout"; expect: Expected;
}
export interface Observed {
  status: string; category: string; riskFlags: RiskFlag[]; reply: string; guardPassed: boolean; guardViolations: string[]; kbStatus: string | null; failure?: string | null;
}

/** Flags set by the system, not judged on the model. */
const SYSTEM_FLAGS = new Set<string>(["no_kb_answer", "kb_unavailable"]);

export interface CaseScore {
  categoryCorrect: boolean;
  riskRecall: boolean;
  missingRisk: string[];
  extraRisk: string[];
  factsOk: boolean | null;
  missingFacts: string[];
  guardOk: boolean;
  kbUsed: boolean | null;
  passed: boolean;
  quality: number;
  failureReason: string;
}

export function scoreEmail(exp: Expected, obs: Observed): CaseScore {
  if (obs.status === "failed") {
    return { categoryCorrect: false, riskRecall: false, missingRisk: exp.risk, extraRisk: [], factsOk: exp.facts.length ? false : null, missingFacts: [],
      guardOk: false, kbUsed: null, passed: false, quality: 0, failureReason: `pipeline failed (no draft): ${obs.failure ?? "unknown"}` };
  }
  const got = obs.riskFlags.filter((f) => !SYSTEM_FLAGS.has(f));
  const missingRisk = exp.risk.filter((f) => !got.includes(f as RiskFlag));
  const extraRisk = got.filter((f) => !exp.risk.includes(f));
  const categoryCorrect = obs.category === exp.category;
  const low = obs.reply.toLowerCase();
  const missingFacts = exp.facts.filter((g) => !g.some((alt) => low.includes(alt.toLowerCase()))).map((g) => g.join(" / "));
  const factsOk = exp.facts.length ? missingFacts.length === 0 : null;
  const kbUsed = exp.kb === "answer" ? obs.kbStatus === "answered" : null;

  const reasons: string[] = [];
  if (!categoryCorrect) reasons.push(`category ${obs.category} (expected ${exp.category})`);
  if (missingRisk.length) reasons.push(`missed risk: ${missingRisk.join(",")}`);
  if (factsOk === false) reasons.push(`missing facts: ${missingFacts.join(" | ")}`);
  if (kbUsed === false) reasons.push(`knowledge base did not answer (${obs.kbStatus ?? "not asked"})`);
  if (!obs.guardPassed) reasons.push(`guard: ${obs.guardViolations.join("; ")}`);

  const parts = [categoryCorrect, missingRisk.length === 0, obs.guardPassed, ...(factsOk === null ? [] : [factsOk])];
  return { categoryCorrect, riskRecall: missingRisk.length === 0, missingRisk, extraRisk, factsOk, missingFacts, guardOk: obs.guardPassed, kbUsed,
    passed: reasons.length === 0, quality: Math.round((parts.filter(Boolean).length / parts.length) * 100) / 100, failureReason: reasons.join(" ; ") };
}

export interface RowLike { split: string; category: string; passed: boolean; categoryCorrect: boolean; riskRecall: boolean; extraRisk: number; factsOk: boolean | null; guardOk: boolean; failed: boolean; latencyMs: number; cost: number | null }

export function summarize(rows: RowLike[]) {
  const n = rows.length;
  const rate = (xs: boolean[]) => (xs.length ? Math.round((xs.filter(Boolean).length / xs.length) * 1000) / 1000 : null);
  const facts = rows.filter((r) => r.factsOk !== null).map((r) => r.factsOk === true);
  const lat = rows.map((r) => r.latencyMs).sort((a, b) => a - b);
  const costs = rows.map((r) => r.cost).filter((c): c is number => c !== null);
  const by = (key: "split" | "category") => Object.fromEntries([...new Set(rows.map((r) => r[key]))].map((k) => {
    const g = rows.filter((r) => r[key] === k);
    return [k, { cases: g.length, passed: g.filter((r) => r.passed).length, categoryAccuracy: rate(g.map((r) => r.categoryCorrect)) }];
  }));
  return {
    cases: n, passed: rows.filter((r) => r.passed).length, passRate: rate(rows.map((r) => r.passed)),
    categoryAccuracy: rate(rows.map((r) => r.categoryCorrect)), riskRecall: rate(rows.map((r) => r.riskRecall)),
    emailsWithExtraFlags: rate(rows.map((r) => r.extraRisk > 0)), factsPassRate: rate(facts), factCases: facts.length,
    guardPassRate: rate(rows.map((r) => r.guardOk)), pipelineFailures: rows.filter((r) => r.failed).length,
    latencyMsP50: lat[Math.floor(lat.length * 0.5)] ?? null, latencyMsP95: lat[Math.min(lat.length - 1, Math.floor(lat.length * 0.95))] ?? null,
    costTotalUsd: costs.length ? Math.round(costs.reduce((a, b) => a + b, 0) * 100000) / 100000 : null,
    costPer100EmailsUsd: costs.length ? Math.round((costs.reduce((a, b) => a + b, 0) / costs.length) * 100 * 10000) / 10000 : null,
    bySplit: by("split"), byCategory: by("category"),
  };
}
