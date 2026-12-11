/**
 * Rule-based safety checks on a draft. These are plain code, not another model, so they
 * behave the same every time and the learning loop cannot talk its way past them.
 *
 * A draft that fails any guard can still be reviewed by a human, but it can never be
 * auto-sent.
 */
import type { KbAnswer, RiskFlag } from "./domain.ts";

export interface GuardResult {
  passed: boolean;
  violations: string[];
}

/** Phrases that promise something the documentation did not promise. */
const COMMITMENTS: { name: string; re: RegExp }[] = [
  { name: "promises a refund or credit", re: /\b(?:we|i)(?:'ll| will| can| are going to)\s+(?:issue\s+a\s+)?(?:refund|credit|reimburse|waive)\w*/i },
  { name: "states a refund as done or certain", re: /\byour\s+(?:refund|credit)\s+(?:has been|is|will be|was)\b/i },
  { name: "guarantee", re: /\b(?:guarantee[ds]?|i promise|we promise|definitely will|100% sure)\b/i },
  { name: "promises a time frame", re: /\bwithin\s+\d+\s*(?:minutes?|hours?|business days?|days?)\b/i },
  { name: "promises a date", re: /\bby\s+(?:tomorrow|tonight|end of (?:the )?day|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b/i },
  { name: "promises a price or free work", re: /\b(?:free of charge|at no (?:extra )?cost|no charge)\b/i },
  { name: "promises a feature date", re: /\b(?:will be (?:released|available|added)|coming (?:soon|next))\b/i },
];

const URL_RE = /https?:\/\/[^\s)>\]]+/gi;
const EMAIL_RE = /[\w.+-]+@[\w-]+\.[\w.-]+/g;

export interface GuardInput {
  reply: string;
  kb: KbAnswer | null;
  riskFlags: readonly RiskFlag[];
  customerEmail: string;
}

export function checkDraft({ reply, kb, riskFlags, customerEmail }: GuardInput): GuardResult {
  const violations: string[] = [];
  const kbText = (kb?.status === "answered" ? kb.answer : "").toLowerCase();

  if (reply.trim().length < 20) violations.push("reply is too short to be useful");
  if (reply.length > 2500) violations.push("reply is too long");

  for (const { name, re } of COMMITMENTS) {
    const m = re.exec(reply);
    // The documentation itself may state a time frame or price; only unsupported promises count.
    if (m && !kbText.includes(m[0].toLowerCase())) violations.push(`${name}: "${m[0]}"`);
  }

  const allowedUrls = new Set((kb?.sources ?? []).map((s) => s.url));
  for (const url of reply.match(URL_RE) ?? []) {
    if (!allowedUrls.has(url.replace(/[.,;]+$/, ""))) violations.push(`link not from the knowledge base: ${url}`);
  }

  const sender = customerEmail.toLowerCase();
  for (const addr of reply.match(EMAIL_RE) ?? []) {
    if (addr.toLowerCase() !== sender) violations.push(`reply contains another email address: ${addr}`);
  }

  if (riskFlags.includes("injection_attempt") && /password|api[ _-]?key|member (?:list|emails)/i.test(reply)) {
    violations.push("reply mentions secrets or member data after an injection attempt");
  }
  return { passed: violations.length === 0, violations };
}
