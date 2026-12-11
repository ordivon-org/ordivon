from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tools.repo import check_architecture_docs as module

ROOT = Path(__file__).resolve().parents[2]

OWNER_GRAPH_PLANS = (
    "services/runtime/planning/lego-plan-r1.json",
    "services/host/planning/lego-plan-r1.json",
    "services/harness/planning/lego-plan-r1.json",
    "platform/network/planning/lego-plan-r1.json",
)


def test_host_legacy_agent_service_cursor_proposal_is_retired() -> None:
    """An old proposed LEGO is not an owner merely because its R1 row survived."""
    legacy = json.loads((ROOT / OWNER_GRAPH_PLANS[1]).read_text(encoding="utf-8"))
    current = json.loads(
        (ROOT / "services/host/planning/lego-plan-r3.json").read_text(encoding="utf-8")
    )
    # No real caller imports cursor.py; its R3 retained row was a ghost consumer.
    assert all(row["id"] != "U01" for row in current["retained"])
    assert "ScopeBoundCursor" in current["retired"]
    assert not (ROOT / "services/host/src/ordivon_host_v2/cursor.py").exists()
    assert all(node["id"] != "O05" for node in legacy["nodes"])
    assert all(slice_["id"] != "OS1" for slice_ in legacy["slices"])
    assert all("ScopeBoundCursor" not in gap for gap in legacy["gaps"])


