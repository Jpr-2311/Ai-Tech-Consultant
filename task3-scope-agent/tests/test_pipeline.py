from pathlib import Path

import pytest

from scope_agent.agents import analyst
from scope_agent.llm import Usage
from scope_agent.pipeline import run_meeting
from scope_agent.store import Store, StoreError
from scope_agent.transcript import parse, chunk, find_quote
from tests.fakes import ScriptedLLM, answered, deps, fake_kb

T = Path(__file__).resolve().parent.parent / "data" / "transcripts"
T1 = (T / "t1_harbor_kickoff.txt").read_text(encoding="utf-8")
T2 = (T / "t2_harbor_followup.txt").read_text(encoding="utf-8")


def q(text: str, kind="feature", status="active", quote="", pc=False):
    return {"text": text, "kind": kind, "status": status, "quote": quote, "platform_check": pc}


def extract_t1(prompt):
    return {"requirements": [
        q("Searchable member directory by trade, city and ZIP radius for 812 members", quote="Search by trade, by city, and by ZIP with a radius", pc=True),
        q("Three membership tiers (Basic free, Pro $29/month, Premier $79/month) billed monthly through Stripe", "commercial", quote="We already have a Stripe account, so please use Stripe.", pc=True),
        q("Events calendar with RSVP for monthly meetups", quote="We want an events calendar on the site with RSVP", pc=True),
        q("Native mobile app", status="out_of_scope", quote="A native iOS and Android app is a separate project with its own budget."),
        q("Star-rating reviews on profiles", status="deferred", quote="Let's not do reviews for launch."),
        q("A made-up requirement", quote="The client asked for a hologram lobby display"),          # fabricated quote -> must be dropped
    ], "budget_usd": 18000, "weeks": 10, "deadline": "2027-01-24", "notes": []}


def scope_t1(prompt):
    return {"items": [
        {"id": "S01", "title": "Member directory and search", "description": "Search 812 members by trade, city and ZIP radius.", "requirement_ids": ["m1-R01"], "acceptance": ["Search by ZIP radius works"]},
        {"id": "S02", "title": "Paid membership tiers", "description": "Basic free, Pro $29/month, Premier $79/month via Stripe.", "requirement_ids": ["m1-R02"], "acceptance": ["Card payment creates a subscription"]},
        {"id": "S03", "title": "Events calendar", "description": "Calendar with RSVP.", "requirement_ids": ["m1-R03"], "acceptance": ["Visitor can RSVP"]},
    ], "out_of_scope": [{"title": "Native mobile app", "reason": "separate project", "requirement_ids": ["m1-R04"]},
                        {"title": "Reviews", "reason": "postponed after launch", "requirement_ids": ["m1-R05"]}],
        "open_questions": [], "assumptions": ["Client supplies the logo"]}


def estimates(prompt):
    import json
    ids = [i["item_id"] for i in json.loads(prompt.split("<items>")[1].split("</items>")[0])]
    table = {"S01": (8, 12, 20), "S02": (6, 10, 16), "S03": (6, 9, 14), "S04": (10, 16, 28), "S05": (4, 6, 10)}
    return {"estimates": [{"item_id": i, "low": table[i][0], "likely": table[i][1], "high": table[i][2], "assumptions": "a"} for i in ids]}


def kbs():
    return fake_kb({"zip": answered("Directory search supports location and radius search."),
                    "stripe": answered("Stripe is supported for recurring membership payments."),
                    "events": answered("An events add-on supports RSVP.")})


def llm1(**over):
    h = dict(analyst=extract_t1,
             feasibility=lambda p: {"verdicts": [{"requirement_id": r, "verdict": "supported", "explanation": "Built in."} for r in ("m1-R01", "m1-R02", "m1-R03") if f'id="{r}"' in p]},
             scope=scope_t1, estimator=estimates,
             proposal=lambda p: {"summary": "A member directory with paid tiers and events.", "blurbs": {"S01": "Find members by trade and place.", "S02": "Members pay by card each month.", "S03": "Members sign up for meetups."}, "changes": ""},
             reviewer=lambda p: {"issues": []})
    h.update(over)
    return ScriptedLLM(**h)


