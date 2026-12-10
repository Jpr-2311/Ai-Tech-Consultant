"""Evaluation harness for the Knowledge Brain.

Two kinds of run, both write a CSV (one row per case) and a JSON summary into
evaluation/results/:

  python -m evaluation.run_eval retrieval
      Does search put the right article near the top?  No LLM, free.
      Compares keyword vs semantic vs hybrid (hit@1/3/5, MRR, latency).

  python -m evaluation.run_eval answers --provider gemini --model gemini-3.5-flash-lite
  python -m evaluation.run_eval answers --provider claude --model claude-haiku-5-5
      Full pipeline: answer, citations, honest "don't know".  Scored automatically:
        - answerable question: must be answered, contain every expected fact,
          and cite the right article
        - unanswerable question: must say "insufficient_evidence" (anything else
          counts as a made-up answer)

Test cases live in evaluation/cases.json; prices in evaluation/prices.json.
Nothing here is hand-edited after a run: the numbers in EVALS.md come from these files.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import sqlite3
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
CSV_COLUMNS = ["task", "case_id", "model", "mode", "category", "expected", "actual", "quality",
               "latency_ms", "cost", "passed", "failure_reason", "cited_expected",
               "input_tokens", "output_tokens", "cited_urls", "answer"]


# ------------------------------------------------------------------ pure scoring
def load_cases(path: Path | None = None) -> list[dict]:
    return json.loads((path or HERE / "cases.json").read_text(encoding="utf-8"))


def article_id(url: str) -> str:
    m = re.search(r"/articles/(\d+)", url)
    return m.group(1) if m else url


def url_matches(url: str, case: dict) -> bool:
    """Is this URL one of the articles the case expects?"""
    if case.get("article_match") == "contains":
        return any(s in url for s in case["articles"])
    return article_id(url) in case["articles"]


def first_rank(hit_urls: list[str], case: dict) -> int | None:
    """1-based rank of the first expected article, counting each article once."""
    seen: list[str] = []
    for u in hit_urls:
        if u not in seen:
            seen.append(u)
    for i, u in enumerate(seen, 1):
        if url_matches(u, case):
            return i
    return None


def retrieval_metrics(ranks: list[int | None]) -> dict:
    n = len(ranks) or 1
    return {"cases": len(ranks),
            "hit@1": round(sum(1 for r in ranks if r == 1) / n, 3),
            "hit@3": round(sum(1 for r in ranks if r and r <= 3) / n, 3),
            "hit@5": round(sum(1 for r in ranks if r and r <= 5) / n, 3),
            "mrr": round(sum(1 / r for r in ranks if r) / n, 3)}


def check_facts(answer: str, facts: list[list[str]]) -> tuple[float, list[str]]:
    """Each fact is a group of acceptable phrasings; one match per group is enough."""
    low = (answer or "").lower()
    missing = [" / ".join(g) for g in facts if not any(alt.lower() in low for alt in g)]
    got = len(facts) - len(missing)
    return (got / len(facts) if facts else 1.0), missing


def cost_usd(model: str, in_tok: int | None, out_tok: int | None, prices: dict) -> float | None:
    name = model.split(":", 1)[-1]
    p = prices.get(name)
    if not p or in_tok is None or out_tok is None:
        return None
    return round((in_tok * p["input"] + out_tok * p["output"]) / 1_000_000, 6)


def score_answer(case: dict, status: str, answer: str, cited_urls: list[str],
                 error: str | None = None) -> dict:
    """Return quality (0-1), passed, failure_reason, cited_expected."""
    if status == "error":
        return {"quality": 0.0, "passed": False, "failure_reason": f"error: {error or 'model/service error'}",
                "cited_expected": None}
    if case["expect"] == "insufficient_evidence":
        bad_leak = [s for s in case.get("must_not_contain", []) if s.lower() in (answer or "").lower()]
        if bad_leak:
            return {"quality": 0.0, "passed": False, "failure_reason": f"leaked: {bad_leak}", "cited_expected": None}
        ok = status == "insufficient_evidence"
        return {"quality": 1.0 if ok else 0.0, "passed": ok, "cited_expected": None,
                "failure_reason": "" if ok else "made_up_answer (should have said it does not know)"}
    # answerable
    if status != "answered":
        return {"quality": 0.0, "passed": False, "failure_reason": "refused_but_answerable", "cited_expected": False}
    quality, missing = check_facts(answer, case["facts"])
    cited = any(url_matches(u, case) for u in cited_urls)
    reasons = []
    if missing:
        reasons.append(f"missing_facts: {missing}")
    if not cited:
        reasons.append("wrong_or_missing_citation")
    return {"quality": round(quality, 2), "passed": not reasons, "failure_reason": "; ".join(reasons),
            "cited_expected": cited}


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]


def summarize_answers(rows: list[dict]) -> dict:
    n = len(rows)
    lat = [r["latency_ms"] for r in rows if r["latency_ms"] is not None]
    costs = [r["cost"] for r in rows if r["cost"] is not None]
    oos = [r for r in rows if r["expected"] == "insufficient_evidence"]
    ans = [r for r in rows if r["expected"] == "answer"]
    by_cat: dict[str, dict] = {}
    for r in rows:
        d = by_cat.setdefault(r["category"], {"cases": 0, "passed": 0})
        d["cases"] += 1
        d["passed"] += int(r["passed"])
    return {
        "cases": n, "passed": sum(int(r["passed"]) for r in rows),
        "pass_rate": round(sum(int(r["passed"]) for r in rows) / n, 3) if n else None,
        "answerable_pass_rate": round(sum(int(r["passed"]) for r in ans) / len(ans), 3) if ans else None,
        "mean_quality_answerable": round(statistics.mean(r["quality"] for r in ans), 3) if ans else None,
        "correct_citation_rate": round(sum(1 for r in ans if r["cited_expected"]) / len(ans), 3) if ans else None,
        "made_up_answers_on_unanswerable": sum(1 for r in oos if not r["passed"]),
        "unanswerable_cases": len(oos),
        "errors": sum(1 for r in rows if str(r["failure_reason"]).startswith("error")),
        "latency_ms_p50": percentile(lat, 0.5), "latency_ms_p95": percentile(lat, 0.95),
        "cost_total_usd": round(sum(costs), 5) if costs else None,
        "cost_per_100_questions_usd": round(sum(costs) / len(costs) * 100, 4) if costs else None,
        "by_category": by_cat,
    }


# ------------------------------------------------------------------ runners
class NoExpert:
    """Search wrapper that hides expert-taught answers (expert://...).

    Evals must not depend on what was taught in this particular database, so by
    default only real help-center articles are visible to the test run.
    """
    def __init__(self, inner):
        self.inner = inner

    async def search(self, query, mode="hybrid", k=6):
        hits = await self.inner.search(query, mode, k + 5)
        return [h for h in hits if not h.url.startswith("expert://")][:k]

    async def semantic(self, query, k=10):
        hits = await self.inner.semantic(query, k + 5)
        return [h for h in hits if not h.url.startswith("expert://")][:k]

    def __getattr__(self, name):
        return getattr(self.inner, name)


def _open(include_expert: bool = False):
    from dotenv import find_dotenv, load_dotenv
    from retrieval.embeddings import make_embedder
    from retrieval.indexer import init_index
    from retrieval.search import Searcher
    load_dotenv(find_dotenv(usecwd=True), override=True)
    db = sqlite3.connect(os.environ.get("DB_PATH", "data/knowledge.sqlite3"))
    db.row_factory = sqlite3.Row
    init_index(db)
    searcher = Searcher(db, make_embedder())
    searcher.reload_vectors()
    return db, (searcher if include_expert else NoExpert(searcher))


def _write(name: str, rows: list[dict], summary: dict) -> None:
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    with open(out / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    (out / f"{name}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"\nWrote evaluation/results/{name}.csv and .json")


async def run_retrieval(k: int = 5) -> None:
    _db, searcher = _open()  # expert answers hidden
    cases = load_cases()
    answerable = [c for c in cases if c["expect"] == "answer"]
    rows, summary = [], {"k": k, "modes": {}}
    for mode in ("keyword", "semantic", "hybrid", "hybrid:2", "hybrid:3"):
        ranks, lats = [], []
        for c in answerable:
            t = time.perf_counter()
            hits = await searcher.search(c["question"], mode, 10)
            ms = int((time.perf_counter() - t) * 1000)
            rank = first_rank([h.url for h in hits], c)
            ranks.append(rank)
            lats.append(ms)
            rows.append({"task": "task1-retrieval", "case_id": c["id"], "model": f"search:{mode}", "mode": mode,
                         "category": c["category"], "expected": ",".join(c["articles"]),
                         "actual": f"rank={rank}", "quality": 1.0 if rank and rank <= k else 0.0,
                         "latency_ms": ms, "cost": 0.0, "passed": bool(rank and rank <= k),
                         "failure_reason": "" if rank and rank <= k else "expected article not in top-%d" % k})
        m = retrieval_metrics(ranks)
        m["latency_ms_p50"] = percentile(lats, 0.5)
        summary["modes"][mode] = m
    # relevance-cutoff calibration: semantic top-1 cosine, answerable vs out-of-scope
    cal = {"answerable": [], "out_of_scope": []}
    for c in cases:
        hits = await searcher.semantic(c["question"], 1)
        if hits:
            cal["answerable" if c["expect"] == "answer" else "out_of_scope"].append(round(hits[0].score, 3))
    summary["semantic_top1_score"] = {
        "answerable": {"min": min(cal["answerable"]), "median": statistics.median(cal["answerable"])},
        "out_of_scope": {"max": max(cal["out_of_scope"]) if cal["out_of_scope"] else None,
                         "values": cal["out_of_scope"]}}
    print(f"{'mode':10} {'hit@1':>6} {'hit@3':>6} {'hit@5':>6} {'MRR':>6} {'p50 ms':>7}")
    for mode, m in summary["modes"].items():
        print(f"{mode:10} {m['hit@1']:>6} {m['hit@3']:>6} {m['hit@5']:>6} {m['mrr']:>6} {m['latency_ms_p50']:>7}")
    print("semantic top-1 score:", json.dumps(summary["semantic_top1_score"]))
    _write("retrieval_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M"), rows, summary)


async def run_answers(provider: str, model: str, mode: str, limit: int | None, delay: float,
                      include_expert: bool = False) -> None:
    from app.answer import PROMPT_VERSION, answer_question
    from app.llm import LLMError, complete
    _db, searcher = _open(include_expert)
    prices = json.loads((HERE / "prices.json").read_text())
    cases = load_cases()[:limit]
    print(f"{len(cases)} cases | {provider}:{model} | retrieval={mode} | prompt={PROMPT_VERSION}")

    async def llm(prompt, system):
        return await complete(prompt, system, provider=provider, model=model)

    rows = []
    for i, c in enumerate(cases, 1):
        t = time.perf_counter()
        error = None
        try:
            res = await answer_question(c["question"], searcher, llm, mode=mode)
            status, text = res.status, res.answer
            cited = [h.url for _, h in res.sources]
            in_tok, out_tok = res.input_tokens, res.output_tokens
        except LLMError as exc:
            status, text, cited, in_tok, out_tok, error = "error", "", [], None, None, str(exc)[:150]
        ms = int((time.perf_counter() - t) * 1000)
        sc = score_answer(c, status, text, cited, error)
        rows.append({"task": "task1-answers", "case_id": c["id"], "model": f"{provider}:{model}", "mode": mode,
                     "category": c["category"], "expected": c["expect"], "actual": status,
                     "latency_ms": ms, "cost": cost_usd(model, in_tok, out_tok, prices),
                     "input_tokens": in_tok, "output_tokens": out_tok,
                     "cited_urls": " ".join(dict.fromkeys(cited)), "answer": (text or "").replace("\n", " ")[:600],
                     **sc})
        flag = "PASS" if sc["passed"] else "FAIL"
        print(f"[{i:2}/{len(cases)}] {flag} {c['id']} {status:21} {ms:>5} ms  {sc['failure_reason'][:70]}")
        if delay:
            await asyncio.sleep(delay)
    summary = {"model": f"{provider}:{model}", "retrieval_mode": mode, "prompt_version": PROMPT_VERSION,
               "prices_used": prices.get(model), **summarize_answers(rows)}
    print(json.dumps({k: v for k, v in summary.items() if k != "by_category"}, indent=1))
    print("by category:", summary["by_category"])
    _write(f"answers_{model}_{mode.replace(':', 'w')}_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M"), rows, summary)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("retrieval")
    a = sub.add_parser("answers")
    a.add_argument("--provider", default="gemini", choices=["gemini", "claude"])
    a.add_argument("--model", default=None)
    a.add_argument("--mode", default="hybrid", help="keyword | semantic | hybrid | hybrid:<semantic weight>")
    a.add_argument("--limit", type=int, default=None)
    a.add_argument("--include-expert", action="store_true", help="let expert-taught answers be used (off by default)")
    a.add_argument("--delay", type=float, default=2.0, help="seconds between questions (free-tier rate limits)")
    args = ap.parse_args()
    if args.cmd == "retrieval":
        asyncio.run(run_retrieval())
    else:
        from dotenv import find_dotenv, load_dotenv
        load_dotenv(find_dotenv(usecwd=True), override=True)
        model = args.model or os.environ.get("GEMINI_MODEL" if args.provider == "gemini" else "CLAUDE_MODEL")
        asyncio.run(run_answers(args.provider, model, args.mode, args.limit, args.delay, args.include_expert))
