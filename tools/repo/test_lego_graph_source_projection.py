from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.repo import check_architecture_docs as module

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("relative", module.OWNER_LEGO_PLANS)
def test_owner_project_source_evidence_is_current_source_bound(relative: str) -> None:
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    module.validate_owner_lego_source_evidence(ROOT, relative, plan)


@pytest.mark.parametrize("relative", module.OWNER_LEGO_PLANS)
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

def test_native_owner_source_projection_is_scoped_and_deterministic() -> None:
    first = module.project_owner_lego_source_graph(ROOT)
    assert first == module.project_owner_lego_source_graph(ROOT)
    assert first["truthRole"] == "DERIVED_READ_ONLY_SOURCE_PLANNING_NOT_LEGO_TRUTH"
    assert "ACTUAL_CONSUMER" in first["excluded"]["unverifiedFacets"]
    assert "CROSS_OWNER_RELATION_CLOSURE" in first["excluded"]["unverifiedFacets"]
    assert all(row["sha256"].startswith("sha256:") for row in first["sourcePlans"])
    names = {row["ref"] for row in first["vertices"]}
    assert all(row["from"] in names and row["to"] in names for row in first["relations"])
    assert len(names) == len(first["vertices"])
    assert any("NODE_DEPENDENCIES" in row["declaredBy"] for row in first["relations"])
    assert all("#" in row["ref"] for row in first["vertices"])
    # The old public projection interface is retired.
    with pytest.raises(SystemExit) as exc:
        module.main(["--project-owner-graphs"])
    assert exc.value.code == 2


def test_native_git_sourcecut_graph_ignores_mutable_worktree_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git source identity must bind projected node bytes, not only plan hashes."""
    import subprocess

    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    baseline = module.project_owner_lego_source_graph(ROOT, source_revision=sha)
    assert baseline["sourceCut"] == sha
    original = module._load_json
    chosen = module.OWNER_LEGO_PLANS[0]

    def mutable_substitution(path: Path, *, source_bytes=None):
        result = original(path) if source_bytes is None else original(path, source_bytes=source_bytes)
        if path.relative_to(ROOT).as_posix() == chosen and source_bytes is None:
            result["nodes"][0]["id"] = "forged worktree identity"
        return result

    monkeypatch.setattr(module, "_load_json", mutable_substitution)
    assert module.project_owner_lego_source_graph(ROOT, source_revision=sha) == baseline



def test_immutable_owner_plan_projection_ignores_local_git_blob_replace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Git replace must not rewrite claims for the same exact commit SHA."""
    import subprocess

    def git(*args: str, input_bytes: bytes | None = None) -> str:
        result = subprocess.check_output(
            ["git", "-c", "maintenance.auto=false", "-C", str(tmp_path), *args],
            input=input_bytes, stderr=subprocess.PIPE,
        )
        return result.decode("ascii").strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "SourceCut Falsifier")
    git("config", "user.email", "sourcecut@local.invalid")
    owner_plan = "services/runtime/planning/lego-plan-r1.json"
    original = (ROOT / owner_plan).read_bytes()
    plan = json.loads(original)
    for name in [owner_plan, *plan["project"]["sourceEvidence"]]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / name).read_bytes())
    # Include the immutable registration SourceCut in the synthetic repo:
    # historical graph queries must not borrow the current process's plan list.
    registry = tmp_path / "tools/repo/check_architecture_docs.py"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(f"OWNER_LEGO_PLANS = ({owner_plan!r},)\n")
    git("add", ".")
    git("commit", "-qm", "immutable owner-plan source cut")
    source_cut = git("rev-parse", "HEAD")
    monkeypatch.setattr(module, "OWNER_LEGO_PLANS", (owner_plan,))
    expected = module.project_owner_lego_source_graph(tmp_path, source_revision=source_cut)
    old_blob = git("rev-parse", source_cut + ":" + owner_plan)
    other = json.loads(original)
    other["nodes"][0]["kind"] = "REPLACEMENT_NOT_PART_OF_GIT_COMMIT"
    replacement_blob = git(
        "hash-object", "-w", "--stdin", input_bytes=json.dumps(other).encode()
    )
    git("replace", old_blob, replacement_blob)
    assert git("cat-file", "blob", old_blob) != original.decode()
    actual = module.project_owner_lego_source_graph(tmp_path, source_revision=source_cut)
    assert actual == expected

    # Registration is source-qualified: after a registered plan disappears,
    # its absence must fail closed rather than being treated as an empty owner.
    git("replace", "-d", old_blob)
    git("rm", owner_plan)
    git("commit", "-qm", "registered LEGO plan absent")
    missing_cut = git("rev-parse", "HEAD")
    with pytest.raises(module.ArchitectureDocsError, match="Owner plan absent/nonregular"):
        module.project_owner_lego_source_graph(tmp_path, source_revision=missing_cut)


