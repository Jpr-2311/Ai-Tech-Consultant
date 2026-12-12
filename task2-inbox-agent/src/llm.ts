/**
 * Model router for Task 2: the only file that talks to an LLM provider.
 * Same idea as Task 1: switch provider/model by setting, record latency and
 * tokens on every call (the evals need cost and speed), retry temporary errors,
 * and validate JSON replies with a schema.
 */
import type { ZodType } from "zod";

export type Provider = "gemini" | "claude" | "nvidia";

export interface LlmCall {
  system: string;
  prompt: string;
  provider?: Provider;
  model?: string;
  maxOutputTokens?: number;
}
export interface LlmResult {
  text: string;
  provider: Provider;
  model: string;
  latencyMs: number;
  inputTokens: number | null;
  outputTokens: number | null;
  attempts: number;
}

export class LlmError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "LlmError";
  }
}

export interface LlmDeps {
  env: NodeJS.ProcessEnv;
  fetchImpl: typeof fetch;
  sleep: (ms: number) => Promise<void>;
}

const RETRY_STATUS = new Set([429, 500, 502, 503, 529]);
const MAX_ATTEMPTS = 5;
const defaultDeps = (): LlmDeps => ({
  env: process.env,
  fetchImpl: fetch,
  sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
});

async function postWithRetry(deps: LlmDeps, url: string, init: RequestInit, timeoutMs = 60_000): Promise<{ res: Response; attempts: number }> {
  let last = "unknown";
  let wait = 0;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
    try {
      const res = await deps.fetchImpl(url, { ...init, signal: AbortSignal.timeout(timeoutMs) });
      if (!RETRY_STATUS.has(res.status)) return { res, attempts: attempt };
      last = `HTTP ${res.status}`;
      // Rate limits (429) need a long pause: the free tier counts calls per minute.
      const retryAfter = Number(res.headers.get("retry-after")) * 1000 || 0;
      wait = res.status === 429 ? Math.max(retryAfter, 10_000 * attempt) : 1000 * 2 ** (attempt - 1);
    } catch (err) {
      last = err instanceof Error ? err.message : String(err);
      wait = 1000 * 2 ** (attempt - 1);
    }
    if (attempt < MAX_ATTEMPTS) await deps.sleep(Math.min(wait, 60_000));
  }
  throw new LlmError(`LLM call failed after ${MAX_ATTEMPTS} attempts: ${last}`);
}

export function defaultModel(provider: Provider, env: NodeJS.ProcessEnv): string {
  if (provider === "nvidia") return env["NVIDIA_MODEL"] ?? "nvidia/nemotron-3.5-lightning-30b-a3b";
  return provider === "gemini" ? (env["GEMINI_MODEL"] ?? "gemini-3.5-flash-lite") : (env["CLAUDE_MODEL"] ?? "claude-haiku-5-5");
}

