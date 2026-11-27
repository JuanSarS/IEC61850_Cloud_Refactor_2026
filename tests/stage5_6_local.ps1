# Offline integration through Windows PowerShell 5.1. AWS and producer execution are doubles.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$fixture = Join-Path $root ('.venv/stage56-ps-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Force -Path (Join-Path $fixture 'scripts'),(Join-Path $fixture 'deploy')
foreach ($name in 'check-aws','deploy','capacity','deployment-state','run-producer') {
    Copy-Item -LiteralPath (Join-Path $root "scripts/$name.ps1") -Destination (Join-Path $fixture 'scripts')
}
'function Ensure-AwsSession { param($Profile, $Region) if ($Profile -ne "opendss-deployer" -or $Region -ne "us-east-2") { throw "Unexpected profile/region" } }' |
    Set-Content -Encoding ascii -LiteralPath (Join-Path $fixture 'scripts/ensure-auth.ps1')
'throw "No implicit AWS refresh in local diagnostic"' |
    Set-Content -Encoding ascii -LiteralPath (Join-Path $fixture 'scripts/status.ps1')

$global:Stage56TestScenario = 'ok'
function aws {
    $global:LASTEXITCODE = 0
    if ($args -contains 'get-caller-identity') { '{"Account":"fixture"}'; return }
    if ($args -contains 'describe-vpcs') { 'vpc-fixture'; return }
    if ($args -contains 'describe-subnets') {
        if ($args -contains 'Subnets[0].VpcId') { 'vpc-fixture'; return }
        elseif ($args -contains 'Subnets[0].SubnetId') { 'subnet-fixture'; return }
        '{"Subnets":[{"AvailabilityZone":"us-east-2a","State":"available","VpcId":"vpc-fixture"}]}'; return
    }
    if ($args -contains 'describe-route-tables') {
        if ($args -contains 'Name=association.subnet-id,Values=subnet-fixture') { '{"RouteTables":[]}'; return }
        if ($args -notcontains 'Name=association.main,Values=true') { throw 'Wrong route association lookup' }
        if ($global:Stage56TestScenario -eq 'no-igw') {
            '{"RouteTables":[{"Routes":[{"DestinationCidrBlock":"0.0.0.0/0","State":"active","NatGatewayId":"nat-fixture"}]}]}'
        } else {
            '{"RouteTables":[{"Routes":[{"DestinationCidrBlock":"0.0.0.0/0","State":"active","GatewayId":"igw-fixture"}]}]}'
        }
        return
    }
    if ($args -contains 'describe-instance-types') {
        $types = foreach ($name in 'm7i-flex.large','c7i-flex.large','t3.small','m7g.large') {
            $arch = if ($name -eq 'm7g.large') { 'arm64' } else { 'x86_64' }
            @{InstanceType=$name; ProcessorInfo=@{SupportedArchitectures=@($arch)};
              SupportedUsageClasses=@('on-demand'); VCpuInfo=@{DefaultVCpus=2}}
        }
        @{InstanceTypes=@($types)} | ConvertTo-Json -Depth 8 -Compress
        return
    }
    if ($args -contains 'describe-instance-type-offerings') {
        if ($args -notcontains 'Name=location,Values=us-east-2a') { throw 'Wrong AZ filter' }
        $types = 'm7i-flex.large','c7i-flex.large','t3.small','m7g.large'
        if ($global:Stage56TestScenario -eq 'unavailable') { $types = $types -ne 'c7i-flex.large' }
        @{InstanceTypeOfferings=@($types | ForEach-Object { @{InstanceType=$_} })} | ConvertTo-Json -Depth 8 -Compress
        return
    }
    if ($args -contains 'describe-instances') {
        '{"Reservations":[{"Instances":[{"InstanceType":"m7i-flex.large","Placement":{"Tenancy":"default"}},{"InstanceType":"t3.small","InstanceLifecycle":"spot","Placement":{"Tenancy":"default"}}]}]}'
        return
    }
    if ($args -contains 'describe-capacity-reservations') {
        '{"CapacityReservations":[{"InstanceType":"t3.small","AvailableInstanceCount":1}]}'; return
    }
    if ($args -contains 'get-service-quota') {
        if ($args -notcontains 'L-1216C47A') { throw 'Wrong quota code' }
        if ($global:Stage56TestScenario -eq 'quota') { '{"Quota":{"Value":17}}' }
        else { '{"Quota":{"Value":20}}' }
        return
    }
    throw "Unexpected test AWS call. Only read-only operations are allowed in this fixture."
}
function Expect-Failure([scriptblock]$Action, [string]$Pattern) {
    try { & $Action }
    catch {
        if ("$_" -notmatch $Pattern) { throw }
        return
    }
    throw "Expected failure matching $Pattern"
}

$deploy = Join-Path $fixture 'scripts/deploy.ps1'
& (Join-Path $fixture 'scripts/check-aws.ps1')
$global:Stage56TestScenario = 'unavailable'
Expect-Failure { & $deploy -PreflightOnly } 'c7i-flex.large para Harmonics no disponible'
$global:Stage56TestScenario = 'quota'
Expect-Failure { & $deploy -PreflightOnly } '4 usados \+ 14 requeridos'
$global:Stage56TestScenario = 'no-igw'
Expect-Failure { & $deploy -PreflightOnly } 'no tiene una ruta IPv4 activa'
$global:Stage56TestScenario = 'ok'
Expect-Failure { & $deploy -PreflightOnly -HarmonicsInstanceType m7g.large } 'no admite Linux x86_64'
Expect-Failure { & $deploy -PreflightOnly -KafkaDiskGiB 20 } 'KafkaRetentionGiB'
if (Test-Path -LiteralPath (Join-Path $fixture 'deploy/.state.json')) { throw 'Preflight wrote deployment state' }

function python {
    $global:LASTEXITCODE = 0
    $global:Stage56TestProducerArguments = @($args)
}
$launcher = Join-Path $fixture 'scripts/run-producer.ps1'
& $launcher -Mode MU320 -SelfTest
if (($global:Stage56TestProducerArguments -join '|') -ne 'mu320_productor_windows_final.py|--self-test') { throw 'Self-test args' }
& $launcher -Mode MU320 -Mu320Transport Null -Interface 'Lab NIC' -ActivePtp -Duration 17 -BatchSize 480 -Mu320Args @('--vlan','8','--spool','lab spool.jsonl')
$expected = 'mu320_productor_windows_final.py|--adapter|Lab NIC|--transport|null|--batch-size|480|--seconds|17|--active|--vlan|8|--spool|lab spool.jsonl'
if (($global:Stage56TestProducerArguments -join '|') -ne $expected) { throw 'MU320 arguments were not preserved' }
& $launcher -Mode MU320 -NoRefresh -Loop -Mu320Args @('--target','127.0.0.1:9093')
if ($global:Stage56TestProducerArguments -notcontains '0' -or $global:Stage56TestProducerArguments -notcontains 'kafka') { throw 'Kafka/loop args' }
'PASS Windows PowerShell 5.1 preflight and MU320 launcher'