def test_git_sourcecut_evidence_carriers_match_exact_git_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from tools.repo.source_history_legos import current_tree

    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    identity = current_tree(ROOT, sha)
    projection = module.project_owner_lego_source_graph(ROOT, source_revision=sha)
    carriers = projection["sourceEvidenceCarriers"]
    assert carriers
    assert all(item["gitBlobIdentity"] == identity[item["path"]] for item in carriers)
    assert len({item["path"] for item in carriers}) == len(carriers)
    assert "INSTALLED" in projection["excluded"]["unverifiedFacets"]

    # The Git-only mode must remain reconstructable even when the current
    # worktree is unavailable/untrusted. Do not infer installed source bytes.
    def refuse_worktree(*_args, **_kwargs):
        raise AssertionError("immutable Git projection attempted worktree read")
    monkeypatch.setattr(module, "_source_bound_file", refuse_worktree)
    assert module.project_owner_lego_source_graph(ROOT, source_revision=sha) == projection


def test_git_sourcecut_rejects_unqualified_revision_and_symlink_carrier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from tools.repo import source_history_legos

    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    with pytest.raises(module.ArchitectureDocsError, match="exact 40-hex"):
        module.project_owner_lego_source_graph(ROOT, source_revision="HEAD")
    with pytest.raises(module.ArchitectureDocsError, match="cannot resolve exact Git"):
        module.project_owner_lego_source_graph(ROOT, source_revision="0" * 40)

    original = source_history_legos.current_tree
    plan_path = module.OWNER_LEGO_PLANS[0]
    def fake_tree(repo: Path, revision: str):
        result = original(repo, revision)
        result[plan_path] = "120000:blob:" + "0" * 40
        return result
    monkeypatch.setattr(source_history_legos, "current_tree", fake_tree)
    with pytest.raises(module.ArchitectureDocsError, match="absent/nonregular"):
        module.project_owner_lego_source_graph(ROOT, source_revision=sha)


def test_native_owner_source_projection_qualifies_local_ids() -> None:
    projection = module.project_owner_lego_source_graph(ROOT)
    owners = {ref.split("#", 1)[0] for ref in (row["ref"] for row in projection["vertices"])}
    assert set(module.OWNER_LEGO_PLANS) == owners
    for edge in projection["relations"]:
        # R1 edges are Owner-local declarations, not invented cross-owner consumers.
        assert edge["from"].split("#", 1)[0] == edge["to"].split("#", 1)[0]


def test_native_owner_source_projection_rejects_unvalidated_node_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = module._load_json
    owner = module.OWNER_LEGO_PLANS[0]

    def corrupted(path: Path, *, source_bytes: bytes | None = None) -> dict:
        result = original(path, source_bytes=source_bytes)
        if path.relative_to(ROOT).as_posix() == owner:
            result["nodes"][0]["id"] = "invalid identity"
        return result

    monkeypatch.setattr(module, "_load_json", corrupted)
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical LEGO node"):
        module.project_owner_lego_source_graph(ROOT)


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


