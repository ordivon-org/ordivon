param(
    [string]$Materializer = (Join-Path $PSScriptRoot '../packaging/windows/materialize_service.ps1')
)
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $Materializer).Path,[ref]$tokens,[ref]$errors)
if ($errors.Count -ne 0) { throw ($errors | Out-String) }
# Exercise the production transition guard without invoking any SCM or filesystem effects.
$assignment = $ast.Find({param($node) $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and $node.Left.Extent.Text -eq '$toolsChanged'},$true)
if ($null -eq $assignment) { throw 'transition guard not found' }
$statements = @($assignment.Parent.Statements)
$index = [Array]::IndexOf($statements,$assignment)
if ($index -lt 0) { throw 'transition guard not found in statement block' }
$guard = [scriptblock]::Create(($statements[$index..($index+3)] | ForEach-Object { $_.Extent.Text }) -join "`n")
$currentSurface = [pscustomobject]@{surfaceEpoch=20; packageVersion='1.2.3'; contractDigest='sha256:'+('a'*64)}
$cases = @(
 @{digest='b'; epoch=21; version='1.2.4'; names='same'; error=''},
 @{digest='b'; epoch=20; version='1.2.4'; names='same'; error='without advancing surfaceEpoch'},
 @{digest='b'; epoch=21; version='1.2.3'; names='same'; error='without advancing packageVersion'},
 @{digest='a'; epoch=21; version='1.2.4'; names='same'; error='surfaceEpoch changed while tool surface is unchanged'},
 @{digest='a'; epoch=20; version='1.2.3'; names='same'; error=''},
 @{digest='a'; epoch=21; version='1.2.4'; names='different'; error=''}
)
foreach ($case in $cases) {
    $candidateSurface = [pscustomobject]@{surfaceEpoch=$case.epoch; packageVersion=$case.version; contractDigest='sha256:'+($case.digest*64)}
    $candidateToolJson=$case.names
    $currentToolJson='same'
    $observed=''
    try { & $guard } catch { $observed=$_.Exception.Message }
    if (($case.error -eq '' -and $observed -ne '') -or ($case.error -ne '' -and -not $observed.Contains($case.error))) {
        throw "unexpected transition result: expected '$($case.error)', got '$observed'"
    }
}
Write-Output 'native_surface_transition=PASS cases=6'
