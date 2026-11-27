[CmdletBinding()]
param([string]$Profile='opendss-deployer',[string]$Region='us-east-2',[string]$Stack='iec61850-lab-2026',[string]$ProducerCidr='',[string]$ViewerCidr='')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$state = Get-DeploymentStatePath
if(Test-Path $state){
 $s=Get-Content $state -Raw|ConvertFrom-Json
 if(-not $PSBoundParameters.ContainsKey('Profile')){$Profile=$s.Profile}
 if(-not $PSBoundParameters.ContainsKey('Region')){$Region=$s.Region}
 if(-not $PSBoundParameters.ContainsKey('Stack')){$Stack=$s.Stack}
}
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $Profile -Region $Region
$f=@('--profile',$Profile,'--region',$Region)
if(-not $ProducerCidr){$ProducerCidr=((Invoke-RestMethod 'https://checkip.amazonaws.com' -TimeoutSec 12)|Out-String).Trim()+'/32'}
if($ProducerCidr -notmatch '^(\d{1,3}\.){3}\d{1,3}/32$'){throw "Invalid producer IPv4/32 $ProducerCidr"}
if(-not $ViewerCidr){$ViewerCidr=$ProducerCidr}

if (
    $ViewerCidr -ne '0.0.0.0/0' -and
    $ViewerCidr -notmatch '^(\d{1,3}\.){3}\d{1,3}/32$'
) {
    throw "Invalid viewer CIDR: $ViewerCidr"
}

$raw=& aws @f cloudformation describe-stacks --stack-name $Stack --query 'Stacks[0].Parameters' --output json
if($LASTEXITCODE -ne 0){throw 'Stack parameters unavailable'}
$previous=$raw|Out-String|ConvertFrom-Json
$oldProducer=($previous|Where-Object ParameterKey -eq 'ProducerCidr').ParameterValue
$oldViewer=($previous|Where-Object ParameterKey -eq 'ViewerCidr').ParameterValue
if($oldProducer -eq $ProducerCidr -and $oldViewer -eq $ViewerCidr){
 Write-Host 'Security Group access lists already match these CIDRs; no update required.'
 exit 0
}
$params=@()
foreach($p in ($raw|Out-String|ConvertFrom-Json)){
 $key=$p.ParameterKey
 if($key -eq 'ProducerCidr') {$params+= "ParameterKey=$key,ParameterValue=$ProducerCidr"}
 elseif($key -eq 'ViewerCidr' -and $ViewerCidr) {$params+="ParameterKey=$key,ParameterValue=$ViewerCidr"}
 else {$params+="ParameterKey=$key,UsePreviousValue=true"}
}
Write-Host "Updating AWS SG Kafka 9093 = $ProducerCidr; Web 8080 = $ViewerCidr" -ForegroundColor Yellow
& aws @f cloudformation update-stack --stack-name $Stack --use-previous-template --capabilities CAPABILITY_IAM --parameters @params
if($LASTEXITCODE -ne 0){throw 'CloudFormation update failed (if no updates needed, there is nothing to change).'}
& aws @f cloudformation wait stack-update-complete --stack-name $Stack
if($LASTEXITCODE -ne 0){throw 'CloudFormation failed to update access'}
& (Join-Path $PSScriptRoot 'status.ps1') -Profile $Profile -Region $Region -Stack $Stack
