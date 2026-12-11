from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tools.repo import check_architecture_docs as module

ROOT = Path(__file__).resolve().parents[2]


def test_agent_native_one_lego_compact_inspection_preserves_source_and_unknown() -> None:
    """A consumer can inspect one real LEGO without re-reading the full graph."""
    import subprocess
    revision = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    ref = "services/gateway/planning/lego-plan-r1.json#G06"
    result = module.inspect_owner_lego_contract(
        source_revision=revision, node_ref=ref, root=ROOT,
    )
    graph = module.project_owner_lego_source_graph(ROOT, source_revision=revision)
    assert result["ref"] == ref
    assert result["sourceCut"] == revision
    assert result["truthRole"] == "SOURCE_PLAN_DECLARATION_ONLY_NOT_RUNTIME_OR_FORMAL_TRUTH"
    assert result["declaredRoles"]["responsibility"]
    assert result["declaredRoles"]["behavioralContract"]
    assert not result["missingRoles"]
    assert result["sourceAnchors"]
    assert not result["unresolvedSourceEvidence"]
    assert "FORMAL_PROOF" in result["unverifiedFacets"]
    assert "ACTUAL_CONSUMER" in result["unverifiedFacets"]
    assert "INSTALLED" in result["unverifiedFacets"]
    assert result["proofReuseAdmissible"] is False
    assert len(json.dumps(result)) < len(json.dumps(graph)) // 3
    assert all(ref in (x["from"], x["to"]) for x in result["incidentRelations"])

    for invalid in ("services/gateway/planning/lego-plan-r1.json#NONEXISTENT",
                    "../../etc/passwd#G06",
                    "tools/repo/owners.toml#gateway"):
        with pytest.raises(module.ArchitectureDocsError, match="not registered"):
            module.inspect_owner_lego_contract(
                source_revision=revision, node_ref=invalid, root=ROOT
            )
    with pytest.raises(module.ArchitectureDocsError, match="exact 40-hex"):
        module.inspect_owner_lego_contract(
            source_revision="HEAD", node_ref=ref, root=ROOT
        )

def test_agent_compact_source_impact_keeps_unknown_unindexed_and_finite_proof_scope() -> None:
    """Omitted NO_DECLARED_HIT rows never become implicit proof-reuse admission."""
    original = {
        "kind": "ordivon.owner-lego-declared-source-change",
        "beforeSourceCut": "a" * 40,
        "afterSourceCut": "b" * 40,
        "changedGitPaths": ["extensions/ordivon-control-plane/plugin.json"],
        "unindexedChangedPaths": ["extensions/ordivon-control-plane/plugin.json"],
        "proofReuseAdmissible": False,
        "nonClaims": ["NO_DECLARED_HIT does not prove a consumer unchanged."],
        "standingByDeclaredNode": [
            {"ref": "R1", "sourceImpactStanding": "NO_DECLARED_HIT"},
            {"ref": "R2", "sourceImpactStanding": "UNKNOWN"},
            {"ref": "R3", "sourceImpactStanding": "RECHECK_REQUIRED"},
            {"ref": "R4", "sourceImpactStanding": "NO_DECLARED_HIT"},
        ],
    }
    snapshot = copy.deepcopy(original)
    result = module._select_agent_source_impact(original)
    assert original == snapshot
    assert result["proofReuseAdmissible"] is False
    assert result["unindexedChangedPaths"] == original["unindexedChangedPaths"]
    assert result["nonClaims"] == original["nonClaims"]
    assert result["omittedNoDeclaredHitCount"] == 2
    assert result["omittedStanding"] == "NO_DECLARED_HIT"
    assert result["sourceImpactProjection"] == "CHANGED_OR_UNKNOWN_ONLY"
    assert result["standingByDeclaredNode"] == original["standingByDeclaredNode"][1:3]
    assert result["beforeSourceCut"] == original["beforeSourceCut"]
    assert result["afterSourceCut"] == original["afterSourceCut"]