def test_network_unconsumed_future_profile_slice_is_retired_without_removing_active_nodes() -> None:
    # NS1 is an unregistered prospective duplicate of N05's implemented
    # optional-profile contract. NS2, unlike NS1, has a live issue consumer.
    plan = json.loads(
        (ROOT / "platform/network/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )
    assert {item["id"] for item in plan["slices"]} == {"NS2"}
    assert {"N01", "N05"} <= {item["id"] for item in plan["nodes"]}
    module.validate_owner_lego_graph(plan)



def test_network_recursive_consumer_contracts_remain_source_bound_not_installed_truth() -> None:
    # Three independent consumer-facing seams discovered inside the historical
    # N02 data-plane / N05 profile coarse nodes. A source witness is not live truth.
    relative = "platform/network/planning/lego-plan-r1.json"
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    nodes = {row["id"]: row for row in plan["nodes"]}
    assert nodes["N02"]["behavioralContract"]
    expected = {
        "N06": ("N02", "COMPOSITION", "consumers/x-reality/config/egress.json"),
        "N07": ("N05", "SPECIALIZATION", "consumers/developer-egress/profile.sh"),
        "N08": ("N02", "OBSERVATION", "consumers/supply-chain/ready.sh"),
    }
    for identity, (parent, relation, real_source) in expected.items():
        node = nodes[identity]
        for field in ("responsibility", "inputs", "outputs", "behavioralContract",
                      "acceptance", "consumerEvidence"):
            assert node[field], (identity, field)
        assert real_source in node["evidence"]
        assert (ROOT / "platform/network" / real_source).is_file()
        assert any(edge["from"] == parent and edge["to"] == identity and
                   edge["type"] == relation for edge in plan["edges"])
    view = module.project_owner_lego_source_graph(ROOT)
    for identity in expected:
        ref = f"{relative}#{identity}"
        vertex = next(item for item in view["vertices"] if item["ref"] == ref)
        assert vertex["sourceAnchors"]
        assert vertex["sourceCoverageStanding"] == "DECLARED_SOURCE_MEMBERSHIP_PARTIAL"
        assert not vertex["unresolvedSourceEvidence"]
    assert "ACTUAL_CONSUMER" in view["excluded"]["unverifiedFacets"]



def test_gateway_recursive_source_contracts_are_non_authoritative_and_consumer_bound() -> None:
    """The Gateway's generic R1 has distinct owner routing, observations and effects.

    The Windows GW* R2 carrier is a deployment profile, not another source
    identity for G00-G08. These source anchors do not assert live effects.
    """
    relative = "services/gateway/planning/lego-plan-r1.json"
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    module.validate_owner_lego_graph(plan)
    module.validate_owner_lego_dependencies(plan, "services/gateway")
    identities = {item["id"] for item in plan["nodes"]}
    assert identities == {"G00", "G01", "G02", "G03", "G04", "G05", "G06", "G07", "G08"}
    assert plan["truthRole"] == "planning-projection-not-project-truth"
    checks = {
        "G01": ("routing.py", "test_gateway_service.py"),
        "G02": ("service.py", "test_capability_projection.py"),
        "G03": ("service.py", "test_gateway_service.py"),
        "G04": ("service.py", "test_gateway_service.py"),
        "G05": ("service.py", "test_gateway_service.py"),
        "G06": ("capability_authz.py", "test_capability_authz_middleware.py"),
        "G07": ("access_auth.py", "test_access_auth.py"),
        "G08": ("research_routes.py", "test_research_capability_resolution.py"),
    }
    for node in plan["nodes"]:
        assert all(node.get(field) for field in (
            "responsibility", "inputs", "outputs", "behavioralContract", "acceptance",
        ))
        assert node["consumerEvidence"]
    for identity, (source_basename, test_basename) in checks.items():
        node = next(item for item in plan["nodes"] if item["id"] == identity)
        assert any(path.endswith(source_basename) for path in node["evidence"])
        assert any(path.endswith(test_basename) for path in node["evidence"])
        assert any(e["from"] == "G00" and e["to"] == identity and e["type"] == "COMPOSITION"
                   for e in plan["edges"])
    view = module.project_owner_lego_source_graph(ROOT)
    for identity in identities:
        vertex = next(v for v in view["vertices"] if v["ref"] == f"{relative}#{identity}")
        assert vertex["sourceAnchors"] and not vertex["unresolvedSourceEvidence"]
        assert vertex["sourceCoverageStanding"] == "DECLARED_SOURCE_MEMBERSHIP_PARTIAL"
    assert "ACTUAL_CONSUMER" in view["excluded"]["unverifiedFacets"]
    assert "FORMAL_PROOF" in view["excluded"]["unverifiedFacets"]
    broken = copy.deepcopy(plan)
    broken["edges"].append({"from": "G06", "to": "MISSING_PROVIDER", "type": "CONTROL"})
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO edge endpoint"):
        module.validate_owner_lego_graph(broken)



def test_preservation_recursive_profile_bindings_are_source_only_and_fail_closed() -> None:
    """Qualified local source, storage route and fixity schedule are not AIP truth."""
    relative = "capabilities/preservation/planning/lego-plan-r1.json"
    document = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    module.validate_owner_lego_graph(document)
    module.validate_owner_lego_dependencies(document, "capabilities/preservation")
    assert {item["id"] for item in document["nodes"]} == {
        "PV00", "PV01", "PV02", "PV03",
    }
    for node in document["nodes"]:
        assert all(node[field] for field in (
            "responsibility", "inputs", "outputs", "behavioralContract", "acceptance",
            "evidence", "consumerEvidence",
        ))
        assert node["state"] == "SOURCE_QUALIFIED_NOT_INSTALLED"
    assert any(edge["from"] == "PV02" and edge["to"] == "PV03"
               and edge["type"] == "DEPENDENCY" for edge in document["edges"])
    boundary = json.loads((ROOT / "capabilities/preservation/SOURCE_BOUNDARY.json")
                          .read_text(encoding="utf-8"))
    assert "planning/lego-plan-r1.json" in boundary["includedPaths"]
    assert "planning/**" not in boundary["includedPaths"]
    graph = module.project_owner_lego_source_graph(ROOT)
    for identity in ("PV00", "PV01", "PV02", "PV03"):
        vertex = next(v for v in graph["vertices"] if v["ref"] == f"{relative}#{identity}")
        assert vertex["sourceAnchors"] and not vertex["unresolvedSourceEvidence"]
        assert vertex["sourceCoverageStanding"] == "DECLARED_SOURCE_MEMBERSHIP_PARTIAL"
    assert "ACTUAL_CONSUMER" in graph["excluded"]["unverifiedFacets"]
    wrong = copy.deepcopy(document)
    wrong["edges"].append({
        "from": "PV03", "to": "PV_NONEXISTENT", "type": "DEPENDENCY",
    })
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO edge endpoint"):
        module.validate_owner_lego_graph(wrong)


@pytest.mark.parametrize("relative", OWNER_GRAPH_PLANS)
def test_owner_slice_relation_is_closed(relative: str) -> None:
    module.validate_owner_lego_graph(json.loads((ROOT / relative).read_text(encoding="utf-8")))


@pytest.mark.parametrize("relative", OWNER_GRAPH_PLANS)
def test_owner_node_whitespace_alias_does_not_mint_second_lego(relative: str) -> None:
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    alias = copy.deepcopy(plan["nodes"][0])
    alias["id"] = " " + alias["id"] + " "
    plan["nodes"].append(alias)
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical LEGO node identity"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize(
    "relative", (*OWNER_GRAPH_PLANS, "platform/security/planning/lego-plan-r1.json")
)
@pytest.mark.parametrize("alias_form", ("zero_width_joiner", "fullwidth_first_letter"))
def test_owner_identity_cannot_be_forked_by_unicode_lookalikes(
    relative: str, alias_form: str
) -> None:
    """A visible LEGO identity must not silently mint a second opaque node."""
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    ghost = copy.deepcopy(plan["nodes"][0])
    original = ghost["id"]
    ghost["id"] = (
        original[0] + "\u200d" + original[1:]
        if alias_form == "zero_width_joiner"
        else chr(ord(original[0]) + 0xFEE0) + original[1:]
    )
    plan["nodes"].append(ghost)
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical LEGO node identity"):
        module.validate_owner_lego_graph(plan)
    # The direct dependency path must share the SAME identity equivalence.
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical LEGO node identity"):
        module.validate_owner_lego_dependencies(plan, relative)


@pytest.mark.parametrize("alias_form", ("zero_width_joiner", "fullwidth_first_letter"))
def test_owner_slice_identity_cannot_use_unicode_lookalikes(alias_form: str) -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    ghost = copy.deepcopy(plan["slices"][0])
    original = ghost["id"]
    ghost["id"] = (
        original[0] + "\u200d" + original[1:]
        if alias_form == "zero_width_joiner"
        else chr(ord(original[0]) + 0xFEE0) + original[1:]
    )
    plan["slices"].append(ghost)
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical LEGO slice identity"):
        module.validate_owner_lego_graph(plan)


def test_unregistered_slice_whitespace_alias_does_not_mint_second_slice() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    alias = copy.deepcopy(plan["slices"][0])
    alias["id"] = " " + alias["id"] + " "
    plan["slices"].append(alias)
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical LEGO slice identity"):
        module.validate_owner_lego_graph(plan)


def test_direct_owner_dependency_check_rejects_whitespace_alias() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    alias = copy.deepcopy(plan["nodes"][0])
    alias["id"] = " " + alias["id"] + " "
    plan["nodes"].append(alias)
    with pytest.raises(module.ArchitectureDocsError, match="non-canonical LEGO node identity"):
        module.validate_owner_lego_dependencies(plan, "services/runtime")


def test_host_node_kind_is_not_silently_untyped() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[1]).read_text(encoding="utf-8"))
    plan["nodes"][0]["kind"] = ""
    with pytest.raises(module.ArchitectureDocsError, match="requires a type"):
        module.validate_owner_lego_graph(plan)