export async function complete(call: LlmCall, deps: LlmDeps = defaultDeps()): Promise<LlmResult> {
  const provider = call.provider ?? ((deps.env["INBOX_LLM_PROVIDER"] ?? deps.env["LLM_PROVIDER"] ?? "gemini") as Provider);
  const model = call.model ?? defaultModel(provider, deps.env);
  const started = performance.now();

  if (provider === "gemini") {
    const key = deps.env["GEMINI_API_KEY"];
    if (!key) throw new LlmError("GEMINI_API_KEY is not set (see .env.example)");
    const { res, attempts } = await postWithRetry(deps, `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-goog-api-key": key },
      body: JSON.stringify({
        contents: [{ role: "user", parts: [{ text: call.prompt }] }],
        systemInstruction: { parts: [{ text: call.system }] },
        ...(call.maxOutputTokens ? { generationConfig: { maxOutputTokens: call.maxOutputTokens } } : {}),
      }),
    });
    if (!res.ok) throw new LlmError(`Gemini error ${res.status}: ${(await res.text()).slice(0, 300)}`);
    const data = (await res.json()) as {
      candidates?: { content?: { parts?: { text?: string }[] } }[];
      usageMetadata?: { promptTokenCount?: number; candidatesTokenCount?: number };
    };
    const parts = data.candidates?.[0]?.content?.parts;
    if (!parts) throw new LlmError(`Unexpected Gemini response: ${JSON.stringify(data).slice(0, 300)}`);
    return {
      text: parts.map((p) => p.text ?? "").join(""),
      provider, model,
      latencyMs: Math.round(performance.now() - started),
      inputTokens: data.usageMetadata?.promptTokenCount ?? null,
      outputTokens: data.usageMetadata?.candidatesTokenCount ?? null,
      attempts,
    };
  }

  if (provider === "claude") {
    const key = deps.env["ANTHROPIC_API_KEY"];
    if (!key) throw new LlmError("ANTHROPIC_API_KEY is not set (see .env.example)");
    const { res, attempts } = await postWithRetry(deps, "https://api.anthropic.com/v1/messages", {
      method: "POST",
      headers: { "content-type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01" },
      body: JSON.stringify({
        model,
        max_tokens: call.maxOutputTokens ?? 1500,
        system: call.system,
        messages: [{ role: "user", content: call.prompt }],
      }),
    });
    if (!res.ok) throw new LlmError(`Claude error ${res.status}: ${(await res.text()).slice(0, 300)}`);
    const data = (await res.json()) as {
      content?: { type: string; text?: string }[];
      usage?: { input_tokens?: number; output_tokens?: number };
    };
    return {
      text: (data.content ?? []).filter((b) => b.type === "text").map((b) => b.text ?? "").join(""),
      provider, model,
      latencyMs: Math.round(performance.now() - started),
      inputTokens: data.usage?.input_tokens ?? null,
      outputTokens: data.usage?.output_tokens ?? null,
      attempts,
    };
  }
  if (provider === "nvidia") {
    const key = deps.env["NVIDIA_API_KEY"];
    if (!key) throw new LlmError("NVIDIA_API_KEY is not set (put it in .env)");
    const { res, attempts } = await postWithRetry(deps, "https://integrate.api.nvidia.com/v1/chat/completions", {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${key}` },
      body: JSON.stringify({
        model,
        max_tokens: call.maxOutputTokens ?? 1500,
        temperature: 0.2,
        messages: [{ role: "system", content: call.system }, { role: "user", content: call.prompt }],
      }),
 }, 240_000);
    if (!res.ok) throw new LlmError(`NVIDIA error ${res.status}: ${(await res.text()).slice(0, 300)}`);
    const data = (await res.json()) as {
      choices?: { message?: { content?: string | null } }[];
      usage?: { prompt_tokens?: number; completion_tokens?: number };
    };
    const msg = data.choices?.[0]?.message;
    if (!msg) throw new LlmError(`Unexpected NVIDIA response: ${JSON.stringify(data).slice(0, 300)}`);
    return {
      text: msg.content ?? "",
      provider, model,
      latencyMs: Math.round(performance.now() - started),
      inputTokens: data.usage?.prompt_tokens ?? null,
      outputTokens: data.usage?.completion_tokens ?? null,
      attempts,
    };
  }
  throw new LlmError(`Unknown provider '${String(provider)}' (use gemini, claude or nvidia)`);
}

/** Pull the first JSON object out of a reply, tolerating ```json fences and chatter around it. */
export function extractJson(text: string): unknown {
  const fenced = /```(?:json)?\s*([\s\S]*?)```/i.exec(text);
  const candidate = (fenced?.[1] ?? text).trim();
  const start = candidate.indexOf("{");
  const end = candidate.lastIndexOf("}");
  if (start === -1 || end <= start) throw new Error("no JSON object found in the reply");
  return JSON.parse(candidate.slice(start, end + 1));
}

export class LlmOutputError extends Error {
  readonly raw: string;
  constructor(message: string, raw: string) {
    super(message);
    this.name = "LlmOutputError";
    this.raw = raw;
  }
}

export interface JsonResult<T> extends LlmResult {
  value: T;
  /** Total input/output tokens over both tries when a repair was needed. */
  repaired: boolean;
}

/**
 * Ask for JSON and validate it. One repair attempt: if the reply is unusable we show the
 * model what was wrong. Still bad -> LlmOutputError, never a guessed value.
 */
export async function completeJson<T>(
  call: LlmCall,
  schema: ZodType<T>,
  llm: (c: LlmCall) => Promise<LlmResult> = (c) => complete(c),
): Promise<JsonResult<T>> {
  const first = await llm(call);
  const check = (text: string): { ok: true; value: T } | { ok: false; why: string } => {
    try {
      const parsed = schema.safeParse(extractJson(text));
      return parsed.success ? { ok: true, value: parsed.data } : { ok: false, why: parsed.error.message.slice(0, 400) };
    } catch (err) {
      return { ok: false, why: err instanceof Error ? err.message : String(err) };
    }
  };
  const a = check(first.text);
  if (a.ok) return { ...first, value: a.value, repaired: false };

  const second = await llm({
    ...call,
    prompt: `${call.prompt}\n\nYour previous reply was not usable (${a.why}). Reply again with ONE valid JSON object only.`,
  });
  const b = check(second.text);
  if (b.ok) {
    return {
      ...second,
      value: b.value,
      repaired: true,
      latencyMs: first.latencyMs + second.latencyMs,
      inputTokens: sum(first.inputTokens, second.inputTokens),
      outputTokens: sum(first.outputTokens, second.outputTokens),
      attempts: first.attempts + second.attempts,
    };
  }
  throw new LlmOutputError(`Model reply failed validation twice: ${b.why}`, second.text);
}

const sum = (a: number | null, b: number | null) => (a === null || b === null ? null : a + b);