@pytest.fixture
def store():
    return Store(":memory:")


def test_transcript_parse_and_chunk():
    t = parse(T1, "m1")
    assert t.title.startswith("Harbor") and len(t.turns) == 46
    pieces = chunk(t, 2000)
    assert len(pieces) > 2 and all(sum(len(x.line()) for x in p) < 2400 for p in pieces)
    assert pieces[0][-1].at == pieces[1][1].at or pieces[0][-2].at == pieces[1][0].at       # overlap
    assert find_quote(t, "Stripe, monthly RECURRING, three tiers") is not None
    assert find_quote(t, "a sentence nobody said anywhere") is None


def test_analyst_drops_quotes_that_are_not_in_the_transcript():
    a = analyst.analyse(parse(T1, "m1"), llm1(), Usage())
    assert a.dropped_unverified == 1 and len(a.requirements) == 5
    assert [r.id for r in a.requirements] == [f"m1-R0{i}" for i in range(1, 6)]
    assert a.requirements[0].speaker == "Maya Okafor" and a.requirements[0].at == "00:01:42"
    assert a.constraints.budget_usd == 18000


def test_long_transcript_is_read_in_parts_and_merged():
    seen = []

    def per_chunk(prompt):
        seen.append(prompt)
        if "Part 1 of" in prompt:
            return {"requirements": [q("Use Stripe for payments", quote="We already have a Stripe account, so please use Stripe.", pc=True)], "weeks": 10}
        return {"requirements": [q("Use Stripe for payments", quote="Still Stripe.")], "budget_usd": 18000}

    def merge(prompt):
        return {"requirements": [{"from": [1, 2], "text": "Use Stripe for payments", "status": "active"}]}

    t = parse(T1 + "\n" + T2.split("\n", 4)[4], "m1")
    llm = ScriptedLLM(analyst=per_chunk, merge=merge)
    a = analyst.analyse(t, llm, Usage(), max_chars=3000)
    assert a.chunks > 2 and llm.count("analyst") == a.chunks and llm.count("merge") == 1
    assert a.constraints.weeks == 10 and a.constraints.budget_usd == 18000     # constraints from different parts are kept


def test_merge_failure_keeps_every_requirement():
    llm = ScriptedLLM(analyst=lambda p: {"requirements": [q("Use Stripe", quote="We already have a Stripe account, so please use Stripe.")]}, merge=lambda p: "not json at all")
    a = analyst.analyse(parse(T1, "m1"), llm, Usage(), max_chars=3000)
    assert a.chunks > 1 and len(a.requirements) >= 1


def test_first_meeting_makes_a_draft_with_numbers_computed_by_code(store):
    n = run_meeting(store, "harbor", "Harbor Trades Association", T1, deps(llm1(), kbs()))
    v = store.version(1, n)
    d = v["data"]
    assert v["status"] == "draft" and n == 1
    assert [i["id"] for i in d["scope"]["items"]] == ["S01", "S02", "S03"]
    exp = (8 + 4 * 12 + 20) / 6 + (6 + 40 + 16) / 6 + (6 + 36 + 14) / 6
    assert d["totals"]["likely_hours"] == pytest.approx(exp * 1.1 * 1.15, abs=0.1)
    assert abs(d["totals"]["price_likely"] - d["totals"]["likely_hours"] * 75) <= 1
    assert d["totals"]["within_budget"] is True
    assert "Native mobile app" in d["proposal_md"] and "Reviews" in d["proposal_md"]
    assert all(f["verdict"] == "supported" and f["sources"] for f in d["feasibility"])


def test_nothing_is_released_without_approval(store):
    run_meeting(store, "harbor", "HTA", T1, deps(llm1(), kbs()))
    with pytest.raises(StoreError, match="only an approved version"):
        store.release(1, 1, "maya@example.org", "human")
    store.decide(1, 1, approve=True, reviewer="Sam")
    store.release(1, 1, "maya@example.org", "Sam")
    assert len(store.outbox()) == 1
    with pytest.raises(StoreError, match="already sent"):
        store.release(1, 1, "maya@example.org", "Sam")
    actions = [e["action"] for e in store.audit_log()]
    assert actions.index("approved") < actions.index("released")