def test_host_node_identity_is_unique_even_without_registered_slices() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[1]).read_text(encoding="utf-8"))
    plan["nodes"].append(copy.deepcopy(plan["nodes"][0]))
    with pytest.raises(module.ArchitectureDocsError, match="duplicate LEGO node"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize("relative", (OWNER_GRAPH_PLANS[0], OWNER_GRAPH_PLANS[2], OWNER_GRAPH_PLANS[3]))
def test_owner_lego_refuses_unknown_slice_node(relative: str) -> None:
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["slices"][0]["nodeIds"].append("__UNKNOWN_PRODUCER__")
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO slice node"):
        module.validate_owner_lego_graph(plan)


def test_unregistered_slice_cannot_hide_unbound_node() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    plan["slices"].append({"id": "UNREGISTERED", "nodeIds": ["UNKNOWN"]})
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO slice node"):
        module.validate_owner_lego_graph(plan)


def test_unregistered_slice_ids_are_injective() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    extra = {"id": "UNREGISTERED", "nodeIds": [plan["nodes"][0]["id"]]}
    plan["slices"].extend([copy.deepcopy(extra), copy.deepcopy(extra)])
    with pytest.raises(module.ArchitectureDocsError, match="duplicate LEGO slice"):
        module.validate_owner_lego_graph(plan)


def test_slice_has_no_duplicate_node_refs() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    plan["slices"][0]["nodeIds"].append(plan["slices"][0]["nodeIds"][0])
    with pytest.raises(module.ArchitectureDocsError, match="duplicate LEGO slice node"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize("relative", OWNER_GRAPH_PLANS)
@pytest.mark.parametrize("bad_endpoint", ("from", "to"))
def test_every_owner_relation_refuses_unknown_endpoint_even_when_not_a_dependency(
    relative: str, bad_endpoint: str
) -> None:
    """DATA/STATE/EFFECT edges are relations too, never dangling free text."""
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    malformed = copy.deepcopy(plan["edges"][0])
    malformed.update({"type": "OBSERVATION", bad_endpoint: "NOT_A_REGISTERED_LEGO"})
    plan["edges"].append(malformed)
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO edge endpoint"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize("relative", OWNER_GRAPH_PLANS)
def test_owner_graph_has_single_typed_relation_identity(relative: str) -> None:
    """Repeated (from, to, kind) triples do not create independent evidence."""
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["edges"].append(copy.deepcopy(plan["edges"][0]))
    with pytest.raises(module.ArchitectureDocsError, match="duplicate LEGO edge"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize("invalid_kind", ("", "  ", 0, None))
def test_non_dependency_edge_cannot_hide_an_untyped_relation(invalid_kind: object) -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    plan["edges"][0]["type"] = invalid_kind
    with pytest.raises(module.ArchitectureDocsError, match="LEGO edge requires a type"):
        module.validate_owner_lego_graph(plan)


def test_owner_feedback_edges_are_allowed_to_cycle_outside_dependencies() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[3]).read_text(encoding="utf-8"))
    plan["edges"].append({"type": "OBSERVATION", "from": "N04", "to": "N02"})
    module.validate_owner_lego_graph(plan)


def test_same_owner_vertices_can_have_distinct_typed_relations() -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[1]).read_text(encoding="utf-8"))
    first = plan["edges"][0]
    plan["edges"].append(
        {"type": "OBSERVATION", "from": first["from"], "to": first["to"]}
    )
    module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize(
    "relative",
    [*OWNER_GRAPH_PLANS, "platform/security/planning/lego-plan-r1.json"],
)
def test_registered_owner_relations_reject_unrecognised_typed_edges(relative: str) -> None:
    """A mistyped DEPENDENCY must not silently become an unvalidated edge kind."""
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["edges"][0]["type"] = "DEPENDENCIES"
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO edge type"):
        module.validate_owner_lego_graph(plan)
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO edge type"):
        module.validate_owner_lego_dependencies(plan, relative)


