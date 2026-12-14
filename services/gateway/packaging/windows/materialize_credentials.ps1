[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Prefix,
    [Parameter()]
    [ValidatePattern('^[A-Za-z0-9._-]{1,128}$')]
    [string]$ServiceName = 'OrdivonGatewayCandidateR1',
    [Parameter()]
    [string]$LinuxRuntimeBearerSource = '',
    [Parameter()]
    [string]$WindowsRuntimeBearerSource = '',
    [Parameter()]
    [string]$HostBearerSource = '',
    [Parameter()]
    [switch]$CreateLocalServiceBearer,
    [Parameter()]
    [switch]$ReplaceExisting
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-Sha256Lower {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Read-SecretBytesBounded {
    param([Parameter(Mandatory = $true)][string]$Path)
    # Open the source without granting writers access while reading it.
    # Bound both allocation and read length; reject zero bytes and growth.
    $sourceStream = [IO.File]::Open(
        $Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read
    )
    try {
        if ($sourceStream.Length -lt 1 -or $sourceStream.Length -gt 16384) {
            throw 'credential source size is outside 1..16384 byte bound'
        }
        $result = [byte[]]::new([int]$sourceStream.Length)
        $offset = 0
        while ($offset -lt $result.Length) {
            $received = $sourceStream.Read($result, $offset, $result.Length - $offset)
            if ($received -le 0) {
                throw 'credential source truncated while reading'
            }
            $offset += $received
        }
        if ($sourceStream.ReadByte() -ne -1) {
            throw 'credential source grew while reading'
        }
        return ,$result
    }
    finally {
        $sourceStream.Dispose()
    }
}

function Set-NewCredentialAcl {
    param([string]$Path, [hashtable]$Rights)

    # A new file may already have explicit entries. Replacing grants by SID
    # would leave those entries in place. Set the entire DACL before writing.
    $acl = [System.Security.AccessControl.FileSecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in $Rights.Keys) {
        $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
            [System.Security.Principal.SecurityIdentifier]::new($sid),
            $Rights[$sid],
            [System.Security.AccessControl.AccessControlType]::Allow
        ))
    }
    # Persist only the changed access section, without requesting audit privileges.
    if ($PSVersionTable.PSEdition -eq 'Core') {
        [IO.FileSystemAclExtensions]::SetAccessControl([IO.FileInfo]::new($Path), $acl)
    } else {
        [IO.File]::SetAccessControl($Path, $acl)
    }
}

function Assert-CredentialAcl {
    param([string]$Path, [hashtable]$Rights)

    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) {
        throw 'credential DACL is not protected'
    }
    $seen = @{}
    foreach ($rule in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
        $sid = $rule.IdentityReference.Value
        if ($rule.IsInherited -or $rule.AccessControlType -ne 'Allow' -or
            $rule.InheritanceFlags -ne 'None' -or $rule.PropagationFlags -ne 'None') {
            throw 'credential must have only explicit file allow entries'
        }
        if (-not $Rights.ContainsKey($sid) -or $seen.ContainsKey($sid)) {
            throw 'credential ACL principal set mismatch'
        }
        if ($rule.FileSystemRights -ne $Rights[$sid]) {
            throw 'credential ACL rights mismatch'
        }
        $seen[$sid] = $true
    }
    if ($seen.Count -ne $Rights.Count) {
        throw 'credential ACL principal set mismatch'
    }
}

$service = Get-Service -Name $ServiceName -ErrorAction Stop
if ($service.Status -ne 'Stopped') {
    throw "Gateway candidate must be stopped while credentials are materialized"
}

$serviceAccount = New-Object System.Security.Principal.NTAccount("NT SERVICE\$ServiceName")
$serviceSid = $serviceAccount.Translate(
    [System.Security.Principal.SecurityIdentifier]
).Value

$credentialRights = @{
    'S-1-5-18' = [System.Security.AccessControl.FileSystemRights]::FullControl
    'S-1-5-32-544' = [System.Security.AccessControl.FileSystemRights]::FullControl
    $serviceSid = [System.Security.AccessControl.FileSystemRights]'Read, Synchronize'
}

$prefixPath = [System.IO.Path]::GetFullPath($Prefix)
$credentials = Join-Path $prefixPath 'credentials'
$receipts = Join-Path $prefixPath 'receipts'
New-Item -ItemType Directory -Force -Path $credentials, $receipts | Out-Null

