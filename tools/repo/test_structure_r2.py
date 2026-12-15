from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from tools.repo import check_structure_r2 as module
from tools.repo import source_content_facets as scanner

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "docs" / "architecture" / "structure-r2-transition-r1.json"


def load_plan() -> dict:
    value = json.loads(PLAN.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def test_current_structure_r2_plan_is_valid() -> None:
    module.validate_plan(load_plan())


def test_semantic_component_type_claim_fails_closed() -> None:
    value = load_plan()
    value["mappings"][0]["semanticTypeClaim"] = "domain"
    with pytest.raises(module.StructureR2Error, match="semantic component type"):
        module.validate_plan(value)


def test_forbidden_semantic_target_root_fails_closed() -> None:
    value = load_plan()
    value["mappings"][0]["targetPaths"] = ["services/web/"]
    with pytest.raises(module.StructureR2Error, match="forbidden semantic root"):
        module.validate_plan(value)


def test_unknown_target_root_fails_closed() -> None:
    value = load_plan()
    value["mappings"][0]["targetPaths"] = ["mystery/web/"]
    with pytest.raises(module.StructureR2Error, match="not admitted"):
        module.validate_plan(value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("targetPaths", "packages/../../services/runtime/"),
        ("targetPaths", "/packages/runtime/"),
        ("sourcePaths", "services/../services/runtime/"),
        ("sourcePaths", "../../services/runtime/"),
        ("targetPaths", "packages//runtime/"),
        ("sourcePaths", "services" + chr(92) + "runtime/"),
    ],
)
def test_mapping_paths_must_be_canonical_repo_relative(field: str, value: str) -> None:
    plan = load_plan()
    plan["mappings"][0][field] = [value]
    with pytest.raises(module.StructureR2Error, match="canonical repository-relative"):
        module.validate_plan(plan)


def test_declared_target_roots_must_be_canonical() -> None:
    plan = load_plan()
    plan["targetRoots"].append("packages/../../services/")
    with pytest.raises(module.StructureR2Error, match="canonical repository-relative"):
        module.validate_plan(plan)


def test_forbidden_roots_must_be_canonical() -> None:
    plan = load_plan()
    plan["forbiddenSemanticRoots"].append("services/../platform/")
    with pytest.raises(module.StructureR2Error, match="canonical repository-relative"):
        module.validate_plan(plan)


def test_historical_provenance_names_do_not_constrain_current_placement() -> None:
    baseline = load_plan()
    historical = (
        "services/retired-private-monolith/",
        "extensions/ordivon-control-plane/",
        "meta/next/scripts/cognitive_circuit_r1.py",
        "meta/next/scripts/interface_contract_r2.py",
    )
    # Extending provenance must not require old paths to exist or activate them.
    for index, original in enumerate(baseline["mappings"]):
        generated = f"historical/retired-{original['id']}/"
        variants = [(path,) for path in (*historical, generated)]
        for paths in [*variants, historical[2:], historical]:
            value = copy.deepcopy(baseline)
            value["mappings"][index]["sourcePaths"].extend(paths)
            module.validate_plan(value)
    value = copy.deepcopy(baseline)
    mapping = next(m for m in value["mappings"] if m["id"] == "control-plugin")
    mapping["sourcePaths"] = [historical[1]]
    module.validate_plan(value)


@pytest.mark.parametrize(("mapping_id", "task"), [
    ("control-plugin", "gateway:verify"),
    ("gateway-plugin-packaging", "gateway:verify"),
    ("distribution", "//platform/workstation:ci"),
    ("preservation", "//capabilities/artifact:verify"),
    ("chaoxing-app-native-owner", "chaoxing-autosign:verify"),
])
def test_deployed_directory_follows_physical_project_and_keeps_root_runner(mapping_id, task):
    from tools.repo import affected_owners

    row = next(item for item in load_plan()["mappings"] if item["id"] == mapping_id)
    old, = row["sourcePaths"]
    current, = row["targetPaths"]
    assert current.startswith(row["owner"][2:] + "/")
    for path in (old + "removed.py", current + "changed.py"):
        project, = affected_owners.owners_for_paths([path])
        assert project.name == row["owner"] and current.startswith(project.root)
        assert project.task == task
        assert project.queue_task == ("//capabilities/artifact:queue" if mapping_id == "preservation" else task)


