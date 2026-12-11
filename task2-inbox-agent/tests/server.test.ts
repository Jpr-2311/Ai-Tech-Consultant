import { afterEach, describe, expect, it } from "./expect.ts";
import type { AddressInfo } from "node:net";
import type { Server } from "node:http";
import { createApp } from "../src/server.ts";
import { Store } from "../src/store.ts";
import { metricsByPlaybook } from "../src/metrics.ts";
import type { LlmCall, LlmResult } from "../src/llm.ts";

const res = (o: unknown): LlmResult => ({ text: JSON.stringify(o), provider: "gemini", model: "fake", latencyMs: 5, inputTokens: 5, outputTokens: 5, attempts: 1 });
const llm = async (c: LlmCall) => c.system.includes("sort incoming")
  ? res({ category: "how_to", summary: "wants help", kbQuestion: "How to?", riskFlags: [], urgency: "normal" })
  : res({ reply: "Hi there, here is how to do it. Best regards, Support Team", usedSources: [1], reviewerNote: null });
const kb = { query: async () => ({ request_id: "r", status: "answered" as const, answer: "Do it [1].", needs_human: false, sources: [{ n: 1, title: "T", url: "https://h/t", section: "" }] }) };

let server: Server | undefined;
afterEach(() => { server?.close(); });
async function start() {
  const store = new Store();
  server = createApp(store, { kb, llm }).listen(0, "127.0.0.1");
  await new Promise((r) => server?.once("listening", r));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const call = async (method: string, url: string, body?: unknown) => {
    const r = await fetch(base + url, { method, headers: { "content-type": "application/json" }, body: body === undefined ? null : JSON.stringify(body) });
    return { status: r.status, json: (await r.json().catch(() => null)) as any };
  };
  return { store, call, base };
}
const waitFor = async (fn: () => boolean) => { for (let i = 0; i < 100 && !fn(); i++) await new Promise((r) => setTimeout(r, 20)); };

describe("server", () => {
  it("queues an email, shows the draft, and records the review", async () => {
    const { store, call } = await start();
    expect((await call("POST", "/api/emails", { from: "pat@x.example", subject: "Hi", body: "How do I do it?" })).status).toBe(202);
    await waitFor(() => store.listDrafts().length === 1);
    const drafts = (await call("GET", "/api/drafts?status=pending_review")).json;
    expect(drafts).toHaveLength(1);
    expect(drafts[0].email.subject).toBe("Hi");
    const r = await call("POST", `/api/drafts/${drafts[0].id}/review`, { action: "approve", reviewer: "ana" });
    expect(r.status).toBe(200);
    expect(r.json.review.outcome).toBe("unedited");
    expect((await call("POST", `/api/drafts/${drafts[0].id}/review`, { action: "approve", reviewer: "ana" })).status).toBe(409);
    const state = (await call("GET", "/api/state")).json;
    expect(state.counts.approved).toBe(1);
    expect(state.autonomy.find((a: any) => a.category === "how_to").streak).toBe(1);
    expect(metricsByPlaybook(store)).toEqual([{ playbookVersion: 1, reviewed: 1, uneditedRate: 1, editedRate: 0, rejectedRate: 0, meanEditRatio: 0 }]);
  });

  it("rejects malformed input with a clear message and keeps the page free of script injection", async () => {
    const { call, base } = await start();
    const bad = await call("POST", "/api/emails", { from: "x", subject: "s" });
    expect(bad.status).toBe(400);
    expect(bad.json.details.join(" ")).toMatch(/body/);
    const page = await (await fetch(base + "/")).text();
    expect(page).toContain("textContent"); // untrusted email text is never inserted as HTML
    expect(page).not.toMatch(/innerHTML\s*=\s*[^'"`\s]*email/i);
  });

  it("loads sample emails in the background", async () => {
    const { store, call } = await start();
    await call("POST", "/api/emails/sample", { split: "holdout", limit: 3 });
    await waitFor(() => store.listDrafts().length === 3);
    expect(store.listDrafts()).toHaveLength(3);
  });
});
