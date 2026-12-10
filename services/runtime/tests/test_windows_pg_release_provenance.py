"""Execute the packaged PG provenance consumer on synthetic release files."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "packaging/windows/windows-pg-release-provenance.ps1"


@pytest.mark.parametrize("case", ["valid", "unbound", "legacy-schema", "schema-string", "size-string", "size-fraction", "wrong-manifest", "oversize"])
def test_native_pg_provenance_requires_exact_commitment_types(tmp_path, case):
    shell = shutil.which("powershell.exe" if os.name == "nt" else "pwsh")
    if shell is None:
        pytest.skip("PowerShell is not installed")
    if os.name != "nt":
        # A mise shim without a selected toolchain is not an interpreter.
        version = subprocess.run([shell, "--version"], capture_output=True, timeout=10, check=False)
        if version.returncode:
            pytest.skip("PowerShell is not selected in this environment")
    runtime = tmp_path / "runtime.bin"
    launcher = tmp_path / "launcher.bin"
    runtime.write_bytes(b"runtime")
    launcher.write_bytes(b"launcher")
    rd = hashlib.sha256(runtime.read_bytes()).hexdigest()
    ld = hashlib.sha256(launcher.read_bytes()).hexdigest()
    manifest = {
        "schemaVersion": 1,
        "kind": "ordivon.windows-pg-release",
        "truthRole": "builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof",
        "source": {
            "commit": "a" * 40,
            "runtimeTree": "b" * 40,
            "runtimeSourceArchiveSha256": "c" * 64,
            "cargoLockSha256": "d" * 64,
        },
        "files": [
            {"path": "ordivon-runtime-pg.exe", "size": runtime.stat().st_size, "sha256": rd},
            {"path": "ordivon-windows-pg-job-launcher.exe", "size": launcher.stat().st_size, "sha256": ld},
        ],
    }
    if case == "legacy-schema":
        manifest["schemaVersion"] = 2
    elif case == "schema-string":
        manifest["schemaVersion"] = "1"
    elif case == "size-string":
        manifest["files"][0]["size"] = str(runtime.stat().st_size)
    elif case == "size-fraction":
        manifest["files"][0]["size"] = runtime.stat().st_size + 0.1
    path = tmp_path / "manifest.json"
    raw = json.dumps(manifest).encode()
    if case == "oversize":
        raw += b" " * 1048576
    path.write_bytes(raw)
    expected = hashlib.sha256(raw).hexdigest()
    if case == "wrong-manifest":
        expected = "0" * 64
    # Use only the packaged function. No SCM, process execution grant,
    # credentials, or actual executable image is involved.
    script = tmp_path / "probe.ps1"
    script.write_text(
        """param($Helper,$Manifest,$Runtime,$Launcher,$Rd,$Ld,$Expected)
$ErrorActionPreference='Stop'
. $Helper
try {
    $parameters=@{ManifestPath=$Manifest;ExpectedSourceCommit=('a'*40);RuntimePath=$Runtime;LauncherPath=$Launcher;ExpectedRuntimeSha256=$Rd;ExpectedLauncherSha256=$Ld}
    if ($Expected -ne 'unbound') { $parameters.ExpectedManifestSha256=$Expected }
    $r=Get-OrdivonWindowsPgReleaseProvenance @parameters
    $r | ConvertTo-Json -Compress
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 2
}
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script),
         str(HELPER), str(path), str(runtime), str(launcher), rd, ld, "unbound" if case == "unbound" else expected],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if case in {"valid", "unbound"}:
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["manifestSha256"] == expected
    else:
        assert result.returncode == 2, (result.stdout, result.stderr)
        expected_error = {
            "legacy-schema": "version, kind, or truth role",
            "schema-string": "version, kind, or truth role",
            "size-string": "size must be a nonnegative JSON integer",
            "size-fraction": "size must be a nonnegative JSON integer",
            "wrong-manifest": "manifest digest changed",
            "oversize": "at most 1 MiB",
        }[case]
        assert expected_error in result.stderr