def test_nested_move_cannot_select_an_unrelated_project_or_verifier():
    from dataclasses import replace
    from tools.repo import affected_owners

    old = "extensions/ordivon-control-plane/plugin.json"
    gateway, = affected_owners.owners_for_paths([old])
    assert gateway.root == "services/gateway/"
    for mismatched in (replace(gateway, task="other:verify"),
                       replace(gateway, name="//services/other", root="services/other/")):
        assert not affected_owners.owners_for_paths([old], owners=(mismatched,))


def test_deployed_file_move_does_not_match_a_sibling(monkeypatch):
    from tools.repo import affected_owners

    row = next(m for m in load_plan()["mappings"] if m["id"] == "chaoxing-app-native-tests")
    (old, current), = module.deployed_source_moves(row)
    project, = affected_owners.owners_for_paths([old])
    assert project.name == row["owner"]
    assert not affected_owners.owners_for_paths([old + ".bak"])

    cut = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    rows = scanner.exact_tree(ROOT, cut)
    target = next(entry for entry in rows if entry["path"] == current)
    monkeypatch.setattr(scanner, "exact_tree", lambda repo, revision: rows)
    rows.append({**target, "path": old + ".bak"})
    # This neighbor revives the retired parent, not the moved file.
    with pytest.raises(ValueError, match="deployed source split retains old tracked SourceCut: meta/next/"):
        scanner.compile_projection(ROOT, cut)
    rows.pop()
    target["path"] = current + ".bak"
    with pytest.raises(ValueError, match="Deployed source relocation contradicts Git SourceCut: " + old):
        scanner.compile_projection(ROOT, cut)


def test_file_zone_does_not_reclassify_neighbors():
    zones = [{"sourceRef": "app", "sourcePrefix": "apps/"},
             {"sourceRef": "one", "sourcePrefix": "apps/test.py"}]
    assert scanner.candidate_zone("apps/test.py", zones) == "one"
    assert scanner.candidate_zone("apps/test.py.bak", zones) == "app"


def test_split_placement_cannot_expand_a_file_target_to_a_directory():
    value = load_plan()
    mapping = next(m for m in value["mappings"] if m["id"] == "next-residual")
    mapping["targetPaths"] = ["apps/probe.py"]
    mapping["currentPlacementPaths"] = ["apps/probe.py.bak/"]
    with pytest.raises(module.StructureR2Error, match="outside declared targets"):
        module.validate_plan(value)


def test_renamed_owner_routes_deleted_paths_without_activating_future_placement() -> None:
    from tools.repo import affected_owners

    row = next(m for m in load_plan()["mappings"] if m["id"] == "finance")
    old, current, target = "domains/capital/", "domains/finance/", "packages/finance/"
    assert module.deployed_source_moves(row) == ((old, current),)
    assert module.deployed_source_moves({**row, "standing": "DEPLOYED"}) == (
        (current, target), (old, target),
    )
    changed = [old + "README.md", current + "README.md"]
    affected_owners.require_registered_execution_paths(changed)
    for path in changed:
        project, = affected_owners.owners_for_paths([path])
        assert current.startswith(project.root)
        assert project.task == project.queue_task == "//domains/finance:verify"
    with pytest.raises(ValueError, match="unregistered owner path"):
        affected_owners.require_registered_execution_paths([target + "README.md"])


