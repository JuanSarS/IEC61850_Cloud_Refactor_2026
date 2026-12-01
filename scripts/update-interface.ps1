# Windows PowerShell 5.1+. Update only the interface EC2, no new infrastructure.
[CmdletBinding()]
param([switch]$KeepArtifact,[ValidateSet('Storage','Clarke','Harmonics','Interface')][string]$Service='Interface')
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
. (Join-Path $PSScriptRoot 'deployment-state.ps1')
$stateFile = Get-DeploymentStatePath
if (-not (Test-Path $stateFile)) { throw 'Missing deploy/.state.json. Run from the deployed project.' }
$state = Get-Content $stateFile -Raw | ConvertFrom-Json
$Profile = [string]$state.Profile
$Region = [string]$state.Region
$Stack = [string]$state.Stack
$bucket = [string]$state.Bucket
if (-not $bucket -or -not $Stack) { throw 'Invalid deployment state.' }
. (Join-Path $PSScriptRoot 'ensure-auth.ps1')
Ensure-AwsSession -Profile $Profile -Region $Region
$env:AWS_CLI_OUTPUT_ENCODING = 'UTF-8'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$f = @('--profile',$Profile,'--region',$Region,'--no-cli-pager')
function Invoke-AwsChecked([string[]]$Arguments) {
    $v = & aws @f @Arguments
    if ($LASTEXITCODE -ne 0) { throw "AWS CLI failed: $($Arguments[0]) $($Arguments[1])" }
    return $v
}
$id = (Invoke-AwsChecked @('cloudformation','describe-stacks','--stack-name',$Stack,'--query',"Stacks[0].Outputs[?OutputKey=='${Service}InstanceId'].OutputValue | [0]",'--output','text') | Out-String).Trim()
if ($id -notmatch '^i-[0-9a-f]+$') { throw 'Interface instance not found.' }
Write-Host "Updating $Service on $id ($Region)" -ForegroundColor Cyan
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('iec-interface-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
$zip = Join-Path $tmp 'interface.zip'
$key = 'updates/interface-' + [guid]::NewGuid().ToString('N') + '.zip'
$uploaded = $false
$terminal = $false
$sent = $false
try {
    # Explicit source types only, no env files, state, caches or credentials.
    $python = @'
from pathlib import Path
import sys, zipfile
root = Path(sys.argv[1])
interface = root / 'interface'
assert (interface / 'front/index.html').is_file()
assert (interface / 'back/app/services/series_service.py').is_file()
shared = root / 'signal_processing'
assert (shared / 'harmonics.py').is_file()
runtime = [root / ('deploy/' + name) for name in ('compose.aws.yml', 'start-node.sh')]
with zipfile.ZipFile(sys.argv[2], 'w', zipfile.ZIP_DEFLATED) as z:
    role = sys.argv[3].lower()
    source = {'storage':'consumer_storage.py','harmonics':'harmonic_calc.py','clarke':'consumer_metrics.py'}
    files = [*interface.rglob('*'), *shared.glob('*.py'), *runtime] if role == 'interface' else [
        root / 'consumers' / source[role], root / 'consumers/common.py', *shared.glob('*.py')]
    for p in sorted(files):
        if not p.is_file() or p.is_symlink() or p.resolve() != p.absolute():
            continue
        rel = p.relative_to(root)
        if any(x.startswith('.') or x == '__pycache__' for x in rel.parts):
            continue
        if p not in runtime and p.suffix.lower() not in ('.js','.html','.css','.conf','.sh','.py','.dockerignore') and p.name not in ('Dockerfile','Dockerfile.aws','requirements.txt'):
            continue
        if p.suffix == '.sh':
            z.writestr(rel.as_posix(), p.read_bytes().replace(b"\r\n", b"\n"))
        else:
            z.write(p, rel.as_posix())
'@
    $pyFile = Join-Path $tmp 'package-interface.py'
    $python | Set-Content -LiteralPath $pyFile -Encoding ascii
    & python $pyFile $Root $zip $Service
    if ($LASTEXITCODE -ne 0) { throw 'Could not package interface.' }
    Invoke-AwsChecked @('s3api','put-object','--bucket',$bucket,'--key',$key,'--body',$zip,'--server-side-encryption','AES256') | Out-Null
    $uploaded = $true
    # EC2 role can read only the initial project.zip. A short-lived, read-only
    # presigned URL grants access to just this update without changing IAM.
    $url = (Invoke-AwsChecked @('s3','presign',"s3://$bucket/$key",'--expires-in','900') | Out-String).Trim()
    if (-not $url.StartsWith('https://')) { throw 'Invalid update URL.' }
    $url64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($url))
    $remote = @'
#!/bin/bash
set -euo pipefail
ROOT=/opt/iec61850/IEC61850_Cloud_Refactor_2026
cd "$ROOT"
WORK=$(mktemp -d /var/tmp/iec-interface.XXXXXX)
trap 'rm -rf "$WORK"' EXIT
# Do not echo URL or credentials.
URL=$(printf '%s' '__URL_BASE64__' | base64 -d)
curl -fsS --retry 3 --max-time 120 "$URL" -o "$WORK/interface.zip"
unset URL
unzip -oq "$WORK/interface.zip" -d "$WORK"
role=__ROLE__
case "$role" in
  interface) ASSETS=(interface signal_processing deploy/compose.aws.yml deploy/start-node.sh);;
  storage) ASSETS=(consumers/consumer_storage.py consumers/common.py signal_processing);;
  clarke) ASSETS=(consumers/consumer_metrics.py consumers/common.py signal_processing);;
  harmonics) ASSETS=(consumers/harmonic_calc.py consumers/common.py signal_processing);;
