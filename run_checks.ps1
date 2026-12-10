# One command to check everything. Run from anywhere:
#     powershell -ExecutionPolicy Bypass -File D:\ai-tech-consultant\run_checks.ps1
# Optional:  add  -SkipAnswers  to skip the Gemini evaluation (tests + retrieval only).
# Output is saved to task1-knowledge-brain\evaluation\results\last_run.txt so Claude can read it.
param([switch]$SkipAnswers)

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$proj = Join-Path $root "task1-knowledge-brain"
Set-Location $proj
& (Join-Path $proj ".venv\Scripts\Activate.ps1")

$log = Join-Path $proj "evaluation\results\last_run.txt"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
"Run started $(Get-Date -Format s)" | Out-File $log -Encoding utf8

function Step($title, $cmd) {
    "`n===== $title =====" | Tee-Object -FilePath $log -Append
    Invoke-Expression "$cmd 2>&1" | Tee-Object -FilePath $log -Append
}

Step "pytest"            "python -m pytest -q"
Step "retrieval eval"    "python -m evaluation.run_eval retrieval"
if (-not $SkipAnswers) {
    Step "answers eval (gemini)" "python -m evaluation.run_eval answers --provider gemini"
}
"`nDone $(Get-Date -Format s). Tell Claude: finished." | Tee-Object -FilePath $log -Append
