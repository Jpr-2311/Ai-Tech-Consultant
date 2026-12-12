"""Estimation Agent: hours per scope item (model) + totals and price (code)."""
from __future__ import annotations

import json

from pydantic import BaseModel, Field

from ..llm import LLM, Usage, call_json
from ..models import Constraints, Estimate, Feasibility, Scope, ScopeItem, Totals
from ..prompts import ESTIMATOR

MIN_H, MAX_H = 0.5, 200.0


class EstOut(BaseModel):
    item_id: str
    low: float
    likely: float
    high: float
    assumptions: str = ""


class EstimatesOut(BaseModel):
    estimates: list[EstOut] = Field(default_factory=list)


def clean(e: EstOut) -> tuple[Estimate, str | None]:
    """Put the three numbers in order and inside sane limits; say what was changed."""
    note = None
    low, likely, high = sorted(round(max(MIN_H, min(MAX_H, x)) * 2) / 2 for x in (e.low, e.likely, e.high))
    if (low, likely, high) != (e.low, e.likely, e.high):
        note = f"{e.item_id}: numbers adjusted to {low}/{likely}/{high}"
    return Estimate(item_id=e.item_id, low=low, likely=likely, high=high, assumptions=e.assumptions), note


def estimate(items: list[ScopeItem], feas: list[Feasibility], llm: LLM, usage: Usage) -> tuple[list[Estimate], list[str]]:
    """Estimate only the given items. Returns the estimates and any notes about adjustments or gaps."""
    if not items:
        return [], []
    verdict = {f.requirement_id: f for f in feas}
    payload = [{"item_id": i.id, "title": i.title, "description": i.description, "acceptance": i.acceptance,
                "platform_checks": [{"requirement": r, "verdict": verdict[r].verdict, "note": verdict[r].explanation}
                                    for r in i.requirement_ids if r in verdict]} for i in items]
    out = call_json(llm, usage, "estimator", ESTIMATOR, "<items>\n" + json.dumps(payload, indent=1) + "\n</items>", EstimatesOut, 4000)
    wanted = {i.id for i in items}
    done: dict[str, Estimate] = {}
    notes: list[str] = []
    for e in out.estimates:
        if e.item_id in wanted and e.item_id not in done:
            est, note = clean(e)
            done[e.item_id] = est
            if note:
                notes.append(note)
    missing = [i for i in items if i.id not in done]
    if missing:                                         # one retry for the items the model skipped
        again = call_json(llm, usage, "estimator", ESTIMATOR, "<items>\n" + json.dumps([p for p in payload if p["item_id"] in {m.id for m in missing}], indent=1) + "\n</items>", EstimatesOut, 3000)
        for e in again.estimates:
            if e.item_id in {m.id for m in missing} and e.item_id not in done:
                est, note = clean(e)
                done[e.item_id] = est
                if note:
                    notes.append(note)
    for i in items:
        if i.id not in done:
            notes.append(f"{i.id}: no estimate was produced; a person must estimate '{i.title}'")
    return [done[i.id] for i in items if i.id in done], notes


def totals(ests: list[Estimate], constraints: Constraints, *, rate: int, contingency_pct: int, pm_pct: int) -> Totals:
    mult = (1 + pm_pct / 100) * (1 + contingency_pct / 100)
    low = sum(e.low for e in ests) * mult
    likely = sum(e.expected for e in ests) * mult
    high = sum(e.high for e in ests) * mult
    t = Totals(low_hours=round(low, 1), likely_hours=round(likely, 1), high_hours=round(high, 1), contingency_pct=contingency_pct,
               pm_pct=pm_pct, rate_usd=rate, price_low=round(low * rate), price_likely=round(likely * rate),
               price_high=round(high * rate), budget_usd=constraints.budget_usd)
    if constraints.budget_usd:
        t.within_budget = t.price_likely <= constraints.budget_usd
        t.over_by_usd = max(0, t.price_likely - constraints.budget_usd)
    return t
