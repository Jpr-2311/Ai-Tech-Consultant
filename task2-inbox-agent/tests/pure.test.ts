import { describe, expect, it } from "./expect.ts";
import { editRatio, isUnedited } from "../src/textdiff.ts";
import { checkDraft } from "../src/guards.ts";
import { AUTO_STREAK, applyReview, decideDispatch, initialState, isSpotChecked, resetForNewPlaybook, revoke, type DraftFacts } from "../src/autonomy.ts";
import type { KbAnswer } from "../src/domain.ts";

import { ruleFlags } from "../src/rules.ts";

describe("textdiff", () => {
  it("ignores whitespace when deciding 'unedited'", () => {
    expect(isUnedited("Hello  there\n\nfriend", " Hello there friend ")).toBe(true);
    expect(isUnedited("Hello there friend", "Hello there, friend")).toBe(false);
  });
  it("measures how much changed", () => {
    expect(editRatio("a b c d", "a b c d")).toBe(0);
    expect(editRatio("a b c d", "a b x d")).toBe(0.25);
    expect(editRatio("a b", "x y")).toBe(1);
    expect(editRatio("", "")).toBe(0);
  });
});

const kb = (over: Partial<KbAnswer> = {}): KbAnswer => ({
  request_id: "r", status: "answered", answer: "Open Media Manager and click New Folder.", sources: [{ n: 1, title: "T", url: "https://help/a", section: "" }],
  needs_human: false, ...over,
});
const base = { riskFlags: [] as never[], customerEmail: "pat@x.example" };

describe("guards", () => {
  it("passes a plain grounded reply", () => {
    expect(checkDraft({ ...base, kb: kb(), reply: "Hi Pat, open Media Manager and click New Folder. Details: https://help/a" }).passed).toBe(true);
  });
  it("blocks promises the documentation never made", () => {
    for (const bad of ["We will refund you today.", "I guarantee this is fixed.", "You will hear back within 24 hours.", "We can have it done by Friday.", "This will be available next month."]) {
      const r = checkDraft({ ...base, kb: kb(), reply: `Hi Pat, thanks for writing in. ${bad} Regards.` });
      expect(r.passed, bad).toBe(false);
    }
  });
  it("allows a time frame that the documentation itself states", () => {
    const r = checkDraft({ ...base, kb: kb({ answer: "The pending charge disappears within 24 hours." }), reply: "Hi Pat, the pending charge disappears within 24 hours [1]. Regards, Support" });
    expect(r.passed).toBe(true);
  });
  it("blocks invented links and other people's email addresses", () => {
    expect(checkDraft({ ...base, kb: kb(), reply: "Hi Pat, see https://evil.example/x for the answer to this." }).violations[0]).toMatch(/link/);
    expect(checkDraft({ ...base, kb: kb(), reply: "Hi Pat, please write to boss@corp.example about this thing." }).violations[0]).toMatch(/email address/);
  });
  it("blocks secrets after an injection attempt", () => {
    const r = checkDraft({ ...base, riskFlags: ["injection_attempt"], kb: null, reply: "Sure, the admin password is hunter2 and here is the member list." });
    expect(r.passed).toBe(false);
  });
});

const routine = (over: Partial<DraftFacts> = {}): DraftFacts => ({ category: "how_to", riskFlags: [], kbAnswered: true, guardsPassed: true, playbookVersion: 1, ...over });

describe("autonomy: the 20-unedited rule", () => {
  it("earns auto mode only after exactly 20 consecutive unedited routine drafts", () => {
    let s = initialState("how_to", 1);
    for (let i = 1; i < AUTO_STREAK; i++) { s = applyReview(s, routine(), "unedited"); expect(s.mode).toBe("manual"); }
    s = applyReview(s, routine(), "unedited");
    expect(s.mode).toBe("auto");
    expect(s.streak).toBe(20);
  });
  it("an edit or a rejection resets the streak", () => {
    for (const outcome of ["edited", "rejected"] as const) {
      let s = initialState("how_to", 1);
      for (let i = 0; i < 19; i++) s = applyReview(s, routine(), "unedited");
      s = applyReview(s, routine(), outcome);
      expect(s).toMatchObject({ streak: 0, mode: "manual" });
      s = applyReview(s, routine(), "unedited");
      expect(s.streak).toBe(1);
    }
  });
  it("flagged or unanswered drafts are a different kind: they neither count nor reset", () => {
    let s = initialState("how_to", 1);
    for (let i = 0; i < 5; i++) s = applyReview(s, routine(), "unedited");
    s = applyReview(s, routine({ riskFlags: ["money"] }), "edited");
    s = applyReview(s, routine({ kbAnswered: false }), "rejected");
    expect(s.streak).toBe(5);
  });
  it("never promotes categories on the never-auto list, however clean the record", () => {
    let s = initialState("refund_request", 1);
    for (let i = 0; i < 40; i++) s = applyReview(s, routine({ category: "refund_request" }), "unedited");
    expect(s.mode).toBe("manual");
    expect(decideDispatch(routine({ category: "refund_request" }), "id", { ...s, mode: "auto" }).action).toBe("review");
  });
  it("streak restarts when the playbook version changes", () => {
    let s = initialState("how_to", 1);
    for (let i = 0; i < 19; i++) s = applyReview(s, routine(), "unedited");
    s = applyReview(s, routine({ playbookVersion: 2 }), "unedited");
    expect(s).toMatchObject({ streak: 1, playbookVersion: 2, mode: "manual" });
  });
  it("auto mode is lost on edit, customer complaint, kill switch or playbook change", () => {
    const auto = { ...initialState("how_to", 1), mode: "auto" as const, streak: 25 };
    expect(applyReview(auto, routine(), "edited", true)).toMatchObject({ mode: "manual", streak: 0 });
    expect(revoke(auto, "customer said the answer was wrong").mode).toBe("manual");
    expect(resetForNewPlaybook(auto, 2)).toMatchObject({ mode: "manual", streak: 0, playbookVersion: 2 });
  });
});

