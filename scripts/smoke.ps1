[CmdletBinding()]
param(
 [string]$Profile='opendss-deployer', [string]$Region='us-east-2',[string]$Stack='iec61850-lab-2026',
 [ValidateSet('Mock','Comtrade','None')][string]$ProducerMode='Mock',
 [ValidateRange(1,4800)][int]$BatchSize=100,
 [ValidateRange(1,120)][int]$Duration=3,
 [string]$ComtradeFile='', [int]$ReadyWaitMinutes=12
)
$ErrorActionPreference='Stop'
$Root=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$state = Get-DeploymentStatePath
if(Test-Path $state){
 $s=Get-Content $state -Raw | ConvertFrom-Json
 if(-not $PSBoundParameters.ContainsKey('Profile')){$Profile=$s.Profile}
 if(-not $PSBoundParameters.ContainsKey('Region')){$Region=$s.Region}
 if(-not $PSBoundParameters.ContainsKey('Stack')){$Stack=$s.Stack}
}
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $Profile -Region $Region
$f=@('--profile',$Profile,'--region',$Region)
function CallAws {
 param([Parameter(Mandatory=$true)][string[]]$cmd)
 $res=& aws @f @cmd
 if($LASTEXITCODE -ne 0){throw "AWS CLI failed: $($cmd -join ' ')"}
 return $res
}
function Invoke-Node([string]$instance,[string]$script,[int]$timeout=90){
 # JSON passed directly to AWS CLI; scripts contain no user secrets.
 $json=@{commands=@($script)}|ConvertTo-Json -Depth 5 -Compress
$paramFile = [System.IO.Path]::GetTempFileName()
$json | Set-Content -LiteralPath $paramFile -Encoding ascii
 $cmdId=(CallAws -cmd @('ssm','send-command','--instance-ids',$instance,'--document-name','AWS-RunShellScript',
                    '--parameters',"file://$paramFile",'--query','Command.CommandId','--output','text')|Out-String).Trim()
$ssmExitCode = $LASTEXITCODE
Remove-Item -LiteralPath $paramFile -Force
$LASTEXITCODE = $ssmExitCode
 $start=[DateTime]::UtcNow
 while((([DateTime]::UtcNow-$start).TotalSeconds) -lt $timeout){
  Start-Sleep -Seconds 3
  $raw=& aws @f ssm get-command-invocation --command-id $cmdId --instance-id $instance --output json 2>$null
  if($LASTEXITCODE -ne 0){continue}
  $v=$raw|Out-String|ConvertFrom-Json
  if($v.Status -in @('Success','Failed','Cancelled','TimedOut')){
   if($v.StandardOutputContent){Write-Host $v.StandardOutputContent}
   if($v.StandardErrorContent){Write-Warning $v.StandardErrorContent}
   if($v.Status -ne 'Success'){throw "Node $instance check failed: $($v.Status)"}
   return
  }
 }
 throw "SSM command timeout on instance $instance"
}
& (Join-Path $PSScriptRoot 'status.ps1') -Profile $Profile -Region $Region -Stack $Stack
# status.ps1 throws if it fails; avoid trusting a stale LASTEXITCODE after a nested PowerShell script.
$outRaw=CallAws -cmd @('cloudformation','describe-stacks','--stack-name',$Stack,'--query','Stacks[0].Outputs','--output','json')
$o=@{};foreach($v in ($outRaw|Out-String|ConvertFrom-Json)){$o[$v.OutputKey]=$v.OutputValue}
$roles=@('Kafka','Influx','Loki','Storage','Clarke','Harmonics','Interface')
$until=[DateTime]::UtcNow.AddMinutes($ReadyWaitMinutes)
foreach($r in $roles){
  $id=$o["${r}InstanceId"]
  if(-not $id){throw "CloudFormation output missing $r instance"}
  $ready=$false
  while([DateTime]::UtcNow -lt $until){
    try{
      Write-Host "[SMOKE] $r status check..."
      Invoke-Node $id "bash /opt/iec61850/IEC61850_Cloud_Refactor_2026/deploy/check-node.sh $($r.ToLowerInvariant())" 45
      $ready=$true;break
    }catch{
      Write-Warning "Node $r not ready yet: $_"
      Start-Sleep -Seconds 18
    }
  }
  if(-not $ready){throw "Node $r failed readiness before deadline"}
}
$uiip=(CallAws -cmd @('ec2','describe-instances','--instance-ids',$o['InterfaceInstanceId'],
                '--query','Reservations[0].Instances[0].PublicIpAddress','--output','text')|Out-String).Trim()
$ui="http://${uiip}:8080"
Write-Host "[SMOKE] Interface: $ui"
try{
 $web=Invoke-WebRequest -UseBasicParsing -Uri "$ui/api/v1/health" -TimeoutSec 20
 if($web.StatusCode -ne 200){throw "HTTP $($web.StatusCode)"}
 Write-Host '[PASS] UI web/API'
}catch{throw "[FAIL] Public web/API: $_"}
if($ProducerMode -eq 'Comtrade' -and -not $ComtradeFile){throw 'Smoke COMTRADE requires -ComtradeFile to verify the selected measure point. For interactive selection use run-producer.ps1.'}
if($ProducerMode -ne 'None'){
 Push-Location $Root
 try{
  if(-not(Get-Command python -ErrorAction SilentlyContinue)){throw 'Python missing: install Python and pip install -r producer/requirements.txt'}
  if($ProducerMode -eq 'Mock'){
   $args=@('sv_consumer_generic.py','--dummy-4800','--dummy-duration',"$Duration",'--dummy-scenario','mixed','--batch-size',"$BatchSize")
  }else{
   $args=@('sv_consumer_generic.py','--comtrade','--batch-size',"$BatchSize",'--comtrade-rate','4800')
   if($ComtradeFile){$args+=@('--comtrade-file',$ComtradeFile)}
  }
  Write-Host "[SMOKE] LOCAL $ProducerMode producer: $($args -join ' ')"
  & python @args
  if($LASTEXITCODE -ne 0){throw "Producer exited with code $LASTEXITCODE"}
 }finally{Pop-Location}
 Write-Host '[SMOKE] Sleeping 12 s for consumer persistence and Loki delivery...'
 Start-Sleep -Seconds 12
 $measure='MOCK_GE_MU_4800'
 if($ProducerMode -eq 'Comtrade'){
   if($ComtradeFile){$name=[IO.Path]::GetFileNameWithoutExtension($ComtradeFile)}
   else { $name=(Get-ChildItem (Join-Path $Root 'producer/comtrades') -Filter '*.cfg' | Sort-Object Name | Select-Object -First 1).BaseName }
   $measure="COMTRADE_$name"
 }
 if($measure -notmatch '^[A-Za-z0-9_.-]+$'){throw 'Unsafe measure name for SSM command'}
 Invoke-Node $o['InfluxInstanceId'] "bash /opt/iec61850/IEC61850_Cloud_Refactor_2026/deploy/check-ingestion.sh $measure" 90
 Invoke-Node $o['LokiInstanceId'] 'bash /opt/iec61850/IEC61850_Cloud_Refactor_2026/deploy/check-loki.sh' 90
}
Write-Host '[PASS] Smoke test complete. No claims of 4800 samples/s end-to-end without detailed throughput measurements.' -ForegroundColor Green
Write-Host "[INTERFACE] $ui" -ForegroundColor Green
