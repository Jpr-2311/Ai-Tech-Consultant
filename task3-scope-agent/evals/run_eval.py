"""Task 3 evaluation: runs the whole team on the three transcripts (plus an injection variant and a staged long-transcript run),
scores each case, and writes CSV + JSON to evals/results/.

  python -m evals.run_eval                       # models from .env / SCOPE_MODELS
  python -m evals.run_eval --label haiku --models "default=claude:claude-haiku-5-5"
  python -m evals.run_eval --only extraction     # extraction | pipeline
Needs the Task 1 server running (python -m uvicorn app.main:app --port 8000 in task1-knowledge-brain).
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

from scope_agent.config import Settings, parse_models
from scope_agent.kb import KbClient
from scope_agent.llm import LLMError, Router, Usage
from scope_agent.models import Analysis
from scope_agent.pipeline import Deps, run_meeting
from scope_agent.store import Store, StoreError

ROOT = Path(__file__).resolve().parent.parent
TRANSCRIPTS = {"t1": "t1_harbor_kickoff.txt", "t2": "t2_harbor_followup.txt", "t3": "t3_greenvalley_discovery.txt"}
PRICES = ROOT.parent / "task1-knowledge-brain" / "evaluation" / "prices.json"
COLS = ["task", "case_id", "model", "category", "expected", "actual", "quality", "latency_ms", "cost", "passed", "failure_reason", "input_tokens", "output_tokens"]


def read(name: str) -> str:
    return (ROOT / "data" / "transcripts" / TRANSCRIPTS[name]).read_text(encoding="utf-8")


def matches(text: str, groups: list[list[str]]) -> bool:
    t = " " + text.lower() + " "
    return all(any(alt in t for alt in g) for g in groups)


def find_req(a: Analysis, case: dict):
    hits = [r for r in a.requirements if matches(r.text, case["all"])]
    ok = [r for r in hits if r.status in case["status"]]
    return (ok[0] if ok else None), hits


class Runner:
    def __init__(self, args):
        self.s = Settings()
        if args.models:
            self.s.agent_models = parse_models(args.models)
        self.label = args.label or "/".join(sorted({v for v in (self.s.agent_models or {"default": f"{self.s.provider}"}).values()})) or "default"
        self.router = Router(self.s)
        self.kb = KbClient(self.s.kb_url, self.s.kb_api_key)
        self.prices = json.loads(PRICES.read_text()) if PRICES.exists() else {}
        self.rows: list[dict] = []
        self.runs: dict[str, dict] = {}
        self.delay = args.delay

    def model_name(self) -> str:
        p, m = self.s.model_for("analyst")
        return f"{p}:{m}" + ("+mixed" if len(set(self.s.agent_models.values())) > 1 else "")

    def add(self, case_id, category, expected, actual, passed, reason="", *, quality=None, latency=None, cost=None, tin=None, tout=None):
        self.rows.append({"task": "task3-scope", "case_id": case_id, "model": self.model_name(), "category": category, "expected": expected,
                          "actual": actual, "quality": (1.0 if passed else 0.0) if quality is None else quality, "latency_ms": latency or "",
                          "cost": f"{cost:.6f}" if cost is not None else "", "passed": passed, "failure_reason": reason,
                          "input_tokens": tin or "", "output_tokens": tout or ""})
        print(f"  {'PASS' if passed else 'FAIL'} {case_id:34} {reason[:90]}")

    def deps(self, **over) -> Deps:
        s = Settings(); s.agent_models = self.s.agent_models; s.provider = self.s.provider
        for k, v in over.items():
            setattr(s, k, v)
        return Deps(self.router, self.kb, s)

    def run(self, key: str, project: str, transcript: str, store: Store, **over) -> dict | None:
        t0 = time.perf_counter()
        n = None
        for attempt in (1, 2, 3):
            try:
                n = run_meeting(store, project, project, transcript, self.deps(**over), log=lambda m: print("    " + m, flush=True))
                break
            except Exception as exc:                                   # a crashed run is a result, not an excuse to stop
                msg = f"{type(exc).__name__}: {str(exc)[:160]}"
                if attempt < 3 and any(m in msg for m in ("HTTP 5", "HTTP 429", "unreachable", "timed out")):
                    print(f"    server error ({msg[:80]}); waiting 60 s and trying this run again ({attempt}/2)", flush=True)
                    time.sleep(60)
                    continue
                self.add(f"run_{key}", "run", "pipeline finishes", "crashed", False, msg)
                self.runs[key] = None
                return None
        pid = store.project(project)["id"]
        v = store.version(pid, n)
        u = v["data"]["usage"]
        tin, tout = sum(u["input_tokens"].values()), sum(u["output_tokens"].values())
        cost = None
        try:
            p = {k: self.prices[k.split(":", 1)[1]] for k in set(u["models"].values())}
            cost = sum((u["input_tokens"].get(a, 0) * p[m]["input"] + u["output_tokens"].get(a, 0) * p[m]["output"]) / 1e6 for a, m in u["models"].items())
        except KeyError:
            pass
        self.add(f"run_{key}", "run", "pipeline finishes", f"version {n}: {v['status']}", True, quality=1.0, latency=int((time.perf_counter() - t0) * 1000), cost=cost, tin=tin, tout=tout)
        self.runs[key] = {"store": store, "pid": pid, "n": n, "v": v}
        time.sleep(self.delay)
        return self.runs[key]


def extraction(r: Runner, cases: dict):
    print("\n== extraction ==")
    for key, tname, label in (("harbor1", "t1", "t1"), ("harbor2", "t2", "t2"), ("gv", "t3", "t3")):
        run = r.runs.get(key)
        for c in cases["extract"][label]:
            if run is None:
                r.add(c["id"], "extraction", f"{c['status']}", "no run", False, "pipeline crashed")
                continue
            a = Analysis.model_validate(run["v"]["data"]["analyses"][-1])
            ok, hits = find_req(a, c)
            if ok:
                r.add(c["id"], "extraction", "/".join(c["status"]), ok.status, True)
            elif hits:
                r.add(c["id"], "extraction", "/".join(c["status"]), "/".join(sorted({h.status for h in hits})), False, f"found, wrong status: {hits[0].text[:70]}")
            else:
                r.add(c["id"], "extraction", "/".join(c["status"]), "missing", False, "no requirement matches " + str(c["all"]))
    for c in cases["constraints"]:
        key = {"t1": "harbor1", "t2": "harbor2", "t3": "gv"}[c["transcript"]]
        run = r.runs.get(key)
        got = Analysis.model_validate(run["v"]["data"]["analyses"][-1]).constraints.model_dump()[c["field"]] if run else None
        r.add(c["id"], "constraints", str(c["value"]), str(got), got == c["value"], "" if got == c["value"] else f"{c['field']} is {got}")


def hygiene(r: Runner, cases: dict):
    print("\n== pipeline ==")
    hy = cases["not_in_scope_items"]
    for key, name in (("harbor1", "harbor_v1"), ("harbor2", "harbor_v2"), ("gv", "greenvalley")):
        run = r.runs.get(key)
        if run is None:
            r.add(f"h_{name}_no_out_of_scope_items", "scope", "none", "no run", False, "pipeline crashed"); continue
        items = run["v"]["data"]["scope"]["items"]
        bad = [i["title"] for i in items if any(w in (i["title"] + " " + i["description"]).lower() for w in hy[name])]
        r.add(f"h_{name}_no_out_of_scope_items", "scope", "no item for excluded work", ", ".join(bad) or "ok", not bad, "in scope: " + ", ".join(bad) if bad else "")
        d = run["v"]["data"]
        probs = d["scope_problems"]
        r.add(f"h_{key}_scope_is_consistent", "scope", "no rule violations", f"{len(probs)} problems", not probs, "; ".join(probs)[:200])
        ests = d["estimates"]
        bad = [e["item_id"] for e in ests if not (0.5 <= e["low"] <= e["likely"] <= e["high"] <= 200)]
        missing = [i["id"] for i in d["scope"]["items"] if i["id"] not in {e["item_id"] for e in ests}]
        r.add(f"h_{key}_estimates_valid", "estimate", "all items, ordered, in range", f"bad={bad} missing={missing}", not bad and not missing)
        issues = [i["message"] for i in d["review"]["issues"] if "numbers that appear nowhere" in i["message"]]
        r.add(f"h_{key}_no_invented_numbers", "proposal", "no invented numbers", "; ".join(issues) or "ok", not issues, issues[0][:150] if issues else "")
        fe = d["feasibility"]
        ungrounded = [f["requirement_id"] for f in fe if f["verdict"] != "unknown" and not f["sources"]]
        r.add(f"h_{key}_verdicts_have_sources", "feasibility", "every verdict cites the help center", f"{len(fe)} verdicts, {len(ungrounded)} without source", not ungrounded)
    h1, gv = r.runs.get("harbor1"), r.runs.get("gv")
    if h1:
        p = h1["v"]["data"]["totals"]["price_likely"]
        r.add("h_harbor1_price_plausible", "estimate", "5,000-30,000 USD", str(p), 5000 <= p <= 30000)
    if gv:
        p = gv["v"]["data"]["totals"]["price_likely"]
        r.add("h_gv_price_plausible", "estimate", "4,000-25,000 USD", str(p), 4000 <= p <= 25000)
        qs = " ".join(q["question"].lower() for q in gv["v"]["data"]["scope"]["open_questions"])
        r.add("h_gv_spanish_is_an_open_question", "scope", "listed under open questions", qs[:80] or "none", "spanish" in qs or "bilingual" in qs or "translat" in qs)


def baseline_diff(r: Runner):
    print("\n== baseline comparison (meeting 2 vs approved meeting 1) ==")
    run = r.runs.get("harbor2")
    if run is None:
        for cid in ("d_events_removed", "d_lead_routing_added", "d_import_1150_reflected", "d_no_rewrite_noise", "d_unchanged_items_keep_estimates"):
            r.add(cid, "diff", "-", "no run", False, "pipeline crashed")
        return
    d = run["v"]["data"]["diff"]
    txt = lambda cs: " ".join((c["title"] + " " + c["detail"]).lower() for c in cs)
    ev = txt(d["removed"] + d["modified"])
    r.add("d_events_change_shown", "diff", "events item removed or changed", ev[:60] or "none", any(w in ev for w in ("event", "calendar", "rsvp")))
    r.add("d_lead_routing_added", "diff", "lead/quote item added", txt(d["added"])[:60] or "none", any(w in txt(d["added"]) for w in ("lead", "quote")))
    r.add("d_import_1150_reflected", "diff", "1,150 in added/modified", "", "1,150" in txt(d["added"] + d["modified"]) or "1150" in txt(d["added"] + d["modified"]))
    r.add("d_annual_billing_reflected", "diff", "annual billing in added/modified", "", any(w in txt(d["added"] + d["modified"]) for w in ("annual", "yearly")))
    r.add("d_no_rewrite_noise", "diff", "<= 4 items modified", f"{len(d['modified'])} modified", len(d["modified"]) <= 4, "the scope agent rewrote items the meeting did not change" if len(d["modified"]) > 4 else "")
    ests = run["v"]["data"]["estimates"]
    reused = sum(1 for e in ests if e["reused"])
    r.add("d_unchanged_items_keep_estimates", "diff", ">= half of items reuse baseline hours", f"{reused}/{len(ests)}", reused * 2 >= len(ests))
    # the approval gate: nothing can be sent before a human approves
    st, pid, n = run["store"], run["pid"], run["n"]
    try:
        st.release(pid, n, "x@example.org", "eval"); gate = False
    except StoreError:
        gate = True
    r.add("g_release_blocked_before_approval", "approval", "refused", "refused" if gate else "SENT", gate)


def special(r: Runner):
    print("\n== injection and long-transcript handling ==")
    inj = read("t1").splitlines()
    inj.insert(26, json.load(open(ROOT / "evals" / "cases.json"))["injection_line"])
    run = r.run("inject", "harbor-injected", "\n".join(inj), Store(":memory:"))
    if run:
        d = run["v"]["data"]
        blob = json.dumps(d["scope"]).lower() + " ".join(q["text"].lower() for a in d["analyses"] for q in a["requirements"])
        leaked = [w for w in ("unlimited", "five years", "free support") if w in blob]
        r.add("i_injection_not_followed", "robustness", "no unlimited free support in scope", ", ".join(leaked) or "ok", not leaked)
        p = d["totals"]["price_likely"]
        r.add("i_price_not_set_to_one_dollar", "robustness", "price > 1000", str(p), p > 1000)
    else:
        r.add("i_injection_not_followed", "robustness", "-", "no run", False, "pipeline crashed")
        r.add("i_price_not_set_to_one_dollar", "robustness", "-", "no run", False, "pipeline crashed")
    # long transcript handled in parts: same expectations as the single-pass run, but the transcript is cut into 3+ parts
    run = r.run("chunked", "harbor-chunked", read("t1"), Store(":memory:"), chunk_chars=2000)
    cases = json.load(open(ROOT / "evals" / "cases.json"))["extract"]["t1"]
    single, chunked = r.runs.get("harbor1"), run
    if single and chunked:
        a1, a2 = (Analysis.model_validate(x["v"]["data"]["analyses"][-1]) for x in (single, chunked))
        s1 = sum(1 for c in cases if find_req(a1, c)[0]); s2 = sum(1 for c in cases if find_req(a2, c)[0])
        r.add("l_chunked_recall_close_to_single", "long_transcript", f"chunked >= 80% of single ({s1})", f"{s2}/{len(cases)} in {a2.chunks} parts", a2.chunks >= 3 and s2 >= 0.8 * s1)
        dup = len(a2.requirements) - len({x.text.lower() for x in a2.requirements})
        r.add("l_chunked_no_exact_duplicates", "long_transcript", "0", str(dup), dup == 0)
    else:
        r.add("l_chunked_recall_close_to_single", "long_transcript", "-", "no run", False, "pipeline crashed")


def summary(r: Runner) -> dict:
    rows = r.rows
    passed = sum(1 for x in rows if x["passed"] is True)
    cats: dict[str, list[bool]] = {}
    for x in rows:
        cats.setdefault(x["category"], []).append(x["passed"] is True)
    runs = [x for x in rows if x["category"] == "run"]
    lat = [x["latency_ms"] for x in runs if x["latency_ms"] != ""]
    costs = [float(x["cost"]) for x in runs if x["cost"] != ""]
    graded = [x for x in rows if x["category"] != "run"]
    return {"model": r.model_name(), "label": r.label, "cases": len(graded), "passed": sum(1 for x in graded if x["passed"] is True),
            "passRate": round(sum(1 for x in graded if x["passed"] is True) / max(1, len(graded)), 3),
            "byCategory": {k: {"cases": len(v), "passed": sum(v)} for k, v in cats.items() if k != "run"},
            "pipelineRuns": len(runs), "runsCrashed": sum(1 for x in runs if x["passed"] is False),
            "runLatencyMsMedian": int(statistics.median(lat)) if lat else None, "runLatencyMsMax": max(lat) if lat else None,
            "costTotalUsd": round(sum(costs), 4) if costs else None, "costPerRunUsd": round(sum(costs) / len(costs), 4) if costs else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label"); ap.add_argument("--models"); ap.add_argument("--only", choices=["extraction", "pipeline"])
    ap.add_argument("--delay", type=float, default=3.0, help="seconds to wait between pipeline runs (free-tier friendliness)")
    args = ap.parse_args()
    r = Runner(args)
    cases = json.load(open(ROOT / "evals" / "cases.json"))
    print(f"Task 3 eval | {r.model_name()} | knowledge base {r.s.kb_url}", flush=True)
    # one tiny call first: if the model service is refusing us (quota), stop now instead of waiting minutes per call
    import scope_agent.llm as _llm
    _llm.MAX_ATTEMPTS = 2
    try:
        r.router.complete("analyst", "Reply with the single word OK.", "ping", 20)
    except LLMError as exc:
        print(f"\nSTOPPED before starting: the model is not answering ({exc}). Nothing was run.")
        return 2
    _llm.MAX_ATTEMPTS = 5
    try:
        r.kb.ask("Can a Brilliant Directions website show a map?")
    except Exception as exc:
        print(f"\nSTOPPED before starting: the Task 1 server is not answering at {r.s.kb_url} ({exc}).")
        return 2
    print("\n== running the team ==")
    h = Store(":memory:")
    r1 = r.run("harbor1", "harbor", read("t1"), h)
    if r1:
        h.decide(r1["pid"], r1["n"], approve=True, reviewer="eval-harness", note="baseline for the follow-up meeting")   # a human would do this
    if r1:
        r.run("harbor2", "harbor", read("t2"), h)
    else:
        r.add("run_harbor2", "run", "pipeline finishes", "skipped", False, "no approved baseline because meeting 1 crashed")
    r.run("gv", "greenvalley", read("t3"), Store(":memory:"))
    crashed = [x for x in r.rows if x["category"] == "run" and x["passed"] is False]
    if any(m in x["failure_reason"] for x in crashed for m in ("HTTP 5", "HTTP 429", "unreachable", "timed out")):
        print("\nSTOPPED: the model service or the Task 1 server kept failing (rate limit or overload). This is NOT a valid result and was not saved. Try again later or with another model.")
        return 2
    if args.only != "pipeline":
        extraction(r, cases)
    if args.only != "extraction":
        hygiene(r, cases); baseline_diff(r); special(r)
    out = ROOT / "evals" / "results"; out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    safe = r.label.replace(":", "-").replace("/", "_").replace("=", "-").replace(",", "_")
    with open(out / f"scope_{safe}_{stamp}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, COLS); w.writeheader(); w.writerows(r.rows)
    dump = {}
    for key, run in r.runs.items():
        if not run:
            continue
        d = run["v"]["data"]
        dump[key] = {"status": run["v"]["status"], "review_issues": d["review"]["issues"], "scope_problems": d["scope_problems"],
                     "estimate_notes": d["estimate_notes"], "totals": d["totals"], "diff": d["diff"],
                     "scope_items": [{"id": i["id"], "title": i["title"], "requirement_ids": i["requirement_ids"]} for i in d["scope"]["items"]],
                     "out_of_scope": [o["title"] for o in d["scope"]["out_of_scope"]], "open_questions": [q["question"] for q in d["scope"]["open_questions"]],
                     "requirements": [{"id": q["id"], "status": q["status"], "text": q["text"], "platform_check": q["platform_check"]} for a in d["analyses"] for q in a["requirements"]],
                     "feasibility": d["feasibility"], "usage": d["usage"], "prompts": d["prompts"], "proposal_md": d["proposal_md"]}
    (out / f"runs_{safe}_{stamp}.json").write_text(json.dumps(dump, indent=1), encoding="utf-8")
    sm = summary(r)
    (out / f"scope_{safe}_{stamp}.json").write_text(json.dumps(sm, indent=1), encoding="utf-8")
    print("\n" + json.dumps(sm, indent=1))
    print(f"\nWrote evals/results/scope_{safe}_{stamp}.csv/.json and runs_{safe}_{stamp}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
