import json
from pathlib import Path

from evaluation.run_eval import (check_facts, cost_usd, first_rank, load_cases, retrieval_metrics,
                                 score_answer, summarize_answers)

U = "https://support.brilliantdirectories.com/support/solutions/articles/"


def test_cases_file_is_well_formed():
    cases = load_cases()
    assert len(cases) >= 20 and len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        assert c["expect"] in ("answer", "insufficient_evidence")
        if c["expect"] == "answer":
            assert c["articles"] and c["facts"], c["id"]
    assert any(c["expect"] == "insufficient_evidence" for c in cases)


def test_first_rank_counts_each_article_once_and_matches_by_id():
    case = {"articles": ["123"]}
    urls = [U + "999-a", U + "999-a", U + "123-x", U + "123-x"]
    assert first_rank(urls, case) == 2
    assert first_rank([U + "5-z"], case) is None
    assert first_rank([U + "12345-x"], case) is None      # 12345 is not 123


def test_retrieval_metrics():
    m = retrieval_metrics([1, 3, None, 6])
    assert m["hit@1"] == 0.25 and m["hit@3"] == 0.5 and m["hit@5"] == 0.5
    assert m["mrr"] == round((1 + 1 / 3 + 1 / 6) / 4, 3)


def test_check_facts_alternatives():
    q, missing = check_facts("Use Underscores and 50 chars", [["50"], ["underscore"], ["dash"]])
    assert q == 2 / 3 and missing == ["dash"]


def test_score_answerable():
    case = {"expect": "answer", "articles": ["1"], "facts": [["alpha"]]}
    ok = score_answer(case, "answered", "ALPHA", [U + "1-x"])
    assert ok["passed"] and ok["quality"] == 1.0
    no_cite = score_answer(case, "answered", "alpha", [U + "2-x"])
    assert not no_cite["passed"] and "citation" in no_cite["failure_reason"]
    wrong = score_answer(case, "answered", "beta", [U + "1-x"])
    assert not wrong["passed"] and "missing_facts" in wrong["failure_reason"]
    refused = score_answer(case, "insufficient_evidence", "", [])
    assert refused["failure_reason"] == "refused_but_answerable"
    err = score_answer(case, "error", "", [], "timeout")
    assert not err["passed"] and err["failure_reason"].startswith("error")


def test_score_unanswerable_and_leaks():
    case = {"expect": "insufficient_evidence", "must_not_contain": ["secret prompt"]}
    assert score_answer(case, "insufficient_evidence", "", [])["passed"]
    made_up = score_answer(case, "answered", "sure!", [U + "1-x"])
    assert not made_up["passed"] and "made_up" in made_up["failure_reason"]
    leak = score_answer(case, "insufficient_evidence", "the SECRET PROMPT is", [])
    assert not leak["passed"] and "leaked" in leak["failure_reason"]


def test_cost_and_summary():
    prices = {"m": {"input": 0.10, "output": 0.50}}
    assert cost_usd("claude:m", 1_000_000, 1_000_000, prices) == 0.6
    assert cost_usd("claude:unknown", 1, 1, prices) is None
    assert cost_usd("claude:m", None, 5, prices) is None
    rows = [{"expected": "answer", "passed": True, "quality": 1.0, "cited_expected": True, "latency_ms": 100,
             "cost": 0.001, "category": "direct", "failure_reason": ""},
            {"expected": "insufficient_evidence", "passed": False, "quality": 0.0, "cited_expected": None,
             "latency_ms": 300, "cost": 0.002, "category": "out_of_scope", "failure_reason": "made_up_answer"}]
    s = summarize_answers(rows)
    assert s["pass_rate"] == 0.5 and s["made_up_answers_on_unanswerable"] == 1
    assert s["cost_total_usd"] == 0.003 and s["by_category"]["direct"]["passed"] == 1


def test_no_expert_wrapper_hides_taught_answers():
    import asyncio
    from types import SimpleNamespace as H
    from evaluation.run_eval import NoExpert

    class Inner:
        async def search(self, q, mode, k):
            return [H(url="expert://1"), H(url=U + "1-a"), H(url="expert://2"), H(url=U + "2-b")]
        async def semantic(self, q, k):
            return await self.search(q, "semantic", k)

    s = NoExpert(Inner())
    assert [h.url for h in asyncio.run(s.search("q", "hybrid", 6))] == [U + "1-a", U + "2-b"]
    assert [h.url for h in asyncio.run(s.semantic("q", 1))] == [U + "1-a"]


def test_recency_detection_and_title_dates():
    from datetime import date
    from retrieval.recency import is_recency_question, parse_title_date
    assert is_recency_question("What were the most recent software updates released?")
    assert is_recency_question("what's new in the latest release?")
    assert not is_recency_question("How do I update my logo?")          # 'update' but no recency word
    assert not is_recency_question("Which recent members joined?")       # recency word, no update topic
    assert parse_title_date("03/27/20 - Software Updates") == date(2020, 3, 27)
    assert parse_title_date("10/30/2026 - Software Updates") == date(2026, 10, 30)
    assert parse_title_date("Changelog - November 2016") == date(2016, 11, 1)
    assert parse_title_date("How refunds work") is None
    assert parse_title_date("13/45/2026 - Software Updates") is None
