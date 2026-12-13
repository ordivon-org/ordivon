"""Exercise Git-to-Windows candidate binding, never an installation."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

HELPER = Path(__file__).resolve().parents[1] / "packaging/windows/windows-pg-release-provenance.ps1"
FILES = (
    "ordivon-runtime-pg.exe",
    "ordivon-windows-pg-job-launcher.exe",
    "ordivon-windows-privileged-broker.exe",
    "packaging/windows/materialize-ordivon-runtime-service.ps1",
    "packaging/windows/activate-ordivon-runtime-pg-service.ps1",
    "packaging/windows/windows-pg-release-provenance.ps1",
    "scripts/windows-native-runtime-pg-acceptance.ps1",
)


@pytest.mark.parametrize("case", ("repo-vs-owner", "wrong-owner", "wrong-tree", "poisoned-git-dir", "shallow"))
def test_stage_binds_exact_manifest_to_owner_and_repo(tmp_path, case):
    shell = shutil.which("powershell.exe" if os.name == "nt" else "pwsh")
    git_exe = shutil.which("git")
    if not shell or not git_exe:
        pytest.skip("Git and PowerShell are required")

    repo = tmp_path / "source repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output([git_exe, "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Isolated Release Test")
    git("config", "user.email", "release@example.invalid")
    (repo / "services/runtime").mkdir(parents=True)
    (repo / "services/runtime/Cargo.lock").write_bytes(b"runtime bytes")
    git("add", "services/runtime")
    git("commit", "-qm", "Runtime owner")
    owner = git("rev-parse", "HEAD")
    (repo / "README").write_bytes(b"other component")
    git("add", "README")
    git("commit", "-qm", "Unrelated repository commit")
    selected = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD:services/runtime")
    assert owner != selected
    package = tmp_path / "package"
    stage = tmp_path / "stage"
    stage.mkdir()
    records = []
    for name in FILES:
        path = package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = name.encode()
        path.write_bytes(data)
        records.append({"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    manifest = {
        "schemaVersion": 1,
        "kind": "ordivon.windows-pg-release",
        "truthRole": "builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof",
        "source": {
            "commit": selected, "runtimeTree": "f" * 40 if case == "wrong-tree" else tree,
            "runtimeSourceArchiveSha256": "a" * 64, "cargoLockSha256": "b" * 64,
        },
        "files": records,
    }
    raw = json.dumps(manifest).encode()
    (package / "manifest.json").write_bytes(raw)
    probe = tmp_path / "probe.ps1"
    probe.write_text("""
param($Helper,$Repo,$Package,$Target,$Commit,$Owner,$Manifest,$Runtime,$Launcher,$Git)
$ErrorActionPreference='Stop'
. $Helper
Stage-OrdivonWindowsPgReleaseCandidate -PackageRoot $Package -CandidateRoot $Target -ExpectedSourceCommit $Commit -ExpectedManifestSha256 $Manifest -ExpectedRuntimeSha256 $Runtime -ExpectedLauncherSha256 $Launcher -SourceRepository $Repo -ExpectedOwnerCommit $Owner -GitExecutable $Git | ConvertTo-Json -Depth 6 -Compress
""", encoding="utf-8")
    env = os.environ.copy()
    if case == "poisoned-git-dir":
        env["GIT_DIR"] = str(tmp_path / "not git")
    if case == "shallow":
        (repo / ".git/shallow").write_text(selected + "\n")
    cmd = [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(probe),
           str(HELPER), str(repo), str(package), str(stage), selected,
           selected if case == "wrong-owner" else owner, hashlib.sha256(raw).hexdigest(),
           records[0]["sha256"], records[1]["sha256"], git_exe]
    result = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=30)
    error_text = {"wrong-owner": "Runtime owner commit differs", "wrong-tree": "Runtime tree differs",
                  "shallow": "Runtime owner history must not be shallow"}
    if case in error_text:
        assert result.returncode != 0
        assert error_text[case] in result.stderr
        assert not list(stage.iterdir())
        return
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["sourceBinding"]["repositoryCommit"] == selected
    assert report["sourceBinding"]["ownerCommit"] == owner
    assert report["sourceBinding"]["runtimeTree"] == tree
    assert report["sourceBinding"]["dispatchAuthorized"] is False
    assert (stage / selected / "manifest.json").read_bytes() == raw
    assert not (stage / owner).exists()
    replay = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=30)
    assert replay.returncode == 0, replay.stderr
    assert json.loads(replay.stdout)["replayed"] is True
