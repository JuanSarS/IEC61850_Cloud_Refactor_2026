[CmdletBinding()]
param([ValidateSet('Storage','Clarke','Harmonics','Interface')][string[]]$Services=@('Storage','Harmonics','Interface'))
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$state=Get-Content -Raw -LiteralPath (Get-DeploymentStatePath) | ConvertFrom-Json
if ($state.Stack -ne 'iec61850-lab-2026' -or $state.Region -ne 'us-east-2' -or $state.Profile -ne 'opendss-deployer') {
    throw 'El estado local no corresponde al ensayo autorizado.'
}
$folder=Join-Path $root ('outputs/actualizacion/'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $folder -Force | Out-Null
$manifest=Get-ChildItem (Join-Path $root 'outputs/MU01_MU01') -Filter metadata.json -Recurse |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($manifest) { Copy-Item -LiteralPath $manifest.FullName -Destination (Join-Path $folder 'ultima-evidencia.json') }
& (Join-Path $PSScriptRoot 'smoke.ps1') -ProducerMode None
foreach ($service in ($Services | Select-Object -Unique)) {
    $file=Join-Path $folder ("antes-$service.ndjson")
    if (@(Get-CimInstance Win32_Process -Filter "Name like 'python%.exe'" | Where-Object {
        $_.CommandLine -match '(sv_consumer_generic\.py.*--(?:iface|pcap|comtrade|dummy-4800)|mu320_productor_windows_final\.py.*--adapter)'
    }).Count) { throw 'Hay un productor local activo.' }
    & (Join-Path $PSScriptRoot 'loki_monitor.ps1') -Once -ActivityStaleSeconds 60 -ExportPath $file
    $record=Get-Content -LiteralPath $file -Encoding UTF8 -Tail 1 | ConvertFrom-Json
    if ($record.errors.Count -or @($record.activity | Where-Object {
        $_.Component -notlike 'consumer-*' -and $_.Status -eq 'ACTIVE'
    }).Count) { throw 'Productor activo o error de observacion; se conserva la captura previa.' }
    foreach ($group in 'storage','metrics','harmonics') {
        $rows=@($record.lag | Where-Object {$_.Consumer -eq $group})
        if (-not $rows.Count) { throw "Falta lag de $group" }
        foreach ($row in $rows) {
            if ($group -eq 'harmonics' -and $row.Status -eq 'ACTIVE' -and $row.Lag_messages -eq 1) {
                # HarmonicProcessor.next_offset keeps the last batch replayable while its final window is open.
                # Confirm that all three groups saw an unchanged end offset in a second independent observation.
                & (Join-Path $PSScriptRoot 'loki_monitor.ps1') -Once -ActivityStaleSeconds 60 -ExportPath $file
                $second=Get-Content -LiteralPath $file -Encoding UTF8 -Tail 1 | ConvertFrom-Json
                $stable=@($second.lag | Where-Object { $_.Partition -eq $row.Partition -and $_.Topic -eq $row.Topic -and
                    $_.Head -eq $row.Head -and $_.Status -eq 'ACTIVE' -and
                    (($_.Consumer -eq 'harmonics' -and $_.Lag_messages -in @(0,1)) -or
                     ($_.Consumer -in @('storage','metrics') -and $_.Lag_messages -eq 0)) })
                if (($stable.Consumer | Sort-Object -Unique).Count -eq 3 -and -not $second.errors.Count -and
                    -not @($second.activity | Where-Object { $_.Component -notlike 'consumer-*' -and $_.Status -eq 'ACTIVE' }).Count) {
                    Write-Host 'Ultimo lote armonico retenido para replay; cabeza estable.'; continue
                }
            }
            if ($row.Status -ne 'ACTIVE' -or $null -eq $row.Lag_messages -or $row.Lag_messages -ne 0) {
                throw "Esperando drenaje verificable de $group. Revisar $file"
            }
        }
    }
    & (Join-Path $PSScriptRoot 'update-interface.ps1') -Service $service
    "$([DateTimeOffset]::UtcNow.ToString('o')) $service OK" | Add-Content -LiteralPath (Join-Path $folder 'actualizados.txt')
}
& (Join-Path $PSScriptRoot 'status.ps1')
& (Join-Path $PSScriptRoot 'smoke.ps1') -ProducerMode None
Write-Host "Verificacion y evidencias: $folder"