def test_agent_source_projection_refines_bounded_formal_filter_and_keeps_future_unknowns() -> None:
    """Executable bounded model bridge for the native Lean filter law.

    This is NOT a proof of all Python states, runtime consumers or readsets.
    """
    import itertools

    standings = (
        "NO_DECLARED_HIT", "UNKNOWN", "RECHECK_REQUIRED",
        "SOURCE_CHANGED", "UNRECOGNIZED_FUTURE_STANDING",
    )
    for length in range(5):
        for sequence in itertools.product(standings, repeat=length):
            rows = [{"ref": f"R{i}", "sourceImpactStanding": standing}
                    for i, standing in enumerate(sequence)]
            source = {"proofReuseAdmissible": False, "standingByDeclaredNode": rows}
            observed = module._select_agent_source_impact(source)
            expected = [row for row in rows
                        if row["sourceImpactStanding"] != "NO_DECLARED_HIT"]
            assert observed["standingByDeclaredNode"] == expected
            assert observed["omittedNoDeclaredHitCount"] == len(rows) - len(expected)
            assert observed["proofReuseAdmissible"] is False
            assert source["standingByDeclaredNode"] == rows


def test_agent_source_projection_rejects_forged_reuse_or_missing_qualification() -> None:
    """Reusing proof without actual closed dependency evidence is forbidden."""
    for forged in (True, None, 0, "PASS"):
        with pytest.raises(module.ArchitectureDocsError, match="proofReuseAdmissible=false"):
            module._select_agent_source_impact({
                "proofReuseAdmissible": forged,
                "standingByDeclaredNode": [
                    {"ref": "R1", "sourceImpactStanding": "NO_DECLARED_HIT"},
                ],
            })
    with pytest.raises(module.ArchitectureDocsError, match="proofReuseAdmissible=false"):
        module._select_agent_source_impact({
            "standingByDeclaredNode": [{"ref": "R1", "sourceImpactStanding": "UNKNOWN"}],
        })


def test_agent_compact_source_impact_does_not_discard_new_unknown_categories() -> None:
    sample = {
        "proofReuseAdmissible": False,
        "standingByDeclaredNode": [
            {"ref": "R1", "sourceImpactStanding": "NO_DECLARED_HIT"},
            {"ref": "R2", "sourceImpactStanding": "SOME_NEW_UNKNOWN"},
            {"ref": "R3", "sourceImpactStanding": "UNKNOWN"},
        ],
    }
    result = module._select_agent_source_impact(sample)
    assert [x["ref"] for x in result["standingByDeclaredNode"]] == ["R2", "R3"]
    assert result["omittedNoDeclaredHitCount"] == 1


def test_agent_compact_source_impact_cli_rejects_unqualified_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for args in (
        ["--agent-impact"],
        ["--project-owner-graphs", "--agent-impact"],
        ["--project-owner-graphs", "--agent-impact", "--source-revision", "x" * 40],
    ):
        assert module.main(args) == 2
        assert "--agent-impact requires" in capsys.readouterr().out