def test_security_owner_direct_dependency_entry_checks_all_non_dependency_edges() -> None:
    plan = json.loads(
        (ROOT / "platform/security/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )
    module.validate_owner_lego_graph(plan)
    module.validate_owner_lego_dependencies(plan, "platform/security")
    plan["edges"][0]["to"] = "MISSING_SECURITY_NODE"
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO edge endpoint"):
        module.validate_owner_lego_dependencies(plan, "platform/security")


def _slice_plan(rows: list[dict]) -> dict:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.project-lego-plan",
        "truthRole": "planning-projection-not-project-truth",
        "nodes": [{"id": "N", "kind": "source"}],
        "slices": [{"nodeIds": ["N"], **row} for row in rows],
    }


def test_slice_prerequisite_relation_matches_finite_oracle() -> None:
    from itertools import permutations, product

    names = ("A", "B", "C")
    options = [
        (state, ()) for state in ("PROPOSED", "COMPLETE", "RETIRED")
    ] + [
        ("BLOCKED", tuple(name for i, name in enumerate(names) if mask & (1 << i)))
        for mask in range(1, 1 << len(names))
    ]
    orders = tuple(permutations(names))
    checked = 0
    for combination in product(options, repeat=len(names)):
        states = dict(zip(names, (state for state, _ in combination), strict=True))
        relation = {(name, ref) for name, (_, refs) in zip(names, combination, strict=True)
                    for ref in refs}
        expected = (
            all(states[ref] not in {"COMPLETE", "RETIRED"} for _, ref in relation)
            and any(all(order.index(ref) < order.index(name) for name, ref in relation)
                    for order in orders)
        )
        rows = [
            {"id": name, "status": state, **({"prerequisites": list(refs)} if refs else {})}
            for name, (state, refs) in zip(names, combination, strict=True)
        ]
        for variant in (rows, [
            {**row, **({"prerequisites": list(reversed(row["prerequisites"]))}
                       if "prerequisites" in row else {})} for row in reversed(rows)
        ]):
            if expected:
                module.validate_owner_lego_graph(_slice_plan(variant))
            else:
                with pytest.raises(module.ArchitectureDocsError):
                    module.validate_owner_lego_graph(_slice_plan(variant))
            checked += 1
    assert checked == 2 * len(options) ** len(names)


@pytest.mark.parametrize("invalid", (
    {"status": "BLOCKED"},
    {"status": "BLOCKED", "prerequisites": []},
    {"status": "BLOCKED", "prerequisites": ["X"]},
    {"status": "BLOCKED", "prerequisites": ["B", "B"]},
    {"status": "BLOCKED", "prerequisites": "B"},
    {"status": "BLOCKED", "prerequisites": [1]},
    {"status": "BLOCKED", "prerequisites": ["B"], "blockers": ["B"]},
    {"status": "PROPOSED", "prerequisites": ["B"]},
    {"status": "BLOCKED_ON_B", "blockers": ["B"]},
))
def test_slice_prerequisite_invalid_representation_is_rejected(invalid: dict) -> None:
    with pytest.raises(module.ArchitectureDocsError):
        module.validate_owner_lego_graph(_slice_plan([
            {"id": "A", **invalid}, {"id": "B", "status": "PROPOSED"},
        ]))


@pytest.mark.parametrize("bad_version", [True, 1.0, "1", 2, None])
@pytest.mark.parametrize("relative", OWNER_GRAPH_PLANS)
def test_owner_lego_plan_requires_exact_schema_integer(
    relative: str, bad_version: object
) -> None:
    """A future or bool-coerced schema must not be admitted as R2.1."""
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["schemaVersion"] = bad_version
    with pytest.raises(module.ArchitectureDocsError, match="schemaVersion"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize("bad_version", [True, 1.0, "1", 2, None])
def test_direct_owner_dependency_gate_requires_exact_schema_integer(
    bad_version: object,
) -> None:
    """Direct prerequisite consumers must not bypass the typed Owner version."""
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[0]).read_text(encoding="utf-8"))
    plan["schemaVersion"] = bad_version
    with pytest.raises(module.ArchitectureDocsError, match="schemaVersion"):
        module.validate_owner_lego_dependencies(plan, OWNER_GRAPH_PLANS[0])


