# Task 3: Meeting to Scope of Work

A team of five agents reads a client meeting transcript and produces a scope of work, hour estimates and a client proposal. Nothing reaches the client until a human approves it.

## Run it

Needs Python 3.11+, the Task 1 server running (`cd ../task1-knowledge-brain; python -m uvicorn app.main:app --port 8000`), and a model key in the root `.env` (`GEMINI_API_KEY`, or `ANTHROPIC_API_KEY` with `LLM_PROVIDER=claude`).

```
cd task3-scope-agent
pip install -r requirements.txt
python -m scope_agent run --project harbor --client "Harbor Trades Association" --transcript data/transcripts/t1_harbor_kickoff.txt
python -m scope_agent show --project harbor
python -m scope_agent approve --project harbor --version 1 --reviewer "Your name"
python -m scope_agent run --project harbor --transcript data/transcripts/t2_harbor_followup.txt
python -m scope_agent diff --project harbor --version 2
python -m scope_agent release --project harbor --version 1 --to client@example.org
python -m scope_agent audit
```

Checks: `powershell -File check.ps1` (15 unit tests). Add `-Eval -Label NAME` for the 79-check evaluation; results go to `evals/results/`.

## The team

| Agent | Job |
|---|---|
| Transcript Analyst | Pulls out requirements, constraints and exclusions. Every item carries a quote, and a quote not found in the transcript is dropped. Long transcripts are read in parts and merged. |
| Product Feasibility | Asks the Task 1 API whether the platform supports each feature. If the answer is "don't know", the item stays in scope and becomes an open question. |
| Scope | Writes scope items, out-of-scope items and open questions. Code checks that every requirement is covered. |
| Estimation | Gives low / likely / high hours per item. Code does the totals, contingency and price. |
| Proposal and Review | Writes the proposal and checks it. Blocking issues need a written override note to approve. |

## Follow-up meetings

The latest approved version is the baseline. A new meeting is compared with it and the diff lists added, modified, removed and out-of-scope items. Unchanged items keep their old wording and estimates.

## Data

`data/transcripts/`: three role-played meetings (Harbor kickoff, Harbor follow-up that changes it, Green Valley discovery). Each has a client budget and deadline.

## Known limits

- Approval is by command line only; "release" writes to a simulated outbox, not real email.
- Numbers for each model are in `../EVALS.md` (still being written). Same-model differences of 1 to 2 checks are noise.
