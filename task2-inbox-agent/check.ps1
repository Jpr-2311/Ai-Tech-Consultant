# One command to install, check and (optionally) evaluate Task 2.
#   powershell -ExecutionPolicy Bypass -File D:\ai-tech-consultant\task2-inbox-agent\check.ps1
#   add  -Eval dev      to also run the 45 development emails through the real model (Task 1 server must be running)
#   add  -Eval holdout  to run the 15 held-out emails
# Output is saved to evals\results\last_run.txt so Claude can read it.
param([string]$Eval = "")

Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)
$log = "evals\results\last_run.txt"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
"Run started $(Get-Date -Format s)" | Out-File $log -Encoding utf8

function Step([string]$title, [scriptblock]$cmd) {
    "`n===== $title =====" | Tee-Object -FilePath $log -Append
    & $cmd 2>&1 | ForEach-Object { "$_" } | Tee-Object -FilePath $log -Append
}

Step "node version" { node --version }
Step "install (no downloads needed: zod is bundled in vendor\zod)" { npm install; "npm exit code: $LASTEXITCODE" }
Step "tests" { npm test }
if ($Eval) { Step "email eval ($Eval)" { npm run eval -- --split $Eval } }
"`nDone $(Get-Date -Format s). Tell Claude: finished." | Tee-Object -FilePath $log -Append
