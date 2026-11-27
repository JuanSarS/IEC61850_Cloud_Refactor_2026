# IEC 61850 - Loki Live Throughput Monitor
# PowerShell 5.1+
# Uses AWS SSM Run Command without Session Manager Plugin.

[CmdletBinding()]
param(
    [ValidateRange(2,300)]
    [int]$RefreshSeconds = 5,

    [switch]$Once
)

$ErrorActionPreference = 'Stop'

$env:AWS_CLI_OUTPUT_ENCODING = 'UTF-8'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

# ==========================================================
# AWS CONFIGURATION
# ==========================================================

$stateFile = Join-Path $PSScriptRoot '.state.json'

if (-not (Test-Path $stateFile)) {
    throw 'Deployment state file not found.'
}

$state = Get-Content $stateFile -Raw | ConvertFrom-Json

$Profile = $state.Profile
$Region  = $state.Region
$Stack   = $state.Stack

. (Join-Path $PSScriptRoot 'ensure-auth.ps1')

Ensure-AwsSession -Profile $Profile -Region $Region

$awsFlags = @(
    '--profile', $Profile,
    '--region', $Region,
    '--no-cli-pager'
)

# ==========================================================
# DISCOVER CURRENT LOKI INSTANCE
# ==========================================================

$id = (
    & aws @awsFlags cloudformation describe-stacks `
        --stack-name $Stack `
        --query "Stacks[0].Outputs[?OutputKey=='LokiInstanceId'].OutputValue | [0]" `
        --output text |
        Out-String
).Trim()

if ($LASTEXITCODE -ne 0 -or $id -notmatch '^i-[a-f0-9]+$') {
    throw 'Could not discover Loki instance.'
}

Write-Host "Loki instance: $id" -ForegroundColor Cyan
Write-Host "AWS region: $Region"
Write-Host "Refresh interval: $RefreshSeconds seconds"

# ==========================================================
# REMOTE PYTHON QUERY
# ==========================================================

$remote = @'
set -e

cd /opt/iec61850/IEC61850_Cloud_Refactor_2026

python3 - <<'PY'

import json
import time
import base64
import urllib.request
import urllib.parse

cfg = {}

with open("config/consumers.env") as f:
    for line in f:
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.strip().split("=", 1)
            cfg[key] = value

auth = base64.b64encode(
    (cfg["LOKI_USER"] + ":" + cfg["LOKI_PASSWORD"]).encode()
).decode()

params = urllib.parse.urlencode({
    "query": '{app="iec_observer"}',
    "start": str(time.time_ns() - 60_000_000_000),
    "limit": 500,
    "direction": "backward"
})

url = (
    "http://127.0.0.1:3101/loki/api/v1/query_range?"
    + params
)

request = urllib.request.Request(
    url,
    headers={
        "Authorization": "Basic " + auth
    }
)

with urllib.request.urlopen(request, timeout=10) as response:
    data = json.load(response)

if data.get("status") != "success":
    raise RuntimeError("Loki did not return success")

latest = {}

for stream in data.get("data", {}).get("result", []):

    for ts, line in stream.get("values", []):

        try:
            item = json.loads(line)
            name = str(item["component"])
            ts = int(ts)

            if name not in latest or ts > latest[name][0]:
                latest[name] = (ts, item)

        except (ValueError, KeyError, TypeError):
            continue

rows = []
now_ns = time.time_ns()

for name, (ts, item) in sorted(latest.items()):

    age = max(0.0, (now_ns - ts) / 1e9)

    if age > 10:
        status = "STALE"
    elif item.get("active"):
        status = "ACTIVE"
    else:
        status = "INACTIVE"

    rows.append({
        "Component": name,
        "Role": item.get("role"),
        "Mode": item.get("mode"),
        "Status": status,
        "Samples_s": item.get("samples_per_s"),
        "Messages_s": item.get("kafka_messages_per_s"),
        "Acked_s": item.get("acked_samples_per_s"),
        "Batch": item.get("batch_size"),
        "Errors": item.get(
            "errors",
            item.get("delivery_errors")
        ),
        "Age_s": round(age, 2)
    })

# Return an object rather than a bare JSON array.
# This avoids PowerShell 5.1 array enumeration issues.

print(json.dumps({
    "rows": rows,
    "count": len(rows)
}, separators=(",", ":")))

PY
'@

# Normalize Windows line endings for Linux.

$remote = $remote.Replace("`r`n", "`n").Replace("`r", "`n")

# ==========================================================
# HELPER FUNCTIONS
# ==========================================================

function Format-Number {
    param($Value)

    if ($null -eq $Value) {
        return '-'
    }

    if ($Value -is [array]) {
        return '-'
    }

    try {
        return [Math]::Round([double]$Value, 2)
    }
    catch {
        return '-'
    }
}

function Invoke-LokiQuery {

    $file = [IO.Path]::GetTempFileName()

    try {

        $parameters = @{
            commands = @($remote)
            executionTimeout = @('30')
        } | ConvertTo-Json -Depth 5

        $parameters |
            Set-Content -LiteralPath $file -Encoding ascii

        $cmd = (
            & aws @awsFlags ssm send-command `
                --instance-ids $id `
                --document-name AWS-RunShellScript `
                --parameters "file://$file" `
                --query 'Command.CommandId' `
                --output text |
                Out-String
        ).Trim()

        if ($LASTEXITCODE -ne 0 -or -not $cmd) {
            throw 'SSM send-command failed.'
        }

    }
    finally {
        Remove-Item -LiteralPath $file -Force `
            -ErrorAction SilentlyContinue
    }

    $deadline = (Get-Date).AddSeconds(60)
    $result = $null

    do {

        Start-Sleep -Seconds 2

        $oldPreference = $ErrorActionPreference

        try {

            $ErrorActionPreference = 'Continue'

            $raw = & aws @awsFlags ssm get-command-invocation `
                --command-id $cmd `
                --instance-id $id `
                --output json 2>$null

            $rc = $LASTEXITCODE

        }
        finally {
            $ErrorActionPreference = $oldPreference
        }

        if ($rc -eq 0 -and $raw) {

            $result = ($raw | Out-String) |
                ConvertFrom-Json

            if ($result.Status -in @(
                'Success',
                'Failed',
                'Cancelled',
                'TimedOut'
            )) {
                break
            }
        }

    } while ((Get-Date) -lt $deadline)

    if ($null -eq $result) {
        throw 'No response received from AWS SSM.'
    }

    if ($result.Status -ne 'Success') {

        throw (
            "SSM status: $($result.Status)`n" +
            "$($result.StandardErrorContent)"
        )
    }

    $output = [string]$result.StandardOutputContent

    if ([string]::IsNullOrWhiteSpace($output)) {
        throw 'Loki returned empty output.'
    }

    return ($output | ConvertFrom-Json)
}

# ==========================================================
# LIVE MONITOR
# ==========================================================

$last = @{}

$expected = @(
    'consumer-storage',
    'consumer-clarke',
    'consumer-harmonics'
)

do {

    $queryError = $null

    try {

        $payload = Invoke-LokiQuery

        $now = (
            [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
        ) / 1000.0

        # Explicitly enumerate individual JSON records.

        foreach ($row in @($payload.rows)) {

            if ($null -eq $row) {
                continue
            }

            $name = [string]$row.Component

            if ([string]::IsNullOrWhiteSpace($name)) {
                continue
            }

            if ($null -eq $row.Age_s -or
                $row.Age_s -is [array]) {
                continue
            }

            $age = [double]$row.Age_s

            $last[$name] = @{
                Row      = $row
                Observed = $now - $age
            }
        }

    }
    catch {

        $queryError = $_.Exception.Message

        if ($Once) {
            throw
        }
    }

    $now = (
        [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    ) / 1000.0

    if (-not $Once) {
        Clear-Host
    }

    Write-Host ''
    Write-Host '==========================================================' `
        -ForegroundColor Cyan

    Write-Host ' IEC 61850 - LIVE THROUGHPUT MONITOR'

    Write-Host '==========================================================' `
        -ForegroundColor Cyan

    Write-Host "Loki instance : $id"
    Write-Host "AWS region    : $Region"
    Write-Host "UTC           : $([DateTime]::UtcNow.ToString('yyyy-MM-dd HH:mm:ss'))"
    Write-Host "Target        : 4800 samples/s"
    Write-Host ''

    if ($queryError) {
        Write-Warning $queryError
        Write-Warning 'Showing last available records.'
    }

    $names = @(
        $expected + @($last.Keys) |
        Sort-Object -Unique
    )

    $display = foreach ($name in $names) {

        if (-not $last.ContainsKey($name)) {

            [PSCustomObject]@{
                Component = $name
                Status    = 'NO DATA'
                Samples_s = '-'
                Msg_s     = '-'
                Acked_s   = '-'
                Batch     = '-'
                Errors    = '-'
                Age_s     = '-'
            }

            continue
        }

        $entry = $last[$name]
        $row = $entry.Row

        $age = [Math]::Round(
            [Math]::Max(0, $now - $entry.Observed),
            1
        )

        $status = [string]$row.Status

        if ($age -gt 10) {
            $status = 'STALE'
        }

        $batch = '-'

        if ($null -ne $row.Batch) {
            $batch = $row.Batch
        }

        $errors = '-'

        if ($null -ne $row.Errors) {
            $errors = $row.Errors
        }

        [PSCustomObject]@{
            Component = $name
            Status    = $status
            Samples_s = (Format-Number $row.Samples_s)
            Msg_s     = (Format-Number $row.Messages_s)
            Acked_s   = (Format-Number $row.Acked_s)
            Batch     = $batch
            Errors    = $errors
            Age_s     = $age
        }
    }

    $display | Format-Table -AutoSize

    Write-Host '----------------------------------------------------------'
    Write-Host 'ACTIVE   : Recent active observer'
    Write-Host 'INACTIVE : Observer reported inactive'
    Write-Host 'STALE    : Last event older than 10 seconds'
    Write-Host 'NO DATA  : No observer event received'
    Write-Host '----------------------------------------------------------'

    Write-Host "Refresh interval: $RefreshSeconds seconds"

    if (-not $Once) {
        Write-Host 'Press Ctrl+C to stop.'
        Start-Sleep -Seconds $RefreshSeconds
    }

} until ($Once)