def test_follow_up_meeting_is_compared_with_the_approved_baseline(store):
    run_meeting(store, "harbor", "HTA", T1, deps(llm1(), kbs()))
    store.decide(1, 1, approve=True, reviewer="Sam")

    def extract_t2(prompt):
        return {"requirements": [
            q("Remove the events calendar and RSVP; link to Eventbrite from the menu", status="removed", quote="So please take the events calendar out entirely."),
            q("Lead request form that routes a quote request to up to three matching members, Premier first", quote="the request goes to up to three matching members in their area", pc=True),
            q("Import 1,150 members instead of 812", "content", quote="we have 1,150 members to import, not 812"),
            q("Native mobile app stays out of this project", status="out_of_scope", quote="It is still a separate project."),
            q("Automatic Spanish translation of the site", status="question", quote="Could the site automatically translate into Spanish?", pc=True),
        ], "weeks": 12, "budget_usd": 18000}

    def scope_t2(prompt):
        import json
        base = json.loads(prompt.split("<input>")[1].split("</input>")[0])["approved_baseline"]
        assert base is not None and [i["id"] for i in base["items"]] == ["S01", "S02", "S03"]       # the baseline was given to the model
        return {"items": [
            {"id": "S01", "title": "Member directory and search", "description": "Search 1,150 members by trade, city and ZIP radius.", "requirement_ids": ["m1-R01", "m2-R03"], "acceptance": ["Search by ZIP radius works"]},
            base["items"][1],
            {"id": "S04", "title": "Quote request routing", "description": "A form sends each request to up to three matching members, Premier first.", "requirement_ids": ["m2-R02"], "acceptance": ["Premier members are offered the lead first"]},
        ], "out_of_scope": base["out_of_scope"] + [{"title": "Automatic Spanish translation", "reason": "needs a platform check first", "requirement_ids": []}],
            "open_questions": [{"question": "Can the platform translate the site to Spanish?", "requirement_ids": ["m2-R05"]}], "assumptions": []}

    llm2 = llm1(analyst=extract_t2, scope=scope_t2,
                feasibility=lambda p: {"verdicts": [{"requirement_id": "m2-R02", "verdict": "custom_needed", "explanation": "Needs custom form routing."}]},
                proposal=lambda p: {"summary": "Updated scope with lead routing.", "blurbs": {"S01": "Find members.", "S02": "Pay by card.", "S04": "Requests reach members."}, "changes": "Events were removed and lead routing was added."})
    kb2 = fake_kb({"lead": answered("Lead routing needs custom code."), "spanish": {"status": "insufficient_evidence", "answer": "", "sources": [], "needs_human": True, "escalation_id": 9}})
    # in meeting 2 the requirement ids are m2-R01.. in time order; fix the scope reply to the order the analyst produces
    n = run_meeting(store, "harbor", "HTA", T2, deps(llm2, kb2))
    v = store.version(1, n)
    d = v["data"]
    assert n == 2 and d["meeting_id"] == "m2"
    diff = d["diff"]
    assert diff["baseline_version"] == 1
    assert [c["item_id"] for c in diff["added"]] == ["S04"]
    assert [c["item_id"] for c in diff["modified"]] == ["S01"]
    assert [c["item_id"] for c in diff["removed"]] == ["S03"]
    assert diff["modified"][0]["because"] == ["m2-R03"]
    assert "Automatic Spanish translation" in diff["out_of_scope_added"]
    est = {e["item_id"]: e for e in d["estimates"]}
    assert est["S02"]["reused"] is True and "S03" not in est and est["S04"]["reused"] is False and est["S01"]["reused"] is False
    assert llm2.count("estimator") == 1                                        # only the changed items were re-estimated
    assert d["diff"]["hours_before"] is not None and d["diff"]["price_after"] == d["totals"]["price_likely"]
    assert {f["requirement_id"]: f["verdict"] for f in d["feasibility"]}["m2-R02"] == "custom_needed"
    assert "Things to know" in d["proposal_md"] and "custom form routing" in d["proposal_md"]
    # the unapproved draft is not a baseline: approving v1 stays the reference until v2 is approved
    assert store.baseline(1)["n"] == 1


