# Sends ONE tiny message to Anthropic's official API and prints the result. Never prints the key.
#   powershell -ExecutionPolicy Bypass -File D:\ai-tech-consultant\check_claude_key.ps1
$envFile = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) ".env"
$line = Get-Content $envFile | Where-Object { $_ -match '^\s*ANTHROPIC_API_KEY\s*=' } | Select-Object -First 1
if (-not $line) { "ANTHROPIC_API_KEY not found in .env"; exit 1 }
$key = ($line -split '=', 2)[1].Trim().Trim('"').Trim("'")
$mline = Get-Content $envFile | Where-Object { $_ -match '^\s*CLAUDE_MODEL\s*=' } | Select-Object -First 1
$model = if ($mline) { ($mline -split '=', 2)[1].Trim() } else { "claude-haiku-5-5" }
$body = @{ model = $model; max_tokens = 10; messages = @(@{ role = "user"; content = "Reply with OK" }) } | ConvertTo-Json -Depth 5
try {
    $r = Invoke-RestMethod -Uri "https://api.anthropic.com/v1/messages" -Method Post -Body $body -ContentType "application/json" `
        -Headers @{ "x-api-key" = $key; "anthropic-version" = "2023-06-01" }
    "WORKS. Model asked: $model | model answering: $($r.model) | reply: $($r.content[0].text)"
} catch {
    $code = $_.Exception.Response.StatusCode.value__
    $msg = $_.ErrorDetails.Message
    "FAILED. HTTP $code"
    if ($msg) { $msg.Substring(0, [Math]::Min(300, $msg.Length)) }
}
