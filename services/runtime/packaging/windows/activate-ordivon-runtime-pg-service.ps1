#requires -version 5.1
<#
Mechanical SCM transition for the existing staged PG Runtime. This does not
certify PG admission, drain, recipient acceptance, or all-issued finality.
Run from an independent, serialized operator session, never from a Job of
either service being switched. The operator must already hold ingress closed
and have consumed the original normal-product and drain evidence.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('Activate','RestoreLegacy','UpdatePg')][string]$Direction,
    [Parameter(Mandatory=$true)][string]$LegacyService,
    [Parameter(Mandatory=$true)][string]$PgService,
    [Parameter(Mandatory=$true)][string]$LegacyImagePath,
    [Parameter(Mandatory=$true)][string]$PgImagePath,
    [Parameter(Mandatory=$true)][string]$LegacyAccount,
    [Parameter(Mandatory=$true)][string]$PgAccount,
    [Parameter(Mandatory=$true)][ValidateSet('Automatic','Manual','DelayedAutomatic')][string]$LegacyStartMode,
    [ValidateSet('Automatic','Manual')][string]$PgStartMode='Automatic',
    [Parameter(Mandatory=$true)][uint32]$ExpectedWriterPid,
    [Parameter(Mandatory=$true)][string]$LegacyBinary,
    [Parameter(Mandatory=$true)][string]$ExpectedLegacySha256,
    [Parameter(Mandatory=$true)][string]$PgBinary,
    [Parameter(Mandatory=$true)][string]$ExpectedPgSha256,
    [Parameter(Mandatory=$true)][string]$PgLauncher,
    [Parameter(Mandatory=$true)][string]$ExpectedLauncherSha256,
    [Parameter(Mandatory=$true)][string]$PgEnvironment,
    [Parameter(Mandatory=$true)][string]$ExpectedEnvironmentSha256,
    [string]$PgReleaseManifest='',
    [string]$ExpectedReleaseManifestSha256='',
    [string]$ExpectedSourceCommit='',
    [ValidateRange(5,120)][int]$TimeoutSeconds=30,
    [string]$PgEndpoint='',
    [string]$ExpectedNodeId='',
    [string]$TokenFile='',
    [string]$PreparedSourceRepo='',
    [string]$PreparedSourceRevision='',
    [string]$AcceptanceRoot='',
    [string]$ExpectedAcceptanceSha256='',
    [ValidateRange(1,65535)][int]$ExpectedActiveUserSessionId=1,
    # Same-identity PG update: prior and staged inputs must already be
    # provisioned by the independent, qualified release operator.
    [string]$PreviousPgEnvironment='',
    [string]$ExpectedPreviousEnvironmentSha256='',
    [string]$PreviousPgLauncher='',
    [string]$ExpectedPreviousLauncherSha256='',
    [long]$ExpectedWriterStartTimeUtcTicks=0,
    [string]$PackageRoot='',
    [string]$ReceiptDirectory='',
    [hashtable]$BrokerPlan=$null,
    [switch]$IngressQuiesced,
    [switch]$OriginalConsumerQualified,
    [switch]$OriginalWriterDrained,
    [switch]$Apply
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'windows-pg-release-provenance.ps1')
$releaseProvenance=$null
if ($null -ne $BrokerPlan -and $Direction -ne 'UpdatePg') { throw 'BrokerPlan applies only to same-identity UpdatePg.' }
if ($LegacyService -notmatch '^[A-Za-z0-9_.-]+$' -or
    $PgService -notmatch '^[A-Za-z0-9_.-]+$' -or
    ($Direction -ne 'UpdatePg' -and $LegacyService -ieq $PgService) -or
    ($Direction -eq 'UpdatePg' -and ($LegacyService -ine $PgService -or $LegacyAccount -ine $PgAccount))) {
    throw 'SCM service identity does not match the selected transition.'
}
function Get-ExactService([string]$Name) {
    $cim=Get-CimInstance Win32_Service -Filter "Name='$Name'"
    if ($null -eq $cim -or $cim.Name -ine $Name) { throw "Missing exact SCM service: $Name" }
    $sc=Get-Service -Name $Name -ErrorAction Stop
    $mode=[string]$sc.StartType
    if ($mode -eq 'Automatic') {
        $key="HKLM:\SYSTEM\CurrentControlSet\Services\$Name"
        $delayed=Get-ItemProperty -LiteralPath $key -Name DelayedAutoStart -ErrorAction SilentlyContinue
        if ($null -ne $delayed -and $delayed.DelayedAutoStart -eq 1) { $mode='DelayedAutomatic' }
    }
    if ([string]$sc.Status -ne [string]$cim.State) { throw "SCM state changed while reading $Name" }
    [pscustomobject]@{name=$Name;state=[string]$sc.Status;mode=$mode;
        pid=[uint32]$cim.ProcessId;image=[string]$cim.PathName;account=[string]$cim.StartName}
}
function Assert-Identity($Observed,[string]$Image,[string]$Account) {
    if ($Observed.image -cne $Image -or $Observed.account -ine $Account) {
        throw "SCM identity changed: $($Observed.name)"
    }
}
function Assert-Commitment([string]$Path,[string]$Expected) {
    if ($Expected -notmatch '^[0-9A-Fa-f]{64}$' -or -not [IO.Path]::IsPathRooted($Path)) {
        throw 'Invalid absolute file commitment.'
    }
    $item=Get-Item -LiteralPath $Path
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ine $Expected) {
        throw 'SCM candidate file commitment differs.'
    }
}
# Verify the exact hashed configuration bytes bind the carrier that SCM will
# start. Individually valid file hashes do not establish a matching product.
# RestoreLegacy must remain possible after a failed candidate configuration.
function Assert-PgEnvironmentBindings([switch]$PassInteractiveSid) {
    if ($Direction -notin @('Activate','UpdatePg')) { return }
    $text=Read-CommittedEnvironment $PgEnvironment $ExpectedEnvironmentSha256
    $values=@{}
    foreach ($rawLine in ($text -split "\r?\n")) {
        $line=$rawLine.Trim()
        if ($line.Length -eq 0 -or $line.StartsWith('#')) { continue }
        $separator=$line.IndexOf('=')
        if ($separator -lt 1) { throw 'Invalid PG environment line.' }
        $key=$line.Substring(0,$separator).Trim()
        $value=$line.Substring($separator+1).Trim()
        if ($key -cnotmatch '^(ORDIVON_[A-Z0-9_]+|RUST_LOG)$' -or $values.ContainsKey($key) -or
            $value.IndexOf([char]0) -ge 0) { throw 'Unsupported or duplicate PG environment key.' }
        $values[$key]=$value
    }
    $expected=@{ORDIVON_PG_RUNNER=$PgLauncher}
    if ($selectedQualification) {
        $expected['ORDIVON_PG_BIND']=([Uri]$PgEndpoint).Authority
        $expected['ORDIVON_NODE_ID']=$ExpectedNodeId
        $expected['ORDIVON_BEARER_TOKEN_FILE']=$TokenFile
    }
    foreach ($key in $expected.Keys) {
        if (-not $values.ContainsKey($key) -or $values[$key] -cne $expected[$key]) {
            throw ('PG environment does not bind the committed activation input: '+$key)
        }
    }
    if ($selectedQualification) {
        $sid=[string]$values['ORDIVON_PG_INTERACTIVE_WORKSPACE_SID']
        if ($sid -cnotmatch '^S-1-(5-21-(?:[0-9]+-){3}[0-9]+|12-1-(?:[0-9]+-){3}[0-9]+)$') {
            throw 'Fresh PG requires one exact committed interactive account SID.'
        }
        if ($PassInteractiveSid) { return $sid }
    } elseif ($PassInteractiveSid) {
        throw 'Interactive SID readback requires selected fresh PG qualification.'
    }
}
function Assert-Commitments {
    Assert-Commitment $LegacyBinary $ExpectedLegacySha256
    Assert-Commitment $PgBinary $ExpectedPgSha256
    Assert-Commitment $PgLauncher $ExpectedLauncherSha256
    Assert-Commitment $PgEnvironment $ExpectedEnvironmentSha256
    Assert-PgEnvironmentBindings
    if ($Direction -in @('Activate','UpdatePg')) {
        if ([string]::IsNullOrWhiteSpace($PgReleaseManifest) -or
            [string]::IsNullOrWhiteSpace($ExpectedReleaseManifestSha256) -or
            [string]::IsNullOrWhiteSpace($ExpectedSourceCommit)) {
            throw 'PG activation requires exact release-manifest provenance inputs.'
        }
        $script:releaseProvenance=Get-OrdivonWindowsPgReleaseProvenance -ManifestPath $PgReleaseManifest -ExpectedSourceCommit $ExpectedSourceCommit -RuntimePath $PgBinary -LauncherPath $PgLauncher -ExpectedRuntimeSha256 $ExpectedPgSha256 -ExpectedLauncherSha256 $ExpectedLauncherSha256 -ExpectedManifestSha256 $ExpectedReleaseManifestSha256
    }
    # Bind the operator's file commitments to the exact installed image paths.
    # Native SCM can omit quotes on whitespace-free paths.
    $exeArgs=@(('"{0}"' -f $PgBinary))
    $envArgs=@(('"{0}"' -f $PgEnvironment))
    if ($PgBinary -notmatch '[\s"]') { $exeArgs += $PgBinary }
    if ($PgEnvironment -notmatch '[\s"]') { $envArgs += $PgEnvironment }
    $images=@(foreach ($exeArg in $exeArgs) {
        foreach ($envArg in $envArgs) { "$exeArg --windows-service --env-file $envArg" }
    })
    if ($PgImagePath -cnotin $images) { throw 'PG SCM image does not bind committed binary and environment.' }
    $legacyArgs=@(('"{0}"' -f $LegacyBinary))
    if ($LegacyBinary -notmatch '[\s"]') { $legacyArgs += $LegacyBinary }
    $legacyMatches=@($legacyArgs | Where-Object {
        $LegacyImagePath -ieq $_ -or $LegacyImagePath.StartsWith(($_+' '),[StringComparison]::OrdinalIgnoreCase)
    })
    if ($legacyMatches.Count -eq 0) { throw 'Legacy SCM image does not bind committed binary.' }
}
function Set-Mode([string]$Name,[string]$Mode) {
    $native=@{Automatic='auto';Manual='demand';DelayedAutomatic='delayed-auto';Disabled='disabled'}[$Mode]
    if (-not $native) { throw 'Unsupported SCM start mode.' }
    & "$env:SystemRoot\System32\sc.exe" config $Name start= $native | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "SCM config failed: $Name" }
    if ((Get-ExactService $Name).mode -ne $Mode) { throw "SCM start-mode readback mismatch: $Name" }
}
function Stop-Disabled([string]$Name,[uint32]$OldPid) {
    # Disable first so ordinary SCM recovery cannot restart the old writer.
    Set-Mode $Name 'Disabled'
    $controller=Get-Service -Name $Name
    if ($controller.Status -ne 'Stopped') {
        # No -Force: dependent services must be handled by the existing operator.
        Stop-Service -Name $Name -ErrorAction Stop
        $controller.WaitForStatus('Stopped',[TimeSpan]::FromSeconds($TimeoutSeconds))
    }
    $state=Get-ExactService $Name
    if ($state.state -ne 'Stopped' -or $state.mode -ne 'Disabled' -or $state.pid -ne 0) {
        throw "Writer stop/disable not established: $Name"
    }
    if ($OldPid -gt 0 -and (Get-Process -Id $OldPid -ErrorAction SilentlyContinue)) {
        throw "Prior SCM process identity remains present: $Name"
    }
    return $state
}
function Assert-StoppedDisabled($State) {
    if ($State.state -ne 'Stopped' -or $State.mode -ne 'Disabled' -or $State.pid -ne 0) {
        throw "Destination is not stopped and disabled: $($State.name)"
    }
}
# Explicit Manual without inputs is only a staged start under fenced ingress.
# Automatic startup requires the existing actual PG consumer gate.
$qualificationInputs=@($PgEndpoint,$ExpectedNodeId,$TokenFile,$PreparedSourceRepo,
    $PreparedSourceRevision,$AcceptanceRoot,$ExpectedAcceptanceSha256)