def test_agent_compact_source_impact_cli_keeps_exact_native_change(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    sample = {
        "kind": "ordivon.owner-lego-declared-source-change",
        "changedGitPaths": ["a.py"],
        "unindexedChangedPaths": ["a.py"],
        "proofReuseAdmissible": False,
        "standingByDeclaredNode": [
            {"ref": "one", "sourceImpactStanding": "NO_DECLARED_HIT"},
            {"ref": "two", "sourceImpactStanding": "UNKNOWN"},
        ],
    }
    monkeypatch.setattr(module, "project_owner_lego_source_change", lambda **kw: copy.deepcopy(sample))
    args = [
        "--project-owner-graphs", "--source-revision", "b" * 40,
        "--compare-source-revision", "a" * 40,
    ]
    assert module.main(args + ["--agent-impact"]) == 0
    compact = json.loads(capsys.readouterr().out)
    assert compact["unindexedChangedPaths"] == ["a.py"]
    assert compact["proofReuseAdmissible"] is False
    assert compact["standingByDeclaredNode"] == [{"ref": "two", "sourceImpactStanding": "UNKNOWN"}]
    assert compact["omittedNoDeclaredHitCount"] == 1
    assert module.main(args) == 0
    normal = json.loads(capsys.readouterr().out)
    assert normal == sample

def test_agent_native_source_path_to_owner_to_single_contract() -> None:
    """Path lookup is an exact-source address, not an inferred effect owner."""
    import subprocess

    revision = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    path = "services/gateway/src/ordivon_gateway/logic/routing.py"
    result = module.inspect_owner_source_path(
        source_revision=revision, source_path=path, root=ROOT,
    )
    assert result["sourceCut"] == revision
    assert result["sourceIdentity"].startswith("100644:blob:")
    assert result["sourceMembershipStanding"] == "TRACKED_SOURCE"
    assert [owner["name"] for owner in result["ownerPartitions"]] == ["gateway"]
    assert result["ownerPartitions"][0]["verifyTask"] == "gateway:verify"
    assert result["legoDiscoveryStanding"] == "DECLARED_ANCHOR_PARTIAL"
    assert result["consumerProofStanding"] == "UNKNOWN"
    assert result["proofReuseAdmissible"] is False
    assert "ACTUAL_CONSUMER" in result["unverifiedFacets"]
    assert "FORMAL_PROOF" in result["unverifiedFacets"]
    assert "INSTALLED" in result["unverifiedFacets"]
    refs = {item["ref"] for item in result["declaredLegoAnchors"]}
    assert "services/gateway/planning/lego-plan-r1.json#G01" in refs
    for ref in refs:
        detailed = module.inspect_owner_lego_contract(
            source_revision=revision, node_ref=ref, root=ROOT,
        )
        assert detailed["declaredRoles"]["responsibility"]
        assert detailed["proofReuseAdmissible"] is False
    assert len(json.dumps(result)) < len(json.dumps(
        module.project_owner_lego_source_graph(ROOT, source_revision=revision)
    )) // 3


def test_agent_native_repo_navigation_fallback_is_not_registered_authority() -> None:
    """Repo CLI lookup has a useful navigational fallback, not an Owner grant."""
    import subprocess

    revision = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    fallback = module.inspect_owner_source_path(
        source_revision=revision,
        source_path="tools/repo/source_history_legos.py",
        root=ROOT,
    )
    assert fallback["ownerPartitions"] == [{
        "name": "tools/repo",
        "root": "tools/repo/",
        "registrationStanding": "REPO_MECHANICS_FALLBACK_NOT_REGISTERED",
        "verifyTask": "repo:ci",
        "queueVerifyTask": "repo:ci",
    }]
    assert fallback["sourceMembershipStanding"] == "TRACKED_SOURCE"
    assert fallback["consumerProofStanding"] == "UNKNOWN"
    assert fallback["proofReuseAdmissible"] is False

    real = module.inspect_owner_source_path(
        source_revision=revision,
        source_path="services/gateway/src/ordivon_gateway/logic/routing.py",
        root=ROOT,
    )
    assert real["ownerPartitions"][0]["registrationStanding"] == (
        "REGISTERED_VERIFICATION_OWNER_AT_SOURCECUT"
    )
    assert real["ownerPartitions"][0]["verifyTask"] == "gateway:verify"


def test_agent_native_unknown_path_does_not_upgrade_no_consumer() -> None:
    import subprocess

    revision = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    missing = module.inspect_owner_source_path(
        source_revision=revision,
        source_path="services/gateway/src/unseen_dynamic_consumer.py",
        root=ROOT,
    )
    assert missing["sourceIdentity"] is None
    assert missing["sourceMembershipStanding"] == "ABSENT_AT_SOURCECUT"
    assert missing["legoDiscoveryStanding"] == "UNKNOWN_UNINDEXED"
    assert missing["declaredLegoAnchors"] == []
    assert missing["consumerProofStanding"] == "UNKNOWN"
    assert missing["ownerPartitions"][0]["name"] == "gateway"

    # The two-file portable Agent Plugin is a Repo partition, not an
    # autonomous runtime or control-plane authority.
    plugin = module.inspect_owner_source_path(
        source_revision=revision,
        source_path="extensions/ordivon-control-plane/plugin.json",
        root=ROOT,
    )
    assert plugin["ownerPartitions"][0]["name"] == "control-plugin"
    assert plugin["sourceIdentity"].startswith("100644:blob:")
    assert plugin["legoDiscoveryStanding"] == "UNKNOWN_UNINDEXED"
    assert plugin["proofReuseAdmissible"] is False


def test_agent_native_owner_query_uses_typed_task_and_fallback() -> None:
    import subprocess

    revision = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    host = module.inspect_owner_source_path(
        source_revision=revision, source_path="services/host/README.md", root=ROOT,
    )
    assert host["ownerPartitions"] == [{
        "name": "host", "root": "services/host/",
        "registrationStanding": "REGISTERED_VERIFICATION_OWNER_AT_SOURCECUT",
        "verifyTask": "host:verify", "queueVerifyTask": "host:queue",
    }]
    mechanics = module.inspect_owner_source_path(
        source_revision=revision, source_path="tools/repo/affected_owners.py", root=ROOT,
    )
    assert mechanics["ownerPartitions"] == [{
        "name": "tools/repo", "root": "tools/repo/",
        "registrationStanding": "REPO_MECHANICS_FALLBACK_NOT_REGISTERED",
        "verifyTask": "repo:ci", "queueVerifyTask": "repo:ci",
    }]


def test_agent_native_path_rejects_unqualified_identity_or_mode() -> None:
    import subprocess

    revision = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    for candidate in ("", "/services/gateway/a.py", "../services/runtime/a.py",
                      "services/gateway/../host/test.py",
                      "services//gateway/a.py", "services\\gateway\\a.py"):
        with pytest.raises(module.ArchitectureDocsError, match="canonical"):
            module.inspect_owner_source_path(
                source_revision=revision, source_path=candidate, root=ROOT,
            )
    with pytest.raises(module.ArchitectureDocsError, match="exact 40-hex"):
        module.inspect_owner_source_path(
            source_revision="origin/main",
            source_path="services/gateway/README.md", root=ROOT,
        )
    bad_mode = module.main([
        "--inspect-owner-path", "services/gateway/README.md",
        "--source-revision", revision, "--compare-source-revision", revision,
    ])
    assert bad_mode == 2


def test_agent_native_portable_plugin_manifest_is_a_native_contract_carrier() -> None:
    """A portable two-file Plugin has a native schema; no extra LEGO plan file."""
    import subprocess

    cut = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    manifest = module.inspect_owner_source_path(
        source_revision=cut,
        source_path="extensions/ordivon-control-plane/plugin.json",
        root=ROOT,
    )
    assert manifest["ownerPartitions"][0]["name"] == "control-plugin"
    assert manifest["legoDiscoveryStanding"] == "UNKNOWN_UNINDEXED"
    assert manifest["nativeContractCarrier"] == {
        "standing": "NATIVE_JSON_SCHEMA_DECLARATION_ONLY",
        "schemaUri": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "sourceIdentity": manifest["sourceIdentity"],
        "declaredPackageName": "ordivon-control-plane",
    }
    assert manifest["proofReuseAdmissible"] is False
    assert manifest["consumerProofStanding"] == "UNKNOWN"
    declared = module.inspect_owner_source_path(
        source_revision=cut,
        source_path="extensions/ordivon-control-plane/mcp.json",
        root=ROOT,
    )
    assert declared["nativeContractCarrier"]["schemaUri"] == (
        "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
    )
    assert declared["nativeContractCarrier"]["declaredMcpServerKeys"] == [
        "ordivon-gateway"
    ]
    assert "DECLARED_ANCHOR_PARTIAL" == declared["legoDiscoveryStanding"]
    # Native declarative fact and existing R2.1 plan anchor are independent.
    assert declared["proofReuseAdmissible"] is False
    assert sorted(p.name for p in (ROOT / "extensions/ordivon-control-plane").iterdir()) == [
        "mcp.json", "plugin.json"
    ]


def test_agent_native_json_schema_source_query_never_infers_consumers() -> None:
    """Typed noncarrier and vanished files never become installed authority."""
    import subprocess

    cut = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    plain = module.inspect_owner_source_path(
        source_revision=cut,
        source_path="services/gateway/src/ordivon_gateway/logic/routing.py",
        root=ROOT,
    )
    assert plain["nativeContractCarrier"] is None
    assert plain["gitEntryStanding"] == "REGULAR_BLOB"
    missing = module.inspect_owner_source_path(
        source_revision=cut,
        source_path="extensions/ordivon-control-plane/missing.json",
        root=ROOT,
    )
    assert missing["nativeContractCarrier"] is None
    assert missing["gitEntryStanding"] == "ABSENT_FROM_GIT_CUT"
    assert missing["legoDiscoveryStanding"] == "UNKNOWN_UNINDEXED"
    assert missing["consumerProofStanding"] == "UNKNOWN"
    assert missing["proofReuseAdmissible"] is False



def test_native_schema_hint_refuses_symlink_and_gitlink_bytes() -> None:
    """A Git tracked symlink is not the regular JSON implementation it targets."""
    assert module._project_native_json_schema_source(
        ROOT, "extensions/ordivon-control-plane/plugin.json",
        "120000:blob:" + "0" * 40,
    ) is None
    assert module._project_native_json_schema_source(
        ROOT, "extensions/ordivon-control-plane/plugin.json",
        "160000:commit:" + "0" * 40,
    ) is None
    assert module._project_native_json_schema_source(
        ROOT, "extensions/ordivon-control-plane/plugin.json",
        None,
    ) is None
    import subprocess
    cut = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    with pytest.raises(module.ArchitectureDocsError, match="canonical"):
        module.inspect_owner_source_path(
            source_revision=cut, source_path="extensions/" + chr(0) + "/plugin.json",
            root=ROOT,
        )


def test_one_lego_inspection_preserves_all_existing_consumer_claim_carriers() -> None:
    """Three *source declaration* shapes cannot vanish into an empty consumer list."""
    import subprocess

    cut = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    cases = [
        ("extensions/chatgpt-skills-mcp/planning/lego-plan-r1.json#SK03", "actualConsumers", "skills_resolve"),
        ("packages/composition/planning/lego-plan-r1.json#C01", "consumerBindings", None),
        ("services/gateway/planning/lego-plan-r1.json#G01", "consumerEvidence", None),
    ]
    for ref, claim_kind, expected_symbol in cases:
        view = module.inspect_owner_lego_contract(
            source_revision=cut, node_ref=ref, root=ROOT,
        )
        claim = view["declaredConsumerClaims"]
        assert set(claim) == {"consumerEvidence", "actualConsumers", "consumerBindings"}
        assert claim[claim_kind], (ref, claim_kind)
        if expected_symbol:
            assert any(row.get("symbol") == expected_symbol for row in claim[claim_kind])
        assert view["consumerClaimQualification"] == "SOURCE_PLAN_DECLARATION_ONLY_NOT_VERIFIED_CONSUMPTION"
        assert view["consumerClosureStanding"] == "UNKNOWN"
        assert view["proofReuseAdmissible"] is False

    # Missing and empty evidence are not positive evidence of zero consumers.
    root = module.inspect_owner_lego_contract(
        source_revision=cut, node_ref="services/harness/planning/lego-plan-r1.json#H01", root=ROOT,
    )
    assert root["declaredConsumerClaims"] == {
        "consumerEvidence": None, "actualConsumers": None, "consumerBindings": None,
    }
    assert root["consumerClosureStanding"] == "UNKNOWN"


def test_native_batch_lego_inspection_shares_cut_and_preserves_response(monkeypatch, capsys):
    import subprocess

    revision = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
    ).strip()
    refs = [
        "services/gateway/planning/lego-plan-r1.json#G01",
        "services/gateway/planning/lego-plan-r1.json#G06",
        "packages/composition/planning/lego-plan-r1.json#C01",
    ]
    expected = [module.inspect_owner_lego_contract(source_revision=revision, node_ref=ref, root=ROOT) for ref in refs]
    project = module.project_owner_lego_source_graph
    calls = []

    def observe(*args, **kwargs):
        calls.append(kwargs["source_revision"])
        return project(*args, **kwargs)

    monkeypatch.setattr(module, "project_owner_lego_source_graph", observe)
    actual = module.inspect_owner_lego_contracts(
        source_revision=revision, node_refs=[*refs, refs[0]], root=ROOT,
    )
    assert actual == [*expected, expected[0]]
    assert calls == [revision]
    assert all(not row["proofReuseAdmissible"] for row in actual)
    assert all(row["consumerClosureStanding"] == "UNKNOWN" for row in actual)
    with pytest.raises(module.ArchitectureDocsError, match="not registered"):
        module.inspect_owner_lego_contracts(source_revision=revision, node_refs=[refs[0], "invalid#node"], root=ROOT)
    assert module.main(["--source-revision", revision, "--inspect-owner-lego", refs[0]]) == 0
    assert json.loads(capsys.readouterr().out) == expected[0]
    assert module.main(["--source-revision", revision, "--inspect-owner-lego", refs[0], "--inspect-owner-lego", refs[1]]) == 0
    assert json.loads(capsys.readouterr().out) == expected[:2]



