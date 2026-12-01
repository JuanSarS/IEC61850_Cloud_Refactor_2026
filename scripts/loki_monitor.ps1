# PowerShell 5.1. All AWS probes use Systems Manager Run Command.
[CmdletBinding()]
param(
    [ValidateRange(3,300)][int]$RefreshSeconds = 8,
    [ValidateRange(5,600)][int]$LatencySeconds = 15,
    [ValidateRange(10,1800)][int]$LagSeconds = 30,
    [ValidateRange(20,3600)][int]$ResourcesSeconds = 60,
    [ValidateRange(5,300)][int]$ActivityStaleSeconds = 15,
    [ValidateRange(0,86400)][int]$DurationSeconds = 0,
    [string]$ExportPath = '',
    [string]$StopFile = '',
    [switch]$Once
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
. (Join-Path $PSScriptRoot 'monitor-functions.ps1')
$stateFile = Get-DeploymentStatePath
if (-not (Test-Path -LiteralPath $stateFile)) { throw 'No se encontro el estado del despliegue.' }
$state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $state.Profile -Region $state.Region
$flags = @('--profile',$state.Profile,'--region',$state.Region,'--no-cli-pager','--cli-connect-timeout','5','--cli-read-timeout','7')

function Invoke-MonitorAws {
    param([string[]]$Arguments, [switch]$Optional)
    $before = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $raw = & aws @flags @Arguments 2>$null
        $rc = $LASTEXITCODE
    } finally { $ErrorActionPreference = $before }
    if ($rc -ne 0 -or -not $raw) {
        if ($Optional) { return $null }
        throw "AWS CLI fallo en $($Arguments[0]) $($Arguments[1])."
    }
    return ($raw | Out-String | ConvertFrom-Json)
}

$roles = @('Kafka','Influx','Loki','Storage','Clarke','Harmonics','Interface')
$ids = @{}
$outputs = Invoke-MonitorAws @('cloudformation','describe-stacks','--stack-name',$state.Stack,
                               '--query','Stacks[0].Outputs','--output','json')
foreach ($role in $roles) {
    $entry = $outputs | Where-Object { $_.OutputKey -eq "${role}InstanceId" } | Select-Object -First 1
    if ($null -eq $entry -or $entry.OutputValue -notmatch '^i-[0-9a-f]+$') { throw "La pila no devuelve el ID de $role." }
    $ids[$role] = [string]$entry.OutputValue
}
$roleById = @{}
foreach ($role in $roles) { $roleById[$ids[$role]] = $role }

function Start-Probe {
    param([string]$Kind, [string[]]$Instances, [int]$TimeoutSeconds)
    $file = [IO.Path]::GetTempFileName()
    try {
        $command = "cd /opt/iec61850/IEC61850_Cloud_Refactor_2026 && python3 monitor/node_probe.py $Kind"
        @{
            commands = @($command)
            executionTimeout = @([string]$TimeoutSeconds)
        } | ConvertTo-Json -Compress | Set-Content -LiteralPath $file -Encoding ascii
        $reply = Invoke-MonitorAws (@('ssm','send-command','--instance-ids') + $Instances +
            @('--document-name','AWS-RunShellScript','--timeout-seconds','45','--parameters',"file://$file",'--output','json'))
        return [string]$reply.Command.CommandId
    } finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
}

function Invoke-Probes($Due) {
    $pending = @()
    foreach ($job in $Due) {
        try {
            $commandId = Start-Probe -Kind $job.Kind -Instances $job.Instances -TimeoutSeconds $job.Timeout
            foreach ($node in $job.Instances) {
                $pending += [pscustomobject]@{
                    Kind=$job.Kind; Id=$node; CommandId=$commandId
                    Deadline=[DateTimeOffset]::UtcNow.AddSeconds($job.Timeout + 20)
                }
            }
        } catch {
            foreach ($node in $job.Instances) {
                [pscustomobject]@{Kind=$job.Kind; Id=$node; Result=@{status='error'; message=$_.Exception.Message}}
            }
        }
    }
    while ($pending.Count) {
        $still = @()
        foreach ($item in $pending) {
            if ([DateTimeOffset]::UtcNow -ge $item.Deadline) {
                $payload = @{status='error'; message='SSM timeout'}
            } else {
                $raw = Invoke-MonitorAws @('ssm','get-command-invocation','--command-id',$item.CommandId,
                                           '--instance-id',$item.Id,'--output','json') -Optional
                if ($null -eq $raw -or $raw.Status -in @('Pending','InProgress','Delayed','Cancelling')) {
                    $still += $item
                    continue
                }
                if ($raw.Status -eq 'Success') {
                    try {
                        $payload = $raw.StandardOutputContent | ConvertFrom-Json
                        if (-not $payload -or $payload.status -notin @('ok','error')) { throw 'Invalid probe result' }
                    } catch { $payload = @{status='error'; message='Resultado SSM vacio o invalido'} }
                } else { $payload = @{status='error'; message="SSM $($raw.Status)"} }
            }
            [pscustomobject]@{Kind=$item.Kind; Id=$item.Id; Result=$payload}
        }
        $pending = $still
        if ($pending.Count) { Start-Sleep -Seconds 2 }
    }
}

