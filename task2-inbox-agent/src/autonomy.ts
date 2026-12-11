/**
 * When may the agent send without a human? (Brief: "20 consecutive unedited drafts of the
 * same kind -> may auto-send", with autonomy lost when quality drops.)
 *
 * Our definitions, so nothing is ambiguous:
 *  - "same kind"   = same category AND routine: no risk flags and the knowledge base answered.
 *                    Drafts that were flagged are reviewed as usual but neither add to nor
 *                    break the streak, because they are a different kind of email.
 *  - "unedited"    = the human approved the draft with no change except whitespace.
 *  - "consecutive" = any edit or rejection of a routine draft in that category resets the
 *                    streak to 0, and so does switching to a new playbook version (a changed
 *                    prompt has to earn trust again).
 *  - Never auto: categories in NEVER_AUTO_CATEGORIES, whatever the record.
 *  - Even in auto mode a draft is only sent if every guard passes and no risk flag is set.
 *  - Spot checks: 1 in 5 auto-eligible drafts is held for a human anyway. If a spot check
 *    is edited or rejected, auto mode is revoked.
 *  - Revocation also happens when a customer reports a bad auto-sent reply or an admin
 *    pulls the kill switch.
 *
 * Everything here is pure functions over a small state record, so it is easy to test.
 */
import { NEVER_AUTO_CATEGORIES, type Category, type RiskFlag } from "./domain.ts";

export const AUTO_STREAK = 20;
export const SPOT_CHECK_PERCENT = 20;

export interface AutonomyState {
  category: Category;
  mode: "manual" | "auto";
  streak: number;
  playbookVersion: number;
  note: string | null;
}

export const initialState = (category: Category, playbookVersion: number): AutonomyState => ({
  category, mode: "manual", streak: 0, playbookVersion, note: null,
});

export interface DraftFacts {
  category: Category;
  riskFlags: readonly RiskFlag[];
  kbAnswered: boolean;
  guardsPassed: boolean;
  playbookVersion: number;
}

export const isRoutine = (d: Pick<DraftFacts, "riskFlags" | "kbAnswered">) => d.riskFlags.length === 0 && d.kbAnswered;

/** Deterministic 20% sample so a spot check cannot be dodged by retrying. */
export function isSpotChecked(emailId: string, percent = SPOT_CHECK_PERCENT): boolean {
  let h = 2166136261;
  for (const ch of emailId) h = Math.imul(h ^ ch.charCodeAt(0), 16777619) >>> 0;
  return h % 100 < percent;
}

export type Dispatch = { action: "auto_send" } | { action: "review"; reason: string };

export function decideDispatch(d: DraftFacts, emailId: string, state: AutonomyState): Dispatch {
  if (NEVER_AUTO_CATEGORIES.includes(d.category)) return { action: "review", reason: `category ${d.category} is never auto-sent` };
  if (state.mode !== "auto") return { action: "review", reason: `not trusted yet (${state.streak}/${AUTO_STREAK} unedited)` };
  if (state.playbookVersion !== d.playbookVersion) return { action: "review", reason: "playbook changed since trust was earned" };
  if (!isRoutine(d)) return { action: "review", reason: "risk flag or no documentation answer" };
  if (!d.guardsPassed) return { action: "review", reason: "a safety guard failed" };
  if (isSpotChecked(emailId)) return { action: "review", reason: "spot check" };
  return { action: "auto_send" };
}

export type ReviewOutcome = "unedited" | "edited" | "rejected";

/** What a human review does to the record for this category. */
export function applyReview(state: AutonomyState, d: DraftFacts, outcome: ReviewOutcome, wasAutoEligibleSpotCheck = false): AutonomyState {
  if (!isRoutine(d)) return state; // different kind of email: does not count either way
  const base: AutonomyState = { ...state };

  if (outcome !== "unedited") {
    const lost = state.mode === "auto";
    return { ...base, mode: "manual", streak: 0, playbookVersion: d.playbookVersion,
      note: lost ? `auto mode revoked: a ${wasAutoEligibleSpotCheck ? "spot-checked " : ""}draft was ${outcome}` : `streak reset: draft ${outcome}` };
  }
  // unedited approval
  const sameVersion = d.playbookVersion === state.playbookVersion;
  const streak = (sameVersion ? state.streak : 0) + 1;
  const promote = state.mode === "manual" && streak >= AUTO_STREAK && !NEVER_AUTO_CATEGORIES.includes(d.category) && d.guardsPassed;
  return { ...base, streak, playbookVersion: d.playbookVersion, mode: promote ? "auto" : state.mode,
    note: promote ? `auto mode earned after ${streak} unedited drafts` : state.note };
}

/** A customer or admin says an auto-sent reply was bad, or the kill switch is pulled. */
export function revoke(state: AutonomyState, reason: string): AutonomyState {
  return { ...state, mode: "manual", streak: 0, note: `auto mode revoked: ${reason}` };
}

/** Activating a new playbook version: nobody keeps trust earned under the old prompt. */
export function resetForNewPlaybook(state: AutonomyState, newVersion: number): AutonomyState {
  return { ...state, mode: "manual", streak: 0, playbookVersion: newVersion,
    note: state.mode === "auto" ? "auto mode revoked: playbook changed" : state.note };
}
