"""Proposal & Review Agent. The model writes only the plain-English wording; every number, list and table is
produced by code from the approved facts, and a reviewer (code + model) checks the result before a human sees it."""
from __future__ import annotations

import json
import re

from pydantic import BaseModel, Field

from ..llm import LLM, Usage, call_json
from ..models import Analysis, Constraints, Diff, Estimate, Feasibility, Review, ReviewIssue, Scope, Totals
from ..prompts import PROPOSAL, REVIEWER


class ProposalText(BaseModel):
    summary: str = ""
    blurbs: dict[str, str] = Field(default_factory=dict)
    changes: str = ""


class ReviewOut(BaseModel):
    issues: list[ReviewIssue] = Field(default_factory=list)


def write_text(scope: Scope, diff: Diff | None, llm: LLM, usage: Usage) -> ProposalText:
    payload = {"items": [{"id": i.id, "title": i.title, "description": i.description} for i in scope.items],
               "change_summary": None if diff is None or diff.baseline_version is None else
               {"added": [c.title for c in diff.added], "modified": [c.title for c in diff.modified],
                "removed": [c.title for c in diff.removed], "newly_out_of_scope": diff.out_of_scope_added}}
    return call_json(llm, usage, "proposal", PROPOSAL, "<facts>\n" + json.dumps(payload, indent=1) + "\n</facts>", ProposalText, 2500)


def _money(n: int) -> str:
    return f"${n:,}"


def render(client: str, scope: Scope, ests: list[Estimate], totals: Totals, constraints: Constraints, diff: Diff | None,
           feas: list[Feasibility], text: ProposalText, version: int) -> str:
    est = {e.item_id: e for e in ests}
    risk = {f.requirement_id: f for f in feas if f.verdict in ("partial", "custom_needed", "unknown")}
    L = [f"# Proposal for {client} (version {version})", "", "## Summary", "", text.summary.strip() or "(summary missing)", ""]
    if diff is not None and diff.baseline_version is not None:
        L += [f"## What changed since version {diff.baseline_version}", ""]
        if text.changes.strip():
            L += [text.changes.strip(), ""]
        for label, rows in (("Added", diff.added), ("Changed", diff.modified), ("Removed", diff.removed)):
            for c in rows:
                L.append(f"- **{label}:** {c.title}")
        for t in diff.out_of_scope_added:
            L.append(f"- **Now not included:** {t}")
        if diff.price_before is not None and diff.price_after is not None:
            L.append(f"- **Price (likely) moves from {_money(diff.price_before)} to {_money(diff.price_after)}.**")
        L.append("")
    L += ["## What is included", "", "| # | Deliverable | What you get | Effort (hours, likely) |", "|---|---|---|---|"]
    for i in scope.items:
        e = est.get(i.id)
        L.append(f"| {i.id} | {i.title} | {text.blurbs.get(i.id, i.description).strip()} | {f'{e.expected:.1f}' if e else 'not estimated'} |")
    L.append("")
    flagged = [(i, [risk[r] for r in i.requirement_ids if r in risk]) for i in scope.items]
    flagged = [(i, f) for i, f in flagged if f]
    if flagged:
        L += ["## Things to know", ""]
        for i, fs in flagged:
            L.append(f"- **{i.title}:** " + " ".join(("We are still confirming that the platform supports this. " if f.verdict == "unknown" else "") + f.explanation for f in fs))
        L.append("")
    L += ["## Not included", ""]
    L += [f"- **{o.title}:** {o.reason}" for o in scope.out_of_scope] or ["- Nothing was ruled out."]
    L.append("")
    if scope.open_questions:
        L += ["## Still to be decided", ""] + [f"- {q.question}" for q in scope.open_questions] + [""]
    if scope.assumptions:
        L += ["## Assumptions", ""] + [f"- {a}" for a in scope.assumptions] + [""]
    L += ["## Price and timeline", "",
          f"- Estimated effort: {totals.likely_hours:.0f} hours likely (range {totals.low_hours:.0f} to {totals.high_hours:.0f}), "
          f"including {totals.pm_pct}% project management and {totals.contingency_pct}% contingency.",
          f"- Rate: {_money(totals.rate_usd)} per hour.",
          f"- **Price: about {_money(totals.price_likely)}** (range {_money(totals.price_low)} to {_money(totals.price_high)})."]
    if constraints.budget_usd:
        L.append(f"- Your stated budget ceiling: {_money(constraints.budget_usd)}." + ("" if totals.within_budget else f" This estimate is {_money(totals.over_by_usd)} above it, so we would agree together what to adjust."))
    if constraints.weeks:
        L.append(f"- Target timeline: {constraints.weeks} weeks" + (f" ({constraints.deadline})" if constraints.deadline else "") + ".")
    L += ["", "## Next steps", "", "1. You review this proposal and tell us what to change.", "2. We confirm the open questions above.", "3. We agree the final scope in writing before work starts.", ""]
    return "\n".join(L)


