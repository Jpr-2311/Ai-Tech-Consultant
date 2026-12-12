"""Command line: run a meeting, look at the draft, approve or reject it, send it.

  python -m scope_agent run --project harbor --client "Harbor Trades Association" --transcript data/transcripts/t1_harbor_kickoff.txt
  python -m scope_agent show --project harbor [--version 1]
  python -m scope_agent diff --project harbor --version 2
  python -m scope_agent approve --project harbor --version 1 --reviewer "Sam" [--note "why, if there are blocking issues"]
  python -m scope_agent release --project harbor --version 1 --to maya@example.org
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import Settings
from .kb import KbClient
from .llm import Router
from .pipeline import Deps, run_meeting
from .store import Store, StoreError


def _project_id(store: Store, name: str) -> int:
    row = store.db.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()
    if row is None:
        sys.exit(f"no project named '{name}'")
    return row["id"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scope_agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("--project", required=True); r.add_argument("--client"); r.add_argument("--transcript", required=True)
    for name in ("show", "diff", "approve", "reject", "release"):
        s = sub.add_parser(name); s.add_argument("--project", required=True); s.add_argument("--version", type=int)
        if name in ("approve", "reject"):
            s.add_argument("--reviewer", required=True); s.add_argument("--note")
        if name == "release":
            s.add_argument("--to", required=True); s.add_argument("--actor", default="human")
    sub.add_parser("audit")
    a = ap.parse_args(argv)

    settings = Settings()
    store = Store(settings.db_path)
    try:
        if a.cmd == "run":
            deps = Deps(Router(settings), KbClient(settings.kb_url, settings.kb_api_key), settings)
            n = run_meeting(store, a.project, a.client, Path(a.transcript).read_text(encoding="utf-8"), deps, log=print)
            v = store.version(_project_id(store, a.project), n)
            d = v["data"]
            print(f"\nVersion {n} saved as '{v['status']}'. Price (likely) ${d['totals']['price_likely']:,}; "
                  f"{len(d['scope']['items'])} items; {sum(1 for i in d['review']['issues'] if i['severity']=='blocking')} blocking issue(s).")
            for i in d["review"]["issues"]:
                print(f"  [{i['severity']}] {i['message']}")
            print("Next: python -m scope_agent show --project", a.project, "| approve with --reviewer NAME")
        elif a.cmd == "audit":
            for e in store.audit_log():
                print(e["ts"], e["actor"], e["action"], e["target"], json.dumps(e["detail"]))
        else:
            pid = _project_id(store, a.project)
            n = a.version or (store.latest(pid) or {}).get("n")
            if n is None:
                sys.exit("no versions yet")
            if a.cmd == "show":
                v = store.version(pid, n)
                print(f"# version {n} ({v['status']})\n"); print(v["data"]["proposal_md"])
            elif a.cmd == "diff":
                print(json.dumps(store.version(pid, n)["data"]["diff"], indent=2))
            elif a.cmd in ("approve", "reject"):
                store.decide(pid, n, approve=a.cmd == "approve", reviewer=a.reviewer, note=a.note)
                print(f"version {n} {a.cmd}d by {a.reviewer}")
            elif a.cmd == "release":
                store.release(pid, n, a.to, a.actor)
                print(f"version {n} written to the outbox for {a.to} (simulated send)")
    except StoreError as exc:
        sys.exit(f"refused: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
