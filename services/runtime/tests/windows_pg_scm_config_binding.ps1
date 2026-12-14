#requires -version 5.1
# Pure source-bound test: extract only the original commitment functions.
# No SCM access, Runtime process, production environment, or credential read.
param([string]$Operator=(Join-Path $PSScriptRoot '../packaging/windows/activate-ordivon-runtime-pg-service.ps1'))
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
. (Join-Path (Split-Path (Resolve-Path $Operator).Path -Parent) 'windows-pg-release-provenance.ps1')
$tokens=$null;$errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $Operator).Path,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw ($errors|Out-String) }
foreach ($name in @('Assert-Commitment','Assert-PgEnvironmentBindings','Assert-Commitments','Read-CommittedEnvironment','Assert-SamePgConfiguration','Get-PgBrokerCommand')) {
    $fn=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true)
    if ($null -eq $fn) { throw "Missing original function $name" }
    . ([scriptblock]::Create($fn.Extent.Text))
}
$probe=Join-Path $PSScriptRoot '../scripts/windows-native-runtime-pg-acceptance.ps1'
$ast=[System.Management.Automation.Language.Parser]::ParseFile($probe,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw ($errors|Out-String) }
$fn=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Assert-PgSession1ActiveIdentity'},$true)
if ($null -eq $fn) { throw 'Missing original consumer identity function' }
. ([scriptblock]::Create($fn.Extent.Text))
$fixture=Join-Path ([IO.Path]::GetTempPath()) ('ordivon-scm-config-'+[Guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $fixture
try {
    $LegacyBinary=Join-Path $fixture 'legacy.bin';$PgBinary=Join-Path $fixture 'pg.bin'
    $PgLauncher=Join-Path $fixture 'launcher.bin';$PgEnvironment=Join-Path $fixture 'candidate.env';$PgReleaseManifest=Join-Path $fixture 'manifest.json'
    $TokenFile=Join-Path $fixture 'token-reference-only'
    foreach ($p in @($LegacyBinary,$PgBinary,$PgLauncher)) { [IO.File]::WriteAllText($p,'fixture') }
    $ExpectedLegacySha256=(Get-FileHash $LegacyBinary).Hash
    $ExpectedPgSha256=(Get-FileHash $PgBinary).Hash
    $ExpectedLauncherSha256=(Get-FileHash $PgLauncher).Hash
    $ExpectedSourceCommit='b'*40
    $release=[ordered]@{schemaVersion=1;kind='ordivon.windows-pg-release';truthRole='builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof';source=[ordered]@{commit=$ExpectedSourceCommit;runtimeTree=('c'*40);runtimeSourceArchiveSha256=('d'*64);cargoLockSha256=('e'*64)};files=@([ordered]@{path='ordivon-runtime-pg.exe';size=(Get-Item $PgBinary).Length;sha256=$ExpectedPgSha256.ToLowerInvariant()},[ordered]@{path='ordivon-windows-pg-job-launcher.exe';size=(Get-Item $PgLauncher).Length;sha256=$ExpectedLauncherSha256.ToLowerInvariant()})}
    [IO.File]::WriteAllText($PgReleaseManifest,($release|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))
    $ExpectedReleaseManifestSha256=(Get-FileHash $PgReleaseManifest).Hash
    $PgImagePath='"'+$PgBinary+'" --windows-service --env-file "'+$PgEnvironment+'"'
    $LegacyImagePath='"'+$LegacyBinary+'"'
    $Direction='Activate';$selectedQualification=$true
    $PgEndpoint='http://127.0.0.1:19001/mcp';$ExpectedNodeId='windows-pg-fixture'
    $sid='S-1-5-21-111-222-333-1001'
    $other='S-1-5-21-111-222-333-1002'
    $lines=@("ORDIVON_PG_RUNNER=$PgLauncher","ORDIVON_PG_BIND=127.0.0.1:19001",
        "ORDIVON_NODE_ID=$ExpectedNodeId","ORDIVON_BEARER_TOKEN_FILE=$TokenFile","ORDIVON_PG_INTERACTIVE_WORKSPACE_SID=$sid")
    $utf8=[Text.UTF8Encoding]::new($false)
    function Write-Fixture([string[]]$body) {
        [IO.File]::WriteAllLines($PgEnvironment,$body,$utf8)
        (Get-FileHash $PgEnvironment).Hash
    }
    function Expect-Rejection([string]$label,[string]$pattern) {
        $caught=$false
        try { Assert-Commitments } catch {
            if ($_.Exception.Message -notmatch $pattern) { throw }
            $caught=$true
        }
        if (-not $caught) { throw "Expected rejection: $label" }
        Write-Output "PASS $label"
    }
    $ExpectedEnvironmentSha256=Write-Fixture $lines
    Assert-Commitments
    if ((Assert-PgEnvironmentBindings -PassInteractiveSid) -cne $sid) { throw 'Committed interactive SID differs' }
    Assert-PgSession1ActiveIdentity ([pscustomobject]@{userSid=$sid;sessionId=1}) $sid 1
    'PASS exact selected bindings and interactive account'
    foreach ($bad in @(@{userSid=$other;sessionId=1},@{userSid=$sid;sessionId=2},@{userSid=$sid;sessionId='1'})) {
        $caught=$false
        try { Assert-PgSession1ActiveIdentity ([pscustomobject]$bad) $sid 1 }
        catch { if ($_.Exception.Message -notmatch 'OPERATOR_ACCOUNT_IDENTITY_MISMATCH') {throw}; $caught=$true }
        if (-not $caught) { throw 'Incorrect interactive account/session accepted' }
    }
    'PASS wrong interactive account, session, and type refused'
    $ExpectedEnvironmentSha256=Write-Fixture @($lines | Where-Object { -not $_.StartsWith('ORDIVON_PG_INTERACTIVE_WORKSPACE_SID=') })
    Expect-Rejection 'missing interactive SID' 'one exact committed interactive account SID'
    $ExpectedEnvironmentSha256=Write-Fixture @($lines | ForEach-Object { if ($_.StartsWith('ORDIVON_PG_INTERACTIVE_WORKSPACE_SID=')) {'ORDIVON_PG_INTERACTIVE_WORKSPACE_SID=S-1-5-18'} else {$_} })
    Expect-Rejection 'system SID not interactive account' 'one exact committed interactive account SID'
    $ExpectedEnvironmentSha256=Write-Fixture ($lines + $lines[-1])
    Expect-Rejection 'duplicate interactive SID' 'duplicate'
    $ExpectedEnvironmentSha256=Write-Fixture $lines
    [IO.File]::AppendAllText($PgEnvironment,'# changed')
    $caught=$false
    try { Assert-PgEnvironmentBindings -PassInteractiveSid | Out-Null } catch {if ($_.Exception.Message -notmatch 'bytes changed') {throw};$caught=$true}
    if (-not $caught) {throw 'Changed committed bytes accepted'}
    'PASS changed identity carrier bytes refused'
    $ExpectedEnvironmentSha256=Write-Fixture @('x'*65537)
    Expect-Rejection 'oversized environment' 'parser bound'

    foreach ($key in @('ORDIVON_PG_RUNNER','ORDIVON_PG_BIND','ORDIVON_NODE_ID','ORDIVON_BEARER_TOKEN_FILE')) {
        $wrong=@($lines | ForEach-Object { if ($_.StartsWith($key+'=')) { $key+'=wrong' } else { $_ } })
        $ExpectedEnvironmentSha256=Write-Fixture $wrong
        Expect-Rejection "rehashed wrong $key" $key
        $ExpectedEnvironmentSha256=Write-Fixture @($lines | Where-Object { -not $_.StartsWith($key+'=') })
        Expect-Rejection "rehashed missing $key" $key
    }
    $ExpectedEnvironmentSha256=Write-Fixture ($lines+$lines[0])
    Expect-Rejection 'duplicate configuration key' 'duplicate'
    $ExpectedEnvironmentSha256=Write-Fixture $lines
    $originalManifestSha=$ExpectedReleaseManifestSha256
    $ExpectedReleaseManifestSha256='0'*64
    Expect-Rejection 'changed release manifest digest' 'manifest digest changed'
    $ExpectedReleaseManifestSha256=$originalManifestSha
    $selectedQualification=$false
    $ExpectedEnvironmentSha256=Write-Fixture @($lines[0])
    Assert-Commitments
    'PASS manual stage still binds launcher'
    $ExpectedEnvironmentSha256=Write-Fixture @('ORDIVON_PG_RUNNER=wrong')
    Expect-Rejection 'manual stage wrong launcher' 'ORDIVON_PG_RUNNER'
    $Direction='RestoreLegacy'
    Assert-Commitments
    'PASS explicit restore independent of candidate configuration binding'
    # Same-service updates preserve exact configuration bytes except for one
    # Launcher binding; no SCM, token or real PG source is consumed here.
    $PreviousPgEnvironment=Join-Path $fixture 'previous.env'
    $PreviousPgLauncher=Join-Path $fixture 'previous-launcher.bin'
    [IO.File]::WriteAllText($PreviousPgLauncher,'prior fixture launcher')
    $priorLines=@("ORDIVON_PG_RUNNER=$PreviousPgLauncher",'ORDIVON_PG_SCHEMA=fresh',('ORDIVON_PG_SOURCE_SHA256='+('a'*64)),'# preserve exactly')
    [IO.File]::WriteAllLines($PreviousPgEnvironment,$priorLines,$utf8)
    $ExpectedPreviousEnvironmentSha256=(Get-FileHash $PreviousPgEnvironment).Hash
    $nextLines=@($priorLines | ForEach-Object {if($_.StartsWith('ORDIVON_PG_RUNNER=')) {"ORDIVON_PG_RUNNER=$PgLauncher"} else {$_}})
    $ExpectedEnvironmentSha256=Write-Fixture $nextLines
    Assert-SamePgConfiguration
    'PASS exact same-service PG Launcher-only configuration change'
    foreach($change in @('ORDIVON_PG_SCHEMA=other',('ORDIVON_PG_SOURCE_SHA256='+('b'*64)),'# changed')) {
        $key=($change -split '=',2)[0]
        $bad=@($nextLines|ForEach-Object {if($_.StartsWith($key+'=') -or ($_ -eq '# preserve exactly' -and $change -eq '# changed')) {$change} else {$_}})
        if (($bad -join '|') -ceq ($nextLines -join '|')) { throw 'mutation fixture did not change bytes' }
        $ExpectedEnvironmentSha256=Write-Fixture $bad
        $rejected=$false
        try { Assert-SamePgConfiguration } catch {if($_.Exception.Message -notmatch 'changes configuration beyond'){throw};$rejected=$true}
        if(-not $rejected){throw 'PG configuration mutation accepted'}
    }
    'PASS same-service PG schema, source and unrelated bytes protected'
    $ExpectedEnvironmentSha256=Write-Fixture $nextLines
    [IO.File]::AppendAllText($PreviousPgEnvironment,'# changed after observation')
    $rejected=$false
    try { Assert-SamePgConfiguration } catch {if($_.Exception.Message -notmatch 'commitment differs|bytes changed'){throw};$rejected=$true}
    if(-not $rejected){throw 'stale previous configuration accepted'}
    'PASS stale previous environment digest refused'
    [IO.File]::WriteAllLines($PreviousPgEnvironment,($priorLines+@('ORDIVON_WINDOWS_PRIVILEGED_BROKER_PIPE=fixture')),$utf8)
    $ExpectedPreviousEnvironmentSha256=(Get-FileHash $PreviousPgEnvironment).Hash
    $rejected=$false
    try { Assert-SamePgConfiguration } catch {if($_.Exception.Message -notmatch 'coordinated Broker'){throw};$rejected=$true}
    if(-not $rejected){throw 'uncoordinated Broker accepted'}
    'PASS uncoordinated Broker configuration refused'

    $PackageRoot=Join-Path $fixture 'verified package'
    $oldBroker=Join-Path $fixture 'old broker.exe'
    $newBroker=Join-Path $PackageRoot 'ordivon-windows-privileged-broker.exe'
    $ExpectedPreviousLauncherSha256=(Get-FileHash $PreviousPgLauncher).Hash.ToLowerInvariant()
    $prefix=' --service --service-name FixtureBroker --pipe-name FixturePipe --launcher-path '
    $suffix=' --allowed-client-sid S-1-5-18 --allowed-bundle-root "fixture only"'
    $image='"'+$oldBroker+'"'+$prefix+'"'+$PreviousPgLauncher+'" --launcher-sha256 '+$ExpectedPreviousLauncherSha256+$suffix
    $pair=@{service='FixtureBroker';previousBinary=$oldBroker;pipe='FixturePipe';previousImage=$image}
    $before=$priorLines+@("ORDIVON_WINDOWS_PRIVILEGED_BROKER_PATH=$oldBroker",'ORDIVON_WINDOWS_PRIVILEGED_BROKER_PIPE=FixturePipe')
    $after=$nextLines+@("ORDIVON_WINDOWS_PRIVILEGED_BROKER_PATH=$newBroker",'ORDIVON_WINDOWS_PRIVILEGED_BROKER_PIPE=FixturePipe')
    [IO.File]::WriteAllLines($PreviousPgEnvironment,$before,$utf8)
    $ExpectedPreviousEnvironmentSha256=(Get-FileHash $PreviousPgEnvironment).Hash
    $ExpectedEnvironmentSha256=Write-Fixture $after
    Assert-SamePgConfiguration $pair
    $target='"'+$newBroker+'"'+$prefix+'"'+$PgLauncher+'" --launcher-sha256 '+$ExpectedLauncherSha256.ToLowerInvariant()+$suffix
    if((Get-PgBrokerCommand $pair) -cne $target){throw 'Broker argument preservation differs'}
    foreach($bad in @($image.Replace('FixturePipe','NoPipe'),$image.Replace($ExpectedPreviousLauncherSha256,('0'*64)),($image+' --launcher-path extra'))) {
        $pair.previousImage=$bad;$denied=$false
        try { $null=Get-PgBrokerCommand $pair } catch {$denied=$true}
        if(-not $denied){throw 'Stale or ambiguous broker command accepted'}
    }
    $pair.previousImage=$image
    $ExpectedEnvironmentSha256=Write-Fixture @($after | ForEach-Object {$_.Replace('FixturePipe','NoPipe')})
    $denied=$false
    try { Assert-SamePgConfiguration $pair } catch {$denied=$true}
    if(-not $denied){throw 'Changed broker pipe accepted'}
    'PASS pair launch pin and stable pipe, authority and unrelated environment'

} finally { Remove-Item -LiteralPath $fixture -Recurse -Force }
