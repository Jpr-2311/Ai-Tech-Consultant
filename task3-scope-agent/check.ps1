# Task 3 checks.   powershell -ExecutionPolicy Bypass -File D:\ai-tech-consultant\task3-scope-agent\check.ps1 [-Eval] [-Label NAME] [-Models "default=claude:claude-haiku-5-5"]
#   no flag : runs the unit tests only (no model calls, no quota used)
#   -Eval   : also runs the full evaluation with real models. The Task 1 server must be running (port 8000).
# Output is saved to evals\results\last_run.txt so Claude can read it.
param([switch]$Eval, [string]$Label = "", [string]$Models = "")

Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)
$venv = Join-Path (Split-Path -Parent $PWD) ".venv\Scripts\Activate.ps1"
if (Test-Path $venv) { & $venv }
$log = "evals\results\last_run.txt"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
"Run started $(Get-Date -Format s)" | Out-File $log -Encoding utf8

function Step([string]$title, [scriptblock]$cmd) {
    "`n===== $title =====" | Tee-Object -FilePath $log -Append
    & $cmd 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append
}

Step "python" { python --version }
Step "install requirements" { python -m pip install -q -r requirements.txt; "pip exit code: $LASTEXITCODE" }
Step "unit tests" { python -m pytest tests -q }
if ($Eval) {
    $extra = @()
    if ($Label) { $extra += @("--label", $Label) }
    if ($Models) { $extra += @("--models", $Models) }
    Step "evaluation" { python -u -m evals.run_eval @extra }
}
"`nDone $(Get-Date -Format s). Tell Claude: finished." | Tee-Object -FilePath $log -Append