def test_native_module_manifest_query_preserves_declared_identity_and_entrypoints(tmp_path):
    import subprocess

    cases = (
        ("packages/composition/pyproject.toml", "python", "ordivon-composition",
         "ordivon-interface-contract", "jsonschema>=4.26,<5"),
        ("apps/web/package.json", "node", "@ordivon/web", "typecheck", "fastify"),
        ("services/runtime/crates/ordivon-runtime-core/Cargo.toml", "cargo",
         "ordivon-runtime-core", "ordivon-runtime-runner", "serde"),
    )
    def git(*args, input=None):
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args], input=input,
            env=module._source_git_env(), stderr=subprocess.PIPE,
        ).decode().strip()
    git("init", "-q")
    for path, ecosystem, name, entrypoint, dependency in cases:
        raw = (ROOT / path).read_bytes()
        oid = git("hash-object", "-w", "--stdin", input=raw)
        identity = "100644:blob:" + oid
        declaration = module._project_native_module_source(tmp_path, path, identity)
        assert declaration["ecosystem"] == ecosystem
        assert declaration["name"] == name
        assert declaration["sourceIdentity"] == identity
        assert declaration["standing"] == "NATIVE_MANIFEST_DECLARATION_ONLY"
        assert entrypoint in declaration["declaredEntrypoints"]
        assert dependency in declaration["declaredDependencies"]
        if ecosystem == "cargo":
            assert declaration["version"] == {"workspace": True}
        for invalid in (None, "120000:blob:" + oid, "160000:commit:" + oid):
            assert module._project_native_module_source(tmp_path, path, invalid) is None
        assert module._project_native_module_source(tmp_path, "notes.toml", identity) is None


