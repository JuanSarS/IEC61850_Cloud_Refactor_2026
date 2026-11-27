[CmdletBinding()]
param([string]$Profile='opendss-deployer',[string]$Region='us-east-2',[string]$Stack='iec61850-lab-2026')
$ErrorActionPreference='Stop'
$s=Join-Path $PSScriptRoot '.state.json'
if (Test-Path $s){$v=Get-Content $s -Raw | ConvertFrom-Json;if(-not $PSBoundParameters.ContainsKey('Profile')){$Profile=$v.Profile};if(-not $PSBoundParameters.ContainsKey('Region')){$Region=$v.Region};if(-not $PSBoundParameters.ContainsKey('Stack')){$Stack=$v.Stack}}
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $Profile -Region $Region
$f=@('--profile',$Profile,'--region',$Region)
$instance=& aws @f cloudformation describe-stacks --stack-name $Stack --query "Stacks[0].Outputs[?OutputKey=='InfluxInstanceId'].OutputValue | [0]" --output text
if($LASTEXITCODE -ne 0 -or -not $instance){throw 'Influx EC2 not found'}
$par=@{commands=@('bash /opt/iec61850/IEC61850_Cloud_Refactor_2026/deploy/check-ingestion.sh')}|ConvertTo-Json -Compress -Depth 4
$paramFile = [System.IO.Path]::GetTempFileName()
$par | Set-Content -LiteralPath $paramFile -Encoding ascii
$id=& aws @f ssm send-command --instance-ids $instance.Trim() --document-name AWS-RunShellScript --parameters "file://$paramFile" --query 'Command.CommandId' --output text
$ssmExitCode = $LASTEXITCODE
Remove-Item -LiteralPath $paramFile -Force
$LASTEXITCODE = $ssmExitCode
if($LASTEXITCODE -ne 0){throw 'Unable to invoke SSM';}
Start-Sleep -Seconds 5
$r=& aws @f ssm get-command-invocation --command-id $id.Trim() --instance-id $instance.Trim() --output json | ConvertFrom-Json
Write-Host "Result: $($r.Status)"
Write-Host $r.StandardOutputContent
if($r.StandardErrorContent){Write-Warning $r.StandardErrorContent}
Write-Host 'Rows with MOCK_GE_MU_4800 in Measurements and ClarkeMeasurements confirm E2E persistence. Empty output does NOT.'
