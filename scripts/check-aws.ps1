# Read-only AWS preflight. Explicit deployment options are also accepted by deploy.ps1 -PreflightOnly.
[CmdletBinding()]
param(
  [string]$Profile='opendss-deployer',
  [string]$Region='us-east-2',
  [string]$VpcId='',
  [string]$SubnetId=''
)
$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'deploy.ps1') -PreflightOnly -Profile $Profile -Region $Region -VpcId $VpcId -SubnetId $SubnetId
