from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.repo import check_architecture_docs as module

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("relative", module.validate_owner_plan_inventory(ROOT))
def test_owner_project_source_evidence_is_current_source_bound(relative: str) -> None:
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    module.validate_owner_lego_source_evidence(ROOT, relative, plan)


@pytest.mark.parametrize("relative", module.validate_owner_plan_inventory(ROOT))
def test_owner_project_source_evidence_rejects_retired_paths(relative: str) -> None:
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["project"]["sourceEvidence"][0] = "docs/RETIRED_NONEXISTENT_LEGO_PROOF.md"
    with pytest.raises(module.ArchitectureDocsError, match="Owner LEGO sourceEvidence escapes SourceCut"):
        module.validate_owner_lego_source_evidence(ROOT, relative, plan)


def test_owner_project_source_evidence_rejects_traversal_and_duplicate_carriers() -> None:
    relative = "services/runtime/planning/lego-plan-r1.json"
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["project"]["sourceEvidence"][0] = "../../../../README.md"
    with pytest.raises(module.ArchitectureDocsError, match="invalid Owner LEGO sourceEvidence path"):
        module.validate_owner_lego_source_evidence(ROOT, relative, plan)
    plan["project"]["sourceEvidence"] = ["README.md", "README.md"]
    with pytest.raises(module.ArchitectureDocsError, match="invalid or duplicate Owner LEGO sourceEvidence"):
        module.validate_owner_lego_source_evidence(ROOT, relative, plan)


@pytest.mark.parametrize(
    "alias",
    (
        "services/host/README.md",
        "./README.md",
        "docs//SOCIAL_WORK_FABRIC_R2_SPEC.md",
    ),
)
def test_owner_evidence_alias_cannot_mint_duplicate_provenance(alias: str) -> None:
    """One SourceCut file must not become independent proofs via spelling aliases."""
    relative = "services/host/planning/lego-plan-r1.json"
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["project"]["sourceEvidence"].append(alias)
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical|duplicate"):
        module.validate_owner_lego_source_evidence(ROOT, relative, plan)


def test_owner_evidence_rejects_mixed_absolute_and_relative_representations() -> None:
    relative = "services/host/planning/lego-plan-r1.json"
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["project"]["sourceEvidence"] = ["README.md", "services/host/README.md"]
    with pytest.raises(module.ArchitectureDocsError, match="duplicate"):
        module.validate_owner_lego_source_evidence(ROOT, relative, plan)


def test_source_snapshot_strict_parser_preserves_captured_bytes_and_guards(tmp_path: Path) -> None:
    """Exact projection bytes must be parsed by the existing strict Owner parser."""
    source = tmp_path / "owner.json"
    source.write_bytes(b'{"value":"B-after-capture"}')
    # The file can change after capture: do not parse it a second time.
    assert module._load_json(source, source_bytes=b'{"value":"A-at-capture"}') == {
        "value": "A-at-capture"
    }
    # Avoid trading ABA consistency for an unsafe default JSON decoder.
    with pytest.raises(module.ArchitectureDocsError, match="duplicate JSON object key"):
        module._load_json(source, source_bytes=b'{"value":1,"value":2}')
    with pytest.raises(module.ArchitectureDocsError, match="non-finite JSON constant"):
        module._load_json(source, source_bytes=b'{"value":NaN}')
    with pytest.raises(module.ArchitectureDocsError, match="unrepresentable JSON number"):
        module._load_json(source, source_bytes=b'{"value":1e999}')


    # No source-level presence is equivalent to a test execution or formal proof.


def test_native_source_observation_at_immutable_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    def git(*args, data=None):
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args], input=data, stderr=subprocess.PIPE,
            env=module._source_git_env(),
        ).decode().strip()

    git("init", "-q")
    git("config", "user.name", "Native source fixture")
    git("config", "user.email", "fixture@local.invalid")
    manifest = tmp_path / "package.json"
    manifest.write_text('{"name":"native-original","dependencies":{}}')
    (tmp_path / "linked.json").symlink_to(manifest.name)
    git("add", ".")
    git("commit", "-qm", "native fixture")
    cut = git("rev-parse", "HEAD")
    expected = module.inspect_source_path(root=tmp_path, source_revision=cut, source_path=manifest.name)
    assert expected["nativeModuleDeclaration"]["name"] == "native-original"
    oid = git("rev-parse", cut + ":package.json")
    replacement = git("hash-object", "-w", "--stdin", data=b'{"name":"replacement"}')
    git("replace", oid, replacement)
    assert git("cat-file", "blob", oid) == '{"name":"replacement"}'
    manifest.write_text('{"name":"dirty-worktree"}')
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    subprocess.run(["git", "init", "-q", str(foreign)], check=True, env=module._source_git_env())
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    assert module.inspect_source_path(root=tmp_path, source_revision=cut, source_path=manifest.name) == expected
    linked = module.inspect_source_path(root=tmp_path, source_revision=cut, source_path="linked.json")
    assert linked["gitEntryStanding"] == "SYMLINK_BLOB_NOT_TARGET_CONTENT"
    assert linked["nativeContractCarrier"] is None and linked["nativeModuleDeclaration"] is None
    for invalid in ("HEAD", "0" * 40, oid, git("rev-parse", cut + "^{tree}")):
        with pytest.raises(module.ArchitectureDocsError):
            module.inspect_source_path(root=tmp_path, source_revision=invalid, source_path=manifest.name)
    missing = module.inspect_source_path(root=tmp_path, source_revision=cut, source_path="missing.json")
    assert missing["gitEntryStanding"] == "ABSENT_FROM_GIT_CUT"
    assert missing["proofReuseAdmissible"] is False
