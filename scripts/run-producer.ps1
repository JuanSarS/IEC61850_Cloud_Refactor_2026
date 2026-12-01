[CmdletBinding()]
param(
 [ValidateSet('Mock','Comtrade','SV','PCAP','CSV','MU320')][string]$Mode='Mock',
 [ValidateRange(1,4800)][int]$BatchSize=100,
 [int]$Duration=10,[ValidateSet('steady','variable')][string]$ThroughputProfile='steady',[string]$Scenario='mixed',[string]$File='',
 [string]$Interface='Ethernet',
 [string]$AppId, [string]$SvId, [string]$DstMac,
 [ValidateRange(1,30)][int]$QueueSeconds=15,
 [switch]$Loop,
 [switch]$NoRefresh,
 [switch]$ActivePtp,
 [switch]$SelfTest,
 [switch]$ListAdapters,
 [ValidateSet('Kafka','Null')][string]$Mu320Transport='Kafka',
 [string[]]$Mu320Args=@()
)
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$envFile=Join-Path $root 'config/producer.env'
$isMu320 = $Mode -eq 'MU320'
if ($Mode -eq 'SV' -and -not $PSBoundParameters.ContainsKey('BatchSize')) { $BatchSize=960 }
if (-not $isMu320 -and ($ActivePtp -or (($SelfTest -or $ListAdapters) -and $Mode -ne 'SV') -or $Mu320Args.Count -or
    $PSBoundParameters.ContainsKey('Mu320Transport'))) { throw 'Las opciones PTP requieren -Mode MU320.' }
if ($SelfTest -and $ListAdapters) { throw 'Elige -SelfTest o -ListAdapters.' }
$localDiagnostic = $isMu320 -and ($SelfTest -or $ListAdapters -or $Mu320Transport -eq 'Null')
if ($Mode -eq 'SV' -and ($SelfTest -or $ListAdapters)) { $localDiagnostic = $true }
if (-not $NoRefresh -and -not $localDiagnostic) {
    Write-Host 'Consultando la direccion actual de Kafka...' -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot 'status.ps1')
}
if (-not $localDiagnostic -and -not (Test-Path -LiteralPath $envFile) -and -not $env:KAFKA_BOOTSTRAP -and
    -not ($Mu320Args -match '^--target(=|$)')) {
    throw 'Configura config/producer.env o KAFKA_BOOTSTRAP antes de publicar.'
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Python no esta disponible.' }

Push-Location $root
try {
 if ($isMu320) {
     $pythonArgs=@('mu320_productor_windows_final.py')
     if ($SelfTest) { $pythonArgs += '--self-test' }
     elseif ($ListAdapters) { $pythonArgs += '--list' }
     else {
         $pythonArgs += @('--adapter',$Interface,'--transport',$Mu320Transport.ToLowerInvariant())
         if ($PSBoundParameters.ContainsKey('BatchSize')) { $pythonArgs += @('--batch-size',"$BatchSize") }
         if ($Loop) { $pythonArgs += @('--seconds','0') }
         elseif ($PSBoundParameters.ContainsKey('Duration')) { $pythonArgs += @('--seconds',"$Duration") }
         if ($ActivePtp) { $pythonArgs += '--active' }
         $pythonArgs += $Mu320Args
     }
     Write-Host '[LOCAL] MU320 Windows/Npcap'
 } else {
     $pythonArgs=@('sv_consumer_generic.py','--batch-size',"$BatchSize")
     switch ($Mode) {
         'Mock' {if($Loop){$Duration=0}; $pythonArgs+=@('--dummy-4800','--dummy-duration',"$Duration",'--dummy-scenario',$Scenario,'--dummy-profile',$ThroughputProfile)}
         'Comtrade' {$pythonArgs+=@('--comtrade','--comtrade-rate','4800'); if($File){$pythonArgs+=@('--comtrade-file',$File)}}
         'SV' {
             if ($SelfTest) { $pythonArgs += '--self-test'; break }
             if ($ListAdapters) { $pythonArgs += '--list-ifaces'; break }
             $pythonArgs+=@('--iface',$Interface,'--profile','9-2le','--require-kafka')
             if ($PSBoundParameters.ContainsKey('QueueSeconds')) { $pythonArgs+=@('--queue-seconds',"$QueueSeconds") }
             if ($AppId) { $pythonArgs+=@('--appid',$AppId) }
             if ($SvId) { $pythonArgs+=@('--sv-id',$SvId) }
             if ($DstMac) { $pythonArgs+=@('--dst-mac',$DstMac) }
             if (-not $Loop -and $PSBoundParameters.ContainsKey('Duration') -and $Duration -gt 0) { $pythonArgs+=@('--duration',"$Duration") }
         }
         'PCAP' {if(-not $File){throw '-File path is required for PCAP'}; $pythonArgs+=@('--pcap',$File,'--profile','9-2le')}
         'CSV' {if(-not $File){throw '-File path is required for CSV'}; $pythonArgs+=@('--csv',$File,'--csv-rate','4800')}
     }
     if ($Mode -eq 'Comtrade' -and $Loop) { $pythonArgs += '--comtrade-loop' }
     Write-Host "[LOCAL] Mode $Mode; samples per Kafka message $BatchSize"
 }
 & python @pythonArgs
 if ($LASTEXITCODE -ne 0) { throw "Producer failed with exit code $LASTEXITCODE" }
} finally { Pop-Location }
