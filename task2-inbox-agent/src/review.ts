/** Human decisions on drafts: approve, edit-then-approve, reject. Also the ways trust is withdrawn. */
import { CATEGORIES, type Category } from "./domain.ts";
import { applyReview, isRoutine, revoke, type AutonomyState, type DraftFacts } from "./autonomy.ts";
import { editRatio, isUnedited } from "./textdiff.ts";
import type { DraftRecord, ReviewRecord, Store } from "./store.ts";

export class ReviewError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ReviewError";
  }
}

export interface ReviewInput {
  action: "approve" | "edit" | "reject";
  finalText?: string | undefined;
  reviewer: string;
  reason?: string | undefined;
}

export const factsOf = (d: DraftRecord): DraftFacts => ({
  category: d.category, riskFlags: d.riskFlags, kbAnswered: d.kb?.status === "answered", guardsPassed: d.guard.passed, playbookVersion: d.playbookVersion,
});

export function reviewDraft(store: Store, draftId: number, input: ReviewInput): { review: ReviewRecord; draft: DraftRecord; autonomy: AutonomyState } {
  const draft = store.getDraft(draftId);
  if (!draft) throw new ReviewError(`draft ${draftId} not found`);
  if (draft.status !== "pending_review") throw new ReviewError(`draft ${draftId} is ${draft.status}, not waiting for review`);
  const email = store.getEmail(draft.emailId);
  if (!email) throw new ReviewError(`email ${draft.emailId} not found`);
  if (!input.reviewer.trim()) throw new ReviewError("reviewer name is required");

  let finalText = draft.reply;
  if (input.action === "edit") {
    finalText = (input.finalText ?? "").trim();
    if (finalText.length < 5) throw new ReviewError("an edited reply needs text");
  }
  if (input.action === "reject" && !(input.reason ?? "").trim()) throw new ReviewError("rejecting needs a short reason");

  const outcome = input.action === "reject" ? "rejected" : isUnedited(draft.reply, finalText) ? "unedited" : "edited";
  const review = store.insertReview({
    draftId, action: input.action, outcome, finalText: input.action === "reject" ? "" : finalText,
    editRatio: input.action === "reject" ? 1 : editRatio(draft.reply, finalText), reviewer: input.reviewer.trim(), reason: input.reason?.trim() ?? null,
  });
  store.setDraftStatus(draftId, outcome === "rejected" ? "rejected" : outcome === "edited" ? "edited_approved" : "approved");
  if (outcome !== "rejected") store.send(draftId, email.from, `Re: ${email.subject}`, finalText, "human_approved");
  store.audit(input.reviewer.trim(), `review_${outcome}`, `draft:${draftId}`, { editRatio: review.editRatio, reason: input.reason ?? null });

  const before = store.getAutonomy(draft.category);
  const after = applyReview(before, factsOf(draft), outcome, draft.dispatchReason.startsWith("spot check"));
  if (after !== before) {
    store.saveAutonomy(after);
    if (after.mode !== before.mode || after.streak !== before.streak) {
      store.audit("system", after.mode !== before.mode ? `autonomy_${after.mode}` : "autonomy_streak", `category:${draft.category}`,
        { from: before.streak, to: after.streak, mode: after.mode, note: after.note, counted: isRoutine(factsOf(draft)) });
    }
  }
  return { review, draft: store.getDraft(draftId) as DraftRecord, autonomy: store.getAutonomy(draft.category) };
}

/** A customer or colleague says an auto-sent reply was wrong: that category loses auto mode at once. */
export function reportBadAutoSend(store: Store, draftId: number, actor: string, reason: string): AutonomyState {
  const draft = store.getDraft(draftId);
  if (!draft) throw new ReviewError(`draft ${draftId} not found`);
  if (draft.status !== "auto_sent") throw new ReviewError("only auto-sent drafts can be reported this way");
  const next = revoke(store.getAutonomy(draft.category), reason);
  store.saveAutonomy(next);
  store.audit(actor, "autonomy_revoked", `category:${draft.category}`, { reason, draft: draftId });
  return next;
}

/** The kill switch: every category back to manual review, immediately. */
export function revokeAll(store: Store, actor: string, reason: string): void {
  for (const c of CATEGORIES as readonly Category[]) {
    const cur = store.getAutonomy(c);
    if (cur.mode === "auto") {
      store.saveAutonomy(revoke(cur, reason));
      store.audit(actor, "autonomy_revoked", `category:${c}`, { reason });
    }
  }
}
