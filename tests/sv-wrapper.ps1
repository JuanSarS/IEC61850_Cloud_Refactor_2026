# Offline argument contract. Run with Windows PowerShell 5.1.
$ErrorActionPreference='Stop'
$wrapper=Join-Path $PSScriptRoot '../scripts/run-producer.ps1'
$previousBootstrap=$env:KAFKA_BOOTSTRAP
$arguments=New-Object 'Collections.Generic.List[string]'
function python {
    $arguments.Clear()
    foreach ($arg in $args) { $arguments.Add([string]$arg) }
    $global:LASTEXITCODE=0
}
try {
    $env:KAFKA_BOOTSTRAP='127.0.0.1:1'
    & $wrapper -Mode SV -NoRefresh -Interface 'Lab Ethernet' -AppId '0x4000' -SvId LAB -DstMac '01:0c:cd:04:00:01' -Duration 5
    $expected='sv_consumer_generic.py|--batch-size|100|--iface|Lab Ethernet|--profile|9-2le|--require-kafka|--appid|0x4000|--sv-id|LAB|--dst-mac|01:0c:cd:04:00:01|--duration|5'
    if (($arguments -join '|') -ne $expected) { throw "Unexpected arguments: $arguments" }
    & $wrapper -Mode SV -NoRefresh
    if ($arguments.Contains('--duration')) { throw 'Unexpected SV timeout' }
    & $wrapper -Mode SV -ListAdapters
    if (-not $arguments.Contains('--list-ifaces')) { throw 'Missing interface diagnostic' }
    Write-Host 'PASS: SV wrapper, filters, continuous mode and local diagnostics'
} finally { $env:KAFKA_BOOTSTRAP=$previousBootstrap }