def _numbers(s: str) -> set[str]:
    return {x.replace(",", "").rstrip(".") for x in re.findall(r"\d[\d,]*(?:\.\d+)?", s)}


def allowed_numbers(analyses: list[Analysis], scope: Scope, totals: Totals, ests: list[Estimate], constraints: Constraints) -> set[str]:
    pool = [r.text + " " + r.quote for a in analyses for r in a.requirements]
    pool += [i.title + " " + i.description + " " + " ".join(i.acceptance) for i in scope.items]
    pool += [str(totals.model_dump()), str([e.model_dump() for e in ests]), str(constraints.model_dump())]
    out: set[str] = set()
    for p in pool:
        out |= _numbers(p)
    return out | {str(round(float(x))) for x in out if re.fullmatch(r"\d+\.\d+", x)}


def review(markdown: str, text: ProposalText, analyses: list[Analysis], scope: Scope, ests: list[Estimate], totals: Totals,
           constraints: Constraints, feas: list[Feasibility], scope_problems: list[str], notes: list[str],
           llm: LLM, usage: Usage) -> Review:
    issues: list[ReviewIssue] = []
    B = lambda m: issues.append(ReviewIssue(severity="blocking", message=m))
    W = lambda m: issues.append(ReviewIssue(severity="warning", message=m))
    for p in scope_problems:
        B(f"scope check: {p}")
    for n in notes:
        (B if "no estimate" in n else W)(f"estimate: {n}")
    for i in scope.items:
        if i.title not in markdown:
            B(f"scope item '{i.title}' is missing from the proposal")
    for o in scope.out_of_scope:
        if o.title not in markdown:
            B(f"out-of-scope item '{o.title}' is missing from the proposal")
    allowed = allowed_numbers(analyses, scope, totals, ests, constraints)
    wording = text.summary + " " + text.changes + " " + " ".join(text.blurbs.values())
    bad = sorted(n for n in _numbers(wording) if n not in allowed)
    if bad:
        B("the written text contains numbers that appear nowhere in the facts: " + ", ".join(bad))
    if constraints.budget_usd and totals.within_budget is False:
        B(f"the likely price (${totals.price_likely:,}) is ${totals.over_by_usd:,} over the client's budget ceiling (${constraints.budget_usd:,}); decide what to cut or get agreement before sending")
    elif constraints.budget_usd and totals.price_high > constraints.budget_usd:
        W(f"the high-end price (${totals.price_high:,}) is above the budget ceiling (${constraints.budget_usd:,})")
    if scope.open_questions:
        W(f"{len(scope.open_questions)} open question(s) could change the scope or price")
    if any(a.dropped_unverified for a in analyses):
        W("some statements the analyst extracted were dropped because their quote was not in the transcript")
    facts = {"requirements": [{"id": r.id, "text": r.text, "status": r.status} for a in analyses for r in a.requirements],
             "platform_checks": [{"id": f.requirement_id, "verdict": f.verdict, "note": f.explanation} for f in feas]}
    try:
        out = call_json(llm, usage, "reviewer", REVIEWER, "<facts>\n" + json.dumps(facts) + "\n</facts>\n<proposal>\n" + markdown + "\n</proposal>", ReviewOut, 2000)
        issues += [ReviewIssue(severity=i.severity, message="reviewer: " + i.message) for i in out.issues]
    except Exception as exc:                           # a reviewer that cannot run must not look like a clean pass
        W(f"the model reviewer could not run ({str(exc)[:120]}); only the automatic checks were applied")
    return Review(passed=not any(i.severity == "blocking" for i in issues), issues=issues)