@pytest.mark.parametrize("former", [
    "domains/finance/", "domains/game/", "services/capital/", "domains/../capital/",
    "domains/capital", "domains/", "domains/old/capital/", "/domains/capital/",
])
def test_owner_rename_cannot_steal_another_source_or_jump_roots(former: str) -> None:
    plan = load_plan()
    next(m for m in plan["mappings"] if m["id"] == "finance")["renamedFrom"] = former
    with pytest.raises(module.StructureR2Error, match="renamedFrom"):
        module.validate_plan(plan)


def test_duplicate_mapping_id_fails_closed() -> None:
    value = load_plan()
    value["mappings"].append(copy.deepcopy(value["mappings"][0]))
    with pytest.raises(module.StructureR2Error, match="duplicate mapping id"):
        module.validate_plan(value)


def test_s0_cannot_move_source() -> None:
    value = load_plan()
    s0 = next(w for w in value["waves"] if w["id"] == "S0")
    s0["movesSource"] = True
    with pytest.raises(module.StructureR2Error, match="S0 must not move source"):
        module.validate_plan(value)


def test_partial_deployment_requires_s1a_evidence() -> None:
    value = load_plan()
    value["deployedSlices"] = ["S0", "S1B"]
    with pytest.raises(module.StructureR2Error, match="requires S0 and S1A"):
        module.validate_plan(value)


def test_s1b_cannot_be_deployed_and_open() -> None:
    value = load_plan()
    value["openSlices"].append("S1B")
    with pytest.raises(module.StructureR2Error, match="both deployed and open"):
        module.validate_plan(value)


def test_s1b_must_remain_open_before_deployment() -> None:
    value = load_plan()
    value["deployedSlices"] = [
        item for item in value["deployedSlices"] if item != "S1B"
    ]
    mapping = next(m for m in value["mappings"] if m["id"] == "composition-mechanics")
    mapping["standing"] = "PARTIALLY_DEPLOYED"
    with pytest.raises(module.StructureR2Error, match="remain explicitly open"):
        module.validate_plan(value)


def test_s1b_deployment_requires_deployed_composition_standing() -> None:
    value = load_plan()
    mapping = next(m for m in value["mappings"] if m["id"] == "composition-mechanics")
    mapping["standing"] = "PARTIALLY_DEPLOYED"
    with pytest.raises(
        module.StructureR2Error, match="composition standing must be DEPLOYED"
    ):
        module.validate_plan(value)


def test_deployed_move_target_can_change_within_its_admitted_owner_root() -> None:
    value = load_plan()
    mapping = next(m for m in value["mappings"] if m["id"] == "control-plugin")
    mapping["targetPaths"] = ["extensions/replaced-control-plugin/"]
    module.validate_plan(value)
    # An invalid target authority/owner boundary MUST still be rejected.
    mapping["targetPaths"] = ["meta/replaced-control-plugin/"]
    with pytest.raises(module.StructureR2Error, match="forbidden semantic root"):
        module.validate_plan(value)


def test_exhaustive_source_cut_has_distinct_semantic_truth_boundary() -> None:
    """Existing Structure R2 CI consumer: source placement != LEGO proof."""
    spec = importlib.util.spec_from_file_location(
        "ordivon_exhaustive_coverage",
        ROOT / "tools" / "repo" / "exhaustive_coverage.py",
    )
    assert spec is not None and spec.loader is not None
    coverage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(coverage)
    source_cut = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    result = coverage.classification(ROOT, source_cut)
    assert result["summary"]["trackedPaths"] == result["summary"]["accountedForPaths"]
    assert result["summary"]["nodes"] == len(result["semanticPlans"]["nodes"])
    assert result["summary"]["edges"] == len(result["semanticPlans"]["edges"])
    assert result["proofReuseAdmissible"] is False
    assert all(
        n["formalQualification"] == "UNKNOWN" for n in result["semanticPlans"]["nodes"]
    )
    assert (
        len({p["path"] for p in result["sourcePaths"]})
        == result["summary"]["trackedPaths"]
    )