def test_native_module_manifest_existing_consumer_at_disposable_source_cut(tmp_path):
    import subprocess

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(tmp_path), *args], env=module._source_git_env(),
            stderr=subprocess.PIPE,
        ).decode().strip()

    git("init", "-q")
    git("config", "user.name", "Native module fixture")
    git("config", "user.email", "fixture@local.invalid")
    plan_path = "packages/composition/planning/lego-plan-r1.json"
    plan = json.loads((ROOT / plan_path).read_bytes())
    paths = {
        plan_path, "tools/repo/owners.toml",
        "packages/composition/pyproject.toml", "apps/web/package.json",
        "services/runtime/crates/ordivon-runtime-core/Cargo.toml",
        *module.validate_owner_lego_source_evidence(ROOT, plan_path, plan),
    }
    for relative in paths:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    (tmp_path / "tools/repo/check_architecture_docs.py").write_text(
        f"OWNER_LEGO_PLANS = ({plan_path!r},)" + chr(10)
    )
    git("add", ".")
    git("commit", "-qm", "native manifest consumer fixture")
    cut = git("rev-parse", "HEAD")
    cases = [
        ("packages/composition/pyproject.toml", "ordivon-composition"),
        ("apps/web/package.json", "@ordivon/web"),
        ("services/runtime/crates/ordivon-runtime-core/Cargo.toml", "ordivon-runtime-core"),
    ]
    for path, name in cases:
        result = module.inspect_owner_source_path(
            source_revision=cut, source_path=path, root=tmp_path,
        )
        assert result["nativeModuleDeclaration"]["name"] == name
        assert result["sourceCut"] == cut
        assert result["ownerPartitions"]
        assert result["consumerProofStanding"] == "UNKNOWN"
        assert result["proofReuseAdmissible"] is False
        assert result["nativeModuleDeclaration"]["sourceIdentity"] == result["sourceIdentity"]
        # Uncommitted package content is not an immutable declaration.
        (tmp_path / path).write_text("uncommitted invalid data")
        assert module.inspect_owner_source_path(
            source_revision=cut, source_path=path, root=tmp_path,
        ) == result
    missing = module.inspect_owner_source_path(
        source_revision=cut, source_path="apps/web/missing/package.json", root=tmp_path,
    )
    assert missing["nativeModuleDeclaration"] is None
    assert missing["consumerProofStanding"] == "UNKNOWN"


