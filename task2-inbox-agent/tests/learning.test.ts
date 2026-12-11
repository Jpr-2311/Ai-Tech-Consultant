import { describe, expect, it } from "./expect.ts";
import { Store } from "../src/store.ts";
import { processEmail } from "../src/pipeline.ts";
import { reviewDraft, reportBadAutoSend, revokeAll, ReviewError } from "../src/review.ts";
import { activatePlaybook, evaluatePlaybook, extractLessons, proposePlaybook, rollbackPlaybook, PlaybookError } from "../src/learning.ts";
import { AUTO_STREAK } from "../src/autonomy.ts";
import type { LlmCall, LlmResult } from "../src/llm.ts";
import type { KbAnswer } from "../src/domain.ts";

const res = (o: unknown): LlmResult => ({ text: JSON.stringify(o), provider: "gemini", model: "fake", latencyMs: 5, inputTokens: 50, outputTokens: 10, attempts: 1 });
const kb: KbAnswer = { request_id: "r", status: "answered", answer: "Click New Folder [1].", needs_human: false, sources: [{ n: 1, title: "Folders", url: "https://help/f", section: "" }] };
const HUMAN_STYLE = "Hi there, thanks for reaching out! Click New Folder. Cheers, Sam";
const DEFAULT = "Hello. Click New Folder. Best regards, Support Team";

/** A fake model whose drafts get closer to the human's wording once the playbook mentions 'friendly'. */
function world(opts: { lessonRule?: string; playbookText?: string } = {}) {
  const llm = async (c: LlmCall): Promise<LlmResult> => {
    if (c.system.includes("sort incoming")) return res({ category: "how_to", summary: "folder", kbQuestion: "How to create a folder?", riskFlags: [], urgency: "normal" });
    if (c.system.includes("study how a human editor")) return res({ rules: [{ rule: opts.lessonRule ?? "Open with a friendly thanks and sign as Sam", appliesTo: "all" }] });
    if (c.system.includes("maintain a short team playbook")) return res({ playbook: opts.playbookText ?? "- Be friendly: open with thanks and sign as Sam.", changeSummary: "friendlier" });
    const friendly = c.system.includes("friendly");
    return res({ reply: friendly ? HUMAN_STYLE : DEFAULT, usedSources: [], reviewerNote: null });
  };
  const store = new Store();
  return { store, llm, deps: { store, llm, kb: { query: async () => kb } } };
}
const mail = (i: number) => ({ id: `m${i}`, from: "pat@x.example", subject: "Folder", body: "How do I make a folder?" });

describe("review", () => {
  it("records approve / edit / reject, sends approved text, and validates input", async () => {
    const { store, deps } = world();
    const d1 = await processEmail(mail(1), deps);
    const a = reviewDraft(store, d1.id, { action: "approve", reviewer: "ana" });
    expect(a.review.outcome).toBe("unedited");
    expect(store.outbox()).toHaveLength(1);
    expect(() => reviewDraft(store, d1.id, { action: "approve", reviewer: "ana" })).toThrow(ReviewError); // already reviewed

    const d2 = await processEmail(mail(2), deps);
    const e = reviewDraft(store, d2.id, { action: "edit", finalText: HUMAN_STYLE, reviewer: "ana" });
    expect(e.review.outcome).toBe("edited");
    expect(e.review.editRatio).toBeGreaterThan(0);
    expect(store.getDraft(d2.id)?.status).toBe("edited_approved");

    const d3 = await processEmail(mail(3), deps);
    expect(() => reviewDraft(store, d3.id, { action: "reject", reviewer: "ana" })).toThrow(/reason/);
    reviewDraft(store, d3.id, { action: "reject", reviewer: "ana", reason: "wrong tone" });
    expect(store.outbox()).toHaveLength(2); // rejected text is never sent

    const d4 = await processEmail(mail(4), deps);
    const same = reviewDraft(store, d4.id, { action: "edit", finalText: `  ${d4.reply}\n`, reviewer: "ana" });
    expect(same.review.outcome).toBe("unedited"); // whitespace-only change is not an edit
  });

  it("promotes to auto mode after 20 unedited reviews, and an edit takes it away again", async () => {
    const { store, deps } = world();
    for (let i = 0; i < AUTO_STREAK; i++) {
      const d = await processEmail(mail(i), deps);
      reviewDraft(store, d.id, { action: "approve", reviewer: "ana" });
    }
    expect(store.getAutonomy("how_to")).toMatchObject({ mode: "auto", streak: AUTO_STREAK });
    expect(store.auditLog().some((a) => a.event === "autonomy_auto")).toBe(true);

    // next drafts are sent by the agent (except spot checks, which wait for review)
    let spot: number | null = null;
    for (let i = 100; i < 160 && spot === null; i++) {
      const d = await processEmail(mail(i), deps);
      if (d.status === "pending_review") spot = d.id;
    }
    expect(spot).not.toBeNull();
    expect(store.outbox().some((o) => o["mode"] === "auto")).toBe(true);
    reviewDraft(store, spot!, { action: "edit", finalText: "something quite different here", reviewer: "ana" });
    expect(store.getAutonomy("how_to")).toMatchObject({ mode: "manual", streak: 0 });
  });

  it("customer complaint and kill switch withdraw trust", async () => {
    const { store, deps } = world();
    store.saveAutonomy({ category: "how_to", mode: "auto", streak: 25, playbookVersion: store.activePlaybook().id, note: null });
    let sent: number | null = null;
    for (let i = 0; i < 60 && sent === null; i++) { const d = await processEmail(mail(i), deps); if (d.status === "auto_sent") sent = d.id; }
    expect(sent).not.toBeNull();
    reportBadAutoSend(store, sent!, "ana", "customer said the answer was wrong");
    expect(store.getAutonomy("how_to").mode).toBe("manual");
    store.saveAutonomy({ category: "presales", mode: "auto", streak: 30, playbookVersion: 1, note: null });
    revokeAll(store, "ana", "pausing everything");
    expect(store.getAutonomy("presales").mode).toBe("manual");
  });
});

