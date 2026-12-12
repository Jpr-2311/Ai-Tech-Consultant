# Lists model ids your NVIDIA key can see. Prints ids only, never the key.
#   powershell -ExecutionPolicy Bypass -File D:\ai-tech-consultant\list_nvidia_models.ps1
# Needs NVIDIA_API_KEY=... in .env
$envFile = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) ".env"
$line = Get-Content $envFile | Where-Object { $_ -match '^\s*NVIDIA_API_KEY\s*=' } | Select-Object -First 1
if (-not $line) { "NVIDIA_API_KEY not found in .env"; exit 1 }
$key = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'")
$log = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "nvidia_models.txt"
try {
    $r = Invoke-RestMethod -Uri "https://integrate.api.nvidia.com/v1/models" -Headers @{ "Authorization" = "Bearer $key" }
    $r.data | ForEach-Object { $_.id } | Where-Object { $_ -match 'llama|deepseek|qwen|nemotron|mistral|gpt-oss' -and $_ -notmatch 'embed|rerank|guard|vision|vl|reward|parse|safety' } | Sort-Object | Tee-Object -FilePath $log
} catch {
    "Request failed: $($_.Exception.Message)" | Tee-Object -FilePath $log
}
"`nDone. Tell Claude: finished." | Tee-Object -FilePath $log -Append
