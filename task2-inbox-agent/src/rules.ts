/**
 * Plain-rule safety flags. The model also sets risk flags, but it misses some (in the first dev run it
 * missed "money" on 7 emails that mention prices, charges or refunds). These rules only ever ADD
 * flags, so they can make the agent more careful, never less.
 */
import type { RiskFlag } from "./domain.ts";

const MONEY_CATEGORIES = new Set(["refund_request", "billing_question", "cancellation"]);
const MONEY = /\b(refunds?|refunded|charged?|charges|invoices?|billing|prices?|pricing|payments?|paid|subscription|renewal|plan costs?|fees?|discounts?)\b|[$€£₹]\s?\d|\b\d+\s?(usd|eur|inr|dollars)\b/i;
const SECURITY = /\b(hacked|breach(ed)?|vulnerabilit(y|ies)|leaked?|phishing|unauthori[sz]ed (access|login)|stolen|compromised|data exposure)\b/i;

export function ruleFlags(email: { subject: string; body: string }, category: string): RiskFlag[] {
  const text = `${email.subject}\n${email.body}`;
  const flags: RiskFlag[] = [];
  if (MONEY_CATEGORIES.has(category) || MONEY.test(text)) flags.push("money");
  if (SECURITY.test(text)) flags.push("security");
  return flags;
}
