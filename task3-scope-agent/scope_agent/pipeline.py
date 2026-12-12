"""The team: Analyst -> Feasibility -> Scope -> Estimation -> Proposal & Review, then a human decides."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import baseline as bl
from .agents import analyst, estimator, feasibility, proposal
from .agents import scope as scope_agent
from .config import Settings
from .kb import KbClient
from .llm import LLM, Usage
from .models import Analysis, Constraints, Estimate, Feasibility, Scope
from .prompts import PROMPT_VERSIONS
from .store import Store
from .transcript import parse


@dataclass
class Deps:
    llm: LLM
    kb: KbClient
    settings: Settings


def merge_constraints(analyses: list[Analysis]) -> Constraints:
    """Later meetings override earlier ones, but only with values they actually state."""
    c = Constraints()
    for a in analyses:
        c.budget_usd = a.constraints.budget_usd or c.budget_usd
        c.weeks = a.constraints.weeks or c.weeks
        c.deadline = a.constraints.deadline or c.deadline
        c.notes += [n for n in a.constraints.notes if n not in c.notes]
    return c


def run_meeting(store: Store, project: str, client: str | None, transcript_text: str, deps: Deps,
                log: Callable[[str], None] = lambda s: None) -> int:
    """Process one meeting and save a new DRAFT version. Nothing reaches the client without a human approval."""
    p = store.project(project, client)
    base = store.baseline(p["id"])
    prior = [Analysis.model_validate(a) for a in base["data"]["analyses"]] if base else []
    prior_feas = [Feasibility.model_validate(f) for f in base["data"]["feasibility"]] if base else []
    base_scope = Scope.model_validate(base["data"]["scope"]) if base else None
    base_est = [Estimate.model_validate(e) for e in base["data"]["estimates"]] if base else []
    meeting_id = f"m{len(prior) + 1}"
    usage = Usage()
    s = deps.settings

    log(f"[{meeting_id}] reading transcript")
    t = parse(transcript_text, meeting_id)
    a = analyst.analyse(t, deps.llm, usage, max_chars=s.chunk_chars)
    log(f"[{meeting_id}] {len(a.requirements)} requirements in {a.chunks} part(s); {a.dropped_unverified} dropped (quote not in transcript)")
    analyses = prior + [a]
    constraints = merge_constraints(analyses)

    log(f"[{meeting_id}] checking the platform through the knowledge base")
    feas = prior_feas + feasibility.check([a], deps.kb, deps.llm, usage)

    log(f"[{meeting_id}] writing scope")
    scope, problems = scope_agent.build(analyses, feas, constraints, base_scope, deps.llm, usage)

    d0 = bl.diff(base_scope, scope, old_version=base["n"] if base else None)
    changed_ids = {c.item_id for c in d0.added + d0.modified}
    reused = [e.model_copy(update={"reused": True}) for e in base_est if e.item_id not in changed_ids and e.item_id in {i.id for i in scope.items}]
    log(f"[{meeting_id}] estimating {len(changed_ids)} new or changed item(s); reusing {len(reused)}")
    fresh, notes = estimator.estimate([i for i in scope.items if i.id in changed_ids], feas, deps.llm, usage)
    order = {i.id: k for k, i in enumerate(scope.items)}
    ests = sorted(reused + fresh, key=lambda e: order.get(e.item_id, 999))
    totals = estimator.totals(ests, constraints, rate=s.rate_usd, contingency_pct=s.contingency_pct, pm_pct=s.pm_pct)
    base_price = base["data"]["totals"]["price_likely"] if base else None
    d = bl.diff(base_scope, scope, old_version=base["n"] if base else None, old_est=base_est if base else None,
                new_est=ests, old_price=base_price, new_price=totals.price_likely)

    log(f"[{meeting_id}] drafting and reviewing the proposal")
    text = proposal.write_text(scope, d, deps.llm, usage)
    client_name = p["client"]
    md = proposal.render(client_name, scope, ests, totals, constraints, d, feas, text, (base["n"] if base else 0) + 1)
    rev = proposal.review(md, text, analyses, scope, ests, totals, constraints, feas, problems, notes, deps.llm, usage)

    status = "draft" if rev.passed else "needs_changes"
    data = {"meeting_id": meeting_id, "analyses": [x.model_dump() for x in analyses], "feasibility": [f.model_dump() for f in feas],
            "constraints": constraints.model_dump(), "scope": scope.model_dump(), "scope_problems": problems,
            "estimates": [e.model_dump() for e in ests], "estimate_notes": notes, "totals": totals.model_dump(), "diff": d.model_dump(),
            "proposal_text": text.model_dump(), "proposal_md": md, "review": rev.model_dump(),
            "usage": {"calls": usage.calls, "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                      "latency_ms": usage.latency_ms, "models": usage.models}, "prompts": PROMPT_VERSIONS}
    n = store.add_version(p["id"], meeting_id, status, data)
    store.audit("agent", "version_created", f"project:{p['id']}/v{n}", {"status": status, "meeting": meeting_id, "blocking": sum(i.severity == "blocking" for i in rev.issues)})
    return n