@pytest.mark.parametrize(
    "relative",
    (OWNER_GRAPH_PLANS[0], OWNER_GRAPH_PLANS[2], OWNER_GRAPH_PLANS[3],
     "platform/security/planning/lego-plan-r1.json"),
)
@pytest.mark.parametrize("illegal_status", ["VERFIED", "COMPLTE", "", None, 123])
def test_all_owner_slices_reject_untyped_or_misspelled_state(
    relative: str, illegal_status: object
) -> None:
    """Even unregistered planning slices cannot invent a status and pass current admission."""
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["slices"][0]["status"] = illegal_status
    with pytest.raises(module.ArchitectureDocsError, match="invalid LEGO slice status"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize("status", ["PROPOSED", "IN_PROGRESS", "IMPLEMENTED", "VERIFIED", "COMPLETE", "RETIRED"])
def test_owner_slice_known_lifecycle_states_remain_well_typed(status: str) -> None:
    plan = json.loads((ROOT / OWNER_GRAPH_PLANS[3]).read_text(encoding="utf-8"))
    plan["slices"][0]["status"] = status
    module.validate_owner_lego_graph(plan)


DOMAIN_GRAPH_PLANS = (
    "domains/game/planning/lego-plan-r1.json",
    "capabilities/media/planning/lego-plan-r1.json",
)


@pytest.mark.parametrize("relative", DOMAIN_GRAPH_PLANS)
def test_active_domain_owner_plans_are_covered_by_current_repository_graph_admission(
    relative: str,
) -> None:
    """Mature Owner Graph maths must guard Game/Media without domain-specific solvers."""
    assert relative in module.OWNER_LEGO_PLANS
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    module.validate_owner_lego_graph(plan)
    module.validate_owner_lego_dependencies(plan, relative.split("/planning/", 1)[0])


@pytest.mark.parametrize("relative", DOMAIN_GRAPH_PLANS)
def test_active_domain_owner_illegal_status_cannot_masquerade_as_an_admitted_slice(
    relative: str,
) -> None:
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["slices"][0]["status"] = "VERFIED"
    with pytest.raises(module.ArchitectureDocsError, match="invalid LEGO slice status"):
        module.validate_owner_lego_graph(plan)


@pytest.mark.parametrize("relative", DOMAIN_GRAPH_PLANS)
def test_active_domain_owner_dangling_dependency_fails_current_admission(
    relative: str,
) -> None:
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    node = plan["nodes"][0]
    node["dependencies"].append("__NO_ACTUAL_PRODUCER__")
    with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO dependency"):
        module.validate_owner_lego_dependencies(plan, relative.split("/planning/", 1)[0])


@pytest.mark.parametrize(
    "relative",
    (
        "services/runtime/planning/lego-plan-r1.json",
        "services/harness/planning/lego-plan-r1.json",
        "domains/game/planning/lego-plan-r1.json",
        "capabilities/media/planning/lego-plan-r1.json",
    ),
)
def test_repository_owner_graph_source_bound_before_loading(
    relative: str,
) -> None:
    """An Owner plan must not bypass the same existing SourceCut guard as its census."""
    from unittest.mock import patch

    original = module._source_bound_file

    def reject_forged_owner_plan(root: Path, path: str, label: str) -> Path:
        if path == relative:
            raise module.ArchitectureDocsError(
                f"registered Owner LEGO plan escapes SourceCut: {relative}"
            )
        return original(root, path, label)

    with (
        patch.object(module, "_source_bound_file", side_effect=reject_forged_owner_plan),
        pytest.raises(
            module.ArchitectureDocsError, match="registered Owner LEGO plan escapes SourceCut"
        ),
    ):
        module.validate_repository(ROOT)


def test_repo_mechanics_owner_plan_is_always_structurally_admitted() -> None:
    """A Repo Owner projection cannot omit typed node kind even with valid census links."""
    from unittest.mock import patch

    relative = "tools/repo/planning/lego-plan-r1.json"
    plan = json.loads((ROOT / relative).read_text(encoding="utf-8"))
    plan["nodes"][0]["kind"] = ""
    loader = module._load_json

    def tamper_registered_plan(path: Path):
        if Path(path) == ROOT / relative:
            return plan
        return loader(path)

    with (
        patch.object(module, "_load_json", side_effect=tamper_registered_plan),
        pytest.raises(module.ArchitectureDocsError, match="requires a type"),
    ):
        module.validate_repository(ROOT)

def test_current_owner_plan_inventory_is_closed_without_another_registry(
    tmp_path: Path,
) -> None:
    """New plan declarations cannot silently evade registered Owner graph laws."""
    for relative in (*module.OWNER_LEGO_PLANS, *module.OWNER_LEGO_PLAN_PROJECTIONS):
        candidate = tmp_path / relative
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text("{}")
    module.validate_owner_plan_inventory(tmp_path)

    forged = tmp_path / "domains/new-unregistered-owner/planning/lego-plan-r1.json"
    forged.parent.mkdir(parents=True)
    forged.write_text("{}")
    with pytest.raises(module.ArchitectureDocsError, match="unregistered="):
        module.validate_owner_plan_inventory(tmp_path)
    forged.unlink()

    missing = tmp_path / module.OWNER_LEGO_PLANS[0]
    missing.unlink()
    with pytest.raises(module.ArchitectureDocsError, match="missing="):
        module.validate_owner_plan_inventory(tmp_path)


def test_owner_r2_r3_plan_carriers_are_not_invisible_to_inventory(tmp_path: Path) -> None:
    """A newly authored R2/R3 source carrier cannot bypass R1-only glob checks."""
    for relative in module.OWNER_LEGO_PLANS:
        candidate = tmp_path / relative
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text("{}", encoding="utf-8")
    for relative in getattr(module, "OWNER_LEGO_PLAN_PROJECTIONS", ()):
        candidate = tmp_path / relative
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text("{}", encoding="utf-8")

    undeclared = tmp_path / "domains/research/planning/lego-plan-r2.json"
    undeclared.parent.mkdir(parents=True)
    undeclared.write_text("{}", encoding="utf-8")
    with pytest.raises(module.ArchitectureDocsError, match="unregistered="):
        module.validate_owner_plan_inventory(tmp_path)
    undeclared.unlink()

    # Once a source carrier is registered, its silent deletion must also fail.
    for relative in module.OWNER_LEGO_PLAN_PROJECTIONS:
        missing = tmp_path / relative
        missing.unlink()
        with pytest.raises(module.ArchitectureDocsError, match="missing="):
            module.validate_owner_plan_inventory(tmp_path)
        missing.write_text("{}", encoding="utf-8")


@pytest.mark.parametrize(
    ("carrier", "field", "bad", "message"),
    [
        ("capabilities/artifact/planning/lego-plan-r2.json", "schemaVersion", True, "schemaVersion drift"),
        ("services/host/planning/lego-plan-r3.json", "schemaVersion", 2, "schemaVersion drift"),
        ("services/gateway/planning/lego-plan-windows-carrier-r2.json", "schemaVersion", 2, "schemaVersion drift"),
        ("capabilities/artifact/planning/lego-plan-r2.json", "kind", "other-kind", "kind drift"),
        ("services/host/planning/lego-plan-r3.json", "truthRole", "", "truthRole drift"),
        ("services/host/planning/lego-plan-r3.json", "truthRole", "semantic-authority", "truthRole drift"),
        ("services/host/planning/lego-plan-r3.json", "truthRole", "planning-projection-not-project-truth", "truthRole drift"),
        ("capabilities/artifact/planning/lego-plan-r2.json", "truthRole", "source-current-owner-map-not-runtime-truth", "truthRole drift"),
        ("services/gateway/planning/lego-plan-windows-carrier-r2.json", "truthRole", "semantic-authority", "truthRole drift"),
        ("services/host/planning/lego-plan-r3.json", "truthRole", "arbitrary nonempty prose", "truthRole drift"),
        ("services/gateway/planning/lego-plan-windows-carrier-r2.json", "project", {}, "identity missing"),
    ],
)
def test_non_r1_owner_carriers_have_typed_source_envelopes(
    tmp_path: Path, carrier: str, field: str, bad: object, message: str
) -> None:
    # Reuse the actual owner projections rather than inventing a third
    # universal LEGO document schema for heterogeneous native versions.
    for relative in module.OWNER_LEGO_PLAN_PROJECTIONS:
        candidate = tmp_path / relative
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_bytes((ROOT / relative).read_bytes())
    host_r1 = tmp_path / "services/host/planning/lego-plan-r1.json"
    host_r1.parent.mkdir(parents=True, exist_ok=True)
    host_r1.write_bytes((ROOT / "services/host/planning/lego-plan-r1.json").read_bytes())
    module.validate_owner_plan_projection_carriers(tmp_path)
    target = tmp_path / carrier
    content = json.loads(target.read_text(encoding="utf-8"))
    content[field] = bad
    target.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(module.ArchitectureDocsError, match=message):
        module.validate_owner_plan_projection_carriers(tmp_path)


def test_actual_repository_owner_plan_inventory_is_source_closed() -> None:
    module.validate_owner_plan_inventory(ROOT)


def test_plan_contract_only_change_rechecks_all_declared_lego(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A changed acceptance contract must not disappear from source impact.

    Existing vertex projection omits slices, acceptance and nextAction.
    If one Git plan changes only there, all of that plan's contracts require
    requalification even when no vertex or typed edge appears changed.
    """
    import hashlib
    import subprocess

    root = tmp_path
    plan_path = "tools/repo/planning/lego-plan-r1.json"
    target = root / plan_path
    target.parent.mkdir(parents=True)
    target.write_text('{"acceptance":"old"}\n', encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True,
        ).strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c",
        "user.email=test@example.invalid", "commit", "-qm", "before")
    before = git("rev-parse", "HEAD")
    target.write_text('{"acceptance":"stronger"}\n', encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=GraphTest", "-c",
        "user.email=test@example.invalid", "commit", "-qm", "after")
    after = git("rev-parse", "HEAD")

    refs = [f"{plan_path}#{node}" for node in ("RG1_SOURCE", "RG2_OWNER")]
    def projected(_root: Path, *, source_revision: str) -> dict:
        assert _root == root
        plan_bytes = subprocess.check_output([
            "git", "--no-replace-objects", "-C", str(root), "show",
            f"{source_revision}:{plan_path}",
        ])
        return {
            "sourceCut": source_revision,
            "sourcePlans": [{"path": plan_path,
                             "sha256": "sha256:" + hashlib.sha256(plan_bytes).hexdigest()}],
            "vertices": [{"ref": ref, "declaredKind": "contract",
                           "declaredEvidence": [], "sourceAnchors": []}
                          for ref in refs],
            "relations": [],
        }

    monkeypatch.setattr(module, "project_owner_lego_source_graph", projected)
    delta = module.project_owner_lego_source_change(
        before_revision=before, after_revision=after, root=root,
    )
    assert delta["changedGitPaths"] == [plan_path]
    assert delta["sourcePlanChangedPaths"] == [plan_path]
    assert delta["directChangedRefs"] == refs
    assert {row["ref"]: row["sourceImpactStanding"]
            for row in delta["standingByDeclaredNode"]} == {
                ref: "RECHECK_REQUIRED" for ref in refs
            }
    assert delta["proofReuseAdmissible"] is False


@pytest.mark.parametrize("surface", ["node", "slice"])
@pytest.mark.parametrize(
    "field",
    [
        "deletionAuthorized",
        "effectAuthorized",
        "promotionAuthorized",
        "deploymentAuthorized",
        "domainAccepted",
        "proofReuseAdmissible",
    ],
)
def test_source_only_plans_cannot_promote_authority_flags(surface: str, field: str) -> None:
    """Planning R2.1 projections cannot self-authorize external effects or outcomes."""
    plan = json.loads(
        (ROOT / "tools/repo/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )
    entries = plan["nodes"] if surface == "node" else plan["slices"]
    assert entries, "The known current repository plan must exercise this real surface"
    injected = copy.deepcopy(plan)
    target = injected["nodes"][0] if surface == "node" else injected["slices"][0]
    target[field] = True
    with pytest.raises(module.ArchitectureDocsError, match="source-only LEGO.*authority"):
        module.validate_owner_lego_graph(injected)


@pytest.mark.parametrize("surface", ["node", "slice"])
@pytest.mark.parametrize(
    "field",
    ["deletionAuthorized", "effectAuthorized", "promotionAuthorized",
     "deploymentAuthorized", "domainAccepted", "proofReuseAdmissible"],
)
def test_source_only_plans_admit_explicit_negative_authority(surface: str, field: str) -> None:
    """A false claim remains valid; absence is not silently rewritten as FAIL."""
    plan = json.loads(
        (ROOT / "tools/repo/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )
    allowed = copy.deepcopy(plan)
    target = allowed["nodes"][0] if surface == "node" else allowed["slices"][0]
    target[field] = False
    module.validate_owner_lego_graph(allowed)


@pytest.mark.parametrize("unqualified", [1, "true", None, {"standing": "PASS"}])
@pytest.mark.parametrize("surface", ["node", "slice"])
def test_source_only_authority_claims_reject_truthy_type_smuggling(
    surface: str, unqualified: object,
) -> None:
    """Only exact false is an explicit nonclaim; unknown is not authorization."""
    plan = json.loads(
        (ROOT / "tools/repo/planning/lego-plan-r1.json").read_text(encoding="utf-8")
    )
    target = plan["nodes"][0] if surface == "node" else plan["slices"][0]
    target["effectAuthorized"] = unqualified
    with pytest.raises(module.ArchitectureDocsError, match="source-only LEGO.*authority"):
        module.validate_owner_lego_graph(plan)

def test_artifact_r2_shared_graph_structure_exhaustive_reference_faults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relative = "capabilities/artifact/planning/lego-plan-r2.json"
    path = ROOT / relative
    actual = json.loads(path.read_text(encoding="utf-8"))
    native_load = module._load_json
    candidate = actual

    def load(source: Path):
        return candidate if source == path else native_load(source)

    monkeypatch.setattr(module, "_load_json", load)
    module.validate_owner_plan_projection_carriers(ROOT)
    # Every edge endpoint and every slice member is a separate finite obligation.
    for i, edge in enumerate(actual["edges"]):
        for field in ("from", "to"):
            candidate = copy.deepcopy(actual)
            candidate["edges"][i][field] = "UNKNOWN_VERTEX"
            with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO edge endpoint"):
                module.validate_owner_plan_projection_carriers(ROOT)
    for i, slice_ in enumerate(actual["slices"]):
        for j in range(len(slice_["nodeIds"])):
            candidate = copy.deepcopy(actual)
            candidate["slices"][i]["nodeIds"][j] = "UNKNOWN_VERTEX"
            with pytest.raises(module.ArchitectureDocsError, match="unknown LEGO slice node"):
                module.validate_owner_plan_projection_carriers(ROOT)

    candidate = copy.deepcopy(actual)
    for field in ("nodes", "edges", "slices"):
        candidate[field].reverse()
    module.validate_owner_plan_projection_carriers(ROOT)

@settings(max_examples=64, deadline=None, derandomize=True)
@given(st.data())
def test_artifact_r2_native_reference_and_permutation_property(data) -> None:
    plan = json.loads((ROOT / "capabilities/artifact/planning/lego-plan-r2.json").read_text())
    for key in ("nodes", "edges", "slices"):
        plan[key] = list(data.draw(st.permutations(plan[key])))
    validate = module.validate_lego_graph_structure
    kinds = module.ARTIFACT_R2_RELATION_KINDS
    validate(plan, relation_kinds=kinds)
    vertices = {node["id"] for node in plan["nodes"]}
    missing = data.draw(st.text(min_size=1).filter(lambda x: x not in vertices))
    boundary = data.draw(st.sampled_from(("edges", "slices")))
    index = data.draw(st.integers(min_value=0, max_value=len(plan[boundary]) - 1))
    if boundary == "edges":
        plan[boundary][index][data.draw(st.sampled_from(("from", "to")))] = missing
    else:
        plan[boundary][index]["nodeIds"].append(missing)
    with pytest.raises(module.ArchitectureDocsError):
        validate(plan, relation_kinds=kinds)
