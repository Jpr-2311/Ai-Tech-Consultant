# Lists the Gemini models your key can use for text. Prints model names only, never the key.
#   powershell -ExecutionPolicy Bypass -File D:\ai-tech-consultant\list_gemini_models.ps1
$envFile = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) ".env"
$line = Get-Content $envFile | Where-Object { $_ -match '^\s*GEMINI_API_KEY\s*=' } | Select-Object -First 1
if (-not $line) { "GEMINI_API_KEY not found in .env"; exit 1 }
$key = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'")
$log = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "gemini_models.txt"
try {
    $r = Invoke-RestMethod -Uri "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200" -Headers @{ "x-goog-api-key" = $key }
    $names = $r.models | Where-Object { $_.supportedGenerationMethods -contains "generateContent" } | ForEach-Object { $_.name -replace '^models/', '' } | Sort-Object
    $names | Tee-Object -FilePath $log
} catch {
    "Request failed: $($_.Exception.Message)" | Tee-Object -FilePath $log
}
"`nDone. Tell Claude: finished." | Tee-Object -FilePath $log -Append
