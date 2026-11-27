[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
if (Get-Command aws -ErrorAction SilentlyContinue) {
  Write-Host 'AWS CLI already exists:'; & aws --version; exit 0
}
if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
  Write-Host 'winget unavailable. Download the official AWS CLI v2 Windows MSI:'
  Write-Host 'https://awscli.amazonaws.com/AWSCLIV2.msi'
  Write-Host 'Install, reopen PowerShell, then run aws --version.'
  exit 1
}
Write-Host 'Installing AWS CLI v2 with Windows Package Manager (Amazon.AWSCLI)...'
& winget install --id Amazon.AWSCLI --exact --source winget --accept-source-agreements --accept-package-agreements
if($LASTEXITCODE -ne 0) {throw 'Installation failed; use the official AWS MSI installer.'}
# Refresh the CURRENT PowerShell process PATH using well-known AWS CLI v2 paths.
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
try {
  $awsExe = Resolve-AwsCli
  Write-Host 'AWS CLI instalado y accesible en esta terminal:' -ForegroundColor Green
  & $awsExe --version
} catch {
  Write-Warning 'AWS CLI se instalo, pero el PATH aun no se actualizo. Abre otra terminal y prueba aws --version.'
}