esac
BACKUP="$ROOT/interface-backup-$(date -u +%Y%m%dT%H%M%S)-$$"
for item in "${ASSETS[@]}"; do test -e "$WORK/$item"; done
mkdir -p "$BACKUP/deploy" "$BACKUP/consumers"
installed=()
backup_and_install() {
    local item
    for item in "${ASSETS[@]}"; do
        if [[ -e "$ROOT/$item" ]]; then mv "$ROOT/$item" "$BACKUP/$item" || return 1; fi
        installed+=("$item")
        mv "$WORK/$item" "$ROOT/$item" || return 1
    done
}
restore_assets() {
    local failed="$ROOT/interface-failed-$(date -u +%Y%m%dT%H%M%S)-$$" item
    mkdir -p "$failed/deploy" "$failed/consumers"
    for item in "${installed[@]}"; do
        if [[ -e "$ROOT/$item" ]]; then mv "$ROOT/$item" "$failed/$item"; fi
        if [[ -e "$BACKUP/$item" ]]; then mv "$BACKUP/$item" "$ROOT/$item"; fi
    done
}
start_interface() {
    if systemctl is-active --quiet iec61850-node.service; then
        bash deploy/start-node.sh "$role"
    else
        systemctl reset-failed iec61850-node.service || true
        systemctl start iec61850-node.service
    fi
}
check_interface() {
    if [[ "$role" != interface ]]; then
        bash deploy/check-node.sh "$role" || return 1
        local log
        log=$(docker logs --since 2m --tail 150 "iec61850-consumer-$role-1" 2>&1) || return 1
        if grep -Eq 'Traceback \(most recent call last\)|CRITICAL' <<< "$log"; then return 1; fi
        return 0
    fi
    for i in $(seq 1 12); do
        echo "Health check attempt $i/12"
        if curl -fsS --max-time 8 http://127.0.0.1:8080/ >/dev/null &&
           curl -fsS --max-time 20 http://127.0.0.1:8080/api/v1/health >/dev/null; then
            return 0
        fi
        sleep 5
    done
    return 1
}
if backup_and_install && start_interface && check_interface; then
    echo "[OK] $role rebuilt and readiness verified"
    echo "Backup: $BACKUP"
    docker ps --format '{{.Names}} {{.Status}}'
else
    echo '[ERROR] Interface update failed. Restoring previous code.' >&2
    journalctl -u iec61850-node.service -n 20 --no-pager >&2 || true
    restore_assets
    start_interface || true
    exit 1
fi
'@
    $remote = $remote.Replace('__URL_BASE64__',$url64).Replace('__ROLE__',$Service.ToLowerInvariant())
    # Normalize Windows CRLF to Linux LF before sending to SSM.
    $remote = $remote.Replace("`r`n", "`n").Replace("`r", "`n")
    $paramFile = Join-Path $tmp 'params.json'
    $remote = "bash <<'IEC_INTERFACE_UPDATE'" + [char]10 + $remote + [char]10 + 'IEC_INTERFACE_UPDATE'
    @{commands=@($remote);executionTimeout=@('1800')} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $paramFile -Encoding ascii
    $cmd = (Invoke-AwsChecked @('ssm','send-command','--instance-ids',$id,'--document-name','AWS-RunShellScript','--parameters',"file://$paramFile",'--query','Command.CommandId','--output','text') | Out-String).Trim()
    $sent = $true
    Write-Host "SSM command: $cmd"
    $deadline = (Get-Date).AddMinutes(32)
    $result = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 5
        $old = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $raw = & aws @f ssm get-command-invocation --command-id $cmd --instance-id $id --output json 2>$null
            $rc = $LASTEXITCODE
        } finally { $ErrorActionPreference = $old }
        if ($rc -ne 0 -or -not $raw) { continue }
        $result = ($raw | Out-String) | ConvertFrom-Json
        Write-Host "$Service $($result.Status)"
        if ($result.Status -in @('Success','Failed','Cancelled','TimedOut')) { $terminal = $true; break }
    }
    if ($result) {
        Write-Host $result.StandardOutputContent
        if ($result.Status -ne 'Success') { Write-Warning $result.StandardErrorContent }
    }
    if (-not $terminal -or $result.Status -ne 'Success') { throw 'Update not verified. Check the SSM command result before retrying.' }
    & (Join-Path $PSScriptRoot 'status.ps1') -Profile $Profile -Region $Region -Stack $Stack
    Write-Host '[OK] Open the interface and press Ctrl+F5.' -ForegroundColor Green
} finally {
    if ($uploaded -and -not $KeepArtifact -and ($terminal -or -not $sent)) {
        try { Invoke-AwsChecked @('s3api','delete-object','--bucket',$bucket,'--key',$key) | Out-Null } catch { Write-Warning "Could not delete private artifact: s3://$bucket/$key" }
    } elseif ($uploaded) {
        Write-Host "Private artifact retained: s3://$bucket/$key"
    }
    $tempRoot=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    if ((Split-Path -Parent (Resolve-Path -LiteralPath $tmp).Path) -eq $tempRoot) {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}
