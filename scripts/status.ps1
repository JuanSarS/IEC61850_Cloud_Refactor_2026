[CmdletBinding()]
param([string]$Profile='opendss-deployer',[string]$Region='us-east-2',[string]$Stack='iec61850-lab-2026')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$state = Get-DeploymentStatePath
if(Test-Path $state){
  $saved=Get-Content $state -Raw | ConvertFrom-Json
  if(-not $PSBoundParameters.ContainsKey('Profile')){$Profile=$saved.Profile}
  if(-not $PSBoundParameters.ContainsKey('Region')){$Region=$saved.Region}
  if(-not $PSBoundParameters.ContainsKey('Stack')){$Stack=$saved.Stack}
}
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $Profile -Region $Region
$f=@('--profile',$Profile,'--region',$Region)
$json=& aws @f cloudformation describe-stacks --stack-name $Stack --output json
if($LASTEXITCODE -ne 0){throw "Stack $Stack not found"}
$data=($json|Out-String|ConvertFrom-Json).Stacks[0]
Write-Host "Stack $Stack : $($data.StackStatus)"
$o=@{};foreach($x in $data.Outputs){$o[$x.OutputKey]=$x.OutputValue}
$roles=@('Kafka','Influx','Loki','Storage','Clarke','Harmonics','Interface')
$table=foreach($r in $roles){
  $id=$o["${r}InstanceId"]
  $ip=$null;$private=$null;$ssm='Unknown'
  if($id){
    $network=& aws @f ec2 describe-instances --instance-ids $id --query 'Reservations[0].Instances[0].[PublicIpAddress,PrivateIpAddress]' --output text 2>$null
    if($LASTEXITCODE -eq 0 -and $network){$a=($network|Out-String).Trim() -split '\s+';if($a.Length -ge 2){$ip=$a[0];$private=$a[1]}}
    $v=& aws @f ssm describe-instance-information --filters "Key=InstanceIds,Values=$id" --query 'InstanceInformationList[0].PingStatus' --output text 2>$null
    if($LASTEXITCODE -eq 0){$ssm=($v|Out-String).Trim()}
  }
  [pscustomobject]@{Role=$r;Instance=$id;PublicIPv4=$ip;PrivateIPv4=$private;SSM=$ssm}
}
$table|Format-Table -AutoSize
# Save current AWS infrastructure configuration.
$configDir = Join-Path $PSScriptRoot '..\config'
$nodesEnv = Join-Path $configDir 'nodes.env'

New-Item -ItemType Directory -Force -Path $configDir |
    Out-Null

$lines = @(
    "# Generated automatically from CloudFormation"
    "AWS_PROFILE=$Profile"
    "AWS_REGION=$Region"
    "AWS_STACK=$Stack"
    "LOKI_PORT=3101"
    "KAFKA_PORT=9093"
    "INTERFACE_PORT=8080"
)

foreach ($node in $table) {

    if (-not $node.Instance -or $node.Instance -eq 'None') {
        continue
    }

    $role = $node.Role.ToUpperInvariant()

    $lines += "${role}_INSTANCE_ID=$($node.Instance)"
    $lines += "${role}_PUBLIC_IP=$($node.PublicIPv4)"
    $lines += "${role}_PRIVATE_IP=$($node.PrivateIPv4)"
}

$lines | Set-Content -LiteralPath $nodesEnv -Encoding ascii

Write-Host "[OK] config/nodes.env updated" `
    -ForegroundColor Green
$kafka=($table|Where-Object Role -eq 'Kafka').PublicIPv4
$ui=($table|Where-Object Role -eq 'Interface').PublicIPv4
if($kafka -and $kafka -ne 'None'){
  $envPath=Join-Path (Join-Path $PSScriptRoot '..') 'config/producer.env'
  $updates = [ordered]@{KAFKA_BOOTSTRAP="${kafka}:9093"}
  if ($ui -and $ui -ne 'None') { $updates.UI_PUBLIC_URL = "http://${ui}:8080" }
  if (Test-Path -LiteralPath $envPath) {
    $lines = @(Get-Content -LiteralPath $envPath -Encoding UTF8)
  } else {
    $lines = @('DEFAULT_TOPIC=CWSproyect', 'OBSERVER_TOPIC=iec-observer')
  }
  foreach ($key in $updates.Keys) {
    $pattern = '^\s*' + [regex]::Escape($key) + '\s*='
    $lines = @($lines | Where-Object { $_ -notmatch $pattern }) + "$key=$($updates[$key])"
  }
  [IO.File]::WriteAllLines($envPath, [string[]]$lines)
  Write-Host "[PRODUCER LOCAL] config/producer.env updated: KAFKA_BOOTSTRAP=${kafka}:9093" -ForegroundColor Green
}
if($ui -and $ui -ne 'None'){
  Write-Host "[INTERFACE] http://${ui}:8080" -ForegroundColor Green
}
Write-Host 'Security Groups: Kafka TCP/9093 from producer /32; web TCP/8080 from viewer /32; Influx and Loki private only.'
Write-Host 'Addresses are dynamic, not Elastic IP. A public IPv4 still incurs hourly costs.'