def test_projection_passes_exact_captured_bytes_into_strict_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hash input and validator's decoded bytes are identical."""
    original = module._load_json
    seen: list[bytes] = []

    def strict_decode(path: Path, *, source_bytes: bytes | None = None) -> dict:
        if path.relative_to(ROOT).as_posix() in module.OWNER_LEGO_PLANS:
            assert source_bytes is not None
            seen.append(source_bytes)
        return original(path, source_bytes=source_bytes)

    monkeypatch.setattr(module, "_load_json", strict_decode)
    graph = module.project_owner_lego_source_graph(ROOT)
    assert len(seen) == len(module.OWNER_LEGO_PLANS)
    import hashlib
    assert [x["sha256"] for x in graph["sourcePlans"]] == [
        "sha256:" + hashlib.sha256(x).hexdigest() for x in seen
    ]

def test_node_source_anchors_are_exact_immutable_git_membership_not_consumer_proof() -> None:
    import subprocess

    from tools.repo.source_history_legos import current_tree

    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    tree = current_tree(ROOT, sha)
    projection = module.project_owner_lego_source_graph(ROOT, source_revision=sha)
    rels = projection["nodeSourceRelations"]
    assert rels and len(rels) >= 150  # bounded existing Owner plan evidence
    nodes = {vertex["ref"]: vertex for vertex in projection["vertices"]}
    assert all(
        relation["sourceIdentity"] == tree[relation["toSourcePath"]]
        and relation["qualification"] == "GIT_BLOB_MEMBERSHIP_ONLY"
        and relation["type"] == "EVIDENCE"
        and relation["from"] in nodes
        for relation in rels
    )
    assert len({(e["from"], e["toSourcePath"]) for e in rels}) == len(rels)
    assert set(module.OWNER_LEGO_PLANS) == {
        row["from"].split("#")[0] for row in rels
    }
    assert any(
        a.get("declaredSymbolUnverified", "").startswith("test_")
        for node in nodes.values() for a in node["sourceAnchors"]
    )
    assert all(
        row["sourceCoverageStanding"] == "DECLARED_SOURCE_MEMBERSHIP_PARTIAL"
        for row in nodes.values()
    )
    assert any(
        len(row["declaredEvidence"]) > len(row["sourceAnchors"])
        for row in nodes.values()
    )
    assert "ACTUAL_CONSUMER" in projection["excluded"]["unverifiedFacets"]
    assert "FORMAL_PROOF" in projection["excluded"]["unverifiedFacets"]


def test_node_source_anchors_prefer_owner_context_over_root_alias() -> None:
    from tools.repo.check_architecture_docs import _node_declared_source_anchors

    owner = "services/host"
    graph = {
        "services/host/README.md": "100644:blob:" + "a" * 40,
        "README.md": "100644:blob:" + "b" * 40,
        "tools/repo/check_sql_dialects.py": "100644:blob:" + "c" * 40,
    }
    anchors, unresolved = _node_declared_source_anchors(
        ROOT, owner,
        ["README.md", "tools/repo/check_sql_dialects.py", "not/the/source.py"],
        git_tree=graph,
    )
    assert [x["path"] for x in anchors] == [
        "services/host/README.md", "tools/repo/check_sql_dialects.py"
    ]
    assert unresolved == ["not/the/source.py"]


def test_node_source_anchors_do_not_promote_untrusted_evidence_text_or_symbols() -> None:
    from tools.repo.check_architecture_docs import _node_declared_source_anchors
    expected = "100644:blob:" + "a" * 40
    anchors, unresolved = _node_declared_source_anchors(
        ROOT, "services/runtime",
        ["tests/proof.py::test_property", "tests/proof.py::fake extra",
         "../../private.env", "job-xyz passed", "unavailable.rs"],
        git_tree={"services/runtime/tests/proof.py": expected},
    )
    assert anchors == [{
        "path": "services/runtime/tests/proof.py",
        "sourceIdentity": expected,
        "qualification": "GIT_BLOB_MEMBERSHIP_ONLY",
        "declaredSymbolUnverified": "test_property",
    }]
    assert unresolved == ["unavailable.rs"]
    # No source-level presence is equivalent to a test execution or formal proof.


