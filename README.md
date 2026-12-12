# AI Tech Consultant

Three connected tools for the Brilliant Directions help center, built for the Business Labs AI Engineer Intern assignment.

| Folder | Language | What it does |
|---|---|---|
| `task1-knowledge-brain/` | Python | Crawls the help center, answers questions with citations, says "not enough evidence" when it does not know, and sends those questions to a human expert whose answer goes back into memory. |
| `task2-inbox-agent/` | TypeScript | Reads customer emails, asks Task 1, drafts replies for a human to approve, edit or reject, and may auto-send after 20 unedited drafts of one kind. |
| `task3-scope-agent/` | Python | Turns a meeting transcript into a scope of work, hour estimates and a client proposal with five agents, and shows what changed since the approved version. |

Tasks 2 and 3 call Task 1 over HTTP (`http://localhost:8000`).

## Run it

You need Python 3.11+, Node 22+, and a model key in `.env` (copy `.env.example`; never commit `.env`).

```
powershell -ExecutionPolicy Bypass -File .\run.ps1
```

This installs, runs all tests, starts Task 1 (port 8000) and Task 2 (port 3000), and runs a Task 3 demo (meeting, approval, follow-up, diff). Steps one at a time: `-Action setup | test | start | demo | stop`. The demo calls the model about 15 times, so on the free Gemini tier run it when your daily quota is fresh. `run.ps1` was written for Windows PowerShell; it has not been run on macOS or Linux. Each task folder has its own commands (Task 3: `task3-scope-agent/README.md`).

Model settings in `.env`: `LLM_PROVIDER` (`gemini`, `claude` or `nvidia`), `GEMINI_MODEL`, `CLAUDE_MODEL`. Evaluations: `run_checks.ps1` (Task 1), `task2-inbox-agent\check.ps1 -Eval dev`, `task3-scope-agent\check.ps1 -Eval`.

## Status (honest)

- All tests pass: Task 1 68, Task 2 53, Task 3 16.
- Measured on two Gemini models. **Claude was not measured** (no API credit). See `EVALS.md` for every number, `DESIGN.md` for how it works and what is unfinished, `AI_LOG.md` for how AI was used.
- Not done: Docker run (a Dockerfile exists, untested), most screenshots, a web page for Task 3 approvals.
