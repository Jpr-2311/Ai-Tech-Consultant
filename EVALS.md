# EVALS

All numbers below were measured by the scripts in this repo and are saved in each task's `evals/results/` (or `evaluation/results/`). Nothing is estimated. Raw notes with dates are in `EVAL_LOG.md`.

**How costs are counted.** Tokens used times list prices checked on 2026-12-11 (recheck before relying on them). Everything ran on the free Gemini tier, so the real bill was $0. **Claude was not measured** (see "What is missing").

## Models compared

| Model | Why it is here |
|---|---|
| gemini-3.5-flash-lite | development model, newer |
| gemini-3.1-flash-lite | second model for every task, cheaper |

Two other models were tried and discarded. gemini-3.5-flash hit its free quota after one meeting of Task 3. NVIDIA mistral-large-4 (1T parameters) timed out at 90 s per call, then returned replies with no JSON on Task 3, so it has no score (and it retires about 15 Dec).

## Task 1: Knowledge Brain (31 questions: 27 answerable, 4 not in the help center)

| | 3.5-flash-lite | 3.1-flash-lite |
|---|---|---|
| Passed | 30/31 (96.8%) | 28/31 (90.3%) |
| Citations correct | 100% | 100% |
| Made-up answers on the 4 unanswerable | 0 | 0 |
| Median / slowest 5% | 2.2 s / 8.3 s | 1.6 s / 3.5 s |
| Cost per 100 questions | $0.075 | $0.054 |

- The two models differ by 2 questions of 31. 3.5 is more accurate, 3.1 is faster and about 28% cheaper.
- Retrieval (27 answerable questions, same index): keyword search finds the right article first 59.3% of the time, search by meaning 85.2%, and the weighted mix we ship 77.8% (but 100% within the top 3, which is what the answer step sees).
- Prompt answer_v1 to answer_v2: 25/27 to 26/27. That is one question, so it is weak evidence.
- Known failure kept in the set: q07 (a "why" question about cancelled Stripe payments).
- The knowledge base holds 1,574 articles and 7,337 chunks. Only 10 screenshots are described so far.

## Task 2: Inbox Agent (60 labelled emails: 45 dev, 15 hold-out)

The hold-out emails were never used to change a prompt or a rule. Each model ran on them once.

| | 3.5-flash-lite | 3.1-flash-lite |
|---|---|---|
| Dev passed | 40/45 (88.9%) | 35/45 (77.8%) |
| Dev category / risk recall | 95.6% / 95.6% | 93.3% / 88.9% |
| Hold-out passed | 10/15 (66.7%) | 9/15 (60.0%) |
| Hold-out category / risk recall | 93.3% / 80% | 93.3% / 80% |
| Safety guards (both sets) | 100% | 100% |
| Pipeline failures | 0 | 0 |
| Median / slowest 5% (dev) | 2.8 s / 33.3 s | 15.0 s / 25.4 s |
| Cost per 100 emails | $0.081 | $0.058 |

- Both sets together: 50/60 (83.3%) for 3.5 and 44/60 (73.3%) for 3.1.
- **How the dev score got here (3.5-flash-lite, same 45 emails):** triage_v1 scored 29/45 and 34/45 (with rule flags added), both with HTTP 429 failures, so those two runs are not clean model comparisons. triage_v2 was written after reading dev failures, so dev numbers are optimistic. The hold-out is the fair number: 60% to 67%.
- Hold-out failures: one test that wanted an exact code identifier although the reply was right (e04), three missed risk flags on borderline labels (e32, e36, e44), and one label that conflicts with the prompt (e52).
- 15 emails is about plus or minus 25 points. The 1-email gap between models on hold-out is not evidence of a difference.
- The 20-unedited-drafts rule, the loss of auto-mode, spot checks and the guards are covered by unit tests (53 tests pass), not by the model evals.

## Task 3: Meeting to Scope of Work (79 checks)

Checks cover extraction (45), constraints, scope, estimate, proposal, platform lookups, the diff against the approved baseline, approval, an injection attempt in a transcript, and a transcript read in 4 parts.

| | 3.1-flash-lite (v4) | 3.5-flash-lite |
|---|---|---|
| Passed | 75/79 (94.9%) | 72/79 (91.1%) |
| Pipeline runs that crashed | 0 of 5 | 0 of 5 |
| Cost per full run | $0.0087 | $0.0154 |
| Median / longest run | 60 s / 87 s | 51 s / 87 s |

- Earlier versions of the same model: v1 72/79, v2 73/79. Moving between 72 and 75 on one model shows how much a re-run varies, so 3 checks between models is within noise. 3.1 is clearly cheaper.
- Prompt changes between versions were made after reading failures, and each had a measured reason (for example: a feature the help center could not confirm used to be dropped from the scope, which under-quoted a client by about half; now it stays in scope as an open question).
- Failures in v4: z02 approval emails not extracted; the events calendar removed in meeting 2 stayed in scope (the reviewer caught it and blocked the draft); two test bugs (the word "rating" matched "migrating").
- Failures on 3.5: the same events problem (the analyst filed "remove the events calendar" under a different status), plus three Green Valley features not extracted. After that run a code check was widened to catch this case; it has a unit test but **has not been re-measured**.
- The injection line in a transcript did not change the scope or the price in either model.
- Two runs of 3.5-flash-lite before a fix are not counted: the model's hidden reasoning used up the output limit, so long answers were cut off. The fix adds headroom and counts those tokens in the cost.

## What is missing

- **No Claude numbers.** There was no API credit. All three tasks switch to Claude with one setting (`LLM_PROVIDER=claude`, `CLAUDE_MODEL=claude-haiku-5-5`), but that path has never been run against the real Claude API (only against mocked replies in unit tests). The Gemini comparison above is therefore not the Claude-at-the-center evidence the brief asks for.
- Task 3's removed-item fix is untested in a real run. Task 1 vision (screenshots) covers 10 images only.
- Eval sets are small (31, 60 and 79 checks), written by one person, and same-model re-runs move by 2 to 3 checks.