$jobs = @(
    [pscustomobject]@{Kind='activity'; Instances=@($ids.Loki); Every=$RefreshSeconds; Timeout=12; Next=0},
    [pscustomobject]@{Kind='latency'; Instances=@($ids.Influx); Every=[Math]::Max($LatencySeconds,$RefreshSeconds); Timeout=12; Next=0},
    [pscustomobject]@{Kind='lag'; Instances=@($ids.Kafka); Every=[Math]::Max($LagSeconds,$RefreshSeconds*2); Timeout=18; Next=0},
    [pscustomobject]@{Kind='resources'; Instances=@($roles | ForEach-Object { $ids[$_] }); Every=[Math]::Max($ResourcesSeconds,$RefreshSeconds*3); Timeout=25; Next=0}
)
$results = @{}
$activityCache = @{}
$clock = [Diagnostics.Stopwatch]::StartNew()
if ($ExportPath) {
    $ExportPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ExportPath)
    $exportParent = [IO.Path]::GetDirectoryName($ExportPath)
    [void][IO.Directory]::CreateDirectory($exportParent)
}

function Get-ProbeKey($Kind, $Id) { if ($Kind -eq 'resources') { return "resources:$($roleById[$Id])" }; return $Kind }
function Get-Result($Key) { if ($results.ContainsKey($Key)) { return $results[$Key] }; return $null }
function Table($Values) {
    if (@($Values).Count) { $Values | Format-Table -AutoSize | Out-Host }
}

