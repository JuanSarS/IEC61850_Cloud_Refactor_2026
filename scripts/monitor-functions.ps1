# Pure display helpers for the Windows SSM monitor.
function Get-ObservationAge {
    param($Observed, [DateTimeOffset]$Now)
    if ($null -eq $Observed) { return $null }
    try {
        if ($Observed -is [DateTime]) { $stamp = [DateTimeOffset]$Observed.ToUniversalTime() }
        else { $stamp = [DateTimeOffset]::Parse([string]$Observed, [Globalization.CultureInfo]::InvariantCulture) }
        return [Math]::Round(($Now - $stamp).TotalSeconds, 1)
    } catch { return $null }
}

function Get-ObservationStatus {
    param($Age, [double]$MaxAge, $Active = $true, [switch]$Failed)
    if ($Failed -or ($null -ne $Age -and $Age -lt -5)) { return 'ERROR' }
    if ($null -eq $Age) { return 'NO DATA' }
    if ($Age -gt $MaxAge) { return 'STALE' }
    if (-not $Active) { return 'INACTIVE' }
    return 'ACTIVE'
}

function Get-BogotaDisplay([DateTimeOffset]$Now) {
    $zone = [TimeZoneInfo]::FindSystemTimeZoneById('SA Pacific Standard Time')
    return [TimeZoneInfo]::ConvertTime($Now, $zone).ToString('yyyy-MM-dd HH:mm:ss zzz')
}
