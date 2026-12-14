#requires -version 5.1
<#
Opt-in native Windows SCM acceptance. Run from an elevated test operator
session. Only two unique, disposable own-process fixture services are
created; neither service is an actual Runtime or database Writer.
#>
[CmdletBinding()]
param(
    [string]$Operator=(Join-Path $PSScriptRoot '..\packaging\windows\activate-ordivon-runtime-pg-service.ps1')
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$run=[Guid]::NewGuid().ToString('N').Substring(0,12)
$root=Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) ("OrdivonGcaPgScmFixture-"+$run)
$legacy="OrdivonGcaScmFixtureLegacy$run"
$pg="OrdivonGcaScmFixturePg$run"
if ((Test-Path -LiteralPath $root) -or (Get-Service -Name $legacy -ErrorAction SilentlyContinue) -or (Get-Service -Name $pg -ErrorAction SilentlyContinue)) { throw 'fixture identity already exists' }
$null=New-Item -ItemType Directory -Path $root
$sc="$env:SystemRoot\System32\sc.exe"
$legacyExe=Join-Path $root 'legacy.exe'
$pgExe=Join-Path $root 'pg.exe'
$envFile=Join-Path $root 'pg-fixture.env'
$launcher=Join-Path $root 'launcher-fixture.bin'
$manifest=Join-Path $root 'manifest.json'
function Assert-State($name,$status,$mode) {
    $v=Get-Service -Name $name
    if ($v.Status -ne $status -or $v.StartType -ne $mode) { throw "Unexpected state $name $($v.Status) $($v.StartType)" }
}
function Compile-Service($name,$exe,[switch]$FailStart) {
    $fail=if($FailStart){'true'}else{'false'}
    $code=@"
using System;
using System.IO;
using System.ServiceProcess;
public sealed class Fixture : ServiceBase {
    private readonly string env;
    private Fixture(string p) { ServiceName="$name"; env=p; CanStop=true; }
    protected override void OnStart(string[] args) {
        if ($fail || (env != null && File.ReadAllText(env).Contains("# FAIL"))) throw new InvalidOperationException("fixture start failure");
    }
    protected override void OnStop() {}
    public static void Main(string[] args) { ServiceBase.Run(new Fixture(args.Length==3?args[2]:null)); }
}
"@
    $cs=Join-Path $root ($name+'.cs')
    [IO.File]::WriteAllText($cs,$code)
    & "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /r:System.ServiceProcess.dll "/out:$exe" $cs
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $exe)) { throw 'fixture compile failed' }
}
function Get-WriterPid($name){ return [uint32](Get-CimInstance Win32_Service -Filter "Name='$name'").ProcessId }
function Expect-Reject([scriptblock]$action,[string]$pattern) {
    $caught=$false
    try { & $action | Out-Null } catch { if ($_.Exception.Message -notmatch $pattern){throw}; $caught=$true }
    if (-not $caught) { throw 'expected rejection absent' }
}
try {
    $Operator=(Resolve-Path -LiteralPath $Operator).Path
    $errors=$null;$tokens=$null
    [System.Management.Automation.Language.Parser]::ParseFile($Operator,[ref]$tokens,[ref]$errors)|Out-Null
    if ($errors.Count) { throw ($errors|Out-String) }
    'PASS_NATIVE_SCRIPT_PARSER'
    & (Join-Path $PSScriptRoot 'windows_pg_scm_config_binding.ps1') -Operator $Operator
    Compile-Service $legacy $legacyExe
    Compile-Service $pg $pgExe
    [IO.File]::WriteAllText($envFile,('ORDIVON_PG_RUNNER='+$launcher))
    [IO.File]::WriteAllText($launcher,'fixture only')
    $sourceCommit='b'*40
    $release=[ordered]@{schemaVersion=1;kind='ordivon.windows-pg-release';truthRole='builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof';source=[ordered]@{commit=$sourceCommit;runtimeTree=('c'*40);runtimeSourceArchiveSha256=('d'*64);cargoLockSha256=('e'*64)};files=@([ordered]@{path='ordivon-runtime-pg.exe';size=(Get-Item $pgExe).Length;sha256=(Get-FileHash $pgExe).Hash.ToLowerInvariant()},[ordered]@{path='ordivon-windows-pg-job-launcher.exe';size=(Get-Item $launcher).Length;sha256=(Get-FileHash $launcher).Hash.ToLowerInvariant()})}
    [IO.File]::WriteAllText($manifest,($release|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))
    $oldImage='"'+$legacyExe+'"'
    $newImage='"'+$pgExe+'" --windows-service --env-file "'+$envFile+'"'
    # The fixture services do not run Runtime, PG, or user payloads.
    New-Service -Name $legacy -BinaryPathName $oldImage -StartupType Manual | Out-Null
    New-Service -Name $pg -BinaryPathName $newImage -StartupType Disabled | Out-Null
    Start-Service -Name $legacy
    (Get-Service $legacy).WaitForStatus('Running',[TimeSpan]::FromSeconds(20))
    $oldPid=Get-WriterPid $legacy
    $params=@{
      Direction='Activate';LegacyService=$legacy;PgService=$pg
      LegacyImagePath=$oldImage;PgImagePath=$newImage;LegacyAccount='LocalSystem';PgAccount='LocalSystem'
      LegacyStartMode='Manual';PgStartMode='Manual';ExpectedWriterPid=$oldPid
      LegacyBinary=$legacyExe;ExpectedLegacySha256=(Get-FileHash $legacyExe).Hash
      PgBinary=$pgExe;ExpectedPgSha256=(Get-FileHash $pgExe).Hash
      PgLauncher=$launcher;ExpectedLauncherSha256=(Get-FileHash $launcher).Hash
      PgEnvironment=$envFile;ExpectedEnvironmentSha256=(Get-FileHash $envFile).Hash
      PgReleaseManifest=$manifest;ExpectedReleaseManifestSha256=(Get-FileHash $manifest).Hash;ExpectedSourceCommit=$sourceCommit
      TimeoutSeconds=15
    }
    $preview=(& $Operator @params|ConvertFrom-Json)
    if ($preview.effect -ne $false){throw 'preview claims effect'}
    Assert-State $legacy 'Running' 'Manual';Assert-State $pg 'Stopped' 'Disabled'
    'PASS_PREVIEW_NO_SCM_MUTATION'
    Expect-Reject { & $Operator @params -Apply } 'Operator must establish'
    $wrong=@{}+$params;$wrong.PgStartMode='Automatic'
    Expect-Reject { & $Operator @wrong -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'Automatic PG startup requires'
    $wrong=@{}+$params;$wrong.PgEndpoint='http://127.0.0.1:19001/mcp'
    Expect-Reject { & $Operator @wrong -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'inputs must be supplied together'
    Assert-State $legacy 'Running' 'Manual';Assert-State $pg 'Stopped' 'Disabled'
    if ((Get-WriterPid $legacy) -ne $oldPid) {throw 'preflight changed original writer process'}
    'PASS_AUTOMATIC_AND_PARTIAL_QUALIFICATION_REFUSED_BEFORE_EFFECT'

    $wrong=@{}+$params;$wrong.ExpectedWriterPid=$oldPid+1
    Expect-Reject { & $Operator @wrong -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'preimage changed'
    $wrong=@{}+$params;$wrong.ExpectedPgSha256='0'*64
    Expect-Reject { & $Operator @wrong -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'commitment differs'
    $wrong=@{}+$params;$wrong.ExpectedSourceCommit='a'*40
    Expect-Reject { & $Operator @wrong -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'source provenance'
    Assert-State $legacy 'Running' 'Manual';Assert-State $pg 'Stopped' 'Disabled'
    'PASS_UNQUALIFIED_STALE_PID_HASH_REJECT_BEFORE_EFFECT'
    $receipt=(& $Operator @params -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained|ConvertFrom-Json)
    if (-not $receipt.scmTransitionObserved -or $receipt.consumerQualificationEvaluated -or $receipt.freshPgSessionQualified -or $receipt.fullCutoverAccepted -or $receipt.pgWriterUniquenessEvaluated) {throw 'incorrect truth boundary'}
    Assert-State $legacy 'Stopped' 'Disabled';Assert-State $pg 'Running' 'Manual'
    if (Get-Process -Id $oldPid -ErrorAction SilentlyContinue){throw 'legacy PID present'}
    'PASS_REAL_SCM_ACTIVATE_EXCLUSIVE'
    $params.Direction='RestoreLegacy';$params.ExpectedWriterPid=Get-WriterPid $pg
    $pgPid=$params.ExpectedWriterPid
    $receipt=(& $Operator @params -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained|ConvertFrom-Json)
    Assert-State $legacy 'Running' 'Manual';Assert-State $pg 'Stopped' 'Disabled'
    if (Get-Process -Id $pgPid -ErrorAction SilentlyContinue){throw 'PG PID present'}
    'PASS_REAL_SCM_RESTORE_EXCLUSIVE'
    [IO.File]::WriteAllText($envFile,('ORDIVON_PG_RUNNER='+$launcher+[Environment]::NewLine+'# FAIL'))
    $params.Direction='Activate';$params.ExpectedWriterPid=Get-WriterPid $legacy
    $params.ExpectedEnvironmentSha256=(Get-FileHash $envFile).Hash
    Expect-Reject { & $Operator @params -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'Destination activation failed'
    Assert-State $legacy 'Stopped' 'Disabled';Assert-State $pg 'Stopped' 'Disabled'
    'PASS_FAILED_START_BOTH_DISABLED_NO_AUTOMATIC_ROLLBACK'
    $params.Direction='RestoreLegacy';$params.ExpectedWriterPid=0
    $null=& $Operator @params -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained
    Assert-State $legacy 'Running' 'Manual';Assert-State $pg 'Stopped' 'Disabled'
    'PASS_EXPLICIT_RESTORE_AFTER_FAILED_START'

    # Actual same-SCM-identity update using only this disposable fixture.
    # The fixture has no PG database, credentials, or real Runtime Writer.
    [IO.File]::WriteAllText($envFile,('ORDIVON_PG_RUNNER='+$launcher))
    $null=& $sc config $pg start= demand
    if($LASTEXITCODE -ne 0){throw 'fixture mode update failed'}
    Start-Service $pg
    (Get-Service $pg).WaitForStatus('Running',[TimeSpan]::FromSeconds(20))
    $samePid=Get-WriterPid $pg
    $sameTicks=(Get-Process -Id $samePid).StartTime.ToUniversalTime().Ticks
    $package=Join-Path $root 'same-service-package'
    $null=[IO.Directory]::CreateDirectory($package)
    $newExe=Join-Path $package 'ordivon-runtime-pg.exe'
    $newLauncher=Join-Path $package 'ordivon-windows-pg-job-launcher.exe'
    Compile-Service $pg $newExe
    [IO.File]::WriteAllText($newLauncher,'next launcher fixture')
    $names=@('ordivon-runtime-pg.exe','ordivon-windows-pg-job-launcher.exe','ordivon-windows-privileged-broker.exe','packaging/windows/materialize-ordivon-runtime-service.ps1','packaging/windows/activate-ordivon-runtime-pg-service.ps1','packaging/windows/windows-pg-release-provenance.ps1','scripts/windows-native-runtime-pg-acceptance.ps1')
    foreach($name in $names[2..6]) {
        $f=Join-Path $package $name
        $null=[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($f))
        [IO.File]::WriteAllText($f,'isolated fixture member')
    }
    $newEnv=Join-Path $root 'same-service-next.env'
    [IO.File]::WriteAllText($newEnv,('ORDIVON_PG_RUNNER='+$newLauncher))
    $newManifest=Join-Path $package 'manifest.json'
    $nextRelease=[ordered]@{schemaVersion=1;kind='ordivon.windows-pg-release';truthRole='builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof';source=[ordered]@{commit=('f'*40);runtimeTree=('c'*40);runtimeSourceArchiveSha256=('d'*64);cargoLockSha256=('e'*64)};files=@(foreach($name in $names){$f=Join-Path $package $name;[ordered]@{path=$name;size=(Get-Item $f).Length;sha256=(Get-FileHash $f).Hash.ToLowerInvariant()}})}
    [IO.File]::WriteAllText($newManifest,($nextRelease|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))
    $receiptDir=Join-Path $root 'same-service-receipt'
    $null=[IO.Directory]::CreateDirectory($receiptDir)
    $same=@{
        Direction='UpdatePg';LegacyService=$pg;PgService=$pg;LegacyAccount='LocalSystem';PgAccount='LocalSystem'
        LegacyImagePath=$newImage;PgImagePath=('"{0}" --windows-service --env-file "{1}"' -f $newExe,$newEnv)
        LegacyStartMode='Manual';PgStartMode='Manual';ExpectedWriterPid=$samePid;ExpectedWriterStartTimeUtcTicks=$sameTicks
        LegacyBinary=$pgExe;ExpectedLegacySha256=(Get-FileHash $pgExe).Hash
        PreviousPgEnvironment=$envFile;ExpectedPreviousEnvironmentSha256=(Get-FileHash $envFile).Hash
        PreviousPgLauncher=$launcher;ExpectedPreviousLauncherSha256=(Get-FileHash $launcher).Hash
        PgBinary=$newExe;ExpectedPgSha256=(Get-FileHash $newExe).Hash;PgLauncher=$newLauncher;ExpectedLauncherSha256=(Get-FileHash $newLauncher).Hash
        PgEnvironment=$newEnv;ExpectedEnvironmentSha256=(Get-FileHash $newEnv).Hash
        PackageRoot=$package;ReceiptDirectory=$receiptDir;PgReleaseManifest=$newManifest
        ExpectedReleaseManifestSha256=(Get-FileHash $newManifest).Hash;ExpectedSourceCommit=('f'*40);TimeoutSeconds=15
    }
    $preview=& $Operator @same|ConvertFrom-Json
    if($preview.effect -or $preview.fullCutoverAccepted -or $preview.preimage.pid -ne $samePid){throw 'same-service preview truth differs'}
    $bad=@{}+$same;$bad.ExpectedWriterStartTimeUtcTicks=$sameTicks+1
    Expect-Reject { & $Operator @bad -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'creation identity changed'
    if((Get-WriterPid $pg) -ne $samePid -or @(Get-ChildItem -LiteralPath $receiptDir).Count -ne 0){throw 'stale preimage caused effect'}
    Expect-Reject { & $Operator @same -Apply } 'Operator must establish'
    if((Get-WriterPid $pg) -ne $samePid){throw 'unqualified same-service update caused effect'}
    $result=& $Operator @same -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained|ConvertFrom-Json
    if(-not $result.scmTransitionObserved -or $result.fullCutoverAccepted -or $result.consumerQualificationEvaluated -or $result.ingressReopened){throw 'same-service update overclaims'}
    Assert-State $pg 'Running' 'Manual'
    $actual=Get-CimInstance Win32_Service -Filter "Name='$pg'"
    if($actual.StartName -ine 'LocalSystem' -or $actual.PathName -cne $same.PgImagePath -or $actual.ProcessId -eq $samePid){throw 'same-service SCM readback differs'}
    if((Get-FileHash $pgExe).Hash -ne $same.ExpectedLegacySha256 -or (Get-FileHash $envFile).Hash -ne $same.ExpectedPreviousEnvironmentSha256){throw 'original inputs mutated'}
    if(-not (Test-Path -LiteralPath (Join-Path $receiptDir 'scm-preimage.json')) -or -not (Test-Path -LiteralPath (Join-Path $receiptDir 'scm-observed.json'))){throw 'durable physical receipt missing'}
    Expect-Reject { & $Operator @same -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'SCM identity changed|preimage changed'
    'PASS_REAL_SCM_SAME_SERVICE_UPDATE_PRESERVES_ACCOUNT_AND_PREIMAGE'
    # The next native image refuses OnStart. The source must not be
    # restarted automatically after an uncertain candidate effect.
    $failedPackage=Join-Path $root 'same-service-failed-package'
    $null=[IO.Directory]::CreateDirectory($failedPackage)
    foreach($name in $names){
        $f=Join-Path $failedPackage $name
        $null=[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($f))
        [IO.File]::Copy((Join-Path $package $name),$f)
    }
    $failedExe=Join-Path $failedPackage $names[0]
    [IO.File]::Delete($failedExe)
    Compile-Service $pg $failedExe -FailStart
    $failedLauncher=Join-Path $failedPackage $names[1]
    $failedEnv=Join-Path $root 'same-service-failed.env'
    [IO.File]::WriteAllText($failedEnv,('ORDIVON_PG_RUNNER='+$failedLauncher))
    $failedManifest=Join-Path $failedPackage 'manifest.json'
    $nextRelease.source.commit='1'*40
    $nextRelease.files=@(foreach($name in $names){$f=Join-Path $failedPackage $name;[ordered]@{path=$name;size=(Get-Item $f).Length;sha256=(Get-FileHash $f).Hash.ToLowerInvariant()}})
    [IO.File]::WriteAllText($failedManifest,($nextRelease|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))
    $failedReceipts=Join-Path $root 'same-service-failed-receipt'
    $null=[IO.Directory]::CreateDirectory($failedReceipts)
    $failure=@{}+$same
    $failure.ExpectedWriterPid=Get-WriterPid $pg
    $failure.ExpectedWriterStartTimeUtcTicks=(Get-Process -Id $failure.ExpectedWriterPid).StartTime.ToUniversalTime().Ticks
    $failure.LegacyImagePath=$same.PgImagePath
    $failure.LegacyBinary=$newExe;$failure.ExpectedLegacySha256=$same.ExpectedPgSha256
    $failure.PreviousPgEnvironment=$newEnv;$failure.ExpectedPreviousEnvironmentSha256=$same.ExpectedEnvironmentSha256
    $failure.PreviousPgLauncher=$newLauncher;$failure.ExpectedPreviousLauncherSha256=$same.ExpectedLauncherSha256
    $failure.PgBinary=$failedExe;$failure.ExpectedPgSha256=(Get-FileHash $failedExe).Hash
    $failure.PgLauncher=$failedLauncher;$failure.ExpectedLauncherSha256=(Get-FileHash $failedLauncher).Hash
    $failure.PgEnvironment=$failedEnv;$failure.ExpectedEnvironmentSha256=(Get-FileHash $failedEnv).Hash
    $failure.PgImagePath=('"{0}" --windows-service --env-file "{1}"' -f $failedExe,$failedEnv)
    $failure.PackageRoot=$failedPackage;$failure.PgReleaseManifest=$failedManifest
    $failure.ExpectedReleaseManifestSha256=(Get-FileHash $failedManifest).Hash
    $failure.ExpectedSourceCommit='1'*40;$failure.ReceiptDirectory=$failedReceipts
    Expect-Reject { & $Operator @failure -Apply -IngressQuiesced -OriginalConsumerQualified -OriginalWriterDrained } 'PG update failed'
    Assert-State $pg 'Stopped' 'Disabled'
    if((Get-FileHash $newExe).Hash -ne $failure.ExpectedLegacySha256 -or (Get-FileHash $newEnv).Hash -ne $failure.ExpectedPreviousEnvironmentSha256){throw 'previous candidate changed during failed update'}
    if(Test-Path -LiteralPath (Join-Path $failedReceipts 'scm-observed.json')){throw 'failed start wrote success observation'}
    $recovery=Get-Content -LiteralPath (Join-Path $failedReceipts 'scm-recovery-required.json') -Raw|ConvertFrom-Json
    if($recovery.status -ne 'reconciliation_required' -or $recovery.fullCutoverAccepted -or -not $recovery.disabled){throw 'incorrect failed update recovery projection'}
    'PASS_REAL_SCM_SAME_SERVICE_FAILED_START_FENCED_WITHOUT_ROLLBACK'


} finally {
    foreach($name in @($legacy,$pg)){
        if (Get-Service -Name $name -ErrorAction SilentlyContinue){
            & $sc config $name start= disabled | Out-Null
            if ((Get-Service $name).Status -ne 'Stopped'){ Stop-Service $name; (Get-Service $name).WaitForStatus('Stopped',[TimeSpan]::FromSeconds(20)) }
            & $sc delete $name | Out-Null
            if ($LASTEXITCODE -ne 0) {throw "fixture service cleanup failed $name"}
        }
    }
    Remove-Item -LiteralPath $root -Recurse -Force
}