$selectedQualification=@($qualificationInputs | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }).Count -gt 0
$acceptance=Join-Path $PSScriptRoot '..\..\scripts\windows-native-runtime-pg-acceptance.ps1'
# A physical SCM update is not PG ReleaseEffect admission or settlement.
# The caller must keep the actual PG cutover fence held across this operation.
# Do not rewrite service account, ACL, unrelated environment, or PG state.
function Read-CommittedEnvironment([string]$Path,[string]$ExpectedDigest) {
    if ($ExpectedDigest -notmatch '^[0-9A-Fa-f]{64}$' -or -not [IO.Path]::IsPathRooted($Path)) { throw 'Invalid absolute file commitment.' }
    $metadata=Get-Item -LiteralPath $Path -Force
    if ($metadata.PSIsContainer -or ($metadata.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Invalid PG environment file.' }
    $item=Get-Item -LiteralPath $Path
    if ($item.Length -gt 65536) { throw 'PG environment exceeds the native parser bound.' }
    $stream=[IO.File]::Open($Path,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    try {
        $bytes=New-Object byte[] 65537
        $count=0
        while ($count -lt $bytes.Length) {
            $n=$stream.Read($bytes,$count,$bytes.Length-$count)
            if ($n -eq 0) { break }
            $count+=$n
        }
        if ($count -gt 65536) { throw 'PG environment exceeds the native parser bound.' }
        $sha=[Security.Cryptography.SHA256]::Create()
        try { $digest=([BitConverter]::ToString($sha.ComputeHash($bytes,0,$count))).Replace('-','') }
        finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
    if ($digest -ine $ExpectedDigest) { throw 'PG environment bytes changed during binding.' }
    $utf8=[Text.UTF8Encoding]::new($false,$true)
    $utf8.GetString($bytes,0,$count)
}
function Assert-SamePgConfiguration([hashtable]$Pair=$null) {
    $old=Read-CommittedEnvironment $PreviousPgEnvironment $ExpectedPreviousEnvironmentSha256
    $next=Read-CommittedEnvironment $PgEnvironment $ExpectedEnvironmentSha256
    $runnerMatches=[regex]::Matches($old,'(?m)^ORDIVON_PG_RUNNER=([^\r\n]+)')
    if ($runnerMatches.Count -ne 1 -or $runnerMatches[0].Groups[1].Value -cne $PreviousPgLauncher) {
        throw 'Prior PG environment does not bind the exact prior Launcher.'
    }
    $match=$runnerMatches[0]
    $expected=$old.Substring(0,$match.Index)+'ORDIVON_PG_RUNNER='+$PgLauncher+$old.Substring($match.Index+$match.Length)
    if ($old -match '(?m)^\s*ORDIVON_WINDOWS_PRIVILEGED_BROKER_(PATH|PIPE)\s*=' -or $null -ne $Pair) {
        if ($null -eq $Pair) { throw 'Configured Broker requires a coordinated Broker service update.' }
        $path=[regex]::Matches($expected,'(?m)^ORDIVON_WINDOWS_PRIVILEGED_BROKER_PATH=([^\r\n]+)')
        $pipe=[regex]::Matches($expected,'(?m)^ORDIVON_WINDOWS_PRIVILEGED_BROKER_PIPE=([^\r\n]+)')
        if ($path.Count -ne 1 -or $pipe.Count -ne 1 -or $path[0].Groups[1].Value -cne $Pair.previousBinary -or
            $pipe[0].Groups[1].Value -cne $Pair.pipe) {throw 'Prior PG Broker path or pipe differs.'}
        $binding=$path[0].Groups[1]
        $expected=$expected.Substring(0,$binding.Index)+(Join-Path $PackageRoot 'ordivon-windows-privileged-broker.exe')+$expected.Substring($binding.Index+$binding.Length)
    }
    if ($next -cne $expected) { throw 'PG update changes configuration beyond exact executable bindings.' }
}
function Assert-LivePgImage($State,[string]$Binary,[string]$Digest,[long]$StartTicks) {
    if ($State.state -ne 'Running' -or $State.pid -eq 0) { throw 'PG service is not running.' }
    $observed=Get-CimInstance Win32_Process -Filter ('ProcessId='+$State.pid)
    if ($null -eq $observed -or [string]$observed.ExecutablePath -ine $Binary) {
        throw 'Actual PG process image is not observable or differs.'
    }
    $process=Get-Process -Id $State.pid -ErrorAction Stop
    if ($StartTicks -gt 0 -and $process.StartTime.ToUniversalTime().Ticks -ne $StartTicks) {
        throw 'PG process creation identity changed.'
    }
    Assert-Commitment $Binary $Digest
    $again=Get-ExactService $State.name
    if ($again.pid -ne $State.pid -or $again.state -ne 'Running') { throw 'PG process changed during observation.' }
    Assert-Identity $again $State.image $State.account
}
function Write-PgPhysicalReceipt([string]$Name,$Value) {
    $path=Join-Path $ReceiptDirectory $Name
    $bytes=[Text.UTF8Encoding]::new($false).GetBytes(($Value|ConvertTo-Json -Depth 8 -Compress))
    $file=[IO.File]::Open($path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    try { $file.Write($bytes,0,$bytes.Length);$file.Flush($true) }
    finally { $file.Dispose() }
}
function Set-PgImageOnly([string]$Image,[string]$Name=$PgService,[string]$Account=$PgAccount) {
    # Win32_Service.Change with only PathName preserves every other SCM
    # configuration field, including the virtual service account.
    $service=Get-CimInstance Win32_Service -Filter "Name='$Name'"
    $result=Invoke-CimMethod -InputObject $service -MethodName Change -Arguments @{PathName=$Image}
    if ($result.ReturnValue -ne 0) { throw 'SCM ImagePath update failed.' }
    $state=Get-ExactService $Name
    Assert-Identity $state $Image $Account
    Assert-StoppedDisabled $state
}
function Get-PgBrokerCommand([hashtable]$Plan) {
    $line=[string]$Plan.previousImage
    $first=[regex]::Match($line,'^(?:"([^"]+)"|([^\s"]+))(?= )')
    $pin=[regex]::Match($line,' --launcher-path (?:"([^"]+)"|([^\s"]+)) --launcher-sha256 ([0-9a-f]{64})(?= --allowed-client-sid )')
    if (-not $first.Success -or -not $pin.Success -or
        ($first.Groups[1].Value+$first.Groups[2].Value) -cne $Plan.previousBinary -or
        ($pin.Groups[1].Value+$pin.Groups[2].Value) -cne $PreviousPgLauncher -or
        $pin.Groups[3].Value -ine $ExpectedPreviousLauncherSha256 -or
        [regex]::Matches($line,' --launcher-(?:path|sha256) ').Count -ne 2 -or
        $line -cnotmatch ' --service ' -or
        $line -cnotmatch (' --service-name '+[regex]::Escape($Plan.service)+' ') -or
        $line -cnotmatch (' --pipe-name '+[regex]::Escape($Plan.pipe)+' ') -or
        $line -match ' --(client|console-server)( |$)') { throw 'Broker command does not bind the previous Launcher and pipe.' }
    # Preserve every other argument, including the SID, bundle root and policy.
    $binding=' --launcher-path "'+$PgLauncher+'" --launcher-sha256 '+$ExpectedLauncherSha256.ToLowerInvariant()
    $binary=Join-Path $PackageRoot 'ordivon-windows-privileged-broker.exe'
    return '"'+$binary+'"'+$line.Substring($first.Length,$pin.Index-$first.Length)+$binding+$line.Substring($pin.Index+$pin.Length)
}
function Assert-PgPairFiles {
    Assert-Commitments
    Assert-SamePgConfiguration $BrokerPlan
    Assert-Commitment $PreviousPgLauncher $ExpectedPreviousLauncherSha256
    Assert-Commitment $BrokerPlan.previousBinary $BrokerPlan.previousSha256
    $binary=Join-Path $PackageRoot 'ordivon-windows-privileged-broker.exe'
    Assert-Commitment $binary $BrokerPlan.sha256
    $verified=Get-OrdivonWindowsPgReleaseProvenance -PackageRoot $PackageRoot -ManifestPath $PgReleaseManifest -ExpectedSourceCommit $ExpectedSourceCommit -RuntimePath $PgBinary -LauncherPath $PgLauncher -ExpectedRuntimeSha256 $ExpectedPgSha256 -ExpectedLauncherSha256 $ExpectedLauncherSha256 -ExpectedManifestSha256 $ExpectedReleaseManifestSha256
    $source=$BrokerPlan.stagedSourceBinding
    $binding=Get-OrdivonWindowsPgDeploymentBinding -DescriptorPath $BrokerPlan.descriptorPath -ExpectedDescriptorSha256 $BrokerPlan.descriptorSha256 -ObservedArchiveSha256 $BrokerPlan.archiveSha256 -StagedSourceBinding $source
    if ($binding.commit -cne $BrokerPlan.ownerCommit -or $binding.candidateManifestDigest -cne $BrokerPlan.candidateManifestDigest -or
        $source.repositoryCommit -cne $verified.sourceCommitClaim -or $source.runtimeTree -cne $verified.runtimeTree -or
        $source.builderManifestSha256 -cne $verified.manifestSha256 -or -not $verified.completePackageVerified) {
        throw 'PG pair candidate and independently staged package differ.'
    }
}
function New-PgServicePair($Prior) {
    $p=$BrokerPlan
    if ($p.service -cnotmatch '^[A-Za-z0-9_.-]{1,96}$' -or $p.databaseService -cnotmatch '^[A-Za-z0-9_.-]{1,96}$' -or
        $p.pipe -cnotmatch '^[A-Za-z0-9_.-]{1,128}$' -or $p.service -ieq $PgService -or
        $p.databaseService -in @($p.service,$PgService) -or $p.previousPid -le 0 -or
        $p.previousPid -eq $Prior.pid -or $p.previousStartUtcTicks -le 0 -or $PgAccount -ine ("NT SERVICE\"+$PgService) -or
        $LegacyStartMode -ne 'Automatic') { throw 'Invalid PG service pair identity.' }
    $deps=@((Get-Service -Name $PgService).ServicesDependedOn | ForEach-Object {$_.Name})
    $clients=@((Get-Service -Name $p.service).DependentServices | ForEach-Object {$_.Name})
    if ($deps.Count -ne 2 -or $p.service -notin $deps -or $p.databaseService -notin $deps -or
        $clients.Count -ne 1 -or $clients[0] -ine $PgService) { throw 'PG service pair dependencies differ.' }
    $database=Get-PgPairRecord (Get-ExactService $p.databaseService)
    $binary=Join-Path $PackageRoot 'ordivon-windows-privileged-broker.exe'
    Assert-PgPairFiles
    if ($p.previousBinary -ieq $binary -or
        (Get-Acl -LiteralPath $binary).Sddl -cne (Get-Acl -LiteralPath $p.previousBinary).Sddl) {
        throw 'PG Broker requires disjoint immutable bytes with preserved ACL.'
    }
    $pair=@{
        runtime=@{name=$PgService;account=$PgAccount;old=$LegacyImagePath;next=$PgImagePath;mode=$LegacyStartMode
            oldPid=$ExpectedWriterPid;oldTicks=$ExpectedWriterStartTimeUtcTicks;previousBinary=$LegacyBinary
            previousSha256=$ExpectedLegacySha256;binary=$PgBinary;sha256=$ExpectedPgSha256}
        broker=@{name=$p.service;account='LocalSystem';old=$p.previousImage;next=(Get-PgBrokerCommand $p);mode='Automatic'
            oldPid=$p.previousPid;oldTicks=$p.previousStartUtcTicks;previousBinary=$p.previousBinary
            previousSha256=$p.previousSha256;binary=$binary;sha256=$p.sha256}
        database=@{name=$database.service;pid=$database.pid;ticks=$database.startUtcTicks}
        sourceCommit=$ExpectedSourceCommit;manifestSha256=$ExpectedReleaseManifestSha256
        candidateManifestDigest=$p.candidateManifestDigest;ownerCommit=$p.ownerCommit
    }
    Assert-PgPairProcess $pair.broker
    return $pair
}
function Assert-PgOperatorIndependent($Pair) {
    # Negative guard only, not proof of release admission. A Runtime Job may
    # not stop its own execution chain even with an elevated payload token.
    $id=$PID
    for($n=0;$n -lt 64;$n++) {
        $process=Get-CimInstance Win32_Process -Filter ('ProcessId='+[uint32]$id) -Property Name,ProcessId,ParentProcessId
        if ($null -eq $process -or $process.ProcessId -ne $id) { throw 'Unable to bind independent operator ancestry.' }
        if ($id -in @($Pair.runtime.oldPid,$Pair.broker.oldPid) -or $process.Name -match '^ordivon-(runtime(-pg)?|windows-.*(launcher|broker))\.exe$') {
            throw 'PG pair update requires a separate operator session.'
        }
        if ($id -eq 4 -or $process.ParentProcessId -eq 0) {return}
        $id=$process.ParentProcessId
    }
    throw 'Unable to bind independent operator ancestry.'
}
function Start-PgManual([string]$Name) {
    Set-Mode $Name 'Manual'
    Start-Service -Name $Name -ErrorAction Stop
    (Get-Service -Name $Name).WaitForStatus('Running',[TimeSpan]::FromSeconds($TimeoutSeconds))
}
function Get-PgPairRecord($State) {
    if ($State.state -ne 'Running' -or $State.pid -le 0) { throw 'PG pair process not running.' }
    $birth=(Get-Process -Id $State.pid -ErrorAction Stop).StartTime.ToUniversalTime().Ticks
    [ordered]@{service=$State.name;pid=$State.pid;startUtcTicks=$birth}
}
function Assert-PgPairProcess($Member,[switch]$New) {
    $state=Get-ExactService $Member.name
    if ($New) {
        Assert-Identity $state $Member.next $Member.account
        if ($state.mode -ne 'Manual') { throw 'Unqualified PG pair must remain Manual.' }
        Assert-LivePgImage $state $Member.binary $Member.sha256 0
    } else {
        Assert-Identity $state $Member.old $Member.account
        if ($state.mode -ne $Member.mode -or $state.pid -ne $Member.oldPid) { throw 'PG pair preimage changed.' }
        Assert-LivePgImage $state $Member.previousBinary $Member.previousSha256 $Member.oldTicks
    }
}
# Execute only the fenced prefix of windows_pair::PATH. The independent PG
# owner retains its claim; neither Auto promotion nor admission occurs here.
function Invoke-FencedPgPair($Pair) {
    $runtime=$Pair.runtime; $broker=$Pair.broker
    function Assert-Database {
        $db=Get-PgPairRecord (Get-ExactService $Pair.database.name)
        if ($db.pid -ne $Pair.database.pid -or $db.startUtcTicks -ne $Pair.database.ticks) {
            throw 'PostgreSQL service generation changed.'
        }
    }
    Assert-Database
    Assert-PgPairProcess $runtime; Assert-PgPairProcess $broker
    $writerIssued=$false
    try {
        foreach ($member in @($runtime,$broker)) {
            Assert-PgPairProcess $member
            $null=Stop-Disabled $member.name $member.oldPid
        }
        Assert-Database; Assert-PgPairFiles
        foreach ($member in @($runtime,$broker)) {
            $state=Get-ExactService $member.name
            Assert-StoppedDisabled $state
            Assert-Identity $state $member.old $member.account
            Set-PgImageOnly $member.next $member.name $member.account
        }
        Assert-PgPairFiles
        foreach ($member in @($runtime,$broker)) {
            $bound=Get-ExactService $member.name
            Assert-StoppedDisabled $bound
            Assert-Identity $bound $member.next $member.account
        }
        Start-PgManual $broker.name
        Assert-PgPairProcess $broker -New
        $observedBroker=Get-PgPairRecord (Get-ExactService $broker.name)
        Assert-Database
        $pending=Get-ExactService $runtime.name
        Assert-Identity $pending $runtime.next $runtime.account
        Assert-StoppedDisabled $pending
        $writerIssued=$true
        Start-PgManual $runtime.name
        Assert-PgPairProcess $runtime -New; Assert-PgPairProcess $broker -New
        $again=Get-PgPairRecord (Get-ExactService $broker.name)
        if ($again.pid -ne $observedBroker.pid -or $again.startUtcTicks -ne $observedBroker.startUtcTicks) {
            throw 'Broker restarted during Runtime startup.'
        }
        $observedRuntime=Get-PgPairRecord (Get-ExactService $runtime.name)
        Assert-PgPairFiles; Assert-Database
        foreach ($observed in @($observedRuntime,$observedBroker)) {
            $current=Get-PgPairRecord (Get-ExactService $observed.service)
            if ($current.pid -ne $observed.pid -or $current.startUtcTicks -ne $observed.startUtcTicks) {
                throw 'PG pair generation changed while re-verifying the package.'
            }
        }
        $receipt=[ordered]@{schemaVersion=1;kind='ordivon.windows-pg-pair-manual'
            runtime=$observedRuntime;broker=$observedBroker
            database=$Pair.database;manifestSha256=$Pair.manifestSha256;sourceCommit=$Pair.sourceCommit
            candidateManifestDigest=$Pair.candidateManifestDigest;ownerCommit=$Pair.ownerCommit
            fullCutoverAccepted=$false;ingressReopened=$false}
        Write-PgPhysicalReceipt 'scm-observed.json' $receipt
        $receipt
    } catch {
        # A failed acknowledgement can hide a started Writer. Only an
        # unissued Writer permits image repair. No automatic restart.
        $restored=$false
        try {
            foreach ($member in @($runtime,$broker)) {
                $state=Get-ExactService $member.name
                if ($state.account -ine $member.account -or $state.image -cnotin @($member.old,$member.next)) {
                    throw 'Unrecognized PG pair preimage; reconcile before changing either service.'
                }
                if ($state.pid -and $state.image -ceq $member.old) {
                    if ($state.pid -ne $member.oldPid) { throw 'Old process generation changed.' }
                    Assert-LivePgImage $state $member.previousBinary $member.previousSha256 $member.oldTicks
                }
                $null=Stop-Disabled $member.name $state.pid
            }
            if (-not $writerIssued) {
                foreach ($member in @($broker,$runtime)) {
                    $state=Get-ExactService $member.name
                    Assert-StoppedDisabled $state
                    if ($state.image -ceq $member.next) { Set-PgImageOnly $member.old $member.name $member.account }
                    Assert-Identity (Get-ExactService $member.name) $member.old $member.account
                }
                $restored=$true
            }
        } finally {
            Write-PgPhysicalReceipt 'scm-recovery-required.json' ([ordered]@{
                schemaVersion=1;status='reconciliation_required';writerStartIssued=$writerIssued
                priorImagesRestored=$restored;fullCutoverAccepted=$false;ingressReopened=$false})
        }
        throw 'PG pair update interrupted; reconcile original publication and saved preimage.'
    }
}
function Invoke-SameIdentityPgUpdate {
    if ($selectedQualification -or $PgStartMode -ne 'Manual' -or $ExpectedWriterPid -eq 0 -or
        $ExpectedWriterStartTimeUtcTicks -le 0 -or [string]::IsNullOrWhiteSpace($PackageRoot) -or
        -not [IO.Path]::IsPathRooted($ReceiptDirectory)) {
        throw 'PG update requires exact prior process, complete staged package, receipt directory and Manual fenced start.'
    }
    $directory=Get-Item -LiteralPath $ReceiptDirectory -Force
    if (-not $directory.PSIsContainer -or ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'PG update receipt directory must be a real operator-owned directory.'
    }
    if ($LegacyBinary -ieq $PgBinary -or $PreviousPgLauncher -ieq $PgLauncher -or
        $PreviousPgEnvironment -ieq $PgEnvironment) { throw 'PG update requires distinct immutable candidate inputs.' }
    Assert-Commitments
    Assert-Commitment $PreviousPgLauncher $ExpectedPreviousLauncherSha256
    Assert-SamePgConfiguration $BrokerPlan
    $oldImages=@(foreach($exe in @(('"{0}"' -f $LegacyBinary),$LegacyBinary)) {
        foreach($cfg in @(('"{0}"' -f $PreviousPgEnvironment),$PreviousPgEnvironment)) {
            if (($exe.StartsWith('"') -or $exe -notmatch '[\s"]') -and ($cfg.StartsWith('"') -or $cfg -notmatch '[\s"]')) {
                "$exe --windows-service --env-file $cfg"
            }
        }
    })
    if ($LegacyImagePath -cnotin $oldImages) { throw 'Prior SCM image does not bind the committed PG environment.' }
    $proof=Get-OrdivonWindowsPgReleaseProvenance -PackageRoot $PackageRoot -ManifestPath $PgReleaseManifest -ExpectedSourceCommit $ExpectedSourceCommit -RuntimePath $PgBinary -LauncherPath $PgLauncher -ExpectedRuntimeSha256 $ExpectedPgSha256 -ExpectedLauncherSha256 $ExpectedLauncherSha256 -ExpectedManifestSha256 $ExpectedReleaseManifestSha256
    if (-not $proof.completePackageVerified) { throw 'Complete PG package proof missing.' }
    foreach($pair in @(@{old=$LegacyBinary;next=$PgBinary},@{old=$PreviousPgLauncher;next=$PgLauncher},@{old=$PreviousPgEnvironment;next=$PgEnvironment})) {
        if ((Get-Acl -LiteralPath $pair.old).Sddl -cne (Get-Acl -LiteralPath $pair.next).Sddl) {
            throw 'Staged PG input ACL differs from its installed preimage.'
        }
    }
    $prior=Get-ExactService $PgService
    Assert-Identity $prior $LegacyImagePath $LegacyAccount
    if ($prior.mode -ne $LegacyStartMode -or $prior.pid -ne $ExpectedWriterPid) { throw 'PG running preimage changed.' }
    Assert-LivePgImage $prior $LegacyBinary $ExpectedLegacySha256 $ExpectedWriterStartTimeUtcTicks
    $preimage=[ordered]@{schemaVersion=1;kind='ordivon.windows-pg-same-service-preimage';service=$PgService;
        image=$prior.image;account=$prior.account;mode=$prior.mode;pid=$prior.pid;startTimeUtcTicks=$ExpectedWriterStartTimeUtcTicks;
        runtimeSha256=$ExpectedLegacySha256;launcherSha256=$ExpectedPreviousLauncherSha256;
        environmentSha256=$ExpectedPreviousEnvironmentSha256;candidateImage=$PgImagePath;
        candidateManifestSha256=$proof.manifestSha256;sourceCommitClaim=$proof.sourceCommitClaim}
    $boundPair=$null
    if ($null -ne $BrokerPlan) {
        $boundPair=New-PgServicePair $prior
        $preimage.pair=$boundPair
    } elseif (@((Get-Service -Name $PgService).ServicesDependedOn | Where-Object { $_.Name -match 'Broker' }).Count) {
        throw 'SCM dependency requires a coordinated Broker service update.'
    }
    if (-not $Apply) { [ordered]@{preimage=$preimage;effect=$false;fullCutoverAccepted=$false}|ConvertTo-Json -Depth 8;return }
    $principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'SCM transition requires the existing elevated operator.' }
    if (-not ($IngressQuiesced -and $OriginalConsumerQualified -and $OriginalWriterDrained)) {
        throw 'Operator must establish original consumer qualification, closed ingress, and writer drain before SCM transition.'
    }
    if ($boundPair) { Assert-PgOperatorIndependent $boundPair }
    Write-PgPhysicalReceipt 'scm-preimage.json' $preimage
    if ($boundPair) {
        Invoke-FencedPgPair $boundPair | ConvertTo-Json -Depth 8
        return
    }
    # A second attempt cannot overwrite the preimage or replay the physical effect.
    $mutationStarted=$false
    try {
        $again=Get-ExactService $PgService
        Assert-Identity $again $LegacyImagePath $LegacyAccount
        if ($again.pid -ne $ExpectedWriterPid -or $again.mode -ne $LegacyStartMode) { throw 'PG running preimage changed.' }
        Assert-LivePgImage $again $LegacyBinary $ExpectedLegacySha256 $ExpectedWriterStartTimeUtcTicks
        $mutationStarted=$true
        $null=Stop-Disabled $PgService $prior.pid
        Assert-Commitments
        Assert-SamePgConfiguration
        $null=Get-OrdivonWindowsPgReleaseProvenance -PackageRoot $PackageRoot -ManifestPath $PgReleaseManifest -ExpectedSourceCommit $ExpectedSourceCommit -RuntimePath $PgBinary -LauncherPath $PgLauncher -ExpectedRuntimeSha256 $ExpectedPgSha256 -ExpectedLauncherSha256 $ExpectedLauncherSha256 -ExpectedManifestSha256 $ExpectedReleaseManifestSha256
        Assert-Identity (Get-ExactService $PgService) $LegacyImagePath $LegacyAccount
        Set-PgImageOnly $PgImagePath
        Set-Mode $PgService 'Manual'
        Start-Service -Name $PgService -ErrorAction Stop
        (Get-Service -Name $PgService).WaitForStatus('Running',[TimeSpan]::FromSeconds($TimeoutSeconds))
        $current=Get-ExactService $PgService
        Assert-Identity $current $PgImagePath $PgAccount
        if ($current.mode -ne 'Manual') { throw 'Candidate startup mode differs.' }
        Assert-LivePgImage $current $PgBinary $ExpectedPgSha256 0
        $null=Get-OrdivonWindowsPgReleaseProvenance -PackageRoot $PackageRoot -ManifestPath $PgReleaseManifest -ExpectedSourceCommit $ExpectedSourceCommit -RuntimePath $PgBinary -LauncherPath $PgLauncher -ExpectedRuntimeSha256 $ExpectedPgSha256 -ExpectedLauncherSha256 $ExpectedLauncherSha256 -ExpectedManifestSha256 $ExpectedReleaseManifestSha256
        Assert-SamePgConfiguration
        $receipt=[ordered]@{schemaVersion=1;kind='ordivon.windows-pg-same-service-transition';
            service=$PgService;account=$current.account;image=$current.image;mode=$current.mode;pid=$current.pid;
            originalMode=$prior.mode;manifestSha256=$proof.manifestSha256;scmTransitionObserved=$true;
            fullCutoverAccepted=$false;consumerQualificationEvaluated=$false;ingressReopened=$false}
        Write-PgPhysicalReceipt 'scm-observed.json' $receipt
        $receipt|ConvertTo-Json -Depth 8
    } catch {
        # A candidate may have admitted durable effects. Never start the old
        # image automatically; leave the exact previous inputs and receipt.
        if ($mutationStarted) {
            $current=Get-ExactService $PgService
            if ($current.account -ine $PgAccount -or $current.image -cnotin @($LegacyImagePath,$PgImagePath)) {
                throw 'PG update outcome unresolved; SCM identity changed.'
            }
            $null=Stop-Disabled $PgService $current.pid
            Write-PgPhysicalReceipt 'scm-recovery-required.json' ([ordered]@{schemaVersion=1;status='reconciliation_required';service=$PgService;previousImage=$LegacyImagePath;candidateImage=$PgImagePath;disabled=$true;fullCutoverAccepted=$false})
        }
        throw 'PG update failed; reconcile durable effects before explicit recovery.'
    }
}

function Assert-QualificationInputs {
    if ($Direction -ne 'Activate') { return }
    if (-not $selectedQualification) {
        if ($PgStartMode -ne 'Manual') { throw 'Automatic PG startup requires exact fresh-PG consumer qualification inputs.' }
        return
    }
    if (@($qualificationInputs | Where-Object { [string]::IsNullOrWhiteSpace($_) }).Count -ne 0) {
        throw 'Fresh-PG consumer qualification inputs must be supplied together.'
    }
    if ($PgService -notmatch 'Candidate' -or $PgService -ieq 'OrdivonRuntime' -or
        $PgAccount -ine ("NT SERVICE\" + $PgService) -or
        $PgEndpoint -notmatch '^http://127\.0\.0\.1:[0-9]{1,5}/mcp$' -or
        $PgEndpoint -match ':8897/mcp$' -or $ExpectedNodeId -ieq 'windows-main') {
        throw 'Fresh-PG qualification must use the original candidate boundary and virtual service identity.'
    }
    $null=[Uri]$PgEndpoint
    Assert-Commitment (Resolve-Path -LiteralPath $acceptance).Path $ExpectedAcceptanceSha256
    if (-not [IO.Path]::IsPathRooted($TokenFile) -or -not [IO.File]::Exists($TokenFile) -or
        -not [IO.Path]::IsPathRooted($PreparedSourceRepo) -or -not [IO.Directory]::Exists($PreparedSourceRepo) -or
        -not [IO.Path]::IsPathRooted($AcceptanceRoot) -or $PreparedSourceRevision -notmatch '^[0-9a-f]{40}$') {
        throw 'Fresh-PG qualification fixture or token path is invalid.'
    }
    $root=[IO.Path]::GetFullPath($AcceptanceRoot).TrimEnd('\')
    $repo=[IO.Path]::GetFullPath($PreparedSourceRepo).TrimEnd('\')
    if (-not ($repo+'\').StartsWith($root+'\',[StringComparison]::OrdinalIgnoreCase)) {
        throw 'Prepared fixture must remain under AcceptanceRoot.'
    }
    $owner=(Get-Acl -LiteralPath $repo).Owner
    $sid=[Security.Principal.NTAccount]::new($owner).Translate([Security.Principal.SecurityIdentifier]).Value
    $expected=[Security.Principal.NTAccount]::new($PgAccount).Translate([Security.Principal.SecurityIdentifier]).Value
    if ($sid -ne $expected) { throw 'Prepared fixture owner differs from the candidate service.' }
}
function Assert-ListenerOwner([uint32]$ExpectedPid,[bool]$Wait) {
    $port=([Uri]$PgEndpoint).Port
    $deadline=[DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    do {
        $listeners=@(Get-NetTCPConnection -State Listen -LocalAddress '127.0.0.1' -LocalPort $port -ErrorAction SilentlyContinue)
        $state=Get-ExactService $PgService
        if ($state.state -ne 'Running' -or $state.pid -ne $ExpectedPid) {
            throw 'Candidate SCM process changed during consumer qualification.'
        }
        if ($listeners.Count -eq 1 -and $listeners[0].OwningProcess -eq $ExpectedPid) { return }
        if (-not $Wait -or [DateTime]::UtcNow -ge $deadline) {
            throw 'Candidate SCM process does not own the exact MCP listener.'
        }
        Start-Sleep -Milliseconds 250
    } while ($true)
}
$mutex=[Threading.Mutex]::new($false,'Global\Ordivon.Runtime.WindowsPgCutover')
$held=$false
try {
    # Abandonment means the prior operation may have been interrupted. The
    # exact current SCM preimage, not this mutex, decides whether replay is safe.
    try { $held=$mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] {
        $held=$true
        throw 'Prior SCM transition was interrupted; reconcile exact service state before another operation.'
    }
    if (-not $held) { throw 'Another operator SCM transition holds the mutex.' }
    if ($Direction -eq 'UpdatePg') { Invoke-SameIdentityPgUpdate;return }
    Assert-QualificationInputs
    Assert-Commitments
    $legacy=Get-ExactService $LegacyService
    $pg=Get-ExactService $PgService
    Assert-Identity $legacy $LegacyImagePath $LegacyAccount
    Assert-Identity $pg $PgImagePath $PgAccount
    if ($Direction -eq 'Activate') {
        $from=$legacy; $to=$pg; $targetMode=$PgStartMode
        if ($from.state -ne 'Running' -or $from.mode -ne $LegacyStartMode -or
            $ExpectedWriterPid -eq 0 -or $from.pid -ne $ExpectedWriterPid) {
            throw 'Legacy running preimage changed.'
        }
    } else {
        $from=$pg; $to=$legacy; $targetMode=$LegacyStartMode
        $running=($from.state -eq 'Running' -and $from.mode -in @($PgStartMode,'Manual') -and
            $ExpectedWriterPid -gt 0 -and $from.pid -eq $ExpectedWriterPid)
        $alreadyStopped=($from.state -eq 'Stopped' -and $from.mode -eq 'Disabled' -and
            $ExpectedWriterPid -eq 0 -and $from.pid -eq 0)
        if (-not ($running -or $alreadyStopped)) { throw 'PG restore preimage changed.' }
    }
    Assert-StoppedDisabled $to
    if (-not $Apply) {
        [ordered]@{schemaVersion=1;kind='ordivon.windows-pg-scm-cutover-preview';
            direction=$Direction;from=$from.name;to=$to.name;fromPid=$from.pid;
            sourceMode=$from.mode;destinationMode=$targetMode;effect=$false;
            releaseProvenanceTruthRole=$(if ($null -ne $releaseProvenance) {$releaseProvenance.truthRole} else {$null});
            sourceCommitClaim=$(if ($null -ne $releaseProvenance) {$releaseProvenance.sourceCommitClaim} else {$null});
            releaseManifestSha256=$(if ($null -ne $releaseProvenance) {$releaseProvenance.manifestSha256} else {$null})} | ConvertTo-Json
        return
    }
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    $principal=[Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'SCM transition requires the existing elevated operator.'
    }
    if (-not ($IngressQuiesced -and $OriginalConsumerQualified -and $OriginalWriterDrained)) {
        throw 'Operator must establish original consumer qualification, closed ingress, and writer drain before SCM transition.'
    }
    # The old writer must be stopped before the new service is enabled.
    $stopped=Stop-Disabled $from.name $ExpectedWriterPid
    Assert-Commitments
    $current=Get-ExactService $to.name
    Assert-StoppedDisabled $current
    Assert-Identity $current $to.image $to.account
    Assert-StoppedDisabled (Get-ExactService $from.name)
    $consumerReceipt=$null
    $initialMode=if ($Direction -eq 'Activate') {'Manual'} else {$targetMode}
    try {
        Set-Mode $to.name $initialMode
        Assert-StoppedDisabled (Get-ExactService $from.name)
        Start-Service -Name $to.name -ErrorAction Stop
        (Get-Service -Name $to.name).WaitForStatus('Running',[TimeSpan]::FromSeconds($TimeoutSeconds))
        $current=Get-ExactService $to.name
        Assert-Identity $current $to.image $to.account
        Assert-StoppedDisabled (Get-ExactService $from.name)
        if ($current.state -ne 'Running' -or $current.mode -ne $initialMode -or $current.pid -eq 0) {
            throw 'Destination start readback differs.'
        }
        if ($Direction -eq 'Activate' -and $selectedQualification) {
            $candidatePid=$current.pid
            Assert-ListenerOwner $candidatePid $true
            Assert-Commitments
            Assert-QualificationInputs
            $expectedInteractiveSid=Assert-PgEnvironmentBindings -PassInteractiveSid
            $acceptanceArgs=@{
                Mode='WorkspaceCwdAdmission';ServiceName=$PgService
                Endpoint=$PgEndpoint;ExpectedNodeId=$ExpectedNodeId;TokenFile=$TokenFile
                PreparedSourceRepo=$PreparedSourceRepo;PreparedSourceRevision=$PreparedSourceRevision
                AcceptanceRoot=$AcceptanceRoot;ExpectedActiveUserSessionId=$ExpectedActiveUserSessionId
                ExpectedActiveUserSid=$expectedInteractiveSid
            }
            $consumerReceipt=(& $acceptance @acceptanceArgs) | ConvertFrom-Json
            if ($consumerReceipt.passed -ne $true -or $consumerReceipt.freshPgProjectionQualified -ne $true -or
                $consumerReceipt.exactReplayVerified -ne $true -or $consumerReceipt.privateGitQualified -ne $true -or
                $consumerReceipt.activeUserSessionId -ne $ExpectedActiveUserSessionId -or
                $consumerReceipt.activeUserSid -cne $expectedInteractiveSid) {
                throw 'Original fresh-PG Session1 consumer qualification failed.'
            }
            Assert-Commitments
            Assert-QualificationInputs
            Assert-StoppedDisabled (Get-ExactService $from.name)
            Assert-ListenerOwner $candidatePid $false
            Set-Mode $to.name $targetMode
            $current=Get-ExactService $to.name
            Assert-Identity $current $to.image $to.account
            Assert-ListenerOwner $candidatePid $false
            Assert-StoppedDisabled (Get-ExactService $from.name)
        }
    } catch {
        # A start error may have admitted effects; never restart the old
        # writer automatically. Attempt to leave BOTH services disabled and
        # require independent reconciliation before RestoreLegacy.
        try {
            $failed=Get-ExactService $to.name
            $null=Stop-Disabled $to.name $failed.pid
        } catch {
            throw 'Destination start and stop outcome unresolved. Source remains disabled; operator reconciliation required.'
        }
        throw 'Destination activation failed; both service starts fenced. Reconcile durable effects before explicit restore.'
    }
    [ordered]@{schemaVersion=1;kind='ordivon.windows-pg-scm-transition';
        direction=$Direction;from=$stopped.name;fromState=$stopped.state;fromMode=$stopped.mode;
        to=$current.name;toState=$current.state;toMode=$current.mode;toPid=$current.pid;
        releaseProvenanceTruthRole=$(if ($null -ne $releaseProvenance) {$releaseProvenance.truthRole} else {$null});
        sourceCommitClaim=$(if ($null -ne $releaseProvenance) {$releaseProvenance.sourceCommitClaim} else {$null});
        releaseManifestSha256=$(if ($null -ne $releaseProvenance) {$releaseProvenance.manifestSha256} else {$null});
        scmTransitionObserved=$true;consumerQualificationEvaluated=($null -ne $consumerReceipt);
        freshPgSessionQualified=($null -ne $consumerReceipt);consumerReceipt=$consumerReceipt;
        pgWriterUniquenessEvaluated=$false;ingressReopened=$false;fullCutoverAccepted=$false} | ConvertTo-Json -Depth 12
} finally {
    if ($held) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
