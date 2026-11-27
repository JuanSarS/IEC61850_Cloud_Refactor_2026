# Runs the actual monitor loop with AWS CLI doubles and a temporary project fixture.
$ErrorActionPreference='Stop'
$root = Split-Path $PSScriptRoot -Parent
$fixture = Join-Path $root ('.venv/monitor-test-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -Force -ItemType Directory -Path (Join-Path $fixture 'scripts'),(Join-Path $fixture 'deploy')
foreach ($name in 'loki_monitor','deployment-state','monitor-functions') {
    Copy-Item -LiteralPath (Join-Path $root "scripts/$name.ps1") -Destination (Join-Path $fixture 'scripts')
}
'function Ensure-AwsSession { param($Profile,$Region) }' | Set-Content -Encoding ascii -LiteralPath (Join-Path $fixture 'scripts/ensure-auth.ps1')
'{"Profile":"fixture","Region":"us-east-2","Stack":"fixture-monitor"}' |
    Set-Content -Encoding ascii -LiteralPath (Join-Path $fixture 'deploy/.state.json')
$env:TEMP = $fixture
$env:TMP = $fixture
$global:IECMonitorRoles = @('Kafka','Influx','Loki','Storage','Clarke','Harmonics','Interface')
function aws {
    $global:LASTEXITCODE=0
    if ($args -contains 'describe-stacks') {
        $outputs = for($i=0;$i -lt $global:IECMonitorRoles.Count;$i++) {
            @{OutputKey="$($global:IECMonitorRoles[$i])InstanceId";OutputValue="i-00$($i+1)"}
        }
        ConvertTo-Json -InputObject @($outputs) -Compress
        return
    }
    if ($args -contains 'send-command') {
        $arg = $args | Where-Object { $_ -like 'file://*' } | Select-Object -First 1
        $doc = Get-Content -LiteralPath $arg.Substring(7) -Raw | ConvertFrom-Json
        $kind = $doc.commands[0].Split(' ')[-1]
        if ($kind -notin @('activity','latency','lag','resources')) { throw 'Unexpected probe' }
        @{Command=@{CommandId=$kind}} | ConvertTo-Json -Compress
        return
    }
    if ($args -contains 'get-command-invocation') {
        $id = $args[[Array]::IndexOf($args,'--command-id') + 1]
        $now = [DateTimeOffset]::UtcNow
        $data = switch ($id) {
            'activity' {
                @{component='consumer-storage';role='consumer';active=$true;time_utc=$now.ToString('o');samples_processed=36;samples_persisted=36}
                @{component='consumer-clarke';role='consumer';active=$true;time_utc=$now.AddSeconds(-31).ToString('o');samples_per_s=4800}
                @{component='producer-fixture';role='producer';active=$false;time_utc=$now.ToString('o');samples_acked=480;acked_samples_per_s=48}
            }
            'latency' { @{consumer='storage';time_utc=$now.ToString('o');latency_ms=-2.25;origin='producer_kafka_enqueue'} }
            'lag' { @{consumer='storage';topic='data';partition=0;lag_messages=46;current_offset=100;log_end_offset=146} }
            'resources' { @{cpu_pct=4;ram_used_mib=64;ram_total_mib=512;disk_used_gib=5;disk_total_gib=20;disk_pct=25;load=@(.1,.2,.3);
                containers=@(@{name='iec-test';status='running';cpu='1%';memory='5MiB';oom=$false;exit=0;restarts=0})} }
        }
        $probe = @{status='ok';time_utc=$now.ToString('o');data=$data} | ConvertTo-Json -Depth 8 -Compress
        if ($id -in @('activity','latency','lag') -and $probe -notmatch '"data":\[') {
            $probe = @{status='ok';time_utc=$now.ToString('o');data=@($data)} | ConvertTo-Json -Depth 8 -Compress
        }
        @{Status='Success';StandardOutputContent=$probe} | ConvertTo-Json -Compress
        return
    }
    throw 'Unexpected call in read-only monitor fixture'
}
$file = Join-Path $fixture 'export.jsonl'
& (Join-Path $fixture 'scripts/loki_monitor.ps1') -Once -ExportPath $file
$e = Get-Content -LiteralPath $file -Raw | ConvertFrom-Json
$clarke = $e.activity | Where-Object Component -eq 'consumer-clarke'
if ($clarke.Status -ne 'STALE' -or $null -ne $clarke.Samples_s) { throw 'Stale values were exposed as live' }
if (($e.activity | Where-Object Component -eq 'consumer-harmonics').Status -ne 'NO DATA') { throw 'Expected missing status' }
if (($e.activity | Where-Object Component -eq 'producer-fixture').Status -ne 'INACTIVE') { throw 'Expected producer stopped status' }
if (($e.activity | Where-Object Component -eq 'producer-fixture').Acked_s -ne 48) { throw 'ACK rate missing' }
if (($e.latency | Where-Object Consumer -eq 'storage').Latency_ms -ne -2.25) { throw 'Latency sign lost' }
if (($e.lag | Where-Object Consumer -eq 'storage').Lag_messages -ne 46) { throw 'Kafka lag missing' }
if ($e.resources.Count -ne 7 -or $e.containers.Count -ne 7) { throw 'Missing EC2 or Docker stats' }
. (Join-Path $root 'scripts/monitor-functions.ps1')
if ((Get-ObservationStatus -Age 0 -MaxAge 15 -Failed) -ne 'ERROR') { throw 'Error status missing' }
if ((Get-ObservationStatus -Age -15 -MaxAge 15) -ne 'ERROR') { throw 'Future timestamps should be flagged' }
'PASS monitor in Windows PowerShell 5.1'
