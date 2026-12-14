from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATERIALIZER = ROOT / "packaging" / "windows" / "materialize_credentials.ps1"


def test_windows_credential_materializer_is_file_reference_only() -> None:
    text = MATERIALIZER.read_text(encoding="utf-8")
    assert "LinuxRuntimeBearerSource" in text
    assert "WindowsRuntimeBearerSource" in text
    assert "HostBearerSource" in text
    # The producer reads file bytes without exposing them in PowerShell
    # strings; the source must be size-bounded before allocation.
    assert "Read-SecretBytesBounded" in text
    assert "[IO.File]::Open(" in text
    assert "[IO.FileShare]::Read" in text
    assert "$sourceStream.Length -lt 1 -or $sourceStream.Length -gt 16384" in text
    assert "$sourceStream.Read($result, $offset, $result.Length - $offset)" in text
    assert "$sourceStream.ReadByte() -ne -1" in text
    assert "ReadAllBytes" not in text
    assert "WriteAllBytes" in text
    assert "Get-Content" not in text


def test_windows_credential_materializer_requires_stopped_candidate() -> None:
    text = MATERIALIZER.read_text(encoding="utf-8")
    assert "Gateway candidate must be stopped while credentials are materialized" in text
    assert "$service.Status -ne 'Stopped'" in text


def test_windows_credential_materializer_protects_exact_principals() -> None:
    text = MATERIALIZER.read_text(encoding="utf-8")
    assert "$acl.SetAccessRuleProtection($true, $false)" in text
    assert "'S-1-5-18' = [System.Security.AccessControl.FileSystemRights]::FullControl" in text
    assert "'S-1-5-32-544' = [System.Security.AccessControl.FileSystemRights]::FullControl" in text
    assert (
        "$serviceSid = [System.Security.AccessControl.FileSystemRights]'Read, Synchronize'" in text
    )
    assert "$rule.FileSystemRights -ne $Rights[$sid]" in text
    assert "$rule.AccessControlType -ne 'Allow'" in text
    create = text.index("New-Item -ItemType File -Path $tmp")
    install = text.index("Set-NewCredentialAcl -Path $tmp")
    before = text.index("Assert-CredentialAcl -Path $tmp")
    write = text.index("WriteAllBytes")
    after = text.index("Assert-CredentialAcl -Path $tmp", write)
    move = text.index("Move-Item -LiteralPath $tmp")
    final = text.index("Assert-CredentialAcl -Path $destination")
    assert create < install < before < write < after < move < final
    assert "credential ACL principal set mismatch" in text
    assert "IsInherited" in text


def test_windows_credential_materializer_emits_digest_only_receipt() -> None:
    text = MATERIALIZER.read_text(encoding="utf-8")
    assert "ordivon.gateway-windows-credential-materialization" in text
    assert "sha256 = $finalDigest" in text
    assert "bytes = $finalItem.Length" in text
    assert "source = $spec.source" not in text