def test_native_module_projection_preserves_dynamic_python_unknown(tmp_path):
    import subprocess

    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)

    def project(raw):
        oid = subprocess.check_output(
            ["git", "-C", str(tmp_path), "hash-object", "-w", "--stdin"],
            input=raw,
        ).decode().strip()
        return module._project_native_module_source(
            tmp_path, "pyproject.toml", "100644:blob:" + oid,
        )

    dynamic = project(b'[project]\nname="example"\ndynamic=["version","dependencies"]\n')
    assert dynamic["version"] is None
    assert dynamic["declaredDependencies"] is None
    assert dynamic["dynamicFields"] == ["version", "dependencies"]
    static = project(b'[project]\nname="example"\nversion="1.0"\n')
    assert static["declaredDependencies"] == []
    assert project(b'[project]\nname="example"\ndependencies=[1]\n') is None


def test_native_batch_source_paths_matches_single_consumer(monkeypatch, capsys):
    import subprocess

    cut = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    paths = [
        "services/gateway/src/ordivon_gateway/logic/routing.py",
        "services/host/README.md",
        "extensions/ordivon-control-plane/plugin.json",
        "extensions/ordivon-control-plane/mcp.json",
        "tools/repo/source_history_legos.py",
        "services/gateway/src/unseen_dynamic_consumer.py",
    ]
    paths.append(paths[0])
    expected = [module.inspect_owner_source_path(source_revision=cut, source_path=p, root=ROOT) for p in paths]
    original = module.project_owner_lego_source_graph
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "project_owner_lego_source_graph", counted)
    actual = module.inspect_owner_source_paths(source_revision=cut, source_paths=paths, root=ROOT)
    assert actual == expected
    assert len(calls) == 1
    assert all(r["proofReuseAdmissible"] is False and r["consumerProofStanding"] == "UNKNOWN" for r in actual)
    calls.clear()
    args = ["--source-revision", cut]
    for path in paths:
        args.extend(["--inspect-owner-path", path])
    assert module.main(args) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert len(calls) == 1
    calls.clear()
    with pytest.raises(module.ArchitectureDocsError, match="canonical"):
        module.inspect_owner_source_paths(source_revision=cut, source_paths=[paths[0], "../invalid"], root=ROOT)
    assert not calls
    with pytest.raises(module.ArchitectureDocsError, match="at least one"):
        module.inspect_owner_source_paths(source_revision=cut, source_paths=[], root=ROOT)
    assert not calls


