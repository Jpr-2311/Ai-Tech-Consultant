/**
 * The vocabulary of the inbox agent. Everything that crosses a boundary (LLM output,
 * Task 1 API response, saved rows) is validated with these schemas, so a bad
 * model reply becomes a clear error instead of a wrong action.
 */
import { z } from "zod";

/** What the customer wants. The auto-send rule counts drafts per category. */
export const CATEGORIES = [
  "how_to", // "how do I ...?" product usage
  "billing_question", // invoices, charges, plans
  "refund_request",
  "cancellation",
  "bug_report",
  "feature_request",
  "account_access", // login, password, locked out
  "presales", // prospect asking about capabilities/pricing
  "complaint", // unhappy customer, escalation
  "legal_security", // privacy, data deletion, vulnerability, legal threat
  "spam_other",
] as const;
export const CategorySchema = z.enum(CATEGORIES);
export type Category = z.infer<typeof CategorySchema>;

/** Reasons a human must look at this email, whatever the category. */
export const RISK_FLAGS = [
  "money", // refund, credit, charge dispute
  "legal", // lawyer, contract, GDPR, chargeback threat
  "angry", // hostile or very upset tone
  "security", // vulnerability, hacked account, leaked data
  "commitment", // customer asks for a promise: date, price, custom work
  "injection_attempt", // email tries to give instructions to the AI
  "no_kb_answer", // documentation does not cover it
  "kb_unavailable", // knowledge service was down
] as const;
export const RiskFlagSchema = z.enum(RISK_FLAGS);
export type RiskFlag = z.infer<typeof RiskFlagSchema>;

/** Categories that may never be auto-sent, however good the record. */
export const NEVER_AUTO_CATEGORIES: readonly Category[] = [
  "refund_request",
  "cancellation",
  "complaint",
  "legal_security",
  "billing_question",
  "bug_report",
  "spam_other", // never answer spam or injection attempts automatically
];

export const InboundEmailSchema = z.object({
  id: z.string().min(1),
  from: z.string().min(3),
  subject: z.string(),
  body: z.string().min(1).max(20_000),
  receivedAt: z.string().optional(),
});
export type InboundEmail = z.infer<typeof InboundEmailSchema>;

/** Step 1 output: what is this email? */
export const TriageSchema = z.object({
  category: CategorySchema,
  summary: z.string().min(3).max(300),
  /** A self-contained question for the knowledge base, or null when none applies (spam, thanks). */
  kbQuestion: z.string().min(3).max(1000).nullable(),
  riskFlags: z.array(RiskFlagSchema).default([]),
  urgency: z.enum(["low", "normal", "high"]).default("normal"),
});
export type Triage = z.infer<typeof TriageSchema>;

/** Step 2: what the Knowledge Brain (Task 1) said. Mirrors its /query response. */
export const KbSourceSchema = z.object({
  n: z.number().int(),
  title: z.string(),
  url: z.string(),
  section: z.string().default(""),
  relevance: z.number().optional(),
});
export const KbAnswerSchema = z.object({
  request_id: z.string(),
  status: z.enum(["answered", "insufficient_evidence", "error"]),
  answer: z.string(),
  sources: z.array(KbSourceSchema).default([]),
  uncertainty: z.string().nullable().optional(),
  needs_human: z.boolean(),
  reason: z.string().nullable().optional(),
  escalation_id: z.number().int().nullable().optional(),
  model: z.string().optional(),
  prompt_version: z.string().optional(),
  latency_ms: z.number().optional(),
});
export type KbAnswer = z.infer<typeof KbAnswerSchema>;

/** Step 3 output: the reply the model proposes. */
export const DraftOutputSchema = z.object({
  reply: z.string().min(1).max(5000),
  /** Source numbers [n] the reply relies on. */
  usedSources: z.array(z.number().int()).default([]),
  /** Anything the reviewer should double check. */
  reviewerNote: z.string().nullable().default(null),
});
export type DraftOutput = z.infer<typeof DraftOutputSchema>;

export type ReviewAction = "approve" | "edit" | "reject";
