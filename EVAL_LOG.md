# Evaluation log (raw notes, real measured numbers only)

Written as results arrive, so EVALS.md can be built from it. Nothing here is estimated.
Model prices are list prices checked on 2026-12-11 (recheck before submitting). The free tier meant the real bill was $0.

## Task 1: Knowledge Brain (2026-12-10, gemini-3.5-flash-lite, answer_v2 + weighted hybrid search)
- 31 questions: 30 passed (96.8%). Answerable questions 96.3%. Citations correct 100%. Made-up answers on 4 unanswerable questions: 0. Identifier questions 4/4.
- Speed: median 2.2 s, 95th percentile 8.3 s. List-price cost about $0.075 per 100 questions.
- Retrieval (27 answerable questions): keyword top-1 0.593, semantic 0.852, weighted hybrid (default) 0.778 top-1 but 1.0 within top-3.
- Prompt answer_v1 to answer_v2: 25/27 to 26/27 (one case; weak evidence). Known failure kept: q07 (Stripe cancelled intents, "why" answer).

## Task 2: Inbox Agent (60 labelled emails: 45 dev, 15 held out, held-out emails never used to change anything)
| Run | Model | Prompts | Cases | Passed | Notes |
|---|---|---|---|---|---|
| Dev run 1 | gemini-3.5-flash-lite | triage_v1/draft_v1 | 45 | 29 (64.4%) | 4 pipeline failures (HTTP 429) |
| Dev run 2 | gemini-3.5-flash-lite | triage_v1/draft_v1 (+ rule flags) | 45 | 34 (75.6%) | 3 pipeline failures (HTTP 429) |
| Dev run 3 | gemini-3.5-flash-lite | triage_v2/draft_v1 | invalid | | daily quota ran out at email 28; discarded |
| Dev run 4 | gemini-3.1-flash-lite | triage_v2/draft_v1 | 45 | 35 (77.8%) | category 93.3%, risk recall 88.9%, guards 100%, 0 failures, median 15.0 s, p95 25.4 s, $0.058 per 100 emails |
| Held-out | gemini-3.1-flash-lite | triage_v2/draft_v1 | 15 | 9 (60.0%) | category 93.3%, risk recall 80%, guards 100%, median 16.9 s, p95 24.8 s, $0.057 per 100 emails |

Changes between runs: rule-based "money"/"security" flags added (rules.ts); retry wait for HTTP 429 lengthened; triage prompt v1 to v2 (sharper definitions of commitment, security, account_access). Runs 1 to 4 are not a clean comparison of model or prompt (quota failures differ).
Held-out failures (6): 2 scoring problems (reply correct, test wanted an exact word or a code identifier: e04, e12), 3 missed risk flags on borderline labels (e32, e36, e44), 1 label that conflicts with the prompt (e52 thanks plus mild complaint).
15 emails is a small sample: roughly plus or minus 25 points.

## Task 3: Scope-of-work team (79 checks on 3 transcripts + injection variant + 4-part long-transcript run; model gemini-3.1-flash-lite for every agent)
| Run | Prompts | Passed | Notes |
|---|---|---|---|
| v1 (2026-12-11 11:40) | analyst_v1, scope_v1 | 72/79 (91.1%) | all 5 pipeline runs ended with blocking review issues; cost $0.0083 per run, median 114 s |
| v2 (2026-12-11 13:54) | analyst_v2, scope_v1 | 73/79 (92.4%) | extraction 41/45, scope 6/7, diff 5/6; cost $0.0080 per run, median 125 s, one run 739 s (rate-limit waits); all 5 runs again ended "needs_changes" |

Finding from the v2 saved details: when the help center could not confirm a requested feature (verdict "unknown"), scope_v1 dropped it from the scope and listed it only as an open question. Effects: events calendar missing from Harbor v1, so meeting 2 had nothing to remove (d_events_removed failed); 7 of 13 requested features missing from the Green Valley scope (price $5,123, under-quoted); the reviewer then reported "missing" items as blocking. Change: scope_v2 keeps unknown items in scope (flagged "being confirmed" and listed as open question, hours included); reviewer prompt narrowed to wrong/unsupported statements (completeness is checked in code).
Scoring-code fixes made after seeing v2 (not model tuning): keyword "priorit" instead of "priority" (y04); the Harbor v2 exclusion list no longer contains "event" because "Eventbrite" is a legitimate item.
Run-to-run variation is real: between v1 and v2 some cases flipped both ways (x13, d_lead_routing fixed; y04, z07 newly failed) with the same model.
Still failing in v2: x18 branding/domain not extracted, z02 approval emails (probably merged into the approval-queue item).

