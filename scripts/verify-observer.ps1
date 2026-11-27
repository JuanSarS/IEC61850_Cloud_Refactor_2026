[CmdletBinding()]
param([string]$Profile='opendss-deployer',[string]$Region='us-east-2',[string]$Stack='iec61850-lab-2026')
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$state = Get-DeploymentStatePath
if (Test-Path $state) {
    $saved = Get-Content $state -Raw | ConvertFrom-Json
    if (-not $PSBoundParameters.ContainsKey('Profile')) { $Profile = $saved.Profile }
    if (-not $PSBoundParameters.ContainsKey('Region')) { $Region = $saved.Region }
    if (-not $PSBoundParameters.ContainsKey('Stack')) { $Stack = $saved.Stack }
}
Ensure-AwsSession -Profile $Profile -Region $Region
$f=@('--profile',$Profile,'--region',$Region)
$id=& aws @f cloudformation describe-stacks --stack-name $Stack --query "Stacks[0].Outputs[?OutputKey=='LokiInstanceId'].OutputValue | [0]" --output text
if($LASTEXITCODE -ne 0){throw 'Could not discover Loki instance'}
$script='bash /opt/iec61850/IEC61850_Cloud_Refactor_2026/deploy/check-loki.sh'
$parameters=@{commands=@($script)}|ConvertTo-Json -Compress -Depth 3
$paramFile = [System.IO.Path]::GetTempFileName()
$parameters | Set-Content -LiteralPath $paramFile -Encoding ascii
$commandId=& aws @f ssm send-command --instance-ids ($id|Out-String).Trim() --document-name AWS-RunShellScript --parameters "file://$paramFile" --query 'Command.CommandId' --output text
$ssmExitCode = $LASTEXITCODE
Remove-Item -LiteralPath $paramFile -Force
$LASTEXITCODE = $ssmExitCode
if($LASTEXITCODE -ne 0){throw 'SSM command submission failed'}
Start-Sleep -Seconds 5
$result=& aws @f ssm get-command-invocation --command-id ($commandId|Out-String).Trim() --instance-id ($id|Out-String).Trim() --output json | Out-String | ConvertFrom-Json
Write-Host $result.StandardOutputContent
if($result.Status -ne 'Success'){throw "Observer check failed: $($result.Status) $($result.StandardErrorContent)"}