def test_node_anchor_git_sourcecut_ignores_modified_worktree_and_no_worktree_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    sha = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    immutable = module.project_owner_lego_source_graph(ROOT, source_revision=sha)

    def refuse_read(*_args, **_kwargs):
        raise AssertionError("read from worktree while projecting an immutable Git source")
    monkeypatch.setattr(module, "_source_bound_file", refuse_read)
    assert module.project_owner_lego_source_graph(ROOT, source_revision=sha) == immutable


def test_exact_graph_read_ignores_foreign_git_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The explicit repository is the authority, not the caller Git environment."""
    import subprocess

    source = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    expected = module.project_owner_lego_source_graph(ROOT, source_revision=source)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    subprocess.run(["git", "init", "-q", str(foreign)], check=True)
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    assert module.project_owner_lego_source_graph(ROOT, source_revision=source) == expected
    path = "packages/composition/pyproject.toml"
    native = module.inspect_source_path(root=ROOT, source_revision=source, source_path=path)
    assert native["nativeModuleDeclaration"]["name"] == "ordivon-composition"
    assert native["sourceIdentity"].startswith("100644:blob:")
    monkeypatch.delenv("GIT_DIR")
    assert module.inspect_source_path(root=ROOT, source_revision=source, source_path=path) == native


def test_extracted_owner_graph_contract_source_membership(tmp_path: Path) -> None:
    """The extracted pure graph contract remains a declared source dependency."""
    import subprocess

    from tools.repo import owner_lego_graph_contract as leaf

    plan_path = "tools/repo/planning/lego-plan-r1.json"
    leaf_path = "tools/repo/owner_lego_graph_contract.py"
    ref = f"{plan_path}#RG2_OWNER"
    plan = json.loads((ROOT / plan_path).read_text(encoding="utf-8"))
    node = next(n for n in plan["nodes"] if n["id"] == "RG2_OWNER")
    assert leaf_path in plan["project"]["sourceEvidence"]
    assert Path(leaf_path).name in node["evidence"]
    assert module.ArchitectureDocsError is leaf.ArchitectureDocsError
    assert module.validate_owner_lego_graph is leaf.validate_owner_lego_graph
    for name in {plan_path, *plan["project"]["sourceEvidence"],
                 "tools/repo/check_architecture_docs.py"}:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    registry = tmp_path / "tools/repo/check_architecture_docs.py"
    registry.write_text(f"OWNER_LEGO_PLANS = ({plan_path!r},)\n", encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "maintenance.auto=false", "-C", str(tmp_path), *args],
            text=True,
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Graph source membership")
    git("config", "user.email", "test@example.invalid")
    git("add", ".")
    git("commit", "-qm", "declared extracted leaf")
    before = git("rev-parse", "HEAD")
    target = tmp_path / leaf_path
    target.write_bytes(target.read_bytes() + b"\n# source identity change\n")
    git("add", leaf_path)
    git("commit", "-qm", "leaf-only source change")
    after = git("rev-parse", "HEAD")
    delta = module.project_owner_lego_source_change(
        root=tmp_path, before_revision=before, after_revision=after,
    )
    assert delta["changedGitPaths"] == [leaf_path]
    assert delta["unindexedChangedPaths"] == []
    assert ref in delta["directChangedRefs"]
    assert delta["proofReuseAdmissible"] is False
    git("rm", leaf_path)
    git("commit", "-qm", "missing declared leaf")
    with pytest.raises(module.ArchitectureDocsError, match="sourceEvidence absent/nonregular"):
        module.project_owner_lego_source_graph(
            tmp_path, source_revision=git("rev-parse", "HEAD"),
        )