$specs = @(
    [ordered]@{
        label = 'linux-runtime-bearer'
        source = $LinuxRuntimeBearerSource
        destination = 'linux-runtime-bearer'
    },
    [ordered]@{
        label = 'windows-runtime-bearer'
        source = $WindowsRuntimeBearerSource
        destination = 'windows-runtime-bearer'
    },
    [ordered]@{
        label = 'host-bearer'
        source = $HostBearerSource
        destination = 'host-bearer'
    },
    [ordered]@{
        label = 'local-service-bearer'
        source = ''
        destination = 'local-service-bearer'
    }
)

$materialized = @()
foreach ($spec in $specs) {
    $generate = $CreateLocalServiceBearer -and $spec.label -eq 'local-service-bearer'
    if ([string]::IsNullOrWhiteSpace($spec.source) -and -not $generate) {
        continue
    }

    $source = $null
    if (-not $generate) {
        $source = (Resolve-Path -LiteralPath $spec.source).Path
        $sourceItem = Get-Item -LiteralPath $source -Force
        if ($sourceItem.PSIsContainer -or ($sourceItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "$($spec.label) source must be a non-reparse regular file"
        }
    }

    $destination = Join-Path $credentials $spec.destination
    if ((Test-Path -LiteralPath $destination) -and -not $ReplaceExisting) {
        throw "credential already exists: $destination"
    }

    $tmp = Join-Path $credentials (".$($spec.destination).tmp-" + [guid]::NewGuid().ToString('N'))
    $bytes = $null
    $generatedDigest = $null
    try {
        New-Item -ItemType File -Path $tmp | Out-Null
        Set-NewCredentialAcl -Path $tmp -Rights $credentialRights
        Assert-CredentialAcl -Path $tmp -Rights $credentialRights
        try {
            if ($generate) {
                $random = New-Object byte[] 32
                $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
                $sha = [Security.Cryptography.SHA256]::Create()
                try {
                    $rng.GetBytes($random)
                    $value = ([BitConverter]::ToString($random)).Replace('-', '').ToLowerInvariant()
                    $bytes = [Text.Encoding]::ASCII.GetBytes($value)
                    $value = $null
                    $generatedDigest = ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
                }
                finally {
                    $rng.Dispose()
                    $sha.Dispose()
                    [Array]::Clear($random, 0, $random.Length)
                }
            }
            else {
                $bytes = Read-SecretBytesBounded -Path $source
            }
            [IO.File]::WriteAllBytes($tmp, $bytes)
        }
        finally {
            if ($null -ne $bytes) {
                [Array]::Clear($bytes, 0, $bytes.Length)
                $bytes = $null
            }
        }

        Assert-CredentialAcl -Path $tmp -Rights $credentialRights
        $sourceDigest = if ($generate) { $generatedDigest } else { Get-Sha256Lower -Path $source }
        $targetDigest = Get-Sha256Lower -Path $tmp
        if ($sourceDigest -ne $targetDigest) {
            throw "$($spec.label) digest mismatch after copy"
        }

        if (Test-Path -LiteralPath $destination) {
            Remove-Item -LiteralPath $destination -Force
        }
        Move-Item -LiteralPath $tmp -Destination $destination
        Assert-CredentialAcl -Path $destination -Rights $credentialRights

        $finalItem = Get-Item -LiteralPath $destination
        $finalDigest = Get-Sha256Lower -Path $destination
        if ($finalDigest -ne $sourceDigest) {
            throw "$($spec.label) digest mismatch after finalization"
        }

        $materialized += [ordered]@{
            label = $spec.label
            destination = $destination
            bytes = $finalItem.Length
            sha256 = $finalDigest
            daclProtected = (Get-Acl -LiteralPath $destination).AreAccessRulesProtected
        }
    }
    finally {
        if ($null -ne $bytes) {
            [Array]::Clear($bytes, 0, $bytes.Length)
        }
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}

if ($materialized.Count -eq 0) {
    throw 'at least one credential source is required'
}

$receipt = [ordered]@{
    schemaVersion = 1
    kind = 'ordivon.gateway-windows-credential-materialization'
    serviceName = $ServiceName
    serviceSid = $serviceSid
    credentials = $materialized
}
$receiptPath = Join-Path $receipts "$ServiceName.credentials.json"
$receipt | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $receiptPath -Encoding utf8
$receipt | ConvertTo-Json -Depth 6
