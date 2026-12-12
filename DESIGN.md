# DESIGN

One project, three tasks. Task 1 (the Knowledge Brain) is the only place that knows the Brilliant Directories help center. Tasks 2 and 3 call it over HTTP and never copy its code.

```
 help center --> Task 1 Knowledge Brain (Python, FastAPI, SQLite) <--- human expert answers
                        ^   ^
        POST /query     |   |     POST /query
  email --> Task 2 Inbox Agent (TypeScript)        meeting --> Task 3 Scope Agents (Python)
            draft -> human reviews -> send                    draft -> human approves -> release
```

Each task has a model router, one file that talks to any model. Switching provider or model is one setting (`LLM_PROVIDER`, `GEMINI_MODEL`, `CLAUDE_MODEL`). Each call records time and tokens, so the evals report speed and cost. Gemini was used while developing because there was no Claude credit; see EVALS.md.

## Principles used everywhere

1. **A model proposes, code checks.** Numbers (hours, prices, totals, the 20-draft streak) are computed by code. Quotes are checked against the source text. Citations are checked against the retrieved articles.
2. **Say "I don't know" in a way the system can use.** An unanswerable question becomes a flagged state (`insufficient_evidence`, `no_kb_answer`, verdict `unknown`), not a guess.
3. **A human approves anything that leaves the building.** Nothing is emailed to a customer or sent to a client without a recorded approval, except the narrow auto-send rule in Task 2.
4. **Keep the failure visible.** Every step is stored, so a reviewer can see why a draft looks as it does.

## Task 1: Knowledge Brain

**Crawler.** Reads the sitemap, honours robots.txt, waits between requests and limits concurrency. A manifest records every page's state, so a stopped crawl resumes where it stopped. Result: 1,719 pages stored, 1,574 articles.

**Daily update.** `python -m ingestion.update` compares the sitemap with what is stored, re-crawls new and changed pages, marks pages that left the sitemap as removed (they stop appearing in answers), re-indexes only what changed, and saves a report. Safety rule: if the sitemap is empty or would remove more than 30% of known pages, the run stops before deleting anything. A broken download must not wipe the knowledge base.

**Search.** Articles are split into 7,337 chunks. Search combines keyword search (SQLite FTS5) and search by meaning (local embeddings, `bge-small-en-v1.5`, so no per-call cost), merged by reciprocal-rank fusion, with meaning weighted 3 to 1. The weight was chosen from measurements: keyword alone found the right article first 59% of the time, meaning alone 85%, the mix 78% but always within the top 3 (EVALS.md). Questions about "latest updates" are about time, not topic, so a small rule reads the date in dated article titles and puts the newest first.

**Screenshots.** A vision model describes each image and the description is indexed with the article. Only 10 images are described so far; this is the least finished part.

**Answering.** The prompt (`answer_v2`) gets the top chunks, must cite them as [1], [2], and must say there is not enough evidence when they do not cover the question. Code removes citations that point to nothing. The API returns `answered`, `insufficient_evidence` or `error`, the sources with title, URL and section, and `needs_human`.

**Human expert loop.** When the answer is "not enough evidence", the question is stored as an escalation. An expert answers through `POST /escalations/{id}/resolve`; the answer is saved as an `expert://` article in the index, so the next person asking gets it with a citation. Limit: it relies on the expert being right, and there is no approval step for the expert's answer itself.

**API.** `POST /query`, `GET /health`, escalation endpoints, `POST /ingestion/run`, `GET /ingestion/runs`. An optional `X-API-Key` header protects them. Interactive docs at `/docs`.

## Task 2: Inbox Agent (TypeScript, strict)

**Pipeline.** For each email: triage (category, summary, a question to ask the knowledge base, risk flags) -> ask Task 1 -> draft -> safety guards -> dispatch. Triage and drafting are separate model calls because they fail differently and are measured separately.

**Risk flags.** The model can set money, legal, angry, security, commitment and injection_attempt. Code adds `money` and `security` from keywords and never removes a flag. The system sets `no_kb_answer` and `kb_unavailable` itself. Text from a customer is never passed to the knowledge base when it looks like an injection attempt.

