#requires -version 5.1
# Side-effect-free validator for the manifest emitted by prepare_windows_pg_release.py.
Set-StrictMode -Version Latest

function Get-OrdivonWindowsPgReleaseProvenance {
    param(
        [Parameter(Mandatory=$true)][string]$ManifestPath,
        [Parameter(Mandatory=$true)][string]$ExpectedSourceCommit,
        [Parameter(Mandatory=$true)][string]$RuntimePath,
        [Parameter(Mandatory=$true)][string]$LauncherPath,
        [Parameter(Mandatory=$true)][string]$ExpectedRuntimeSha256,
        [Parameter(Mandatory=$true)][string]$ExpectedLauncherSha256,
        [string]$ExpectedManifestSha256,
        [string]$PackageRoot
    )
    if ($ExpectedSourceCommit -cnotmatch '^[0-9a-f]{40}$') {
        throw 'Windows PG release source commit must be one exact lowercase Git SHA-1.'
    }
    foreach ($digest in @($ExpectedRuntimeSha256,$ExpectedLauncherSha256)) {
        if ($digest -notmatch '^[0-9A-Fa-f]{64}$') {
            throw 'Windows PG release file commitment must be SHA-256.'
        }
    }
    $resolved=(Resolve-Path -LiteralPath $ManifestPath -ErrorAction Stop).Path
    $item=Get-Item -LiteralPath $resolved -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -gt 1048576) {
        throw 'Windows PG release manifest must be one regular file of at most 1 MiB.'
    }
    # Hash and decode the same bounded observation; a pre-read Length alone
    # cannot bound a file that changes during the read.
    $stream=[IO.File]::Open($resolved,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    try {
        $bytes=New-Object byte[] 1048577
        $count=0
        while ($count -lt $bytes.Length) {
            $n=$stream.Read($bytes,$count,$bytes.Length-$count)
            if ($n -eq 0) { break }
            $count+=$n
        }
        if ($count -gt 1048576) {
            throw 'Windows PG release manifest exceeds the 1 MiB parser bound.'
        }
        $sha=[Security.Cryptography.SHA256]::Create()
        try { $manifestSha=([BitConverter]::ToString($sha.ComputeHash($bytes,0,$count))).Replace('-','').ToLowerInvariant() }
        finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
    if ($PSBoundParameters.ContainsKey('ExpectedManifestSha256') -and
        ($ExpectedManifestSha256 -notmatch '^[0-9a-fA-F]{64}$' -or $manifestSha -ine $ExpectedManifestSha256)) {
        throw 'PG release manifest digest changed after materialization.'
    }
    try {
        $utf8=[Text.UTF8Encoding]::new($false,$true)
        $manifest=($utf8.GetString($bytes,0,$count) | ConvertFrom-Json -ErrorAction Stop)
    } catch {
        throw ('Windows PG release manifest JSON is invalid: '+$_.Exception.Message)
    }
    if (($manifest.schemaVersion -isnot [int] -and $manifest.schemaVersion -isnot [long]) -or
        $manifest.schemaVersion -ne 1 -or $manifest.kind -cne 'ordivon.windows-pg-release' -or
        $manifest.truthRole -cne 'builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof') {
        throw 'Windows PG release manifest version, kind, or truth role is invalid.'
    }
    if ($null -eq $manifest.source -or $manifest.source.commit -cne $ExpectedSourceCommit -or
        [string]$manifest.source.runtimeTree -cnotmatch '^[0-9a-f]{40,64}$' -or
        [string]$manifest.source.runtimeSourceArchiveSha256 -cnotmatch '^[0-9a-f]{64}$' -or
        [string]$manifest.source.cargoLockSha256 -cnotmatch '^[0-9a-f]{64}$') {
        throw 'Windows PG release manifest source provenance is invalid or differs from the selected commit.'
    }
    $files=@($manifest.files)
    function Get-ExactManifestFile([string]$Name) {
        $matches=@($files | Where-Object { [string]$_.path -ceq $Name })
        if ($matches.Count -ne 1) { throw ('Windows PG release manifest must contain exactly one '+$Name) }
        return $matches[0]
    }
    $runtime=Get-ExactManifestFile 'ordivon-runtime-pg.exe'
    $launcher=Get-ExactManifestFile 'ordivon-windows-pg-job-launcher.exe'
    foreach ($pair in @(
        @($runtime,$RuntimePath,$ExpectedRuntimeSha256,'runtime'),
        @($launcher,$LauncherPath,$ExpectedLauncherSha256,'launcher')
    )) {
        $entry=$pair[0];$path=[string]$pair[1];$expected=[string]$pair[2];$label=[string]$pair[3]
        if ([string]$entry.sha256 -notmatch '^[0-9a-f]{64}$' -or [string]$entry.sha256 -ine $expected) {
            throw ('Windows PG release manifest '+$label+' digest differs from the selected commitment.')
        }
        if (($entry.size -isnot [int] -and $entry.size -isnot [long]) -or $entry.size -lt 0) {
            throw ('Windows PG release manifest '+$label+' size must be a nonnegative JSON integer.')
        }
        $actual=Get-Item -LiteralPath $path -Force
        if ($actual.PSIsContainer -or ($actual.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            [int64]$entry.size -ne $actual.Length -or
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ine $expected) {
            throw ('Windows PG release manifest '+$label+' bytes differ from the selected commitment.')
        }
    }
    # Complete package proof for the independent staged release consumer.
    # The older two-image projection remains a separate, narrower contract.
    if ($PSBoundParameters.ContainsKey('PackageRoot')) {
        if (-not $PSBoundParameters.ContainsKey('ExpectedManifestSha256')) {
            throw 'Complete package verification requires a bound manifest digest.'
        }
        $root=(Resolve-Path -LiteralPath $PackageRoot -ErrorAction Stop).Path
        $packageFiles=@(
            'ordivon-runtime-pg.exe',
            'ordivon-windows-pg-job-launcher.exe',
            'ordivon-windows-privileged-broker.exe',
            'packaging/windows/materialize-ordivon-runtime-service.ps1',
            'packaging/windows/activate-ordivon-runtime-pg-service.ps1',
            'packaging/windows/windows-pg-release-provenance.ps1',
            'scripts/windows-native-runtime-pg-acceptance.ps1'
        )
        if ($files.Count -ne $packageFiles.Count) { throw 'Unexpected Windows PG package inventory.' }
        if ([IO.Path]::GetFullPath($resolved) -ine [IO.Path]::GetFullPath((Join-Path $root 'manifest.json'))) {
            throw 'Manifest is outside the selected package.'
        }
        if ([IO.Path]::GetFullPath($RuntimePath) -ine [IO.Path]::GetFullPath((Join-Path $root $packageFiles[0])) -or
            [IO.Path]::GetFullPath($LauncherPath) -ine [IO.Path]::GetFullPath((Join-Path $root $packageFiles[1]))) {
            throw 'Native images must belong to the selected package.'
        }
        $rootItem=Get-Item -LiteralPath $root -Force
        if (-not $rootItem.PSIsContainer -or ($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Invalid package directory.'
        }
        $directoryEntries=@{
            ''=@('manifest.json','ordivon-runtime-pg.exe','ordivon-windows-pg-job-launcher.exe','ordivon-windows-privileged-broker.exe','packaging','scripts')
            'packaging'=@('windows')
            'packaging/windows'=@('materialize-ordivon-runtime-service.ps1','activate-ordivon-runtime-pg-service.ps1','windows-pg-release-provenance.ps1')
            'scripts'=@('windows-native-runtime-pg-acceptance.ps1')
        }
        foreach ($relative in @('','packaging','packaging/windows','scripts')) {
            $folder=if ($relative -eq '') {$root} else {Join-Path $root $relative}
            $directory=Get-Item -LiteralPath $folder -Force
            if (-not $directory.PSIsContainer -or ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'Unsafe package directory.'
            }
            $entries=@(Get-ChildItem -LiteralPath $folder -Force)
            $expected=$directoryEntries[$relative]
            if ($entries.Count -ne $expected.Count -or @($entries | Where-Object {$_.Name -cnotin $expected}).Count -ne 0) {
                throw 'Unexpected Windows PG package directory inventory.'
            }
        }
        foreach ($name in $packageFiles) {
            $entry=Get-ExactManifestFile $name
            $file=$root
            $parts=$name.Split('/')
            for ($i=0;$i -lt $parts.Count;$i++) {
                $file=Join-Path $file $parts[$i]
                $item=Get-Item -LiteralPath $file -Force
                if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                    ($item.PSIsContainer -ne ($i -lt ($parts.Count-1)))) {
                    throw ('Unsafe package member: '+$name)
                }
            }
            if ([string]$entry.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
                ($entry.size -isnot [int] -and $entry.size -isnot [long]) -or
                $entry.size -lt 0 -or $item.Length -ne [int64]$entry.size -or
                (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ine $entry.sha256) {
                throw ('Package member commitment differs: '+$name)
            }
        }
    }
    [pscustomobject]@{
        truthRole='builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof'
        sourceCommitClaim=[string]$manifest.source.commit
        runtimeTree=[string]$manifest.source.runtimeTree
        runtimeSourceArchiveSha256=[string]$manifest.source.runtimeSourceArchiveSha256
        cargoLockSha256=[string]$manifest.source.cargoLockSha256
        manifestSha256=$manifestSha
        completePackageVerified=$PSBoundParameters.ContainsKey('PackageRoot')
        packageFiles=$(if ($PSBoundParameters.ContainsKey('PackageRoot')) { $packageFiles } else { @() })
    }
}


# Correlate existing byte provenance to the very same Git selection used by
# the PG release API. This does not verify a build attestation or grant release.
function Get-OrdivonWindowsPgReleaseSourceBinding {
    param(
        [Parameter(Mandatory=$true)][string]$SourceRepository,
        [Parameter(Mandatory=$true)][string]$ExpectedOwnerCommit,
        [Parameter(Mandatory=$true)][string]$GitExecutable,
        [Parameter(Mandatory=$true)]$PackageProof
    )
    if ($ExpectedOwnerCommit -cnotmatch '^[0-9a-f]{40}$') { throw 'Expected Runtime owner commit must be exact.' }
    if (-not [IO.Path]::IsPathRooted($GitExecutable) -or
        -not (Test-Path -LiteralPath $GitExecutable -PathType Leaf)) { throw 'Use the existing absolute Git executable.' }
    $root=(Resolve-Path -LiteralPath $SourceRepository -ErrorAction Stop).Path
    $repo=[string]$PackageProof.sourceCommitClaim
    function GitEvidence([string[]]$Arguments) {
        $lines=@(& $GitExecutable --no-replace-objects --no-pager -C $root @Arguments)
        if ($LASTEXITCODE -ne 0 -or $lines.Count -ne 1) { throw ('Git evidence missing: '+$Arguments[0]) }
        return ([string]$lines[0]).Trim()
    }
    # The active execution context may inject GIT_DIR/GIT_WORK_TREE. Git evidence
    # here describes the operator's selected native checkout, not that context.
    $environment=@(Get-ChildItem Env:GIT_* -ErrorAction SilentlyContinue)
    try {
        foreach ($entry in $environment) { Remove-Item -LiteralPath ('Env:'+ $entry.Name) -ErrorAction Stop }
        $top=GitEvidence -Arguments @('rev-parse','--show-toplevel')
        $comparison=if ([IO.Path]::DirectorySeparatorChar -eq [char]92) {[StringComparison]::OrdinalIgnoreCase} else {[StringComparison]::Ordinal}
        if (-not [string]::Equals([IO.Path]::GetFullPath($top),[IO.Path]::GetFullPath($root),$comparison)) { throw 'SourceRepository must be the Git top level.' }
        if ((GitEvidence -Arguments @('rev-parse','--is-shallow-repository')) -cne 'false') { throw 'Runtime owner history must not be shallow.' }
        if ((GitEvidence -Arguments @('rev-parse','--verify',("${repo}^{commit}"))) -cne $repo) { throw 'Repository commit differs.' }
        $owner=GitEvidence -Arguments @('log','-1','--format=%H',$repo,'--','services/runtime')
        if ($owner -cne $ExpectedOwnerCommit) { throw 'Runtime owner commit differs from the selected repository revision.' }
        $tree=GitEvidence -Arguments @('rev-parse','--verify',("${repo}:services/runtime"))
        $ownerTree=GitEvidence -Arguments @('rev-parse','--verify',("${owner}:services/runtime"))
        if ((GitEvidence -Arguments @('cat-file','-t',$tree)) -cne 'tree' -or
            $tree -cne $ownerTree -or $tree -cne $PackageProof.runtimeTree) {
            throw 'Runtime tree differs between the package and the exact Git identity.'
        }
        [pscustomobject]@{
            schemaVersion=1;repositoryCommit=$repo;ownerCommit=$owner;runtimeTree=$tree;
            builderManifestSha256=$PackageProof.manifestSha256;dispatchAuthorized=$false
        }
    } finally {
        foreach ($entry in $environment) { [Environment]::SetEnvironmentVariable($entry.Name,$entry.Value,'Process') }
    }
}


# Materialize an immutable, complete candidate without touching SCM, PG,
# credentials or the currently installed service. An operator-owned directory
# is a precondition; this function neither grants permissions nor authorizes
# a release effect. Source attestation must be checked by the caller.
function Stage-OrdivonWindowsPgReleaseCandidate {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][string]$PackageRoot,
        [Parameter(Mandatory=$true)][string]$CandidateRoot,
        [Parameter(Mandatory=$true)][string]$ExpectedSourceCommit,
        [Parameter(Mandatory=$true)][string]$ExpectedManifestSha256,
        [Parameter(Mandatory=$true)][string]$ExpectedRuntimeSha256,
        [Parameter(Mandatory=$true)][string]$ExpectedLauncherSha256,
        [string]$SourceRepository,
        [string]$ExpectedOwnerCommit,
        [string]$GitExecutable
    )
    $ErrorActionPreference='Stop'
    $source=(Resolve-Path -LiteralPath $PackageRoot).Path
    $destination=(Resolve-Path -LiteralPath $CandidateRoot).Path
    $parent=Get-Item -LiteralPath $destination -Force
    if (-not $parent.PSIsContainer -or ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Invalid candidate root.'
    }
    $argsForProof=@{
        PackageRoot=$source;ManifestPath=(Join-Path $source 'manifest.json')
        ExpectedSourceCommit=$ExpectedSourceCommit;ExpectedManifestSha256=$ExpectedManifestSha256
        RuntimePath=(Join-Path $source 'ordivon-runtime-pg.exe')
        LauncherPath=(Join-Path $source 'ordivon-windows-pg-job-launcher.exe')
        ExpectedRuntimeSha256=$ExpectedRuntimeSha256;ExpectedLauncherSha256=$ExpectedLauncherSha256
    }
    $proof=Get-OrdivonWindowsPgReleaseProvenance @argsForProof
    $binding=$null
    if ($PSBoundParameters.ContainsKey('SourceRepository') -or
        $PSBoundParameters.ContainsKey('ExpectedOwnerCommit') -or $PSBoundParameters.ContainsKey('GitExecutable')) {
        if (-not $SourceRepository -or -not $ExpectedOwnerCommit -or -not $GitExecutable) {
            throw 'Runtime source binding requires the repository, owner commit and Git executable together.'
        }
        $binding=Get-OrdivonWindowsPgReleaseSourceBinding -SourceRepository $SourceRepository -ExpectedOwnerCommit $ExpectedOwnerCommit -GitExecutable $GitExecutable -PackageProof $proof
    }
    # The package remains repository-commit keyed; do not publish a renamed
    # builder manifest into the legacy owner-commit PG dispatcher namespace.
    function New-StagedPackageReceipt($Package, [bool]$Replayed) {
        $record=[ordered]@{candidatePath=$target;manifestSha256=$Package.manifestSha256;
            sourceCommit=$Package.sourceCommitClaim;completePackageVerified=$true;
            stagedFiles=(@($Package.packageFiles).Count+1);serviceChanged=$false;replayed=$Replayed}
        if ($null -ne $binding) { $record.sourceBinding=$binding }
        [pscustomobject]$record
    }
    $target=Join-Path $destination $ExpectedSourceCommit
    function Get-StagedPackageProof([string]$Path) {
        $parameters=@{} + $argsForProof
        $parameters.PackageRoot=$Path
        $parameters.ManifestPath=Join-Path $Path 'manifest.json'
        $parameters.RuntimePath=Join-Path $Path 'ordivon-runtime-pg.exe'
        $parameters.LauncherPath=Join-Path $Path 'ordivon-windows-pg-job-launcher.exe'
        Get-OrdivonWindowsPgReleaseProvenance @parameters
    }
    if (Test-Path -LiteralPath $target) {
        # Response-loss recovery is read-only. Existing different bytes must
        # not be replaced or be reported as an equivalent candidate.
        $existing=Get-StagedPackageProof $target
        return (New-StagedPackageReceipt $existing $true)
    }
    $scratch=Join-Path $destination ('.staging-'+[Guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $scratch) { throw 'Candidate staging collision.' }
    $null=[IO.Directory]::CreateDirectory($scratch)
    # Keep interrupted scratch data for independent reconciliation. It is not a
    # candidate until the complete proof and same-volume directory move succeed.
    foreach ($name in (@($proof.packageFiles)+@('manifest.json'))) {
        $file=Join-Path $scratch $name
        $null=[IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file))
        [IO.File]::Copy((Join-Path $source $name),$file,$false)
    }
    $staged=Get-StagedPackageProof $scratch
    [IO.Directory]::Move($scratch,$target)
    New-StagedPackageReceipt $staged $false
}

# Read-only join of separately verified release subjects and the existing
# stage receipt. The caller owns signature checks, the configured owner root
# and the original PG plan. Never invent a Workspace revision from Git HEAD.
function Get-OrdivonWindowsPgDeploymentBinding {
    param(
        [Parameter(Mandatory=$true)][string]$DescriptorPath,
        [Parameter(Mandatory=$true)][string]$ExpectedDescriptorSha256,
        [Parameter(Mandatory=$true)][string]$ObservedArchiveSha256,
        [Parameter(Mandatory=$true)]$StagedSourceBinding
    )
    $s=$StagedSourceBinding
    if (($s.schemaVersion -isnot [int] -and $s.schemaVersion -isnot [long]) -or $s.schemaVersion -ne 1 -or
        $s.dispatchAuthorized -isnot [bool] -or $s.dispatchAuthorized -or
        $s.ownerCommit -isnot [string] -or $s.repositoryCommit -isnot [string] -or
        $s.runtimeTree -isnot [string] -or $s.builderManifestSha256 -isnot [string] -or
        $s.ownerCommit -cnotmatch '^[0-9a-f]{40}\z' -or $s.repositoryCommit -cnotmatch '^[0-9a-f]{40}\z' -or
        $s.runtimeTree -cnotmatch '^[0-9a-f]{40}\z' -or $s.builderManifestSha256 -cnotmatch '^[0-9a-f]{64}\z' -or
        $ObservedArchiveSha256 -cnotmatch '^[0-9a-f]{64}\z' -or $ExpectedDescriptorSha256 -cnotmatch '^[0-9a-f]{64}\z') {
        throw 'Invalid Windows PG release subject commitments.'
    }
    $file=Get-Item -LiteralPath $DescriptorPath -Force -ErrorAction Stop
    if ($file -isnot [IO.FileInfo] -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Windows PG descriptor must be a regular file.'
    }
    $reader=[IO.BinaryReader]::new($file.OpenRead())
    try { $bytes=$reader.ReadBytes(4097) } finally { $reader.Dispose() }
    $sha=[Security.Cryptography.SHA256]::Create()
    try { $digest=([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
    if ($bytes.Length -gt 4096 -or $digest -cne $ExpectedDescriptorSha256) {
        throw 'Windows PG deployment descriptor bytes differ.'
    }
    # Compare the complete canonical seven-field output of publish_release_archive.
    # Keep the observed bytes, including its terminal LF, for windows_pair.
    $raw=[Text.UTF8Encoding]::new($false,$true).GetString($bytes)
    $expected=[ordered]@{
        commit=$s.ownerCommit;kind='ordivon.windows-pg-deployment-manifest'
        repositoryCommit=$s.repositoryCommit;runtimeTree=$s.runtimeTree;schemaVersion=1
        windowsArchiveSha256=$ObservedArchiveSha256;windowsBuilderManifestSha256=$s.builderManifestSha256
    }
    if ($raw -cne (($expected | ConvertTo-Json -Compress)+"`n")) {
        throw 'Windows PG deployment descriptor differs from the archive or staged source.'
    }
    [pscustomobject]@{
        commit=$s.ownerCommit;candidateManifestDigest=('sha256:'+$digest)
        candidateManifestRelativePath=('target/ordivon-release-candidates/'+$s.ownerCommit+'/release/ordivon-deployment-manifest.json')
        deploymentManifestJson=$raw;observedArchiveSha256=$ObservedArchiveSha256
        dispatchAuthorized=$false;published=$false
    }
}
