# PowerShell 5.1+; dot-source from AWS deployment/maintenance scripts.
# Uses an existing session, otherwise opens an interactive login for the SAME profile.
# The default profile here is the one used by the user's existing OpenDSS AWS setup.
$env:AWS_CLI_OUTPUT_ENCODING = "UTF-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
function Resolve-AwsCli {
    $found = Get-Command aws -ErrorAction SilentlyContinue
    if ($found -and $found.CommandType -eq 'Application') {
        return [string]$found.Source
    }

    # Windows installer and some user-scope installations do not refresh PATH
    # in the PowerShell terminal that launched winget.
    $candidates = @()
    if ($env:ProgramFiles) {
        $candidates += (Join-Path $env:ProgramFiles 'Amazon\AWSCLIV2\aws.exe')
    }
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA 'Programs\Amazon\AWSCLIV2\aws.exe')
    }
    $programFilesX86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
    if ($programFilesX86) {
        $candidates += (Join-Path $programFilesX86 'Amazon\AWSCLIV2\aws.exe')
    }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $folder = Split-Path -Path $candidate -Parent
            $env:Path = "$folder;$env:Path"
            return [string]$candidate
        }
    }
    throw 'No se encontro AWS CLI v2. Ejecuta .\scripts\install-awscli.ps1 o instala el MSI oficial.'
}

function Invoke-AwsQuiet {
    param(
        [Parameter(Mandatory=$true)][string]$AwsExe,
        [Parameter(Mandatory=$true)][string[]]$Arguments
    )
    # In Windows PowerShell 5.1, a native command writing to stderr can become
    # a terminating error when ErrorActionPreference = Stop. Ignore expected
    # auth-check errors, but always return the real native exit code.
    $originalPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $result = & $AwsExe @Arguments 2>$null
        $exitCode = $LASTEXITCODE
    } catch {
        $result = $null
        $exitCode = 1
    } finally {
        $ErrorActionPreference = $originalPreference
    }
    return [pscustomobject]@{ Ok = ($exitCode -eq 0); Output = @($result) }
}

function Ensure-AwsSession {
    [CmdletBinding()]
    param(
        [string]$Profile = 'opendss-deployer',
        [string]$Region = 'us-east-2'
    )

    $awsExe = Resolve-AwsCli
    Write-Host "AWS CLI: $awsExe"

    $identityArgs = @('sts','get-caller-identity','--profile',$Profile,'--region',$Region,'--output','json','--no-cli-pager')
    $check = Invoke-AwsQuiet -AwsExe $awsExe -Arguments $identityArgs
    if ($check.Ok) {
        $current = ($check.Output | Out-String | ConvertFrom-Json)
        Write-Host "Sesion AWS activa. Perfil: $Profile | Cuenta: $($current.Account)" -ForegroundColor Green
        return
    }

    Write-Host "No hay sesion AWS valida para '$Profile'. Iniciando acceso interactivo..." -ForegroundColor Yellow

    $ssoSession = Invoke-AwsQuiet -AwsExe $awsExe -Arguments @('configure','get','sso_session','--profile',$Profile)
    $ssoUrl = Invoke-AwsQuiet -AwsExe $awsExe -Arguments @('configure','get','sso_start_url','--profile',$Profile)
    $hasSso = (($ssoSession.Output | Out-String).Trim().Length -gt 0) -or (($ssoUrl.Output | Out-String).Trim().Length -gt 0)

    if ($hasSso) {
        Write-Host "El perfil '$Profile' utiliza IAM Identity Center. Ejecutando aws sso login..." -ForegroundColor Cyan
        & $awsExe sso login --profile $Profile --no-cli-pager
        if ($LASTEXITCODE -ne 0) { throw "No se pudo iniciar sesion SSO para '$Profile'." }
    } else {
        # aws login is supported by AWS CLI >= 2.32, including AWS CLI v2.42.4.
        # It uses console credentials and can initialize a named profile.
        Write-Host "Ejecutando aws login --profile $Profile (navegador de AWS)..." -ForegroundColor Cyan
        & $awsExe login --profile $Profile --region $Region --no-cli-pager
        if ($LASTEXITCODE -ne 0) {
            throw "Fallo aws login para '$Profile'. Si tu organizacion usa SSO, configura antes: aws configure sso --profile $Profile"
        }
    }

    $check = Invoke-AwsQuiet -AwsExe $awsExe -Arguments $identityArgs
    if (-not $check.Ok) {
        throw "AWS no devolvio una identidad valida para '$Profile'. Comprueba los permisos o vuelve a iniciar sesion."
    }
    $identity = ($check.Output | Out-String | ConvertFrom-Json)
    Write-Host "Sesion validada. Perfil: $Profile | Cuenta: $($identity.Account) | Region: $Region" -ForegroundColor Green
}