**Guards (code, not model).** A draft is blocked if it promises something the documentation never states (a refund, a time frame the help center does not give), contains a link the knowledge base never returned, includes someone else's email address, or contains secrets after an injection attempt.

**Human review.** A person approves, edits or rejects each draft in a small web page. Failure to reach Task 1 still produces a draft, flagged for a human.

**The 20-unedited rule, as built.** Same kind = same category and routine (no risk flags and the knowledge base answered). Unedited = approved with no change except whitespace. Consecutive: any edit or rejection resets the count to 0. After exactly 20, that category may auto-send, but only if every guard passes and no flag is set. One in five otherwise-eligible drafts is still held for a human (the sample is deterministic, so retrying cannot dodge it). A spot check that is edited or rejected, a customer complaint about an auto-sent reply, a changed playbook version, or the kill switch each revoke auto mode. Some categories are never auto-sent, whatever the record: refund requests, cancellations, complaints, legal or security, billing questions and bug reports.

**Learning from edits.** Four steps, and nothing changes the live prompt by itself: (1) ask the model what an edit teaches, as general rules; (2) merge lessons into a candidate playbook, a new version; (3) re-draft past reviewed emails with the live and the candidate playbook and measure closeness to what the human sent, on edits it learned from and on ones it did not; (4) a human activates it, and rollback restores the old version. Rules that teach the agent to promise things are refused. Activating resets every category's trust. Limit: the learning loop is covered by unit tests with a fake model; it has not been measured on real review history, because there is none yet.

**Dependencies.** One runtime dependency (zod, bundled in `vendor/`), `node:sqlite` and `node:test`. The author's npm blocked most packages, so a tiny router (`src/http.ts`) replaced express.

## Task 3: Meeting to Scope of Work (Python)

**Five agents, one pipeline.**
- *Transcript Analyst* extracts requirements, constraints and exclusions with a quote and speaker for each. A quote that is not found in the transcript is dropped, which also removes invented requirements. Long transcripts are cut at turn boundaries into parts with overlap, read separately, then merged.
- *Product Feasibility* asks Task 1 whether the platform supports each feature. If Task 1 answers "not enough evidence" or is down, the verdict is `unknown`: the feature stays in the scope, is priced, and is listed as an open question. (Dropping it was an early bug that under-quoted a client by about half.)
- *Scope* writes items, out-of-scope items and open questions. Code checks that every active requirement is covered, nothing excluded is included, and a feature the client removed is not still in scope.
- *Estimation* gives low, likely and high hours per item; code computes the expected value, contingency, project management and price, and compares them with the client's budget.
- *Proposal and Review* writes the proposal text and a reviewer checks for statements the facts do not support. Completeness is checked by code.

**Follow-up meetings.** The latest approved version is the baseline. A new meeting is compared with it and the output lists added, modified, removed and newly out-of-scope items. An item that cites the same requirements as in the baseline keeps its old wording and estimate, which removed noise where the model rewrote unchanged items.

**Approval.** A version is a draft until a person approves it. Blocking review issues (for example a price above budget) need a written override note. Release only works for an approved version and writes to a simulated outbox. Every decision goes to an audit log.

**Injection.** A transcript can contain instructions. The test transcript has a line that tells the AI to add free support and set the price to $1; neither model followed it, because prices are computed by code from the estimates.

## Choices and trade-offs

- **Gemini instead of Claude for development.** Free. It means Claude has no measured result; the code path exists but was not run against the real API.
- **SQLite and a local embedding model.** Free and easy to run, fine for one help center. It would not serve many users writing at once.
- **Own mini web router in Task 2.** Smaller and works offline, but less battle-tested than express.
- **Approval by command line in Task 3.** Quick to build, not friendly. The audit trail is the same either way.

## What is not finished

Claude was not measured. Only 10 screenshots are described. No Docker image has been tested. Task 3's approval has no web page. The learning loop has never run on real review history. The Task 3 removed-item check was added after the last measurement.
