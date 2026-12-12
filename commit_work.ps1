# Commits today's work in four steps. Run from the repo root. It does NOT push.
#   powershell -ExecutionPolicy Bypass -File D:\ai-tech-consultant\commit_work.ps1
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)
$trailer1 = "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
$trailer2 = "Claude-Session: https://claude.ai/code/session_01GkaEWRFkTEiEjquxWwCJit"

# Safety: nothing secret may be tracked or staged
$bad = git ls-files | Select-String -Pattern '(^|/)\.env($|\.)|\.sqlite3?$|\.history' | Where-Object { $_ -notmatch '\.env\.example' }
if ($bad) { "STOP: secret-looking files are tracked:"; $bad; exit 1 }

function Commit($message, [string[]]$paths) {
    git add -- $paths
    $staged = git diff --cached --name-only
    if ($staged -match '(^|/)\.env($|\.)' -and $staged -notmatch '\.env\.example') { "STOP: a .env file is staged"; git reset -q; exit 1 }
    if (-not $staged) { "nothing to commit for: $message"; return }
    git commit -q -m $message -m $trailer1 -m $trailer2
    "committed: $message"
}

Commit "Task 3: meeting-to-scope agents, transcripts, 79-check evaluation" @("task3-scope-agent")
Commit "Task 1 and 2: NVIDIA provider, longer timeouts, prices checked, second-model eval results" @(
    "task1-knowledge-brain/app/llm.py", "task1-knowledge-brain/evaluation/prices.json",
    "task1-knowledge-brain/evaluation/results/answers_gemini-3.1-flash-lite_hybrid_20261212_1206.csv",
    "task1-knowledge-brain/evaluation/results/answers_gemini-3.1-flash-lite_hybrid_20261212_1206.json",
    "task2-inbox-agent/src", "task2-inbox-agent/evals/run.ts", "task2-inbox-agent/evals/results")
Commit "One-command launcher, helper scripts, root README" @("run.ps1", "README.md", ".gitignore", "list_gemini_models.ps1", "list_nvidia_models.ps1", "check_claude_key.ps1", "commit_work.ps1")
Commit "EVALS, DESIGN and AI_LOG drafts; evaluation log" @("EVALS.md", "DESIGN.md", "AI_LOG.md", "EVAL_LOG.md")

"`nLeft uncommitted on purpose (check this list):"
git status --short
"`nIf it looks right: git push"
