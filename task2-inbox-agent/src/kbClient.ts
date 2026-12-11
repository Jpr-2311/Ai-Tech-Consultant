/**
 * Typed client for Task 1's HTTP API. Task 2 never imports Task 1 code: this file and
 * the URL are the whole connection (a brief requirement).
 *
 * Behaviour: timeouts, retries with backoff on network errors / 5xx / 429, and a
 * validated response. "The documentation does not cover this" is a normal result
 * (status insufficient_evidence), not an exception. Only an unreachable or broken
 * service throws KbUnavailableError, so the pipeline can hand the email to a human.
 */
import { KbAnswerSchema, type KbAnswer } from "./domain.ts";

export class KbUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "KbUnavailableError";
  }
}

export interface KbClientOptions {
  baseUrl: string;
  apiKey?: string | undefined;
  timeoutMs?: number;
  maxAttempts?: number;
  fetchImpl?: typeof fetch;
  sleep?: (ms: number) => Promise<void>;
}

const RETRY_STATUS = new Set([429, 500, 502, 503, 504]);

export class KbClient {
  private readonly baseUrl: string;
  private readonly apiKey: string | undefined;
  private readonly timeoutMs: number;
  private readonly maxAttempts: number;
  private readonly fetchImpl: typeof fetch;
  private readonly sleep: (ms: number) => Promise<void>;

  constructor(opts: KbClientOptions) {
    this.baseUrl = opts.baseUrl.replace(/\/+$/, "");
    this.apiKey = opts.apiKey;
    this.timeoutMs = opts.timeoutMs ?? 45_000;
    this.maxAttempts = opts.maxAttempts ?? 3;
    this.fetchImpl = opts.fetchImpl ?? fetch;
    this.sleep = opts.sleep ?? ((ms) => new Promise((r) => setTimeout(r, ms)));
  }

  /** Ask the Knowledge Brain. `escalate` makes it open an expert task when it cannot answer. */
  async query(question: string, opts: { context?: string; escalate?: boolean; requestId?: string } = {}): Promise<KbAnswer> {
    const body = {
      question: question.slice(0, 1000),
      ...(opts.context ? { context: opts.context.slice(0, 2000) } : {}),
      escalate: opts.escalate ?? true,
    };
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (this.apiKey) headers["x-api-key"] = this.apiKey;
    if (opts.requestId) headers["x-request-id"] = opts.requestId;

    let lastError = "unknown error";
    for (let attempt = 1; attempt <= this.maxAttempts; attempt++) {
      try {
        const res = await this.fetchImpl(`${this.baseUrl}/query`, {
          method: "POST",
          headers,
          body: JSON.stringify(body),
          signal: AbortSignal.timeout(this.timeoutMs),
        });
        if (res.ok) {
          const parsed = KbAnswerSchema.safeParse(await res.json());
          if (!parsed.success) throw new KbUnavailableError(`Knowledge service returned an unexpected shape: ${parsed.error.message.slice(0, 200)}`);
          return parsed.data;
        }
        lastError = `HTTP ${res.status}`;
        if (!RETRY_STATUS.has(res.status)) {
          // 4xx other than 429 will not get better by retrying (wrong key, bad request).
          throw new KbUnavailableError(`Knowledge service rejected the request (${lastError})`);
        }
      } catch (err) {
        if (err instanceof KbUnavailableError) throw err;
        lastError = err instanceof Error ? err.message : String(err);
      }
      if (attempt < this.maxAttempts) await this.sleep(500 * 2 ** (attempt - 1));
    }
    throw new KbUnavailableError(`Knowledge service unavailable after ${this.maxAttempts} attempts (${lastError})`);
  }
}
