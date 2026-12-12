# One command for the whole project (Windows PowerShell). Run from the repo root:
#     powershell -ExecutionPolicy Bypass -File .\run.ps1            # setup + tests + start servers + Task 3 demo
# Or pick one step:   -Action setup | test | start | demo | stop
# Needs: Python 3.11+, Node 22+, and a .env in this folder (copy .env.example and add your key).
param([ValidateSet("all","setup","test","start","demo","stop")][string]$Action = "all")

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$t1 = Join-Path $root "task1-knowledge-brain"
$t2 = Join-Path $root "task2-inbox-agent"
$t3 = Join-Path $root "task3-scope-agent"
$venv = Join-Path $root ".venv"
$py = Join-Path $venv "Scripts\python.exe"
$pidFile = Join-Path $root ".servers.pid"

function Say($m) { Write-Host "`n===== $m =====" -ForegroundColor Cyan }

function Setup {
    Say "setup"
    if (-not (Test-Path (Join-Path $root ".env"))) { throw ".env is missing. Copy .env.example to .env and add your model key (never commit it)." }
    if (-not (Test-Path $py)) { python -m venv $venv }
    & $py -m pip install -q -r (Join-Path $t1 "requirements.txt") -r (Join-Path $t3 "requirements.txt")
    Push-Location $t2; npm install --no-audit --no-fund; Pop-Location
}

function Test {
    Say "tests"
    Push-Location $t1; & $py -m pytest -q; Pop-Location
    Push-Location $t2; npm test; Pop-Location
    Push-Location $t3; & $py -m pytest -q; Pop-Location
}

function Start-Servers {
    Say "start Task 1 (port 8000) and Task 2 (port 3000)"
    $a = Start-Process -FilePath $py -ArgumentList "-m","uvicorn","app.main:app","--port","8000" -WorkingDirectory $t1 -PassThru
    $b = Start-Process -FilePath "npm.cmd" -ArgumentList "start" -WorkingDirectory $t2 -PassThru
    "$($a.Id),$($b.Id)" | Set-Content $pidFile
    for ($i = 0; $i -lt 40; $i++) {
        try { Invoke-WebRequest -UseBasicParsing "http://localhost:8000/docs" -TimeoutSec 2 | Out-Null; Write-Host "Task 1 is up: http://localhost:8000/docs"; break } catch { Start-Sleep 2 }
    }
    Write-Host "Task 2 inbox agent: http://localhost:3000 (if the page does not open, check its window for errors)"
}

function Stop-Servers {
    Say "stop servers started by this script"
    if (Test-Path $pidFile) {
        foreach ($p in (Get-Content $pidFile).Split(",")) { Stop-Process -Id ([int]$p) -Force -ErrorAction SilentlyContinue }
        Remove-Item $pidFile
    } else { Write-Host "nothing to stop" }
}

function Demo {
    Say "Task 3 demo: meeting 1, approval, follow-up meeting, diff"
    $env:SCOPE_DB = Join-Path $t3 "data\demo.sqlite3"
    if (Test-Path $env:SCOPE_DB) { Remove-Item $env:SCOPE_DB }
    Push-Location $t3
    & $py -m scope_agent run --project harbor --client "Harbor Trades Association" --transcript data/transcripts/t1_harbor_kickoff.txt
    & $py -m scope_agent approve --project harbor --version 1 --reviewer "demo reviewer" --note "demo run: approved after reading the draft"
    & $py -m scope_agent run --project harbor --transcript data/transcripts/t2_harbor_followup.txt
    & $py -m scope_agent diff --project harbor --version 2
    Pop-Location
    Write-Host "`nVersion 2 is a draft and still needs a human to approve it before release."
}

switch ($Action) {
    "setup" { Setup }
    "test"  { Test }
    "start" { Start-Servers }
    "demo"  { Demo }
    "stop"  { Stop-Servers }
    "all"   { Setup; Test; Start-Servers; Demo }
}
