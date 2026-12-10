"""Exact protected source, immutable release and existing unit consumer."""
import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("artifact_temporal_deploy", ROOT / "scripts/artifact_temporal_deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


def test_directory_identity_alone_cannot_authorize_apply():
    with patch.object(deploy, "MAIN", deploy.ROOT), patch.object(deploy, "active", return_value=True), patch.object(deploy, "temporal_sdk_version", return_value="1.37.0"):
        assert deploy.plan()["applyEligible"] is False


def test_materialized_release_rejects_content_and_extra_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    source = repo / "capabilities/artifact"
    source.mkdir(parents=True)
    (source / "a.py").write_text("print(1)\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"], check=True)
    rev = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    with patch.object(deploy, "REPO", repo), patch.object(deploy, "RELEASES", tmp_path / "releases"):
        root = deploy.materialize(rev)
        deploy.verify_source(root, rev)
        assert not (root / "a.py").stat().st_mode & 0o222
        assert deploy.materialize(rev) == root
        wrapper = root.parent.parent
        assert not wrapper.stat().st_mode & 0o222
        wrapper.chmod(0o755)
        with pytest.raises(ValueError, match="writable release ancestor"):
            deploy.materialize(rev)
        wrapper.chmod(0o555)
        (root / "a.py").chmod(0o644)
        (root / "a.py").write_text("print(2)\n")
        with pytest.raises(ValueError):
            deploy.verify_source(root, rev)
        (root / "a.py").write_text("print(1)\n")
        (root / "a.py").chmod(0o444)
        root.chmod(0o755)
        (root / "extra.py").write_text("extra\n")
        with pytest.raises(ValueError):
            deploy.verify_source(root, rev)


def test_rollback_restores_exact_unit_preimage(tmp_path):
    root = tmp_path / "new"
    root.mkdir()
    unit = tmp_path / "worker.service"
    unit.write_bytes(b"old unit")
    unit.chmod(0o644)
    state = tmp_path / "state"
    calls = []
    def restart(*args, **kwargs):
        calls.append(args[0][-2:])
    def health(path):
        if path == root:
            raise RuntimeError("new process did not qualify")
        assert path == tmp_path / "old"
        assert unit.read_bytes() == b"old unit"
    with (
        patch.object(deploy, "plan", return_value={"applyEligible": True}),
        patch.object(deploy, "materialize", return_value=root),
        patch.object(deploy, "unit_bytes", return_value=b"new unit"),
        patch.object(deploy, "SYSTEM_UNIT", unit),
        patch.object(deploy, "STATE", state),
        patch.object(deploy, "active", return_value=True),
        patch.object(deploy, "verify_source"),
        patch.object(deploy, "protected_revision", return_value=True),
        patch.object(deploy, "ensure_no_running_artifact_workflows"),
        patch.object(deploy, "worker_source_health", side_effect=health),
        patch.object(deploy.subprocess, "check_output", return_value=str(tmp_path / "old") + "\n"),
        patch.object(deploy.subprocess, "run", side_effect=restart),
    ):
        with pytest.raises(RuntimeError, match="new process did not qualify"):
            deploy.apply("a" * 40)
    assert unit.read_bytes() == b"old unit"
    assert len(list((state / "worker-unit-preimages").iterdir())) == 1
    assert len(calls) == 4


def test_no_revision_never_admits_release():
    with patch.object(deploy, "protected_revision") as qualifier:
        with patch.object(deploy, "active", return_value=True), patch.object(deploy, "temporal_sdk_version", return_value="1.37.0"):
            assert deploy.plan()["applyEligible"] is False
        qualifier.assert_not_called()


def test_protected_tree_positive_and_relevant_advance_negative(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    source = repo / "capabilities/artifact/scripts"
    source.mkdir(parents=True)
    script = source / "artifact_temporal_deploy.py"
    script.write_bytes(Path(deploy.__file__).read_bytes())
    git("add", ".")
    git("commit", "-qm", "qualified source")
    rev = git("rev-parse", "HEAD")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(remote)], check=True)
    git("remote", "add", "origin", str(remote))
    with patch.object(deploy, "REPO", repo), patch.object(deploy, "__file__", str(script)):
        assert deploy.protected_revision(rev)
        (repo / "unrelated").write_text("unrelated")
        git("add", ".")
        git("commit", "-qm", "unrelated")
        git("push", "-q", "origin", "main")
        assert deploy.protected_revision(rev)
        (source / "other.py").write_text("changed")
        git("add", ".")
        git("commit", "-qm", "relevant")
        git("push", "-q", "origin", "main")
        assert not deploy.protected_revision(rev)



def test_worker_source_readiness_waits_for_exact_process(tmp_path):
    root=tmp_path / "release"
    expected=bytes(root / "scripts/artifact_temporal_worker.py")
    with (
        patch.object(deploy, "active", return_value=True),
        patch.object(deploy.subprocess, "check_output", return_value="123\n"),
        patch.object(deploy.Path, "resolve", side_effect=[tmp_path, root]),
        patch.object(deploy.Path, "read_bytes", side_effect=[b"launcher\0", expected+b"\0"]),
        patch.object(deploy.time, "sleep") as sleep,
    ):
        assert deploy.worker_source_pid(root)==123
        sleep.assert_called_once()


@pytest.mark.parametrize("wrong_cwd,wrong_argv", [(True, False), (False, True)])
def test_worker_source_readiness_rejects_persistent_identity_mismatch(tmp_path,wrong_cwd,wrong_argv):
    root=tmp_path / "release"
    cwd=tmp_path if wrong_cwd else root
    argv=b"launcher\0" if wrong_argv else bytes(root / "scripts/artifact_temporal_worker.py")+b"\0"
    with (
        patch.object(deploy, "active", return_value=True),
        patch.object(deploy.subprocess, "check_output", return_value="123\n"),
        patch.object(deploy.Path, "resolve", return_value=cwd),
        patch.object(deploy.Path, "read_bytes", return_value=argv),
    ):
        with pytest.raises(RuntimeError, match="did not qualify"):
            deploy.worker_source_pid(root,timeout=0)


def test_environment_bootstrap_consumes_protected_sealed_source_without_service(tmp_path):
    repo = tmp_path / "checkout with spaces"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    source = repo / deploy.SUBTREE / "scripts"
    source.mkdir(parents=True)
    script = source / "artifact_temporal_deploy.py"
    script.write_bytes(Path(deploy.__file__).read_bytes())
    (source / "environment.py").write_text("locked environment source")
    git("add", ".")
    git("commit", "-qm", "qualified source")
    revision = git("rev-parse", "HEAD")
    remote = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(remote)], check=True)
    git("remote", "add", "origin", str(remote))
    with (
        patch.object(deploy, "REPO", repo),
        patch.object(deploy, "RELEASES", tmp_path / "sealed releases"),
        patch.object(deploy, "__file__", str(script)),
        patch.object(deploy, "active", side_effect=AssertionError("service consulted")),
        patch.object(deploy, "temporal_sdk_version", side_effect=AssertionError("runtime consulted")),
    ):
        assert not deploy.environment_source_authority(repo / deploy.SUBTREE)
        receipt = deploy.prepare_source(revision)
        sealed = Path(receipt["sourceRoot"])
        assert deploy.environment_source_authority(sealed)
        assert not deploy.environment_source_authority(tmp_path / "unrelated")
        with pytest.raises(RuntimeError, match="protected source"):
            deploy.prepare_source(None)
        (sealed / "scripts/environment.py").chmod(0o644)
        assert not deploy.environment_source_authority(sealed)