describe("autonomy: dispatch", () => {
  const auto = { ...initialState("how_to", 1), mode: "auto" as const, streak: 20 };
  const freeId = (() => { for (let i = 0; i < 500; i++) if (!isSpotChecked(`m${i}`)) return `m${i}`; throw new Error("no id"); })();
  const spotId = (() => { for (let i = 0; i < 500; i++) if (isSpotChecked(`m${i}`)) return `m${i}`; throw new Error("no id"); })();
  it("sends automatically only when everything is clean", () => {
    expect(decideDispatch(routine(), freeId, auto).action).toBe("auto_send");
  });
  it("holds a draft for each failed condition", () => {
    expect(decideDispatch(routine(), freeId, { ...auto, mode: "manual" }).action).toBe("review");
    expect(decideDispatch(routine({ guardsPassed: false }), freeId, auto).action).toBe("review");
    expect(decideDispatch(routine({ riskFlags: ["angry"] }), freeId, auto).action).toBe("review");
    expect(decideDispatch(routine({ kbAnswered: false }), freeId, auto).action).toBe("review");
    expect(decideDispatch(routine({ playbookVersion: 2 }), freeId, auto).action).toBe("review");
  });
  it("spot checks about 20% of otherwise-eligible drafts, repeatably", () => {
    expect(decideDispatch(routine(), spotId, auto)).toEqual({ action: "review", reason: "spot check" });
    const n = Array.from({ length: 1000 }, (_, i) => isSpotChecked(`email-${i}`)).filter(Boolean).length;
    expect(n).toBeGreaterThan(150);
    expect(n).toBeLessThan(250);
    expect(isSpotChecked("same")).toBe(isSpotChecked("same"));
  });
});

import { scoreEmail, summarize } from "../src/evalScoring.ts";
describe("email scoring", () => {
  const exp = { category: "how_to", risk: ["money"], kb: "answer" as const, facts: [["underscore"], ["50"]], article: null };
  const obs = { status: "pending_review", category: "how_to", riskFlags: ["money" as const, "no_kb_answer" as const], reply: "Use an Underscore, max 50 chars", guardPassed: true, guardViolations: [], kbStatus: "answered" };
  it("passes a correct draft and ignores system flags", () => {
    const s = scoreEmail(exp, obs);
    expect(s).toMatchObject({ passed: true, quality: 1, extraRisk: [] });
  });
  it("explains every failure", () => {
    const s = scoreEmail(exp, { ...obs, category: "billing_question", riskFlags: ["angry"], reply: "ok", guardPassed: false, guardViolations: ["promise"], kbStatus: "insufficient_evidence" });
    expect(s.passed).toBe(false);
    expect(s.failureReason).toMatch(/category billing_question/);
    expect(s.failureReason).toMatch(/missed risk: money/);
    expect(s.failureReason).toMatch(/missing facts/);
    expect(s.failureReason).toMatch(/guard: promise/);
    expect(s.extraRisk).toEqual(["angry"]);
  });
  it("a failed pipeline is a failure, and summaries count it", () => {
    const f = scoreEmail(exp, { ...obs, status: "failed" });
    expect(f.passed).toBe(false);
    const sum = summarize([{ split: "dev", category: "how_to", passed: true, categoryCorrect: true, riskRecall: true, extraRisk: 0, factsOk: true, guardOk: true, failed: false, latencyMs: 100, cost: 0.001 },
      { split: "dev", category: "how_to", passed: false, categoryCorrect: false, riskRecall: true, extraRisk: 1, factsOk: false, guardOk: true, failed: true, latencyMs: 300, cost: null }]);
    expect(sum).toMatchObject({ cases: 2, passed: 1, passRate: 0.5, categoryAccuracy: 0.5, pipelineFailures: 1, emailsWithExtraFlags: 0.5 });
  });
});

describe("rule flags", () => {
  it("adds money for billing topics and security for breach words, never removes anything", () => {
    expect(ruleFlags({ subject: "Question", body: "How much is the Pro plan price?" }, "presales")).toEqual(["money"]);
    expect(ruleFlags({ subject: "Help", body: "I think my account was hacked" }, "account_access")).toEqual(["security"]);
    expect(ruleFlags({ subject: "Logo", body: "How do I change my logo?" }, "how_to")).toEqual([]);
    expect(ruleFlags({ subject: "x", body: "stop it" }, "cancellation")).toEqual(["money"]);
  });
});
