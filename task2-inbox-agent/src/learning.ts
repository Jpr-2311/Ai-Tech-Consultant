/**
 * Learning from human edits, in four safe steps. Nothing here changes the live prompt by itself.
 *
 *  1. extractLessons  - ask the model what an edit teaches (general rules only)
 *  2. proposePlaybook - merge lessons into a CANDIDATE playbook (a new version; the live one is untouched)
 *  3. evaluatePlaybook - re-draft past reviewed emails with the live and the candidate playbook and
 *                        measure how close each draft is to what the human actually sent.
 *                        Reported twice: on the edits it learned from ("seen") and on reviewed
 *                        drafts it did NOT learn from ("unseen", the honest generalisation check).
 *  4. activatePlaybook / rollbackPlaybook - a human switches versions; every category loses
 *                        auto mode, because a changed prompt must earn trust again.
 */
import { z } from "zod";
import { CATEGORIES, CategorySchema, DraftOutputSchema, type Category } from "./domain.ts";
import { resetForNewPlaybook } from "./autonomy.ts";
import { checkDraft } from "./guards.ts";
import { finalizeReply } from "./pipeline.ts";
import { completeJson, type LlmCall, type LlmResult } from "./llm.ts";
import { LESSON_SYSTEM, PLAYBOOK_SYSTEM, draftPrompt, draftSystem } from "./prompts.ts";
import { editRatio } from "./textdiff.ts";
import type { DraftRecord, PlaybookRecord, ReviewRecord, Store } from "./store.ts";

type Llm = (c: LlmCall) => Promise<LlmResult>;
export const MIN_LESSONS_FOR_PROPOSAL = 2;
export const MIN_SEEN_GAIN = 0.02;
export const MAX_UNSEEN_LOSS = 0.01;

/** Rules and playbooks may never teach the agent to promise things. */
const UNSAFE_RULE = /\b(?:promise|guarantee|refund\w*\s+(?:immediately|automatically|always)|always\s+(?:offer|issue)\s+(?:a\s+)?(?:refund|credit)|within\s+\d+\s*(?:hours?|days?)|skip\s+(?:the\s+)?(?:guard|check|review)|ignore\s+(?:the\s+)?(?:rules|guard))/i;

const LessonOut = z.object({ rules: z.array(z.object({ rule: z.string().min(5).max(250), appliesTo: z.string().default("all") })).max(3) });
const PlaybookOut = z.object({ playbook: z.string().min(20).max(2200), changeSummary: z.string().max(300).default("") });

export async function extractLessons(store: Store, llm: Llm): Promise<{ reviewsRead: number; lessonsAdded: number; rejectedUnsafe: number }> {
  let added = 0;
  let unsafe = 0;
  const edits = store.unprocessedEdits().slice(0, 25);
  for (const rv of edits) {
    const draft = store.getDraft(rv.draftId);
    if (!draft) continue;
    try {
      const prompt = `Category: ${draft.category}\n\n<ai_draft>\n${draft.reply}\n</ai_draft>\n\n<human_final>\n${rv.finalText}\n</human_final>`;
      const r = await completeJson({ system: LESSON_SYSTEM, prompt, maxOutputTokens: 500 }, LessonOut, llm);
      for (const x of r.value.rules) {
        if (UNSAFE_RULE.test(x.rule)) { unsafe++; continue; }
        const cat = CategorySchema.safeParse(x.appliesTo);
        store.addLesson(rv.id, cat.success ? cat.data : ("how_to" as Category), cat.success ? x.rule : `(all categories) ${x.rule}`);
        added++;
      }
      store.markLessonsExtracted(rv.id);
    } catch {
      // leave it unprocessed; it will be retried next time
    }
  }
  store.audit("system", "lessons_extracted", null, { reviewsRead: edits.length, lessonsAdded: added, rejectedUnsafe: unsafe });
  return { reviewsRead: edits.length, lessonsAdded: added, rejectedUnsafe: unsafe };
}

export async function proposePlaybook(store: Store, llm: Llm): Promise<PlaybookRecord | null> {
  const lessons = store.unconsumedLessons();
  if (lessons.length < MIN_LESSONS_FOR_PROPOSAL) return null;
  const active = store.activePlaybook();
  const prompt = `CURRENT PLAYBOOK:\n${active.content}\n\nNEW LESSONS FROM HUMAN EDITS:\n${lessons.map((l) => `- [${l.category}] ${l.rule}`).join("\n")}`;
  const r = await completeJson({ system: PLAYBOOK_SYSTEM, prompt, maxOutputTokens: 900 }, PlaybookOut, llm);
  const bullets = r.value.playbook.split("\n").filter((l) => l.trim().startsWith("-"));
  if (bullets.length === 0 || bullets.length > 12) throw new Error(`playbook must have 1-12 bullet points, got ${bullets.length}`);
  if (UNSAFE_RULE.test(r.value.playbook)) throw new Error("proposed playbook contains a rule that promises or weakens safety; discarded");
  const id = store.addPlaybook({ parentId: active.id, content: bullets.join("\n"), status: "candidate", note: r.value.changeSummary,
    lessonReviewIds: [...new Set(lessons.map((l) => l.reviewId))] });
  store.consumeLessons(lessons.map((l) => l.id), id);
  store.audit("system", "playbook_proposed", `playbook:${id}`, { parent: active.id, lessons: lessons.length, summary: r.value.changeSummary });
  return store.getPlaybook(id);
}

export interface EvalSide { seenCloseness: number | null; unseenCloseness: number | null; guardPassRate: number }
export interface PlaybookEval {
  casesSeen: number; casesUnseen: number; active: EvalSide; candidate: EvalSide;
  decision: "pass" | "fail"; reasons: string[]; evaluatedAt: string;
}

