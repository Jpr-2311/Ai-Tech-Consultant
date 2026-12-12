"""Smoke test: the evaluation harness runs end to end with a stand-in model and writes its result files."""
import json
import types

from evals import run_eval
from tests.fakes import ScriptedLLM, answered, fake_kb


def analyst(prompt):
    # one generic requirement per transcript, with a quote that really is in the transcript
    if "Green Valley" in prompt:
        reqs = [{"text": "Curated approval queue for new practitioners", "status": "active", "quote": "An approval queue in the admin, with approve and reject", "platform_check": True}]
        return {"requirements": reqs, "budget_usd": 12000, "weeks": 8}
    if "follow-up" in prompt:
        return {"requirements": [{"text": "Remove the events calendar", "status": "removed", "quote": "So please take the events calendar out entirely.", "platform_check": False},
                                 {"text": "Import 1,150 members", "kind": "content", "status": "active", "quote": "we have 1,150 members to import, not 812", "platform_check": False}],
                "budget_usd": 18000, "weeks": 12}
    return {"requirements": [{"text": "Directory search by trade, city and ZIP radius", "status": "active", "quote": "Search by trade, by city, and by ZIP with a radius", "platform_check": True},
                             {"text": "Events calendar with RSVP", "status": "active", "quote": "We want an events calendar on the site with RSVP", "platform_check": True}],
            "budget_usd": 18000, "weeks": 10}


def scope(prompt):
    data = json.loads(prompt.split("<input>")[1].split("</input>")[0])
    base = data["approved_baseline"]
    reqs = [r for r in data["requirements"] if r["status"] == "active"]
    items = list(base["items"]) if base else []
    have = {rid for i in items for rid in i["requirement_ids"]}
    removed = " ".join(r["text"].lower() for r in data["requirements"] if r["status"] == "removed")
    items = [i for i in items if not ("event" in removed and "event" in i["title"].lower())]
    for r in reqs:
        if r["id"] not in have:
            items.append({"id": f"S{len(items) + 1 + len(base['items'] if base else []):02d}", "title": r["text"][:40], "description": r["text"], "requirement_ids": [r["id"]], "acceptance": ["works"]})
    return {"items": items, "out_of_scope": [], "open_questions": [], "assumptions": []}


def estimator(prompt):
    ids = [i["item_id"] for i in json.loads(prompt.split("<items>")[1].split("</items>")[0])]
    return {"estimates": [{"item_id": i, "low": 4, "likely": 6, "high": 9, "assumptions": "x"} for i in ids]}


def test_harness_runs_end_to_end(tmp_path, monkeypatch):
    llm = ScriptedLLM(analyst=analyst, merge=lambda p: {"requirements": []}, scope=scope, estimator=estimator,
                      feasibility=lambda p: {"verdicts": []},
                      proposal=lambda p: {"summary": "A directory.", "blurbs": {}, "changes": ""}, reviewer=lambda p: {"issues": []})
    monkeypatch.setattr(run_eval, "ROOT", tmp_path)
    (tmp_path / "data" / "transcripts").mkdir(parents=True)
    (tmp_path / "evals").mkdir()
    for f in run_eval.TRANSCRIPTS.values():
        (tmp_path / "data" / "transcripts" / f).write_text((run_eval.ROOT.parent / "task3-scope-agent" / "data" / "transcripts" / f).read_text(encoding="utf-8") if False else open(f"data/transcripts/{f}", encoding="utf-8").read(), encoding="utf-8")
    (tmp_path / "evals" / "cases.json").write_text(open("evals/cases.json", encoding="utf-8").read(), encoding="utf-8")
    monkeypatch.setattr(run_eval, "Router", lambda s: llm)
    monkeypatch.setattr(run_eval, "KbClient", lambda *a, **k: fake_kb(default=answered("Supported by the platform.")))
    monkeypatch.setattr("sys.argv", ["run_eval", "--delay", "0", "--label", "smoke"])
    assert run_eval.main() == 0
    files = sorted((tmp_path / "evals" / "results").iterdir())
    assert len(files) == 3 and {f.suffix for f in files} == {".csv", ".json"}
    summary = json.loads(next(f for f in files if f.name.startswith("scope_") and f.suffix == ".json").read_text())
    assert summary["cases"] > 40 and summary["runsCrashed"] == 0 and summary["pipelineRuns"] == 5
