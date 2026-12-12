"""Product Feasibility Agent: can the platform do it? Asks Task 1's knowledge base, never answers from memory."""
from __future__ import annotations

from pydantic import BaseModel, Field

from ..kb import KbClient, KbUnavailable, KbAnswer
from ..llm import LLM, Usage, call_json
from ..models import Analysis, Feasibility, Verdict
from ..prompts import FEASIBILITY


class VerdictOut(BaseModel):
    requirement_id: str
    verdict: Verdict
    explanation: str = ""


class VerdictsOut(BaseModel):
    verdicts: list[VerdictOut] = Field(default_factory=list)


def kb_question(text: str) -> str:
    return f"Can a Brilliant Directions website do this, and how is it set up? {text}"


def check(analyses: list[Analysis], kb: KbClient, llm: LLM, usage: Usage) -> list[Feasibility]:
    """Check every requirement that depends on the platform and is still wanted or undecided."""
    todo = [(a.meeting_id, r) for a in analyses for r in a.requirements
            if r.platform_check and r.status in ("active", "question")]
    results: dict[str, Feasibility] = {}
    answered: list[tuple[str, str, KbAnswer]] = []
    for _, r in todo:
        try:
            ans = kb.ask(kb_question(r.text), request_id=f"scope-{r.id}")
        except KbUnavailable as exc:
            results[r.id] = Feasibility(requirement_id=r.id, verdict="unknown", needs_human=True,
                                        explanation=f"The knowledge base could not be reached ({exc}); a person must check this.")
            continue
        if ans.status != "answered":
            results[r.id] = Feasibility(requirement_id=r.id, verdict="unknown", needs_human=True,
                                        explanation="The help center does not cover this; it was sent to a human expert.")
            continue
        answered.append((r.id, r.text, ans))
    if answered:
        listing = "\n\n".join(f"<item id=\"{rid}\">\nClient asked: {txt}\nHelp-center answer: {a.answer[:900]}\n</item>" for rid, txt, a in answered)
        out = call_json(llm, usage, "feasibility", FEASIBILITY, listing, VerdictsOut, 3000)
        by_id = {v.requirement_id: v for v in out.verdicts}
        for rid, _, a in answered:
            v = by_id.get(rid)
            urls = [s.get("url", "") for s in a.sources if s.get("url") and not s["url"].startswith("expert://")][:3]
            if v is None:                              # the model skipped it: do not guess
                results[rid] = Feasibility(requirement_id=rid, verdict="unknown", needs_human=True,
                                           explanation="The check did not return a verdict for this item.", sources=urls)
            else:
                results[rid] = Feasibility(requirement_id=rid, verdict=v.verdict, explanation=v.explanation, sources=urls,
                                           needs_human=v.verdict == "unknown")
    return [results[r.id] for _, r in todo if r.id in results]
