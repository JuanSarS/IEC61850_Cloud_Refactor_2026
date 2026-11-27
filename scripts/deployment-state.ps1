function Get-DeploymentStatePath {
    $canonical = Join-Path (Split-Path $PSScriptRoot -Parent) 'deploy/.state.json'
    $previous = Join-Path $PSScriptRoot '.state.json'
    if ((Test-Path -LiteralPath $canonical) -and (Test-Path -LiteralPath $previous)) {
        throw 'Existen deploy/.state.json y scripts/.state.json. Verifica cual corresponde al despliegue activo.'
    }
    if (Test-Path -LiteralPath $previous) { return $previous }
    return $canonical
}
