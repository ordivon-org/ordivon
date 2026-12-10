from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "packaging" / "windows" / "install_release.ps1"
VERIFY_RELEASE = ROOT / "packaging" / "windows" / "verify_release.py"


def test_windows_release_installer_is_exact_sha_and_immutable() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    assert "ValidatePattern('^[0-9a-f]{40}$')" in text
    assert "ProviderPath" in text
    assert "safe.directory=$repoPath" in text
    assert "'rev-parse' '--verify'" in text
    assert "$resolveExitCode = $LASTEXITCODE" in text
    assert "${resolveExitCode}:" in text
    assert "'archive'" in text
    assert "'services/gateway'" in text
    assert "releases" in text
    assert '".tmp-$Commit-$nonce"' in text
    assert "Move-Item -LiteralPath $tmp -Destination $release" in text
    assert "Assert-ReleaseNotReferenced" in text
    assert "incomplete release is referenced by service(s)" in text
    assert "Remove-Item -LiteralPath $release -Recurse -Force" in text


def test_windows_release_installer_uses_pinned_managed_python_and_lock() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    assert "UV_PYTHON_INSTALL_DIR" in text
    assert "'python', 'install'" in text
    assert "'--no-bin'" in text
    assert "& $uvResolved 'python' 'find' '--no-project' '--managed-python'" in text
    assert "'sync'," in text
    assert "'--frozen'," in text
    assert "'--no-dev'," in text
    assert "requires-python must exactly match .python-version" in text
    assert r".venv\Scripts\ordivon-gateway.exe" in text


def test_windows_release_verifier_uses_canonical_mcp_surface() -> None:
    manifest = json.loads((ROOT / "mcp-surface.json").read_text(encoding="utf-8"))
    observed = subprocess.run(
        [sys.executable, str(VERIFY_RELEASE)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert observed.returncode == 0, observed.stdout + observed.stderr
    assert json.loads(observed.stdout) == {
        "packageVersion": manifest["packageVersion"],
        "serverVersion": manifest["packageVersion"],
        "toolCount": len(manifest["tools"]),
        "tools": manifest["tools"],
        "surfaceEpoch": manifest["surfaceEpoch"],
        "matchesExpected": True,
        "contractDigest": manifest["contractDigest"],
        "contractMatchesExpected": True,
    }


def test_windows_release_installer_emits_mechanical_receipt_without_current_pointer() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    assert "ordivon.gateway-windows-release-receipt" in text
    assert "lockSha256" in text
    assert "pyprojectSha256" in text
    assert "uvSha256" in text
    assert "sourceCommit" in text
    assert "current.next" not in text
    assert "New-Item -ItemType SymbolicLink" not in text
    assert "receiptPath" in text
    assert "Move-Item -LiteralPath $receiptTmp -Destination $receiptPath" in text
    assert "existing release receipt source commit mismatch" in text


def test_windows_release_dependencies_do_not_share_cache_acl() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    sync = text.split("'sync',", 1)[1].split("finally", 1)[0]
    assert "'--link-mode', 'copy'," in sync
