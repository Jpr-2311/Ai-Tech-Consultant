"""Transcript Analyst: transcript -> requirements, with a quote for each that is checked against the transcript."""
from __future__ import annotations

from pydantic import BaseModel, Field

from ..llm import LLM, Usage, call_json
from ..models import Analysis, Constraints, Requirement, ReqKind, ReqStatus
from ..prompts import ANALYST, MERGE
from ..transcript import Transcript, Turn, chunk, find_quote


class RawReq(BaseModel):
    text: str = Field(min_length=3)
    kind: ReqKind = "feature"
    status: ReqStatus = "active"
    quote: str = ""
    platform_check: bool = False


class RawExtract(BaseModel):
    requirements: list[RawReq] = Field(default_factory=list)
    budget_usd: int | None = None
    weeks: int | None = None
    deadline: str | None = None
    notes: list[str] = Field(default_factory=list)


class MergedReq(BaseModel):
    from_: list[int] = Field(alias="from")
    text: str = Field(min_length=3)
    status: ReqStatus = "active"


class MergeOut(BaseModel):
    requirements: list[MergedReq] = Field(default_factory=list)


def _render(turns: list[Turn]) -> str:
    return "\n".join(t.line() for t in turns)


def analyse(t: Transcript, llm: LLM, usage: Usage, *, max_chars: int = 6000) -> Analysis:
    pieces = chunk(t, max_chars)
    candidates: list[tuple[int, RawReq]] = []        # (chunk index, requirement) in meeting order
    cons = Constraints()
    for ci, piece in enumerate(pieces):
        head = f"Meeting: {t.title} ({t.date}). Part {ci + 1} of {len(pieces)}.\nAttendees: {'; '.join(t.attendees)}\n\n"
        raw = call_json(llm, usage, "analyst", ANALYST, head + "<transcript>\n" + _render(piece) + "\n</transcript>", RawExtract, 4000)
        candidates += [(ci, r) for r in raw.requirements]
        # later parts override earlier ones, but never with an empty value
        cons.budget_usd = raw.budget_usd or cons.budget_usd
        cons.weeks = raw.weeks or cons.weeks
        cons.deadline = raw.deadline or cons.deadline
        cons.notes += [n for n in raw.notes if n not in cons.notes]

    if len(pieces) > 1 and candidates:
        final = _merge(candidates, llm, usage)
    else:
        final = [(r.text, r.status, r) for _, r in candidates]

    reqs: list[Requirement] = []
    dropped = 0
    for text, status, src in final:
        turn = find_quote(t, src.quote)
        if turn is None:                              # the model quoted words nobody said: do not trust the claim
            dropped += 1
            continue
        reqs.append(Requirement(id="", text=text, kind=src.kind, status=status, quote=src.quote.strip(),
                                speaker=turn.speaker, at=turn.at, platform_check=src.platform_check))
    reqs.sort(key=lambda r: r.at)
    for i, r in enumerate(reqs, 1):
        r.id = f"{t.meeting_id}-R{i:02d}"
    return Analysis(meeting_id=t.meeting_id, title=t.title, date=t.date, attendees=t.attendees, requirements=reqs,
                    constraints=cons, chunks=len(pieces), dropped_unverified=dropped)


def _merge(cands: list[tuple[int, RawReq]], llm: LLM, usage: Usage) -> list[tuple[str, ReqStatus, RawReq]]:
    listing = "\n".join(f"{i}. [part {ci + 1}] status={r.status} | {r.text}" for i, (ci, r) in enumerate(cands, 1))
    try:
        out = call_json(llm, usage, "merge", MERGE, "<candidates>\n" + listing + "\n</candidates>", MergeOut, 4000)
        final: list[tuple[str, ReqStatus, RawReq]] = []
        used: set[int] = set()
        for m in out.requirements:
            idx = [i for i in m.from_ if 1 <= i <= len(cands)]
            if not idx:
                continue
            used.update(idx)
            src = cands[max(idx) - 1][1]               # the latest source supplies kind, quote and platform_check
            final.append((m.text, m.status, src))
        # anything the merge step silently dropped is kept as it was: losing a requirement is worse than a duplicate
        final += [(r.text, r.status, r) for i, (_, r) in enumerate(cands, 1) if i not in used]
        return final
    except Exception:                                  # merge is an optimisation; never lose the extraction
        return [(r.text, r.status, r) for _, r in cands]
