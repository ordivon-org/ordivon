from __future__ import annotations

import copy

import pytest
from verification_fixtures import _two_gate_manifest

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError


def test_manifest_git_sourcecuts_bind_exact_prior_current_bytes(tmp_path) -> None:
    import hashlib
    import json
    import subprocess
    import sys

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*argv: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *argv], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Ordivon Test")
    git("config", "user.email", "ordivon-test@example.invalid")
    previous = _two_gate_manifest()
    path = repo / "manifest.json"
    original = json.dumps(previous).encode()
    path.write_bytes(original)
    git("add", ".")
    git("commit", "-qm", "original")
    old = git("rev-parse", "HEAD")
    current = copy.deepcopy(previous)
    current["gateRequirements"][0]["guarantee"] += " improved"
    updated = json.dumps(current).encode()
    path.write_bytes(updated)
    git("add", ".")
    git("commit", "-qm", "updated")
    new = git("rev-parse", "HEAD")
    # A mutable checkout is not source truth. It now contradicts both cuts.
    path.write_text("{invalid JSON but never read by the Git source mode")
    command = [
        sys.executable,
        "-m",
        "ordivon_composition.verification_obligation_r1",
        "impact-manifests",
        "manifest.json",
        "manifest.json",
        "--git-repo",
        str(repo),
        "--previous-sourcecut",
        old,
        "--current-sourcecut",
        new,
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    assert data["changedLocalGateIds"] == ["gate:candidate-contract"]
    assert data["sharedManifestContextChanged"] is False
    assert (
        data["gitSourceCuts"]["previous"]["sha256"]
        == "sha256:" + hashlib.sha256(original).hexdigest()
    )
    assert (
        data["gitSourceCuts"]["current"]["sha256"]
        == "sha256:" + hashlib.sha256(updated).hexdigest()
    )
    assert data["proofReuseAdmissible"] is False
    # Immutable source read produces byte-identical projection on replay.
    replay = subprocess.run(command, capture_output=True, text=True, check=True)
    assert replay.stdout == result.stdout

    for invalid in (
        command[:-1],  # missing current cut
        [*command[:-1], new[:8]],  # abbreviated mutable rev
        [*command[:4], "../manifest.json", *command[5:]],  # traversal
        [*command[:4], "missing.json", *command[5:]],  # absent source
    ):
        rejected = subprocess.run(invalid, capture_output=True, text=True)
        assert rejected.returncode != 0


def test_manifest_git_sourcecut_rejects_symlinks(tmp_path) -> None:
    import json
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Ordivon Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "ordivon-test@example.invalid"], check=True
    )
    (repo / "manifest.json").write_text(json.dumps(_two_gate_manifest()))
    (repo / "link.json").symlink_to("manifest.json")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "commit"], check=True)
    cut = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    from ordivon_composition.verification_obligation_r1 import _immutable_git_manifest

    with pytest.raises(CircuitContractError, match="regular Git file"):
        _immutable_git_manifest(repo, cut, __import__("pathlib").Path("link.json"))


def test_immutable_manifest_sourcecut_ignores_native_git_replace_refs(tmp_path) -> None:
    """An exact commit ID must not silently alias another commit via Git replace."""
    import json
    import subprocess
    from pathlib import Path

    from ordivon_composition.verification_obligation_r1 import _immutable_git_manifest

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    original = _two_gate_manifest()
    path = repo / "manifest.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "initial")
    initial_cut = git("rev-parse", "HEAD")

    mutated = copy.deepcopy(original)
    mutated["gateRequirements"][0]["guarantee"] += " MUTATED"
    path.write_text(json.dumps(mutated), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "later")
    replacement_cut = git("rev-parse", "HEAD")
    git("replace", initial_cut, replacement_cut)

    # Under Git's default view this is already falsified: show old commit => new blob.
    substituted = git("show", initial_cut + ":manifest.json")
    assert json.loads(substituted) == mutated

    restored, evidence = _immutable_git_manifest(repo, initial_cut, Path("manifest.json"))
    assert evidence["commit"] == initial_cut
    assert restored == original


