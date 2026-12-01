[CmdletBinding()]
param([ValidateRange(1,65535)][int]$Port=8765,[ValidateRange(3,300)][int]$ActivitySeconds=8)
$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$localUrl="http://127.0.0.1:$Port"
try { $existing=Invoke-RestMethod -Uri "$localUrl/local/status" -TimeoutSec 1 } catch { $existing=$null }
if ($existing.service -eq 'iec61850-lab' -and $existing.root -eq $root) {
    Start-Process "$localUrl/monitor"
    return
}
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
if (-not (Test-Path -LiteralPath (Get-DeploymentStatePath))) { throw 'Falta el estado del despliegue.' }
& (Join-Path $PSScriptRoot 'status.ps1')
& python (Join-Path $root 'monitor/local_server.py') --port $Port --activity $ActivitySeconds
if ($LASTEXITCODE -ne 0) { throw "Monitor local: codigo $LASTEXITCODE" }
