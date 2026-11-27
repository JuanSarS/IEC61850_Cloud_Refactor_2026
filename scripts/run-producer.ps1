[CmdletBinding()]
param(
 [ValidateSet('Mock','Comtrade','SV','PCAP','CSV')][string]$Mode='Mock',
 [ValidateRange(1,4800)][int]$BatchSize=100,
 [int]$Duration=10,[string]$Scenario='mixed',[string]$File='',
 [string]$Interface='Ethernet',
 [switch]$Loop
)
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$envFile=Join-Path $root 'config/producer.env'
Write-Host "Consultando IP actual de Kafka..." -ForegroundColor Cyan

& (Join-Path $PSScriptRoot 'status.ps1')

if (-not (Test-Path $envFile)) {
    throw "No se pudo generar config/producer.env."
}

Write-Host "[OK] Configuracion Kafka actualizada." -ForegroundColor Green
Push-Location $root
try {
 $args=@('sv_consumer_generic.py','--batch-size',"$BatchSize")
 switch ($Mode) {
  'Mock' {$args+=@('--dummy-4800','--dummy-duration',"$Duration",'--dummy-scenario',$Scenario)}
  'Comtrade' {$args+=@('--comtrade','--comtrade-rate','4800');if($File){$args+=@('--comtrade-file',$File)}}
  'SV' {$args+=@('--iface',$Interface,'--profile','9-2le')}
  'PCAP' {if(-not $File){throw '-File path is required for PCAP'};$args+=@('--pcap',$File,'--profile','9-2le')}
  'CSV' {if(-not $File){throw '-File path is required for CSV'};$args+=@('--csv',$File,'--csv-rate','4800')}
 }
 if ($Mode -eq 'Comtrade' -and $Loop) {
    $args += '--comtrade-loop'
 }
 Write-Host "[LOCAL] Mode $Mode; samples per Kafka message $BatchSize"
 & python @args
 if($LASTEXITCODE -ne 0){throw "Producer failed with exit code $LASTEXITCODE"}
}finally{Pop-Location}