def test_exhaustive_coverage_overlapping_roots_fail_closed() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "ordivon_exhaustive_coverage",
        ROOT / "tools" / "repo" / "exhaustive_coverage.py",
    )
    assert spec is not None and spec.loader is not None
    coverage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(coverage)
    with pytest.raises(ValueError, match="overlapping"):
        coverage.source_partition(
            "services/runtime/main.py",
            {
                "owners": [
                    {"name": "all", "root": "services/"},
                    {"name": "runtime", "root": "services/runtime/"},
                ],
            },
        )


def test_phase1_content_scan_exact_source_complete_and_non_authoritative():
    cut = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    result = scanner.compile_projection(ROOT, cut)
    assert result["summary"]["tracked"] == result["summary"]["accountedFor"]
    assert len(result["paths"]) == len({x["path"] for x in result["paths"]})
    assert result["summary"]["sourcePathMoves"] == 0
    assert result["summary"]["allFunctionalIdentitiesQualified"] == 0
    # Source regions are materialized only when they contain tracked files.
    # Eliminating a genuinely obsolete source-only area must not force an
    # empty synthetic region back into the live source namespace.
    zones = result["summary"]["allZones"]
    assert zones and all(count > 0 for count in zones.values())
    assert sum(zones.values()) == result["summary"]["tracked"]
    # Counts such as 18/60/26/12 are historical sample sizes, not
    # business laws. Real source removal or a new capability module must not
    # fail CI solely because a snapshot bucket changed size.
    dense = result["summary"]["denseAliases"]
    assert all(
        item["sourceCutDrift"] == item["newCount"] - item["oldCount"] for item in dense
    )
    specific = result["summary"]["specificAliases"]
    assert all(
        item["sourceCutCountDelta"]
        == item["observedCurrentCount"] - item["priorSourceCutCount"]
        for item in specific
    )
    # Unknown consumers cannot authorize physical renames; independently
    # verified consumers may later qualify without rewriting this test.
    assert all(
        not item["mayPhysicallyRename"]
        for item in specific
        if item["consumerStanding"] == "UNKNOWN"
    )
    counterexamples = result["summary"]["contentObservedCounterexamples"]
    assert all(
        not item["physicalRenameAllowed"]
        for item in counterexamples
        if item["consumerStanding"] == "UNKNOWN"
        and item["formalSemanticStanding"] == "NOT_PROVED"
    )
    # Actual consumer ACK is an independent effect; this source-text scanner
    # must neither certify it nor demand that its future standing is UNKNOWN.


def test_new_owner_source_region_uses_existing_manifest_and_rejects_unknown_paths():
    """Exact-cut mechanical Owner roots can extend frozen naming evidence only lexically."""
    zones = [
        {"sourcePrefix": "services/runtime/", "sourceRef": "zone/physical-execution"}
    ]
    owners = {
        "truth_role": "repository-mechanics-only-not-domain-authority",
        "owners": [
            {"name": "runtime", "root": "services/runtime/"},
            {"name": "data", "root": "packages/data/"},
        ],
    }
    paths = {"services/runtime/README.md", "packages/data/AGENTS.md"}
    scanner.add_current_owner_source_zones(zones, owners, paths)
    assert (
        scanner.candidate_zone("services/runtime/README.md", zones)
        == "zone/physical-execution"
    )
    assert (
        scanner.candidate_zone("packages/data/AGENTS.md", zones)
        == "zone/registered-source-owner-data"
    )
    assert len(zones) == 2
    scanner.add_current_owner_source_zones(zones, owners, paths)
    assert len(zones) == 2  # derived zones are idempotent
    with pytest.raises(ValueError, match="Unclassified physical source path"):
        scanner.candidate_zone("packages/unregistered/AGENTS.md", zones)
    with pytest.raises(ValueError, match="mechanical owner manifest"):
        scanner.add_current_owner_source_zones([], {"owners": owners["owners"]}, paths)