| v3 (2026-12-11 14:43) | analyst_v2, scope_v2, review_v2 | INVALID (45/73 shown) | 2 of 5 pipeline runs (Green Valley, injection) crashed on HTTP 503 (Google overloaded); not comparable, discarded as a result. Useful findings from the 3 completed runs: x18 branding now extracted; in meeting 2 the scope agent rewrote 8 unchanged items (rewrite noise, d_no_rewrite_noise failed); the analyst skipped re-confirmed exclusions (native app, reviews) in meeting 2 |
Changes after v3: lock_unchanged() restores baseline wording for items citing the same requirements (code rule); analyst_v3 lists re-confirmed exclusions; eval retries a crashed run twice and refuses to save results polluted by server errors; check d_events_removed became d_events_change_shown (an events item turned into an Eventbrite link is a "modified" item, not "removed"); harbor_v2 exclusion list no longer contains "calendar"/"rsvp" (a scope item may mention them while saying they were removed).

| v4 (2026-12-12 13:51) | analyst_v3, scope_v2, est_v2, proposal_v1, review_v2 + lock_unchanged | 75/79 (94.9%) | VALID: 0 of 5 runs crashed. extraction 44/45, constraints 5/5, scope 5/7, diff 5/6, others all passed. Cost $0.0087 per run ($0.044 total), median 60 s, max 87 s |
v4 failures (4): z02 approval emails not extracted (real miss); d_events_change_shown (real bug: client removed the events calendar in meeting 2, the model kept "Events Calendar" in scope and the diff showed nothing removed; the reviewer caught it, run ended "needs_changes"); h_harbor_v1/v2_no_out_of_scope_items (test bug: the keyword "rating" matched "migrating"; keyword changed to " rating").
Changes after v4: validate() now flags a scope item whose title matches a requirement the client removed, which triggers the existing repair retry (unit test added, not yet measured in an eval run).

Task 3 on gemini-3.5-flash-lite (2026-12-11 15:27, before the thinking-token fix): INVALID. 24/67 checks; both Harbor runs crashed at the scope step ("model gave unusable output twice"). Likely cause: hidden thinking tokens used up the output limit. Fix: +4096 output headroom for Gemini and thinking tokens counted in cost. Not yet re-run on this model.
Task 3 on gemini-3.5-flash (2026-12-11 16:25): INVALID, stopped by HTTP 429 after 1 passing run (Harbor meeting 1).
Task 3 on NVIDIA mistralai/mistral-large-4-1t-a52b (2026-12-12 16:5x): FAILED, not a valid score. First attempt: timeouts at 90 s per call. Second attempt (300 s timeout): the analyst got a reply with no JSON twice, so Harbor meeting 1 crashed. Model retires about 2026-12-15. Not used further.

Task 2 dev, second model (2026-12-12 17:19): gemini-3.5-flash-lite, triage_v2/draft_v1, same 45 emails and prompts as dev run 4.
| Model | Passed | Category | Risk recall | Guards | Failures | p50 | p95 | Cost per 100 emails |
|---|---|---|---|---|---|---|---|---|
| gemini-3.1-flash-lite (run 4) | 35/45 (77.8%) | 93.3% | 88.9% | 100% | 0 | 15.0 s | 25.4 s | $0.058 |
| gemini-3.5-flash-lite | 40/45 (88.9%) | 95.6% | 95.6% | 100% | 0 | 2.8 s | 33.3 s | $0.081 |
3.5-flash-lite failures (5): e13 missing facts (enhanced hosting / forever free); e29 category how_to, expected cancellation; e37 and e46 missed risk "money"; e39 category how_to, expected feature_request.
Caveats: 45 emails, so a 5-email gap is about 11 points and could partly be run-to-run variation; the two runs were on different days and both used triage_v2, which was written after seeing dev failures. Costs are list prices times measured tokens. 3.5-flash-lite is faster at the median but has the longer slow tail (p95 33 s, from retry waits).