@pytest.mark.parametrize(
    ("path", "raw"),
    [
        ("package.json", b'{"name":"example","dependencies":[]}'),
        ("package.json", b'{"name":"example","dependencies":{"bad":true}}'),
        ("Cargo.toml", b'[package]\nname="example"\ndependencies=[]\n[dependencies]\nbad=1\n'),
        ("Cargo.toml", b'dependencies=[]\n[package]\nname="example"\n'),
    ],
)
def test_native_module_malformed_dependency_shapes_are_not_empty(tmp_path, path, raw):
    import subprocess

    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    oid = subprocess.check_output(
        ["git", "-C", str(tmp_path), "hash-object", "-w", "--stdin"],
        input=raw,
    ).decode().strip()
    assert module._project_native_module_source(
        tmp_path, path, "100644:blob:" + oid,
    ) is None


@pytest.mark.parametrize(
    ("path", "raw"),
    [
        ("package.json", b'{"name":"example","dependencies":{}}'),
        ("Cargo.toml", b'[package]\nname="example"\n[dependencies]\n'),
    ],
)
def test_native_module_explicit_empty_dependencies_remain_empty(tmp_path, path, raw):
    import subprocess

    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    oid = subprocess.check_output(
        ["git", "-C", str(tmp_path), "hash-object", "-w", "--stdin"],
        input=raw,
    ).decode().strip()
    value = module._project_native_module_source(tmp_path, path, "100644:blob:" + oid)
    assert value is not None
    assert value["declaredDependencies"] == []


