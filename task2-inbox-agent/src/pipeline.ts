/**
 * One email in, one reviewed-or-sent draft out:
 *   triage (what is this?) -> ask the Knowledge Brain (Task 1) -> draft -> safety guards -> dispatch
 * Every step is recorded so a reviewer can see why the draft looks the way it does.
 */
import { DraftOutputSchema, TriageSchema, RiskFlagSchema, type InboundEmail, type KbAnswer, type RiskFlag, type Triage } from "./domain.ts";
import { checkDraft } from "./guards.ts";
import { decideDispatch, isRoutine } from "./autonomy.ts";
import { KbUnavailableError, type KbClient } from "./kbClient.ts";
import { ruleFlags } from "./rules.ts";
import { completeJson, type LlmCall, type LlmResult } from "./llm.ts";
import { TRIAGE_SYSTEM, draftPrompt, draftSystem, triagePrompt } from "./prompts.ts";
import type { DraftRecord, Store } from "./store.ts";

export interface PipelineDeps {
  store: Store;
  kb: Pick<KbClient, "query">;
  llm: (c: LlmCall) => Promise<LlmResult>;
}

/** Flags the model may set. The system sets no_kb_answer / kb_unavailable itself. */
const MODEL_FLAGS = new Set<RiskFlag>(["money", "legal", "angry", "security", "commitment", "injection_attempt"]);

/** A sign-off is the LAST paragraph, short, and starting with a closing word ("Thanks for writing in" at the top is not one). */
const SIGNOFF_WORD = /^(?:best regards|kind regards|warm regards|regards|best wishes|best|thanks|thank you|sincerely|cheers)\s*[,!.]?\s*(?:\n\s*[^\n]{0,40})?$/i;
const ADD_LINKS_MARK = "Related help articles:";

/** Remove [n] markers, then add links for the sources the draft used, just before the sign-off. */
export function finalizeReply(reply: string, used: number[], kb: KbAnswer | null): { text: string; used: number[] } {
  const clean = reply.replace(/\s*(?:\[\d+\])+/g, "").trim();
  const sources = kb?.status === "answered" ? kb.sources : [];
  const valid = [...new Set(used)].filter((n) => sources.some((s) => s.n === n));
  if (valid.length === 0) return { text: clean, used: [] };
  const block = `${ADD_LINKS_MARK}\n${valid.map((n) => sources.find((s) => s.n === n)).filter((s) => !!s).map((s) => `- ${s?.title}: ${s?.url}`).join("\n")}`;
  const paragraphs = clean.split(/\n\s*\n/);
  const last = paragraphs[paragraphs.length - 1] ?? "";
  const hasSignoff = paragraphs.length > 1 && SIGNOFF_WORD.test(last.trim());
  const text = hasSignoff ? [...paragraphs.slice(0, -1), block, last].join("\n\n") : `${clean}\n\n${block}`;
  return { text, used: valid };
}

const addTokens = (a: number | null, b: number | null) => (a === null || b === null ? null : a + b);

export async function processEmail(email: InboundEmail, deps: PipelineDeps): Promise<DraftRecord> {
  const { store, kb: kbClient, llm } = deps;
  store.saveEmail(email);
  const playbook = store.activePlaybook();
  let latency = 0;
  let inTok: number | null = 0;
  let outTok: number | null = 0;
  let model = "";
  const note = (r: LlmResult) => {
    latency += r.latencyMs; inTok = addTokens(inTok, r.inputTokens); outTok = addTokens(outTok, r.outputTokens); model = `${r.provider}:${r.model}`;
  };

  const fail = (triage: Triage | null, why: string, kb: KbAnswer | null = null): DraftRecord => {
    const t: Triage = triage ?? { category: "spam_other", summary: "pipeline failed before triage finished", kbQuestion: null, riskFlags: [], urgency: "normal" };
    const d = store.insertDraft({ emailId: email.id, playbookVersion: playbook.id, category: t.category, triage: t, kb, reply: "", usedSources: [],
      riskFlags: t.riskFlags, guard: { passed: false, violations: [why] }, status: "failed", dispatchReason: why, model, latencyMs: latency,
      inputTokens: inTok, outputTokens: outTok, failure: why });
    store.audit("system", "draft_failed", `draft:${d.id}`, { email: email.id, why });
    return d;
  };

  // 1. triage
  let triage: Triage;
  try {
    const r = await completeJson({ system: TRIAGE_SYSTEM, prompt: triagePrompt(email), maxOutputTokens: 600 }, TriageSchema, llm);
    note(r);
    triage = { ...r.value, riskFlags: r.value.riskFlags.filter((f) => MODEL_FLAGS.has(RiskFlagSchema.parse(f))) };
  } catch (err) {
    return fail(null, `triage failed: ${err instanceof Error ? err.message : String(err)}`);
  }
  const flags = new Set<RiskFlag>([...triage.riskFlags, ...ruleFlags(email, triage.category)]);

  // 2. knowledge base (never for injection attempts or when nothing product-related was asked)
  let kb: KbAnswer | null = null;
  if (triage.kbQuestion && !flags.has("injection_attempt")) {
    try {
      kb = await kbClient.query(triage.kbQuestion, { requestId: `inbox-${email.id}` });
      if (kb.status !== "answered") flags.add("no_kb_answer");
    } catch (err) {
      if (err instanceof KbUnavailableError) flags.add("kb_unavailable");
      else throw err;
    }
  }

  // 3. draft
  let reply: string;
  let used: number[];
  let reviewerNote: string | null;
  try {
    const r = await completeJson({ system: draftSystem(playbook.content), prompt: draftPrompt(email, { ...triage, riskFlags: [...flags] }, kb), maxOutputTokens: 1200 }, DraftOutputSchema, llm);
    note(r);
    const fin = finalizeReply(r.value.reply, r.value.usedSources, kb);
    reply = fin.text; used = fin.used; reviewerNote = r.value.reviewerNote;
  } catch (err) {
    return fail({ ...triage, riskFlags: [...flags] }, `draft failed: ${err instanceof Error ? err.message : String(err)}`, kb);
  }

  // 4. guards + dispatch
  const riskFlags = [...flags];
  const guard = checkDraft({ reply, kb, riskFlags, customerEmail: email.from });
  const facts = { category: triage.category, riskFlags, kbAnswered: kb?.status === "answered", guardsPassed: guard.passed, playbookVersion: playbook.id };
  const decision = decideDispatch(facts, email.id, store.getAutonomy(triage.category));
  const status = decision.action === "auto_send" ? "auto_sent" : "pending_review";
  const dispatchReason = decision.action === "auto_send" ? "auto mode: all conditions met" : decision.reason;

  const draft = store.insertDraft({ emailId: email.id, playbookVersion: playbook.id, category: triage.category, triage: { ...triage, riskFlags }, kb, reply,
    usedSources: used, riskFlags, guard, status, dispatchReason: reviewerNote ? `${dispatchReason} | model note: ${reviewerNote}` : dispatchReason, model,
    latencyMs: latency, inputTokens: inTok, outputTokens: outTok, failure: null });
  store.audit("system", "draft_created", `draft:${draft.id}`, { email: email.id, category: triage.category, status, riskFlags, guardViolations: guard.violations, routine: isRoutine(facts) });
  if (status === "auto_sent") {
    store.send(draft.id, email.from, `Re: ${email.subject}`, reply, "auto");
    store.audit("agent", "auto_sent", `draft:${draft.id}`, { category: triage.category, playbook: playbook.id });
  }
  return draft;
}
