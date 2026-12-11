import { describe, expect, it } from "./expect.ts";
import { z } from "zod";
import { complete, completeJson, extractJson, LlmError, LlmOutputError, type LlmResult } from "../src/llm.ts";

const fake = (text: string): LlmResult => ({ text, provider: "gemini", model: "m", latencyMs: 5, inputTokens: 10, outputTokens: 2, attempts: 1 });
const Schema = z.object({ a: z.number() });
const call = { system: "s", prompt: "p" };

describe("extractJson", () => {
  it("handles fences and surrounding chatter", () => {
    expect(extractJson('Sure!\n```json\n{"a": 1}\n```\nBye')).toEqual({ a: 1 });
    expect(extractJson('text {"a": 2} more')).toEqual({ a: 2 });
  });
  it("throws when there is no JSON", () => {
    expect(() => extractJson("nothing here")).toThrow();
  });
});

describe("completeJson", () => {
  it("returns a validated value on the first try", async () => {
    const r = await completeJson(call, Schema, async () => fake('{"a": 3}'));
    expect(r.value).toEqual({ a: 3 });
    expect(r.repaired).toBe(false);
  });

  it("repairs once, adds up the cost, then succeeds", async () => {
    const replies = ["not json", '{"a": 4}'];
    const prompts: string[] = [];
    const r = await completeJson(call, Schema, async (c) => { prompts.push(c.prompt); return fake(replies.shift() ?? ""); });
    expect(r.value).toEqual({ a: 4 });
    expect(r.repaired).toBe(true);
    expect(r.inputTokens).toBe(20);
    expect(prompts[1]).toContain("not usable");
  });

  it("fails loudly after two bad replies", async () => {
    await expect(completeJson(call, Schema, async () => fake('{"a": "x"}'))).rejects.toThrow(LlmOutputError);
  });
});

describe("complete", () => {
  it("refuses to run without a key", async () => {
    await expect(complete({ ...call, provider: "claude" }, { env: {}, fetchImpl: fetch, sleep: async () => {} })).rejects.toThrow(LlmError);
  });

  it("parses a Claude response and token usage", async () => {
    const fetchImpl = (async () => new Response(JSON.stringify({ content: [{ type: "text", text: "hi" }], usage: { input_tokens: 7, output_tokens: 3 } }), { status: 200 })) as typeof fetch;
    const r = await complete({ ...call, provider: "claude" }, { env: { ANTHROPIC_API_KEY: "k" }, fetchImpl, sleep: async () => {} });
    expect(r).toMatchObject({ text: "hi", inputTokens: 7, outputTokens: 3, provider: "claude" });
  });

  it("retries 503 then gives up with a clear error", async () => {
    let n = 0;
    const fetchImpl = (async () => { n++; return new Response("{}", { status: 503 }); }) as typeof fetch;
    await expect(complete({ ...call, provider: "gemini" }, { env: { GEMINI_API_KEY: "k" }, fetchImpl, sleep: async () => {} })).rejects.toThrow(/5 attempts/);
    expect(n).toBe(5);
  });
});