do {
    if ($StopFile -and (Test-Path -LiteralPath $StopFile)) { break }
    $elapsed = $clock.Elapsed.TotalSeconds
    $due = @($jobs | Where-Object { $_.Next -le $elapsed })
    if (-not $due.Count) { if ($DurationSeconds -and $elapsed -ge $DurationSeconds) { break }; Start-Sleep -Seconds 1; continue }
    foreach ($job in $due) { $job.Next = $elapsed + $job.Every }
    foreach ($response in @(Invoke-Probes $due)) {
        $results[(Get-ProbeKey $response.Kind $response.Id)] = $response.Result
    }
    $now = [DateTimeOffset]::UtcNow
    $active = Get-Result 'activity'
    if ($active -and $active.status -eq 'ok') {
        foreach ($event in @($active.data)) {
            if ($null -ne $event) { $activityCache[$event.component] = $event }
        }
    }
    $names = @('consumer-storage','consumer-clarke','consumer-harmonics') + @($activityCache.Keys)
    if (-not @($activityCache.Values | Where-Object { $_.role -eq 'producer' }).Count) { $names += 'productor' }
    $activityRows = foreach ($name in $names | Sort-Object -Unique) {
        $event = $activityCache[$name]
        $age = Get-ObservationAge $event.time_utc $now
        $status = Get-ObservationStatus -Age $age -MaxAge $ActivityStaleSeconds -Active $event.active -Failed:($active.status -eq 'error')
        if ($status -notin @('ACTIVE','INACTIVE')) { $event = $null }
        $reportedErrors = $event.errors
        if ($null -eq $reportedErrors) { $reportedErrors = $event.delivery_errors }
        [pscustomobject]@{
            Component=$name; Status=$status; Age_s=$age
            Samples_s=$event.samples_per_s
            Msg_s=$event.kafka_messages_per_s
            Captured_s=$event.captured_samples_per_s
            Acked_s=$event.acked_samples_per_s
            Captured=$event.samples_captured
            Offered=$event.samples_offered
            Acked=$event.samples_acked
            Processed=$event.samples_processed
            Persisted=$event.samples_persisted
            Persisted_s=$event.samples_persisted_per_s
            Errors=$reportedErrors
            Spool=$event.samples_spooled
            Missing=$event.provisional_missing
            Dropped=$event.output_queue_dropped
            SyntheticDropped=$event.synthetic_dropped
            DeliveryFailedSamples=$event.samples_delivery_failed
            PointsWritten=$event.influx_points_persisted
        }
    }

    $latency = Get-Result 'latency'
    $latencyRows = foreach ($group in 'storage','metrics','harmonics') {
        $row = $latency.data | Where-Object { $_.consumer -eq $group } | Select-Object -First 1
        $age = Get-ObservationAge $row.time_utc $now
        $status = Get-ObservationStatus -Age $age -MaxAge ([Math]::Max($jobs[1].Every * 2, 25)) -Failed:($latency.status -eq 'error')
        if ($status -ne 'ACTIVE') { $row = $null }
        [pscustomobject]@{
            Consumer=$group; Status=$status; Age_s=$age
            Latency_ms=$row.latency_ms
            Origin=$row.origin
            AgeClock=$row.age_clock
        }
    }
    $lag = Get-Result 'lag'
    $lagAge = Get-ObservationAge $lag.time_utc $now
    $lagStatus = Get-ObservationStatus $lagAge ($jobs[2].Every * 2) -Failed:($lag.status -eq 'error')
    $lagRows = foreach ($group in 'storage','metrics','harmonics') {
        $records = @($lag.data | Where-Object { $_.consumer -eq $group })
        if ($lagStatus -ne 'ACTIVE' -or -not $records.Count) {
            [pscustomobject]@{Consumer=$group; Status=$(if($lagStatus -eq 'ACTIVE'){'NO DATA'}else{$lagStatus}); Age_s=$lagAge
                              Topic=$null; Partition=$null; Lag_messages=$null; Current=$null; Head=$null}
            continue
        }
        foreach ($row in $records) {
            [pscustomobject]@{Consumer=$group; Status=$(if($null -eq $row.lag_messages){'NO DATA'}else{'ACTIVE'}); Age_s=$lagAge
                              Topic=$row.topic; Partition=$row.partition; Lag_messages=$row.lag_messages; Current=$row.current_offset; Head=$row.log_end_offset}
        }
    }

    $containerRows = @()
    $resourceRows = foreach ($role in $roles) {
        $item = Get-Result "resources:$role"
        $age = Get-ObservationAge $item.time_utc $now
        $status = Get-ObservationStatus $age ($jobs[3].Every * 2) -Failed:($item.status -eq 'error')
        if ($status -eq 'ACTIVE') {
            $resource = $item.data
            foreach ($container in $resource.containers) {
                $containerRows += [pscustomobject]@{
                    Role=$role; Name=$container.name; Status=$container.status; CPU=$container.cpu; Memory=$container.memory
                    BlockIO=$container.block_io; PIDs=$container.pids; OOM=$container.oom; Exit=$container.exit; Restarts=$container.restarts
                }
            }
        } else { $resource = $null }
        $ram = $disk = $load = $null
        if ($resource) {
            $ram = "$($resource.ram_used_mib)/$($resource.ram_total_mib)"
            $disk = "$($resource.disk_used_gib)/$($resource.disk_total_gib)"
            $load = $resource.load -join '/'
        }
        [pscustomobject]@{
            Role=$role; Status=$status; Age_s=$age; CPU_pct=$resource.cpu_pct
            RAM_MiB=$ram
            Disk_GiB=$disk
            Disk_pct=$resource.disk_pct; Load=$load
        }
    }
    $errors = @($results.Keys | Sort-Object | ForEach-Object {
        if ($results[$_].status -eq 'error') { "${_}: $($results[$_].message)" }
    })

    if (-not $Once -and -not [Console]::IsOutputRedirected) { Clear-Host }
    Write-Host "IEC 61850 | $($state.Stack) | $(Get-BogotaDisplay $now) Colombia"
    foreach ($errorText in $errors) { Write-Warning $errorText }
    Write-Host 'Actividad Loki | muestras/s y mensajes/s'
    Table ($activityRows | Select-Object Component,Status,Age_s,Samples_s,Msg_s,Acked_s,Persisted_s)
    Write-Host 'Actividad Loki | muestras acumuladas'
    Table ($activityRows | Select-Object Component,Captured,Offered,Acked,Processed,Persisted,PointsWritten)
    Write-Host 'Actividad Loki | errores y omisiones observadas'
    Table ($activityRows | Select-Object Component,Errors,DeliveryFailedSamples,Spool,Missing,Dropped,SyntheticDropped)
    Write-Host 'Latencia InfluxDB | ms con signo'; Table $latencyRows
    Write-Host 'Kafka lag | mensajes por particion'; Table $lagRows
    Write-Host 'EC2 | recursos del host'; Table $resourceRows
    Write-Host 'Docker | estado de contenedores'; Table $containerRows

    if ($ExportPath) {
        $record = [ordered]@{time_utc=$now.UtcDateTime.ToString('o'); stack=$state.Stack; activity=@($activityRows)
            latency=@($latencyRows); lag=@($lagRows); resources=@($resourceRows); containers=@($containerRows); errors=@($errors)}
        [IO.File]::AppendAllText($ExportPath, (($record | ConvertTo-Json -Depth 10 -Compress) + [Environment]::NewLine),
                                 (New-Object Text.UTF8Encoding($false)))
    }
    if ($Once) {
        if ($errors.Count) { throw 'Una o mas sondas devolvieron ERROR.' }
        break
    }
} while (-not $DurationSeconds -or $clock.Elapsed.TotalSeconds -lt $DurationSeconds)
