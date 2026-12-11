import { describe, expect, it } from "./expect.ts";
import { KbClient, KbUnavailableError } from "../src/kbClient.ts";

const OK = {
  request_id: "r1", status: "answered", answer: "Do X [1].",
  sources: [{ n: 1, title: "T", url: "https://h/a", section: "S", relevance: 0.9 }],
  uncertainty: null, needs_human: false, reason: null, escalation_id: null,
  model: "m", prompt_version: "answer_v2", latency_ms: 10,
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const noSleep = async () => {};

function client(responses: (Response | Error)[], extra: Partial<ConstructorParameters<typeof KbClient>[0]> = {}) {
  const calls: { url: string; init: RequestInit }[] = [];
  const fetchImpl = (async (url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init: init ?? {} });
    const next = responses.shift() ?? new Error("no more responses");
    if (next instanceof Error) throw next;
    return next;
  }) as typeof fetch;
  return { kb: new KbClient({ baseUrl: "http://kb/", fetchImpl, sleep: noSleep, ...extra }), calls };
}

describe("KbClient", () => {
  it("sends the question and returns a validated answer", async () => {
    const { kb, calls } = client([json(OK)], { apiKey: "secret" });
    const a = await kb.query("How do I refund?", { context: "plan: gold", requestId: "abc" });
    expect(a.status).toBe("answered");
    expect(a.sources[0]?.url).toBe("https://h/a");
    expect(calls[0]?.url).toBe("http://kb/query");
    const headers = calls[0]?.init.headers as Record<string, string>;
    expect(headers["x-api-key"]).toBe("secret");
    expect(headers["x-request-id"]).toBe("abc");
    expect(JSON.parse(String(calls[0]?.init.body))).toMatchObject({ question: "How do I refund?", context: "plan: gold", escalate: true });
  });

  it("treats 'documentation does not cover it' as a normal result", async () => {
    const { kb } = client([json({ ...OK, status: "insufficient_evidence", answer: "", sources: [], needs_human: true, escalation_id: 7 })]);
    const a = await kb.query("quantum widgets?");
    expect(a.status).toBe("insufficient_evidence");
    expect(a.escalation_id).toBe(7);
  });

  it("retries temporary failures then succeeds", async () => {
    const { kb, calls } = client([new Error("ECONNRESET"), json({}, 503), json(OK)]);
    expect((await kb.query("q q q")).status).toBe("answered");
    expect(calls).toHaveLength(3);
  });

  it("gives up after max attempts with a clear error", async () => {
    const { kb, calls } = client([json({}, 503), json({}, 503), json({}, 503)]);
    await expect(kb.query("q q q")).rejects.toThrow(KbUnavailableError);
    expect(calls).toHaveLength(3);
  });

  it("does not retry a wrong API key", async () => {
    const { kb, calls } = client([json({ detail: "no" }, 401), json(OK)]);
    await expect(kb.query("q q q")).rejects.toThrow(/rejected/);
    expect(calls).toHaveLength(1);
  });

  it("rejects a response that does not match the contract", async () => {
    const { kb } = client([json({ hello: "world" })]);
    await expect(kb.query("q q q")).rejects.toThrow(/unexpected shape/);
  });
});