def test_blocking_issues_need_a_written_override(store):
    llm = llm1(proposal=lambda p: {"summary": "We will build it for $4,000 in 3 hours.", "blurbs": {}, "changes": ""})
    run_meeting(store, "harbor", "HTA", T1, deps(llm, kbs()))
    v = store.version(1, 1)
    assert v["status"] == "needs_changes"
    assert any("numbers that appear nowhere" in i["message"] for i in v["data"]["review"]["issues"])
    with pytest.raises(StoreError, match="blocking"):
        store.decide(1, 1, approve=True, reviewer="Sam")
    store.decide(1, 1, approve=True, reviewer="Sam", note="Wording will be fixed by hand before sending")
    assert store.version(1, 1)["status"] == "approved"


def test_over_budget_is_blocking(store):
    big = lambda p: {"estimates": [{"item_id": i, "low": 80, "likely": 100, "high": 120, "assumptions": "x"} for i in ("S01", "S02", "S03")]}
    run_meeting(store, "harbor", "HTA", T1, deps(llm1(estimator=big), kbs()))
    v = store.version(1, 1)
    assert v["data"]["totals"]["within_budget"] is False and v["status"] == "needs_changes"
    assert any("over the client's budget" in i["message"] for i in v["data"]["review"]["issues"])


def test_scope_that_includes_a_deferred_requirement_is_caught_and_repaired(store):
    calls = {"n": 0}

    def scope(prompt):
        calls["n"] += 1
        out = scope_t1(prompt)
        if calls["n"] == 1:
            out["items"].append({"id": "S04", "title": "Reviews", "description": "Star ratings.", "requirement_ids": ["m1-R05"], "acceptance": ["x"]})
        return out

    run_meeting(store, "harbor", "HTA", T1, deps(llm1(scope=scope), kbs()))
    assert calls["n"] == 2 and store.version(1, 1)["data"]["scope_problems"] == []


def test_knowledge_base_failure_becomes_unknown_not_a_guess(store):
    import httpx
    from scope_agent.kb import KbClient
    dead = KbClient("http://kb.test", client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))), sleep=lambda s: None, attempts=2)
    llm = llm1(scope=lambda p: {"items": [], "out_of_scope": scope_t1(p)["out_of_scope"], "open_questions": [{"question": "Check the platform", "requirement_ids": ["m1-R01", "m1-R02", "m1-R03"]}], "assumptions": []},
               estimator=lambda p: {"estimates": []})
    run_meeting(store, "harbor", "HTA", T1, deps(llm, dead))
    f = store.version(1, 1)["data"]["feasibility"]
    assert {x["verdict"] for x in f} == {"unknown"} and all(x["needs_human"] for x in f)


def test_a_feature_the_help_center_cannot_confirm_stays_in_scope_and_in_the_price(store):
    """'Unknown' must never silently remove something the client asked for (that would under-quote the project)."""
    kb = fake_kb({"zip": answered("Directory search supports location and radius search."), "stripe": answered("Stripe is supported.")})   # events: no answer -> unknown

    def scope(prompt):
        out = scope_t1(prompt)
        out["open_questions"] = [{"question": "Confirm the platform can run an events calendar with RSVP", "requirement_ids": ["m1-R03"]}]
        return out

    run_meeting(store, "harbor", "HTA", T1, deps(llm1(scope=scope, feasibility=lambda p: {"verdicts": [
        {"requirement_id": r, "verdict": "supported", "explanation": "Built in."} for r in ("m1-R01", "m1-R02") if f'id="{r}"' in p]}), kb))
    d = store.version(1, 1)["data"]
    assert {f["requirement_id"]: f["verdict"] for f in d["feasibility"]}["m1-R03"] == "unknown"
    assert "S03" in [i["id"] for i in d["scope"]["items"]] and d["scope_problems"] == []
    assert "S03" in {e["item_id"] for e in d["estimates"]}                                # its hours are in the price
    assert "still confirming" in d["proposal_md"] and "Events calendar" in d["proposal_md"]


