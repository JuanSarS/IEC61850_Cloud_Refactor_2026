# Free preflight: authenticates and checks EC2 discovery without creating resources.
[CmdletBinding()]
param(
  [string]$Profile='opendss-deployer',
  [string]$Region='us-east-2'
)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $Profile -Region $Region
$f=@('--profile',$Profile,'--region',$Region,'--no-cli-pager')
Write-Host '[CHECK] Perfil, cuenta y region:' -ForegroundColor Cyan
& aws @f sts get-caller-identity --output json
if($LASTEXITCODE -ne 0){throw 'No se pudo consultar sts get-caller-identity.'}
Write-Host '[CHECK] VPC por defecto:' -ForegroundColor Cyan
& aws @f ec2 describe-vpcs --filters 'Name=is-default,Values=true' --query 'Vpcs[].VpcId' --output text
if($LASTEXITCODE -ne 0){throw 'No se pudo consultar EC2 VPC. Revisa permisos ec2:DescribeVpcs.'}
Write-Host '[CHECK] Python local:' -ForegroundColor Cyan
if(Get-Command python -ErrorAction SilentlyContinue){& python --version}
else{Write-Warning 'No se encontro Python. Sera necesario para empaquetar el proyecto.'}
Write-Host '[OK] No se ha creado ninguna EC2 ni bucket en esta comprobacion.' -ForegroundColor Green