def test_git_manifest_sourcecut_uses_repository_object_format(tmp_path) -> None:
    """Git's storage object format—not a universal 40-digit SHA-1 assumption—sets the cut width."""
    import json
    import subprocess
    from pathlib import Path

    from ordivon_composition.verification_obligation_r1 import _immutable_git_manifest

    for object_format, width in (("sha1", 40), ("sha256", 64)):
        repo = tmp_path / object_format
        repo.mkdir()

        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", "--no-replace-objects", "-C", str(repo), *args],
                text=True,
            ).strip()

        subprocess.run(
            ["git", "-C", str(repo), "init", "-q", f"--object-format={object_format}"],
            check=True,
        )
        git("config", "user.name", "Ordivon Source Test")
        git("config", "user.email", "source@example.invalid")
        original = _two_gate_manifest()
        (repo / "manifest.json").write_text(json.dumps(original))
        git("add", ".")
        git("commit", "-qm", "initial")
        old = git("rev-parse", "HEAD")
        assert len(old) == width
        read, evidence = _immutable_git_manifest(repo, old, Path("manifest.json"))
        assert read == original
        assert evidence["commit"] == old
        assert evidence["objectFormat"] == object_format
        with pytest.raises(CircuitContractError, match="exact Git"):
            _immutable_git_manifest(repo, old[:8], Path("manifest.json"))
        with pytest.raises(CircuitContractError, match="exact Git"):
            _immutable_git_manifest(
                repo, old + "0" * (64 if width == 40 else 40), Path("manifest.json")
            )

        newer = copy.deepcopy(original)
        newer["gateRequirements"][0]["guarantee"] += " object-format-independent"
        (repo / "manifest.json").write_text(json.dumps(newer))
        git("add", ".")
        git("commit", "-qm", "newer")
        new = git("rev-parse", "HEAD")
        git("replace", old, new)
        restored, receipt = _immutable_git_manifest(repo, old, Path("manifest.json"))
        assert restored == original  # SHA256/SHA1 both ignore mutable replacement refs
        assert receipt["commit"] == old
        # Verify the public CLI path as consumed by Agents, not just this helper.
        import sys

        process = subprocess.run(
            [
                sys.executable,
                "-m",
                "ordivon_composition.verification_obligation_r1",
                "impact-manifests",
                "manifest.json",
                "manifest.json",
                "--git-repo",
                str(repo),
                "--previous-sourcecut",
                old,
                "--current-sourcecut",
                new,
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        result = json.loads(process.stdout)
        assert result["changedLocalGateIds"] == ["gate:candidate-contract"]
        assert result["gitSourceCuts"]["previous"]["commit"] == old
        assert result["gitSourceCuts"]["current"]["commit"] == new
        assert result["gitSourceCuts"]["previous"]["objectFormat"] == object_format
        assert result["gitSourceCuts"]["current"]["objectFormat"] == object_format
        assert result["proofReuseAdmissible"] is False


def test_immutable_git_manifest_source_path_nul_vs_literal_backslash_x00(tmp_path) -> None:
    """An invalid NUL must fail closed; a literal Git filename is not a NUL."""
    import subprocess
    from pathlib import Path

    from ordivon_composition.verification_obligation_r1 import _immutable_git_manifest

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args],
            text=True,
        ).strip()

    git("init", "-q")
    literal_name = "manifest\\x00.json"
    (tmp_path / literal_name).write_text('{"schemaVersion": 1}\n', encoding="utf-8")
    git("add", "--", literal_name)
    git(
        "-c",
        "user.name=SourceCutTest",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "immutable path fixture",
    )
    commit = git("rev-parse", "HEAD")

    doc, witness = _immutable_git_manifest(tmp_path, commit, Path(literal_name))
    assert doc == {"schemaVersion": 1}
    assert witness["path"] == literal_name
    with pytest.raises(CircuitContractError, match="canonical relative path"):
        _immutable_git_manifest(tmp_path, commit, Path("manifest\x00.json"))
