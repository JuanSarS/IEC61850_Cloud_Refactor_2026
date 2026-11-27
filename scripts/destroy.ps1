# Delete only resources identified by deploy/.state.json; never delete the local project.
[CmdletBinding()]
param([switch]$Yes)
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$state = Get-DeploymentStatePath
if(-not(Test-Path $state)){
  throw 'No existe deploy/.state.json. No se puede identificar con seguridad que recursos borrar.'
}
$s=Get-Content $state -Raw | ConvertFrom-Json
if(-not $Yes) {
  $answer=Read-Host "ELIMINAR stack '$($s.Stack)' y bucket temporal '$($s.Bucket)'? Escribe DELETE"
  if($answer -cne 'DELETE') {Write-Host 'Cancelado';exit 0}
}
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $s.Profile -Region $s.Region
$flags=@('--profile',$s.Profile,'--region',$s.Region,'--no-cli-pager')

# The state can exist even when an earlier deployment failed *before*
# CloudFormation created a stack. Do not let this prevent S3 cleanup.
$originalPreference = $ErrorActionPreference
try {
  $ErrorActionPreference='Continue'
  $stackProbe = & aws @flags cloudformation describe-stacks --stack-name $s.Stack --query 'Stacks[0].StackStatus' --output text 2>&1
  $probeExit = $LASTEXITCODE
} finally {
  $ErrorActionPreference=$originalPreference
}
if ($probeExit -eq 0) {
  Write-Host "Eliminando CloudFormation stack '$($s.Stack)'..." -ForegroundColor Yellow
  & aws @flags cloudformation delete-stack --stack-name $s.Stack
  if($LASTEXITCODE -ne 0){throw 'Fallo la solicitud de eliminacion de CloudFormation. Se conserva .state.json.'}
  & aws @flags cloudformation wait stack-delete-complete --stack-name $s.Stack
  if($LASTEXITCODE -ne 0){throw 'CloudFormation no completo la eliminacion. Revisa Events. Se conserva .state.json.'}
  Write-Host 'CloudFormation eliminado.' -ForegroundColor Green
} else {
  $detail = ($stackProbe | Out-String)
  if ($detail -match 'does not exist|does not exist|ValidationError') {
    Write-Warning 'El stack de CloudFormation no existe; probablemente se interrumpio el despliegue antes de crearlo.'
  } else {
    throw "No fue posible verificar el stack; no se eliminara S3 automaticamente. Detalle AWS: $detail"
  }
}
if($s.ManagedBucket) {
  Write-Host "Eliminando bucket temporal privado '$($s.Bucket)'..."
  & aws @flags s3 rm "s3://$($s.Bucket)/" --recursive
  if($LASTEXITCODE -ne 0){throw 'No se pudo vaciar el bucket temporal. Se conserva .state.json.'}
  & aws @flags s3api delete-bucket --bucket $s.Bucket
  if($LASTEXITCODE -ne 0){throw 'No se pudo eliminar el bucket temporal. Se conserva .state.json.'}
}
Remove-Item -LiteralPath $state -Force
Write-Host 'Limpieza terminada. Revisa AWS Billing y EC2 para detectar posibles recursos externos.' -ForegroundColor Green
Write-Host 'El productor local y las credenciales locales no fueron eliminados.'