describe("learning loop", () => {
  async function editedWorld() {
    const w = world();
    for (let i = 0; i < 4; i++) {
      const d = await processEmail(mail(i), w.deps);
      reviewDraft(w.store, d.id, { action: "edit", finalText: HUMAN_STYLE, reviewer: "ana" });
    }
    for (let i = 10; i < 13; i++) { // reviewed approvals the candidate has not learned from
      const d = await processEmail(mail(i), w.deps);
      reviewDraft(w.store, d.id, { action: "edit", finalText: DEFAULT, reviewer: "ana" });
    }
    return w;
  }

  it("extract -> propose -> evaluate -> activate -> rollback", async () => {
    const { store, llm } = await editedWorld();
    const base = store.activePlaybook();
    const ex = await extractLessons(store, llm);
    expect(ex.lessonsAdded).toBeGreaterThanOrEqual(2);

    const cand = await proposePlaybook(store, llm);
    expect(cand?.status).toBe("candidate");
    expect(cand?.parentId).toBe(base.id);
    expect(store.activePlaybook().id).toBe(base.id); // live prompt untouched
    expect(() => activatePlaybook(store, cand!.id, "ana")).toThrow(PlaybookError); // not evaluated yet

    const ev = await evaluatePlaybook(store, llm, cand!.id);
    expect(ev.casesSeen).toBeGreaterThan(0);
    expect(ev.candidate.seenCloseness!).toBeGreaterThan(ev.active.seenCloseness!);
    // the candidate makes the 3 'unseen' reviewed drafts (where the human kept the default wording) worse -> blocked
    expect(ev.decision).toBe("fail");
    expect(ev.reasons.join(" ")).toMatch(/unseen/);
    expect(store.getPlaybook(cand!.id)?.status).toBe("rejected");
    expect(store.unconsumedLessons().length).toBeGreaterThan(0); // lessons released for another try
  });

  it("a candidate that helps and does not hurt can be activated; activation resets trust; rollback restores", async () => {
    const w = world();
    for (let i = 0; i < 4; i++) {
      const d = await processEmail(mail(i), w.deps);
      reviewDraft(w.store, d.id, { action: "edit", finalText: HUMAN_STYLE, reviewer: "ana" });
    }
    await extractLessons(w.store, w.llm);
    const cand = (await proposePlaybook(w.store, w.llm))!;
    const ev = await evaluatePlaybook(w.store, w.llm, cand.id);
    expect(ev).toMatchObject({ decision: "pass", casesUnseen: 0 });
    expect(ev.candidate.guardPassRate).toBe(1);

    w.store.saveAutonomy({ category: "how_to", mode: "auto", streak: 30, playbookVersion: w.store.activePlaybook().id, note: null });
    const base = w.store.activePlaybook();
    activatePlaybook(w.store, cand.id, "ana");
    expect(w.store.activePlaybook().id).toBe(cand.id);
    expect(w.store.getPlaybook(base.id)?.status).toBe("retired");
    expect(w.store.getAutonomy("how_to")).toMatchObject({ mode: "manual", streak: 0, playbookVersion: cand.id });

    rollbackPlaybook(w.store, "ana", "tone too casual");
    expect(w.store.activePlaybook().id).toBe(base.id);
    expect(w.store.getPlaybook(cand.id)?.status).toBe("rejected");
    expect(() => rollbackPlaybook(w.store, "ana", "again")).toThrow(/first playbook/);
    expect(w.store.auditLog().map((a) => a.event)).toEqual(expect.arrayContaining(["playbook_proposed", "playbook_evaluated", "playbook_activated", "playbook_rolled_back"]));
  });

  it("refuses lessons and playbooks that teach the agent to promise things", async () => {
    const w = world({ lessonRule: "Always promise a refund within 24 hours" });
    const d = await processEmail(mail(1), w.deps);
    reviewDraft(w.store, d.id, { action: "edit", finalText: HUMAN_STYLE, reviewer: "ana" });
    const ex = await extractLessons(w.store, w.llm);
    expect(ex).toMatchObject({ lessonsAdded: 0, rejectedUnsafe: 1 });

    const w2 = world({ playbookText: "- Be friendly.\n- Guarantee a reply within 2 days." });
    for (let i = 0; i < 3; i++) { const x = await processEmail(mail(i), w2.deps); reviewDraft(w2.store, x.id, { action: "edit", finalText: HUMAN_STYLE, reviewer: "ana" }); }
    await extractLessons(w2.store, w2.llm);
    await expect(proposePlaybook(w2.store, w2.llm)).rejects.toThrow(/promises or weakens safety/);
  });
});
