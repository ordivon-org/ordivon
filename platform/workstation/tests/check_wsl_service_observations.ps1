# Exercise the actual function body without launching WSL or changing a service.
param([string]$Entry = (Join-Path $PSScriptRoot '../workstation/providers/windows_wsl_service/WindowsWslServiceControlProvider.ps1'))
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$errors = $null
$tree = [Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path $Entry).Path, [ref]$null, [ref]$errors)
if ($errors) { throw $errors[0] }
$reader = $tree.Find({param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -eq 'Get-UnitState'
}, $false).Body.GetScriptBlock()
$names = @('ordivon-runtime.service','ordivon-host-v2.service')
$active = @(
    @{unit=$names[1];load='loaded';active='active'},
    @{unit=$names[0];load='loaded';active='active'}
)
function Invoke-WslCommand([string[]]$Arguments) {
    $script:calls += ,$Arguments
    if ($Arguments[0] -cne '/usr/bin/systemctl') { throw 'unexpected executable' }
    if ($Arguments[1] -ceq 'list-units') {
        if ($Arguments.Count -ne 7 -or ($Arguments[2..6] -join ' ') -cne ("--all --no-pager --output=json " + ($names -join ' '))) {
            throw 'bad batch query'
        }
        if ($batchCode -eq -1) { throw 'native transport exception' }
        return @{exitCode=$batchCode;output=@($batch)}
    }
    if ($Arguments[1] -cne 'is-active' -or $Arguments.Count -ne 3 -or $Arguments[2] -cnotin $names) {
        throw 'unexpected service action'
    }
    if ($Arguments[2] -ceq $names[1]) { return @{exitCode=$diagnosticCode;output=@($diagnostic)} }
    return @{exitCode=0;output=@('active')}
}

function Check($case,$batch,$batchCode,$diagnostic,$diagnosticCode,$expected,$count) {
    $script:calls = @()
    $observed = @(& $reader $names)
    if ($calls.Count -ne $count -or $observed.Count -ne 2 -or
        ($observed.unit -join ',') -cne ($names -join ',') -or
        $observed[0].state -cne 'active' -or $observed[0].exitCode -ne 0 -or
        $observed[1].state -cne $expected -or $observed[1].exitCode -ne $diagnosticCode) {
        throw "$case unexpected observations: $($observed | ConvertTo-Json -Compress); calls=$($calls.Count)"
    }
    [ordered]@{case=$case;calls=$calls.Count;states=$observed.state} | ConvertTo-Json -Compress
}

$Command = 'probe'
$valid = ConvertTo-Json -InputObject $active -Compress
Check 'unordered' $valid 0 'active' 0 'active' 1
Check 'missing' ('[' + ($active[1] | ConvertTo-Json -Compress) + ']') 0 'unknown' 4 'unknown' 3
Check 'duplicate' (ConvertTo-Json -InputObject @($active[0],$active[0])) 0 'failed' 3 'failed' 3
Check 'unsupported' 'unknown output format' 1 'active' 0 'active' 3
Check 'malformed' '{' 0 'failed' 3 'failed' 3
Check 'transport' $valid 1 'active' 1 'unknown' 3
Check 'denied' 'access denied' 1 'denied' 1 'denied' 3
Check 'native-throws' '' -1 'inactive' 3 'inactive' 3
Check 'mixed-lines' $valid 1 @('active','failed') 0 'unknown' 3
Check 'wrong-name' ($valid.Replace('ordivon-host-v2','unrelated')) 0 'inactive' 3 'inactive' 3
Check 'not-loaded' ($valid.Replace('loaded','error')) 0 'inactive' 3 'inactive' 3
Check 'array-state' ($valid.Replace('"active":"active"','"active":["active"]')) 0 'inactive' 3 'inactive' 3
Check 'recovered' $valid 0 'active' 0 'active' 1
foreach ($state in @('inactive','failed')) {
    $active[0].active = $state
    Check $state (ConvertTo-Json -InputObject $active) 0 $state 3 $state 3
}
$Command = 'ensure'
Check 'ensure' $valid 0 'inactive' 3 'inactive' 2