Task 2 hold-out, second model (2026-12-12 17:25, run once, no prompt changes): gemini-3.5-flash-lite, triage_v2/draft_v1, 15 emails.
| Model | Passed | Category | Risk recall | Guards | Failures | p50 | p95 | Cost per 100 emails |
|---|---|---|---|---|---|---|---|---|
| gemini-3.1-flash-lite | 9/15 (60.0%) | 93.3% | 80% | 100% | 0 | 16.9 s | 24.8 s | $0.057 |
| gemini-3.5-flash-lite | 10/15 (66.7%) | 93.3% | 80% | 100% | 0 | 2.6 s | 34.0 s | $0.080 |
3.5-flash-lite failures (5): e04 (reply fine; test wanted the identifier protect_login_from_iframe: scoring problem), e32 missed money, e36 and e44 missed commitment, e52 labelled complaint but classed spam_other (label conflicts with the prompt). Same five as the 3.1 run except that e12 now passes. One email is 6.7 points, so the 1-email gap between models is not evidence of a difference; hold-out quality is about equal. Dev and hold-out together: 3.5-flash-lite 50/60 (83.3%), 3.1-flash-lite 44/60 (73.3%).

Task 3, second model (2026-12-12 17:31): gemini-3.5-flash-lite, same prompts as v4, after the thinking-token fix. VALID, 0 of 5 runs crashed.
| Model | Passed | Cost per run | Median run | Max run |
|---|---|---|---|---|
| gemini-3.1-flash-lite (v4) | 75/79 (94.9%) | $0.0087 | 60 s | 87 s |
| gemini-3.5-flash-lite | 72/79 (91.1%) | $0.0154 | 51 s | 87 s |
3.5-flash-lite failures (7): y01 (the analyst filed "Remove the events calendar" as out_of_scope, not removed); z10 blog, z15 import 180 members and z16 claim invitations not extracted (2 statements also dropped because the quote was not in the transcript); d_events_change_shown (same cause as y01: the events item stayed in scope, nothing shown as removed; the reviewer caught it); d_import_1150_reflected; h_gv_spanish_is_an_open_question.
Difference of 3 checks between models is within same-model run-to-run variation (v1 to v4 on one model moved 72 to 75). 3.1-flash-lite is cheaper (about 44% less per run) and scored slightly higher; 3.5-flash-lite is slightly faster.
Fix after this run: the removed-item check in validate() only looked at status "removed", so it never fired here. It now also treats a requirement that starts with remove/take out/drop/delete/cancel and is filed as out_of_scope or deferred as a removal (unit test added, not yet measured).

Task 1 answers, second model (2026-12-12 17:36): gemini-3.1-flash-lite, answer_v2, hybrid retrieval, same 31 questions.
| Model | Passed | Answerable pass | Citations correct | Made-up answers (4 unanswerable) | p50 | p95 | Cost per 100 questions |
|---|---|---|---|---|---|---|---|
| gemini-3.5-flash-lite | 30/31 (96.8%) | 96.3% | 100% | 0 | 2.2 s | 8.3 s | $0.075 |
| gemini-3.1-flash-lite | 28/31 (90.3%) | 88.9% | 100% | 0 | 1.6 s | 3.5 s | $0.054 |
3.1-flash-lite failures (3): q04 missing fact "not receive email after cancellation"; q16 missing "maximum number of locations"; q30 missing "select language". Both models answered all 4 unanswerable questions with "not enough evidence" and cited correctly every time. Two questions of difference on 31 is small; 3.5 is more accurate here, 3.1 is faster and about 28% cheaper.
Summary of model choice so far (all Gemini free tier, list prices): Task 1 favours 3.5-flash-lite on accuracy; Task 2 dev favours 3.5-flash-lite (40 vs 35 of 45), hold-out about equal (10 vs 9 of 15); Task 3 favours 3.1-flash-lite slightly (75 vs 72 of 79, within noise) and is cheaper. No Claude measurement yet.