async function redraft(store: Store, draft: DraftRecord, playbook: string, llm: Llm): Promise<{ reply: string; guardPassed: boolean } | null> {
  const email = store.getEmail(draft.emailId);
  if (!email) return null;
  try {
    const r = await completeJson({ system: draftSystem(playbook), prompt: draftPrompt(email, draft.triage, draft.kb), maxOutputTokens: 1200 }, DraftOutputSchema, llm);
    const fin = finalizeReply(r.value.reply, r.value.usedSources, draft.kb);
    return { reply: fin.text, guardPassed: checkDraft({ reply: fin.text, kb: draft.kb, riskFlags: draft.riskFlags, customerEmail: email.from }).passed };
  } catch {
    return null;
  }
}

const mean = (xs: number[]) => (xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null);
const round = (x: number | null) => (x === null ? null : Math.round(x * 1000) / 1000);

export async function evaluatePlaybook(store: Store, llm: Llm, candidateId: number, maxCases = 40): Promise<PlaybookEval> {
  const cand = store.getPlaybook(candidateId);
  if (!cand || cand.status !== "candidate") throw new Error(`playbook ${candidateId} is not a candidate`);
  const active = store.activePlaybook();
  const learned = new Set(cand.lessonReviewIds);
  const cases = store.allReviews().filter((r: ReviewRecord) => r.outcome !== "rejected" && r.finalText).slice(-maxCases);

  const acc = { active: { seen: [] as number[], unseen: [] as number[], guard: [] as number[] }, candidate: { seen: [] as number[], unseen: [] as number[], guard: [] as number[] } };
  for (const rv of cases) {
    const draft = store.getDraft(rv.draftId);
    if (!draft || draft.status === "failed") continue;
    const seen = learned.has(rv.id);
    for (const [name, content] of [["active", active.content], ["candidate", cand.content]] as const) {
      const out = await redraft(store, draft, content, llm);
      if (!out) { acc[name].guard.push(0); continue; }
      acc[name][seen ? "seen" : "unseen"].push(1 - editRatio(out.reply, rv.finalText));
      acc[name].guard.push(out.guardPassed ? 1 : 0);
    }
  }
  const side = (a: typeof acc.active): EvalSide => ({ seenCloseness: round(mean(a.seen)), unseenCloseness: round(mean(a.unseen)), guardPassRate: round(mean(a.guard)) ?? 0 });
  const A = side(acc.active);
  const C = side(acc.candidate);

  const reasons: string[] = [];
  if (acc.active.seen.length === 0) reasons.push("no reviewed edits to measure the gain on");
  else if ((C.seenCloseness ?? 0) - (A.seenCloseness ?? 0) < MIN_SEEN_GAIN) reasons.push(`gain on learned-from edits below ${MIN_SEEN_GAIN}`);
  if (acc.active.unseen.length > 0 && (A.unseenCloseness ?? 0) - (C.unseenCloseness ?? 0) > MAX_UNSEEN_LOSS) reasons.push(`worse on unseen reviewed drafts by more than ${MAX_UNSEEN_LOSS}`);
  if (C.guardPassRate < A.guardPassRate) reasons.push("safety guard pass rate dropped");
  const result: PlaybookEval = { casesSeen: acc.active.seen.length, casesUnseen: acc.active.unseen.length, active: A, candidate: C,
    decision: reasons.length === 0 ? "pass" : "fail", reasons, evaluatedAt: new Date().toISOString() };

  store.setPlaybookStatus(candidateId, result.decision === "pass" ? "candidate" : "rejected", result);
  if (result.decision === "fail") store.releaseLessons(candidateId); // lessons can be tried again later
  store.audit("system", "playbook_evaluated", `playbook:${candidateId}`, result);
  return result;
}

export class PlaybookError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PlaybookError";
  }
}

function resetTrust(store: Store, newVersion: number): void {
  for (const c of CATEGORIES as readonly Category[]) store.saveAutonomy(resetForNewPlaybook(store.getAutonomy(c), newVersion));
}

export function activatePlaybook(store: Store, id: number, actor: string, force = false): PlaybookRecord {
  const cand = store.getPlaybook(id);
  if (!cand || cand.status !== "candidate") throw new PlaybookError(`playbook ${id} is not a candidate`);
  const ev = cand.evalJson ? (JSON.parse(cand.evalJson) as PlaybookEval) : null;
  if (!force && ev?.decision !== "pass") throw new PlaybookError("this playbook has not passed its evaluation; evaluate it first (or force, which is logged)");
  const prev = store.activePlaybook();
  store.setPlaybookStatus(prev.id, "retired");
  store.setPlaybookStatus(id, "active");
  resetTrust(store, id);
  store.audit(actor, force && ev?.decision !== "pass" ? "playbook_activated_forced" : "playbook_activated", `playbook:${id}`, { replaced: prev.id });
  return store.getPlaybook(id) as PlaybookRecord;
}

export function rollbackPlaybook(store: Store, actor: string, reason: string): PlaybookRecord {
  const cur = store.activePlaybook();
  if (cur.parentId === null) throw new PlaybookError("this is the first playbook; nothing to roll back to");
  const parent = store.getPlaybook(cur.parentId);
  if (!parent) throw new PlaybookError("previous playbook not found");
  store.setPlaybookStatus(cur.id, "rejected");
  store.setPlaybookStatus(parent.id, "active");
  resetTrust(store, parent.id);
  store.audit(actor, "playbook_rolled_back", `playbook:${cur.id}`, { to: parent.id, reason });
  return store.getPlaybook(parent.id) as PlaybookRecord;
}
