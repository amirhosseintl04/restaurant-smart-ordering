# Demo of the ordering flow without any LLM key (LLM_PROVIDER=stub): order with a suggestion,
# accepting it, a price question and an out-of-scope message, all through Kong.
#
#   Copy-Item .env.example .env            # once; placeholders only
#   powershell -File scripts/demo/demo.ps1  # builds and starts the stack, then runs the four steps
#
# Stop with: docker compose --env-file .env -f deploy/docker-compose.yml --profile services down -v
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..\..')
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$Utf8 = [System.Text.UTF8Encoding]::new($false)

if (-not (Test-Path .env)) { throw 'Missing .env: run  Copy-Item .env.example .env  first.' }

function Compose { docker compose --env-file .env -f deploy/docker-compose.yml --profile services @args }
function EnvValue($name) {
    $line = Get-Content .env -Encoding UTF8 | Where-Object { $_ -like "$name=*" } | Select-Object -First 1
    if ($line) { return $line.Substring($name.Length + 1) }
    return $null
}

$port = if ($env:KONG_PROXY_PORT) { $env:KONG_PROXY_PORT } else { EnvValue 'KONG_PROXY_PORT' }
if (-not $port) { $port = '8000' }
$base = "http://127.0.0.1:$port"
$apiKey = if ($env:GATEWAY_ADAPTER_API_KEY) { $env:GATEWAY_ADAPTER_API_KEY } else { EnvValue 'GATEWAY_ADAPTER_API_KEY' }
if (-not $apiKey) { $apiKey = 'replace-me' }
$run = [int][double]::Parse((Get-Date -UFormat %s))
$user = "demo-$run"
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) "demo-$run"
New-Item -ItemType Directory -Force $tmp | Out-Null

Write-Host '== Starting the stack (first build takes several minutes)'
Compose up -d --build --wait --wait-timeout 300
if ($LASTEXITCODE -ne 0) { throw 'compose up failed' }

Write-Host '== Loading the menu projection of tenant rest_42'
Compose exec -T conversation-svc python -m conversation_service.rebuild_projection --tenant rest_42
if ($LASTEXITCODE -ne 0) { throw 'projection rebuild failed' }

# Send one chat message; the body goes through a UTF-8 file so Persian text is never mangled.
function Send-Chat($step, [hashtable]$fields) {
    $body = [ordered]@{ channel = 'bale'; external_user_id = $user; message_id = "$run-$step" }
    foreach ($key in $fields.Keys) { $body[$key] = $fields[$key] }
    $file = Join-Path $tmp "$step.json"
    [System.IO.File]::WriteAllText($file, ($body | ConvertTo-Json -Compress), $Utf8)
    $raw = curl.exe -sS -X POST "$base/v1/chat/messages" `
        -H "apikey: $apiKey" -H 'Content-Type: application/json; charset=utf-8' `
        -H "X-Correlation-Id: demo-$run-$step" --data-binary "@$file"
    $response = $raw -join "`n"
    Write-Host ("customer: " + (($fields.Values | ForEach-Object { $_ }) -join ' '))
    Write-Host "response: $response`n"
    return ($response | ConvertFrom-Json)
}

Write-Host "`n== 1. Order with a suggestion"
$first = Send-Chat 'order' @{ text = 'دو تا همبر مرغ با یه نوشابه خانواده' }
if (-not $first.suggestion) { throw 'No suggestion in the reply; is the projection loaded?' }

Write-Host '== 2. Accept the suggestion (the new total comes from Order)'
Send-Chat 'accept' @{ action_id = 'accept_suggestion'; suggestion_id = $first.suggestion.suggestion_id } | Out-Null

Write-Host '== 3. Price question (answered from the menu)'
Send-Chat 'price' @{ text = 'سیب زمینی چنده؟' } | Out-Null

Write-Host '== 4. Out of scope'
Send-Chat 'away' @{ text = 'هوا چطوره؟' } | Out-Null

Write-Host '== Notification would_notify log lines'
Start-Sleep -Seconds 3
Compose logs --no-color notification-svc | Select-String 'would_notify' | Select-Object -Last 5
Remove-Item -Recurse -Force $tmp
