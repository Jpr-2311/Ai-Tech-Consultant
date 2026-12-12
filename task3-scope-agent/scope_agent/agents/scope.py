"""Scope Agent: requirements (+ platform checks, + approved baseline) -> scope of work."""
from __future__ import annotations

import json

from ..llm import LLM, Usage, call_json
from ..models import Analysis, Constraints, Feasibility, Scope
from ..prompts import SCOPE


_STOP = {"remove", "removed", "take", "out", "the", "a", "an", "of", "and", "to", "for", "from", "add", "drop", "no", "longer", "not", "page", "site", "feature", "that", "this", "with", "in", "on"}


def _words(text: str) -> set[str]:
    """Content words, lightly stemmed ('events' -> 'event'), for a rough overlap test."""
    import re
    out = set()
    for w in re.findall(r"[a-z]{3,}", text.lower()):
        if w not in _STOP:
            out.add(w[:-1] if w.endswith("s") else w)
    return out


def _is_removal(r) -> bool:
    """A withdrawn feature. The analyst sometimes files 'Remove the events calendar' as out_of_scope instead of removed."""
    import re
    return r.status == "removed" or (r.status in ("out_of_scope", "deferred") and re.match(r"\s*(remove|take out|drop|delete|get rid of|cancel)\b", r.text, re.I) is not None)


def validate(scope: Scope, analyses: list[Analysis], feas: list[Feasibility]) -> list[str]:
    """Plain-code checks that do not trust the model: returns a list of problems (empty = fine)."""
    by_id = {r.id: r for a in analyses for r in a.requirements}
    verdict = {f.requirement_id: f.verdict for f in feas}
    problems: list[str] = []
    ids = [i.id for i in scope.items]
    if len(ids) != len(set(ids)):
        problems.append("scope item ids are not unique")
    covered: set[str] = set()
    for it in scope.items:
        if not it.requirement_ids:
            problems.append(f"{it.id} '{it.title}' has no requirement ids")
        for rid in it.requirement_ids:
            req = by_id.get(rid)
            if req is None:
                problems.append(f"{it.id} cites unknown requirement {rid}")
            elif req.status != "active":
                problems.append(f"{it.id} '{it.title}' includes {rid}, which is {req.status}, not active")
            elif verdict.get(rid) == "not_supported":
                problems.append(f"{it.id} '{it.title}' includes {rid}, whose platform check is not_supported")
            covered.add(rid)
    for r in by_id.values():
        if _is_removal(r):
            rw = _words(r.text)
            for it in scope.items:
                shared = rw & _words(it.title)
                if rw and len(shared) >= min(2, len(rw)):
                    problems.append(f"requirement {r.id} ('{r.text[:60]}') was removed by the client, but item {it.id} '{it.title}' is still in scope: delete it")
        if r.status == "active" and r.id not in covered and verdict.get(r.id) != "not_supported":
            problems.append(f"active requirement {r.id} ('{r.text[:60]}') is not covered by any scope item")
        if r.status in ("out_of_scope", "deferred", "future") and not any(r.id in o.requirement_ids for o in scope.out_of_scope):
            problems.append(f"{r.status} requirement {r.id} ('{r.text[:60]}') is not listed under out_of_scope")
        if r.status == "question" and not any(r.id in q.requirement_ids for q in scope.open_questions):
            problems.append(f"question requirement {r.id} ('{r.text[:60]}') is not listed under open_questions")
        if r.status == "active" and verdict.get(r.id) == "unknown" and not any(r.id in q.requirement_ids for q in scope.open_questions):
            problems.append(f"requirement {r.id} has an unknown platform check: keep it as an item AND list it under open_questions")
        if r.status == "active" and verdict.get(r.id) == "not_supported" and not any(r.id in o.requirement_ids for o in scope.out_of_scope):
            problems.append(f"requirement {r.id} is not supported by the platform but is not listed under out_of_scope")
    return problems


def lock_unchanged(scope: Scope, baseline: Scope | None) -> list[str]:
    """A scope item that cites exactly the same requirements as in the approved baseline did not change, whatever the model
    wrote. Put the baseline wording back so the comparison shows real changes only. Returns the ids that were restored."""
    if baseline is None:
        return []
    old = {i.id: i for i in baseline.items}
    restored: list[str] = []
    for k, it in enumerate(scope.items):
        o = old.get(it.id)
        if o is not None and sorted(o.requirement_ids) == sorted(it.requirement_ids):
            if (o.title, o.description, o.acceptance) != (it.title, it.description, it.acceptance):
                scope.items[k] = o.model_copy(deep=True)
                restored.append(it.id)
    return restored


def build(analyses: list[Analysis], feas: list[Feasibility], constraints: Constraints, baseline: Scope | None,
          llm: LLM, usage: Usage) -> tuple[Scope, list[str]]:
    reqs = [{"id": r.id, "text": r.text, "status": r.status, "kind": r.kind, "meeting": a.meeting_id, "date": a.date}
            for a in analyses for r in a.requirements]
    payload = {"requirements": reqs,
               "platform_checks": [{"requirement_id": f.requirement_id, "verdict": f.verdict, "note": f.explanation} for f in feas],
               "constraints": constraints.model_dump(),
               "approved_baseline": baseline.model_dump() if baseline else None}
    prompt = "<input>\n" + json.dumps(payload, indent=1) + "\n</input>"
    scope = call_json(llm, usage, "scope", SCOPE, prompt, Scope, 6000)
    lock_unchanged(scope, baseline)
    problems = validate(scope, analyses, feas)
    if problems:                                       # one repair attempt, with the exact problems listed
        fix = prompt + "\n\nYour previous scope had these problems. Fix them and reply with the complete corrected JSON:\n- " + "\n- ".join(problems[:15])
        scope = call_json(llm, usage, "scope", SCOPE, fix, Scope, 6000)
        lock_unchanged(scope, baseline)
        problems = validate(scope, analyses, feas)
    return scope, problems