def test_native_console_script_targets_preserve_object_references(tmp_path):
    import subprocess
    import tomllib

    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)

    def project(raw, path="pyproject.toml"):
        oid = subprocess.check_output(
            ["git", "-C", str(tmp_path), "hash-object", "-w", "--stdin"], input=raw,
        ).decode().strip()
        return module._project_native_module_source(tmp_path, path, "100644:blob:" + oid)

    for path in ("packages/composition/pyproject.toml", "capabilities/media/pyproject.toml"):
        raw = (ROOT / path).read_bytes()
        expected = tomllib.loads(raw.decode())["project"]["scripts"]
        row = project(raw, path)
        assert row["nativeConsoleScriptTargets"] == expected
        assert row["declaredEntrypoints"] == sorted(expected)
        assert row["standing"] == "NATIVE_MANIFEST_DECLARATION_ONLY"

    base = b'[project]\nname="example"\nversion="1"\n'
    assert project(base)["nativeConsoleScriptTargets"] == {}
    assert project(base + b'dynamic=["scripts"]\n')["nativeConsoleScriptTargets"] is None
    assert project(base + b'[project.scripts]\nbad=3\n')["nativeConsoleScriptTargets"] is None
    assert "nativeConsoleScriptTargets" not in project(
        b'{"name":"example","scripts":{"test":"test"}}', "package.json",
    )
