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

@pytest.mark.parametrize("case", ["valid", "broker-tampered", "script-tampered", "duplicate", "missing", "wrong-digest", "existing", "extra-file"])
def test_complete_windows_package_stage_has_no_live_effect(tmp_path, case):
    shell = shutil.which("powershell.exe" if os.name == "nt" else "pwsh")
    if shell is None:
        pytest.skip("PowerShell is not installed")
    source = tmp_path / "source"
    target = tmp_path / "candidates"
    source.mkdir()
    target.mkdir()
    names = [
        "ordivon-runtime-pg.exe",
        "ordivon-windows-pg-job-launcher.exe",
        "ordivon-windows-privileged-broker.exe",
        "packaging/windows/materialize-ordivon-runtime-service.ps1",
        "packaging/windows/activate-ordivon-runtime-pg-service.ps1",
        "packaging/windows/windows-pg-release-provenance.ps1",
        "scripts/windows-native-runtime-pg-acceptance.ps1",
    ]
    records = []
    for name in names:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        records.append({"path": name, "size": path.stat().st_size,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    rd, ld = records[0]["sha256"], records[1]["sha256"]
    manifest = {
        "schemaVersion": 1,
        "kind": "ordivon.windows-pg-release",
        "truthRole": "builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof",
        "source": {"commit": "a"*40, "runtimeTree": "b"*40,
                   "runtimeSourceArchiveSha256": "c"*64, "cargoLockSha256": "d"*64},
        "files": records,
    }
    if case == "broker-tampered":
        (source / names[2]).write_bytes(b"x")
    elif case == "script-tampered":
        (source / names[3]).write_bytes(b"x")
    elif case == "duplicate":
        records[-1] = records[0]
    elif case == "missing":
        records.pop()
    elif case == "extra-file":
        (source / "scripts" / "unexpected.ps1").write_bytes(b"unexpected")
    elif case == "existing":
        (target / ("a"*40)).mkdir()
        (target / ("a"*40) / "preserve").write_bytes(b"existing")
    raw = json.dumps(manifest).encode()
    (source / "manifest.json").write_bytes(raw)
    md = hashlib.sha256(raw).hexdigest() if case != "wrong-digest" else "0"*64
    probe = tmp_path / "stage.ps1"
    probe.write_text("""
param($Helper,$Source,$Target,$Rd,$Ld,$Md)
$ErrorActionPreference='Stop'
. $Helper
try {
    Stage-OrdivonWindowsPgReleaseCandidate -PackageRoot $Source -CandidateRoot $Target -ExpectedSourceCommit ('a'*40) -ExpectedManifestSha256 $Md -ExpectedRuntimeSha256 $Rd -ExpectedLauncherSha256 $Ld | ConvertTo-Json -Compress
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 2
}
""", encoding="utf-8")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(probe),
                             str(HELPER), str(source), str(target), rd, ld, md],
                            capture_output=True, text=True, timeout=30, check=False)
    if case == "valid":
        assert result.returncode == 0, result.stderr
        receipt = json.loads(result.stdout)
        assert receipt["serviceChanged"] is False and receipt["replayed"] is False
        assert receipt["completePackageVerified"] is True and receipt["stagedFiles"] == 8
        assert receipt["manifestSha256"] == md
        candidate = target / ("a"*40)
        assert {str(p.relative_to(candidate)).replace(os.sep, "/")
                for p in candidate.rglob("*") if p.is_file()} == {*names, "manifest.json"}
        assert all((candidate / n).read_bytes() == (source / n).read_bytes()
                   for n in [*names, "manifest.json"])
        replay = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(probe),
                                 str(HELPER), str(source), str(target), rd, ld, md],
                                capture_output=True, text=True, timeout=30, check=False)
        assert replay.returncode == 0, replay.stderr
        assert json.loads(replay.stdout)["replayed"] is True
        assert all((candidate / n).read_bytes() == (source / n).read_bytes()
                   for n in [*names, "manifest.json"])
        (candidate / names[2]).write_bytes(b"changed existing broker")
        refused = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(probe),
                                  str(HELPER), str(source), str(target), rd, ld, md],
                                 capture_output=True, text=True, timeout=30, check=False)
        assert refused.returncode == 2
        assert (candidate / names[2]).read_bytes() == b"changed existing broker"
    else:
        assert result.returncode == 2, (result.stdout, result.stderr)
        if case == "existing":
            assert (target / ("a"*40) / "preserve").read_bytes() == b"existing"
        else:
            assert not list(target.iterdir())
