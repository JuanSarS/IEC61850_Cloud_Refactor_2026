# PowerShell 5.1+ on LOCAL Windows. No EC2/producer on the local PC.
[CmdletBinding()]
param(
  [string]$Profile = 'opendss-deployer',
  [string]$Region = 'us-east-2',
  [string]$Stack = 'iec61850-lab-2026',
  [string]$VpcId = '',
  [string]$SubnetId = '',
  [string]$ProducerCidr = '',
  [string]$ViewerCidr = '',
  [string]$StandardInstanceType = '',
  [string]$KafkaInstanceType = 'm7i-flex.large',
  [string]$InfluxInstanceType = '',
  [string]$LokiInstanceType = '',
  [string]$StorageInstanceType = '',
  [string]$ClarkeInstanceType = '',
  [string]$HarmonicsInstanceType = '',
  [string]$InterfaceInstanceType = '',
  [string]$AiInstanceType = 't3.small',
  [ValidateRange(8,16384)][int]$KafkaDiskGiB = 80,
  [ValidateRange(8,16384)][int]$InfluxDiskGiB = 100,
  [ValidateRange(8,16384)][int]$LokiDiskGiB = 20,
  [ValidateRange(8,16384)][int]$StorageDiskGiB = 20,
  [ValidateRange(8,16384)][int]$ClarkeDiskGiB = 20,
  [ValidateRange(8,16384)][int]$HarmonicsDiskGiB = 20,
  [ValidateRange(8,16384)][int]$InterfaceDiskGiB = 20,
  [ValidateRange(8,16384)][int]$AiDiskGiB = 30,
  [ValidateRange(1,168)][int]$KafkaRetentionHours = 2,
  [ValidateRange(1,16383)][int]$KafkaRetentionGiB = 24,
  [switch]$PreflightOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$state = Get-DeploymentStatePath
if (-not $PreflightOnly -and (Test-Path $state)) { throw "Existe un despliegue anterior o una creacion incompleta ($state). Revisa el estado y ejecuta .\scripts\destroy.ps1 antes de desplegar otra vez." }
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $Profile -Region $Region
$script:AwsFlags = @('--profile', $Profile, '--region', $Region, '--no-cli-pager')
function Invoke-Aws {
  param([Parameter(Mandatory=$true)][string[]]$Arguments)
  # Pass arguments explicitly as one array (PowerShell 5.1 compatible).
  $res = & aws @AwsFlags @Arguments
  if ($LASTEXITCODE -ne 0) { throw "AWS CLI fallo: aws $($Arguments -join ' ')" }
  return $res
}
$identity = Invoke-Aws -Arguments @('sts','get-caller-identity','--output','json') | Out-String | ConvertFrom-Json
$account = [string]$identity.Account
Write-Host "Authenticated AWS account: $account | region: $Region | profile: $Profile"
if (-not $VpcId) {
  $VpcId = (Invoke-Aws -Arguments @('ec2','describe-vpcs','--filters','Name=is-default,Values=true','--query','Vpcs[0].VpcId','--output','text') | Out-String).Trim()
}
if ([string]::IsNullOrWhiteSpace($VpcId) -or $VpcId -eq 'None') { throw 'Specify -VpcId: no default VPC was found.' }
if (-not $SubnetId) {
  $SubnetId = (Invoke-Aws -Arguments @('ec2','describe-subnets','--filters',"Name=vpc-id,Values=$VpcId",'Name=default-for-az,Values=true','--query','Subnets[0].SubnetId','--output','text') | Out-String).Trim()
}
if ([string]::IsNullOrWhiteSpace($SubnetId) -or $SubnetId -eq 'None') { throw 'Specify -SubnetId: no default subnet was found. It must be PUBLIC with an Internet Gateway route.' }
$subnetVpc=(Invoke-Aws -Arguments @('ec2','describe-subnets','--subnet-ids',$SubnetId,'--query','Subnets[0].VpcId','--output','text') | Out-String).Trim()
if ($subnetVpc -ne $VpcId) { throw "Subnet $SubnetId does not belong to VPC $VpcId" }
if ($KafkaRetentionGiB -ge $KafkaDiskGiB) {
  throw 'KafkaRetentionGiB debe ser menor que KafkaDiskGiB.'
}
$nodeTypes = [ordered]@{Kafka=$KafkaInstanceType; Influx=$InfluxInstanceType; Loki=$LokiInstanceType;
    Storage=$StorageInstanceType; Clarke=$ClarkeInstanceType; Harmonics=$HarmonicsInstanceType; Interface=$InterfaceInstanceType}
$defaultTypes = @{Influx='m7i-flex.large'; Loki='t3.small'; Storage='m7i-flex.large';
    Clarke='m7i-flex.large'; Harmonics='c7i-flex.large'; Interface='m7i-flex.large'}
foreach ($role in $defaultTypes.Keys) {
  if (-not $nodeTypes[$role]) {
    if ($StandardInstanceType) { $nodeTypes[$role] = $StandardInstanceType }
    else { $nodeTypes[$role] = $defaultTypes[$role] }
  }
}
. (Join-Path $PSScriptRoot 'capacity.ps1')
Test-DeploymentCapacity -NodeTypes $nodeTypes -SubnetId $SubnetId
if ($PreflightOnly) { return }
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Instala Python 3.11+ localmente para ejecutar package.py.' }
& python --version
if ($LASTEXITCODE -ne 0) { throw 'Python no se puede ejecutar. Comprueba el PATH de Windows.' }
if (-not $ProducerCidr) {
  $pub=([string](Invoke-RestMethod -Uri 'https://checkip.amazonaws.com' -TimeoutSec 12)).Trim()
  $ProducerCidr="$pub/32"
}
if (-not $ViewerCidr) { $ViewerCidr=$ProducerCidr }
foreach ($cidr in @($ProducerCidr,$ViewerCidr)) {
  if ($cidr -notmatch '^(\d{1,3}\.){3}\d{1,3}/32$') { throw "El laboratorio solo acepta IPv4 con prefijo /32: $cidr" }
  $address = $cidr.Substring(0, $cidr.Length - 3)
  $parsedIp = $null
  if (-not [System.Net.IPAddress]::TryParse($address, [ref]$parsedIp) -or
      $parsedIp.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) {
    throw "IPv4 no valida: $cidr"
  }
}
Write-Host "Restricting port 9093 to $ProducerCidr; port 8080 to $ViewerCidr"
# Generate the suffix for the private artifact bucket.
function RandomHex([int]$n) {
  $a = New-Object 'byte[]' $n
  $rng=[System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $rng.GetBytes($a) } finally { $rng.Dispose() }
  return [BitConverter]::ToString($a).Replace('-','').ToLowerInvariant()
}
$deployDir = Join-Path $Root 'deploy'
$bundle = Join-Path $Root ((Split-Path $Root -Leaf) + '-private.zip')
Write-Host "Validando plantilla CloudFormation..." -ForegroundColor Cyan

$template = Join-Path $deployDir 'aws-ec2-stack.yaml'

Invoke-Aws -Arguments @(
    'cloudformation', 'validate-template',
    '--template-body', "file://$template"
) | Out-Null

& python (Join-Path $deployDir 'package.py') --init-config --output $bundle
if ($LASTEXITCODE -ne 0) { throw 'Failed to package project' }
$bucket=("iec61850-"+$account+"-"+$Region+"-"+(RandomHex 4)).ToLowerInvariant()
Write-Host "Creating temporary PRIVATE S3 artifact bucket: $bucket"
if ($Region -eq 'us-east-1') { Invoke-Aws -Arguments @('s3api','create-bucket','--bucket',$bucket) | Out-Null }
else { Invoke-Aws -Arguments @('s3api','create-bucket','--bucket',$bucket,'--create-bucket-configuration',"LocationConstraint=$Region") | Out-Null }
# Record cleanup instructions as soon as the bucket exists, even if stack deployment fails.
$stateObj=[ordered]@{Profile=$Profile;Region=$Region;Stack=$Stack;Bucket=$bucket;Key='project.zip';ManagedBucket=$true}
$stateObj | ConvertTo-Json | Set-Content -Encoding UTF8 $state
Invoke-Aws -Arguments @('s3api','put-public-access-block','--bucket',$bucket,'--public-access-block-configuration','BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true') | Out-Null
Invoke-Aws -Arguments @('s3api','put-object','--bucket',$bucket,'--key','project.zip','--body',$bundle,'--server-side-encryption','AES256') | Out-Null

Write-Host "[OK] Plantilla validada." -ForegroundColor Green
Write-Host "Creando 7 EC2. Esto genera costos en AWS." -ForegroundColor Yellow

try {

    Invoke-Aws -Arguments @(
        'cloudformation', 'deploy',
        '--template-file', $template,
        '--stack-name', $Stack,
        '--capabilities', 'CAPABILITY_IAM',
        '--no-fail-on-empty-changeset',
        '--parameter-overrides',
        "VpcId=$VpcId",
        "PublicSubnetId=$SubnetId",
        "ProducerCidr=$ProducerCidr",
        "ViewerCidr=$ViewerCidr",
        "ArtifactBucket=$bucket",
        "ArtifactKey=project.zip",
        "KafkaInstanceType=$($nodeTypes.Kafka)",
        "InfluxInstanceType=$($nodeTypes.Influx)",
        "LokiInstanceType=$($nodeTypes.Loki)",
        "StorageInstanceType=$($nodeTypes.Storage)",
        "ClarkeInstanceType=$($nodeTypes.Clarke)",
        "HarmonicsInstanceType=$($nodeTypes.Harmonics)",
        "InterfaceInstanceType=$($nodeTypes.Interface)",
        "AiInstanceType=$AiInstanceType",
        "KafkaDiskGiB=$KafkaDiskGiB",
        "InfluxDiskGiB=$InfluxDiskGiB",
        "LokiDiskGiB=$LokiDiskGiB",
        "StorageDiskGiB=$StorageDiskGiB",
        "ClarkeDiskGiB=$ClarkeDiskGiB",
        "HarmonicsDiskGiB=$HarmonicsDiskGiB",
        "InterfaceDiskGiB=$InterfaceDiskGiB",
        "AiDiskGiB=$AiDiskGiB",
        "KafkaRetentionHours=$KafkaRetentionHours",
        "KafkaRetentionGiB=$KafkaRetentionGiB"
    ) | Out-Host

}
catch {

    Write-Host ""
    Write-Host "[ERROR] CloudFormation no pudo completar el despliegue." -ForegroundColor Red
    Write-Host "Consultando el motivo exacto en AWS..." -ForegroundColor Yellow

    $oldPreference = $ErrorActionPreference

    try {
        $ErrorActionPreference = 'Continue'

        & aws @AwsFlags cloudformation describe-stack-events `
            --stack-name $Stack `
            --max-items 40 `
            --query "StackEvents[?ResourceStatus=='CREATE_FAILED' || ResourceStatus=='UPDATE_FAILED'].[Timestamp,LogicalResourceId,ResourceStatus,ResourceStatusReason]" `
            --output table

        if ($LASTEXITCODE -ne 0) {
            Write-Warning "No se pudieron consultar los eventos. Revisa CloudFormation en AWS."
        }

    }
    finally {
        $ErrorActionPreference = $oldPreference
    }

    Write-Warning "Se conserva deploy/.state.json para permitir la limpieza segura."
    throw "Despliegue fallido. Revisa los eventos anteriores antes de volver a intentar."
}

Write-Host ""
Write-Host "[OK] CloudFormation recibio las senales de readiness." -ForegroundColor Green

Write-Host "Consultando direcciones IP actuales..." -ForegroundColor Cyan

& (Join-Path $PSScriptRoot 'status.ps1') `
    -Profile $Profile `
    -Region $Region `
    -Stack $Stack

Write-Host ""
Write-Host "[OK] Despliegue creado. Las IP fueron consultadas y la configuracion del productor fue actualizada." -ForegroundColor Green
Write-Host "Ejecuta smoke.ps1 para comprobar que todos los servicios estan listos."