def test_scope_validation_rejects_dropping_an_unconfirmed_feature():
    from scope_agent.agents.scope import validate
    from scope_agent.models import Analysis, Constraints, Feasibility, OpenQuestion, Requirement, Scope, ScopeItem
    a = Analysis(meeting_id="m1", title="t", date="d", attendees=[], constraints=Constraints(),
                 requirements=[Requirement(id="m1-R01", text="Events calendar", quote="x", platform_check=True),
                               Requirement(id="m1-R02", text="Member map", quote="y", platform_check=True)])
    feas = [Feasibility(requirement_id="m1-R01", verdict="unknown", explanation="?", needs_human=True),
            Feasibility(requirement_id="m1-R02", verdict="not_supported", explanation="no")]
    dropped = Scope(items=[], open_questions=[OpenQuestion(question="events?", requirement_ids=["m1-R01"])])
    problems = validate(dropped, [a], feas)
    assert any("m1-R01" in p and "not covered" in p for p in problems)
    assert any("m1-R02" in p and "out_of_scope" in p for p in problems)             # not supported must be listed as out of scope
    kept = Scope(items=[ScopeItem(id="S01", title="Events", description="d", requirement_ids=["m1-R01"])],
                 open_questions=[OpenQuestion(question="events?", requirement_ids=["m1-R01"])],
                 out_of_scope=[__import__("scope_agent.models", fromlist=["OutOfScope"]).OutOfScope(title="Map", reason="no", requirement_ids=["m1-R02"])])
    assert validate(kept, [a], feas) == []


def test_items_that_cite_the_same_requirements_keep_their_baseline_wording():
    from scope_agent.agents.scope import lock_unchanged
    from scope_agent.models import Scope, ScopeItem
    old = Scope(items=[ScopeItem(id="S01", title="Directory", description="Search 812 members.", requirement_ids=["m1-R01"], acceptance=["a"]),
                       ScopeItem(id="S02", title="Billing", description="Stripe tiers.", requirement_ids=["m1-R02"], acceptance=["b"])])
    new = Scope(items=[ScopeItem(id="S01", title="Member Directory", description="Members can be searched.", requirement_ids=["m1-R01"], acceptance=["a2"]),   # rewritten for no reason
                       ScopeItem(id="S02", title="Billing", description="Stripe tiers, monthly and annual.", requirement_ids=["m1-R02", "m2-R06"], acceptance=["b"])])  # a new requirement changed it
    restored = lock_unchanged(new, old)
    assert restored == ["S01"]
    assert new.items[0].title == "Directory" and new.items[0].description == "Search 812 members."
    assert new.items[1].description == "Stripe tiers, monthly and annual."


def test_an_item_the_client_removed_is_flagged_even_if_the_model_kept_it():
    from scope_agent.agents.scope import validate
    from scope_agent.models import Analysis, Constraints, Requirement, Scope, ScopeItem
    a = Analysis(meeting_id="m2", title="t", date="d", attendees=[], constraints=Constraints(),
                 requirements=[Requirement(id="m2-R01", text="Remove events calendar", quote="x", status="removed"),
                               Requirement(id="m2-R02", text="Add link to Eventbrite in the menu", quote="y")])
    keeps = Scope(items=[ScopeItem(id="S08", title="Events Calendar", description="d", requirement_ids=["m2-R02"])])
    assert any("m2-R01" in p and "S08" in p for p in validate(keeps, [a], []))
    fine = Scope(items=[ScopeItem(id="S14", title="Menu Integration", description="link", requirement_ids=["m2-R02"])])
    assert not any("m2-R01" in p for p in validate(fine, [a], []))


def test_a_removal_filed_as_out_of_scope_is_still_treated_as_a_removal():
    from scope_agent.agents.scope import validate
    from scope_agent.models import Analysis, Constraints, Requirement, Scope, ScopeItem
    a = Analysis(meeting_id="m2", title="t", date="d", attendees=[], constraints=Constraints(),
                 requirements=[Requirement(id="m2-R01", text="Remove the events calendar and RSVP functionality from the site", quote="x", status="out_of_scope")])
    keeps = Scope(items=[ScopeItem(id="S06", title="Events Calendar and RSVPs", description="d", requirement_ids=["m1-R08"])])
    assert any("m2-R01" in p and "S06" in p for p in validate(keeps, [a], []))
