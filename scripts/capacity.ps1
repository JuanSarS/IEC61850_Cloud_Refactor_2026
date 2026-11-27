# Shared by deploy.ps1 and its read-only preflight. Invoke-Aws is supplied by deploy.ps1.
function Read-CapacityJson([string[]]$Arguments) {
    $json = Invoke-Aws -Arguments ($Arguments + @('--output','json'))
    return ($json | Out-String | ConvertFrom-Json)
}

function Get-InstanceTypeCatalog([string[]]$Types) {
    $catalog = @{}
    for ($offset = 0; $offset -lt $Types.Count; $offset += 100) {
        $end = [Math]::Min($offset + 99, $Types.Count - 1)
        $names = $Types[$offset..$end] -join ','
        $result = Read-CapacityJson @('ec2','describe-instance-types','--filters',"Name=instance-type,Values=$names")
        foreach ($type in $result.InstanceTypes) {
            $catalog[$type.InstanceType] = $type
        }
    }
    return $catalog
}

function Test-DeploymentCapacity {
    param(
        [Parameter(Mandatory=$true)][System.Collections.IDictionary]$NodeTypes,
        [Parameter(Mandatory=$true)][string]$SubnetId
    )
    $familyPattern = '^[acdhimrtz][0-9][a-z0-9-]*\.[a-z0-9]+$'
    foreach ($role in $NodeTypes.Keys) {
        if ($NodeTypes[$role] -cnotmatch $familyPattern) {
            throw "$role requiere un tipo EC2 Standard On-Demand. Recibido: $($NodeTypes[$role])"
        }
    }
    $subnet = Read-CapacityJson @('ec2','describe-subnets','--subnet-ids',$SubnetId)
    $zone = $subnet.Subnets[0].AvailabilityZone
    if (-not $zone -or $subnet.Subnets[0].State -ne 'available') {
        throw "La subred $SubnetId no esta disponible."
    }
    $vpc = $subnet.Subnets[0].VpcId
    $routes = Read-CapacityJson @('ec2','describe-route-tables','--filters',"Name=association.subnet-id,Values=$SubnetId")
    if (-not @($routes.RouteTables).Count) {
        $routes = Read-CapacityJson @('ec2','describe-route-tables','--filters',"Name=vpc-id,Values=$vpc",'Name=association.main,Values=true')
    }
    $internet = @($routes.RouteTables | ForEach-Object { $_.Routes } | Where-Object {
        $_.PSObject.Properties['DestinationCidrBlock'] -and $_.DestinationCidrBlock -eq '0.0.0.0/0' -and
        $_.State -eq 'active' -and $_.PSObject.Properties['GatewayId'] -and $_.GatewayId -like 'igw-*'
    })
    if (-not $internet.Count) { throw "La subred $SubnetId no tiene una ruta IPv4 activa a un Internet Gateway." }
    $wanted = @($NodeTypes.Values | Sort-Object -Unique)
    $catalog = Get-InstanceTypeCatalog $wanted
    $joined = $wanted -join ','
    $result = Read-CapacityJson @('ec2','describe-instance-type-offerings','--location-type','availability-zone',
                                  '--filters',"Name=location,Values=$zone","Name=instance-type,Values=$joined")
    $offered = @($result.InstanceTypeOfferings | ForEach-Object { $_.InstanceType })
    $required = 0
    foreach ($role in $NodeTypes.Keys) {
        $name = $NodeTypes[$role]
        $type = $catalog[$name]
        if ($null -eq $type -or $name -notin $offered) { throw "Tipo $name para $role no disponible en $zone." }
        if ('x86_64' -notin $type.ProcessorInfo.SupportedArchitectures -or 'on-demand' -notin $type.SupportedUsageClasses) {
            throw "Tipo $name para $role no admite Linux x86_64 On-Demand."
        }
        $required += [int]$type.VCpuInfo.DefaultVCpus
    }

    $running = Read-CapacityJson @('ec2','describe-instances','--filters','Name=instance-state-name,Values=running')
    $reservations = Read-CapacityJson @('ec2','describe-capacity-reservations','--filters','Name=state,Values=active')
    $usedCounts = @{}
    foreach ($reservation in $running.Reservations) {
        foreach ($instance in $reservation.Instances) {
            if ($instance.InstanceType -match $familyPattern -and -not $instance.PSObject.Properties['InstanceLifecycle'] -and
                $instance.Placement.Tenancy -ne 'host') {
                $usedCounts[$instance.InstanceType] += 1
            }
        }
    }
    foreach ($reservation in $reservations.CapacityReservations) {
        if ($reservation.InstanceType -match $familyPattern) {
            $usedCounts[$reservation.InstanceType] += [int]$reservation.AvailableInstanceCount
        }
    }
    $existingTypes = @($usedCounts.Keys | Where-Object { -not $catalog.ContainsKey($_) })
    if ($existingTypes.Count) {
        $extraCatalog = Get-InstanceTypeCatalog $existingTypes
        foreach ($name in $extraCatalog.Keys) { $catalog[$name] = $extraCatalog[$name] }
    }
    $used = 0
    foreach ($name in $usedCounts.Keys) {
        if (-not $catalog.ContainsKey($name)) { throw "No se pudo calcular el uso de cuota para $name." }
        $used += $usedCounts[$name] * [int]$catalog[$name].VCpuInfo.DefaultVCpus
    }
    $response = Read-CapacityJson @('service-quotas','get-service-quota','--service-code','ec2','--quota-code','L-1216C47A')
    $limit = [double]$response.Quota.Value
    if ($required + $used -gt $limit) {
        throw "Cuota EC2 Standard On-Demand insuficiente en la region ($used usados + $required requeridos > $limit)."
    }
    Write-Host "[PREFLIGHT] $zone, tipos x86_64 On-Demand ofrecidos, vCPU Standard $used en uso + $required requeridos / $limit."
}
