from __future__ import annotations

import pytest
from verification_fixtures import _impact, _statuses

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError
from ordivon_composition.verification_obligation_r1 import (
    select_impacted_obligations,
)


def test_recursive_proof_cycle_change_propagates_without_blocking_independent_branch():
    graph = [
        {"id": "proof:a", "dependsOn": ["proof:b"], "dependenciesComplete": True},
        {"id": "proof:b", "dependsOn": ["proof:a"], "dependenciesComplete": True},
        {"id": "proof:consumer", "dependsOn": ["proof:b"], "dependenciesComplete": True},
        {"id": "proof:independent", "dependsOn": ["source:host"], "dependenciesComplete": True},
    ]
    result = _impact(graph=graph)
    assert _statuses(result) == {
        "proof:a": "UNKNOWN",
        "proof:b": "UNKNOWN",
        "proof:consumer": "UNKNOWN",
        "proof:independent": "REUSE_CANDIDATE",
    }
    assert result["cyclicObligationIds"] == ["proof:a", "proof:b"]
    assert _statuses(_impact(graph=graph, changed=["proof:a"])) == {
        "proof:a": "RECHECK_REQUIRED",
        "proof:b": "RECHECK_REQUIRED",
        "proof:consumer": "RECHECK_REQUIRED",
        "proof:independent": "REUSE_CANDIDATE",
    }


def test_recursive_proof_cycle_current_vs_prior_relation_change_is_not_forgotten():
    old = [
        {"id": "proof:a", "dependsOn": ["proof:b"], "dependenciesComplete": True},
        {"id": "proof:b", "dependsOn": ["proof:a"], "dependenciesComplete": True},
    ]
    new = [
        {"id": "proof:a", "dependsOn": ["source:runtime"], "dependenciesComplete": True},
        {"id": "proof:b", "dependsOn": ["proof:a"], "dependenciesComplete": True},
    ]
    result = select_impacted_obligations(
        authority_refs=["source:runtime"],
        obligations=new,
        changed_refs=[],
        previous_graph={"authorityRefs": ["source:runtime"], "obligations": old},
    )
    assert result["cyclicObligationIds"] == []
    assert result["derivedRelationChangedRefs"] == ["proof:a"]
    assert dict((x["id"], x["standing"]) for x in result["standingByObligation"]) == {
        "proof:a": "RECHECK_REQUIRED",
        "proof:b": "RECHECK_REQUIRED",
    }
    assert result["proofReuseAdmissible"] is False


def test_recursive_proof_self_cycle_and_missing_edge_are_not_vacuous():
    self_cycle = _impact(
        graph=[{"id": "proof:self", "dependsOn": ["proof:self"], "dependenciesComplete": True}]
    )
    assert _statuses(self_cycle) == {"proof:self": "UNKNOWN"}
    assert self_cycle["cyclicObligationIds"] == ["proof:self"]
    with pytest.raises(CircuitContractError, match="depends on unknown"):
        _impact(
            graph=[
                {"id": "proof:self", "dependsOn": ["proof:missing"], "dependenciesComplete": True}
            ]
        )


def test_cyclic_proof_selector_matches_independent_finite_reachability_oracle():
    # Exhaust all 2**12 declared dependency relations for three proof nodes
    # over the same three proofs plus one real authority root. Compare the
    # implementation's monotone lattice fixed point with an independent
    # reachability-based mathematical oracle.
    from itertools import product

    root = "source:r"
    proof_ids = ("proof:a", "proof:b", "proof:c")
    all_nodes = (root, *proof_ids)
    for bits in product((False, True), repeat=12):
        graph = {}
        for index, identity in enumerate(proof_ids):
            graph[identity] = tuple(
                candidate
                for used, candidate in zip(bits[index * 4 : (index + 1) * 4], all_nodes)
                if used
            )

        def ancestors(identity):
            seen = set()
            queue = list(graph.get(identity, ()))
            while queue:
                candidate = queue.pop()
                if candidate in seen:
                    continue
                seen.add(candidate)
                queue.extend(graph.get(candidate, ()))
            return seen

        # Reachability depends only on the graph, not the four evidence cuts.
        closure = {identity: ancestors(identity) for identity in proof_ids}
        cyclic = sorted(identity for identity in proof_ids if identity in closure[identity])
        visited_by_proof = {identity: nodes | {identity} for identity, nodes in closure.items()}
        cyclic_set = set(cyclic)
        for changed, unknown in (
            ({root}, set()),
            ({"proof:b"}, set()),
            (set(), {"proof:c"}),
            (set(), set()),
        ):
            observed = select_impacted_obligations(
                authority_refs=[root],
                obligations=[
                    {
                        "id": identity,
                        "dependsOn": list(graph[identity]),
                        "dependenciesComplete": True,
                    }
                    for identity in proof_ids
                ],
                changed_refs=sorted(changed),
                unknown_refs=sorted(unknown),
            )
            result = {item["id"]: item["standing"] for item in observed["standingByObligation"]}
            expected = {}
            for identity in proof_ids:
                visited = visited_by_proof[identity]
                if visited & changed:
                    expected[identity] = "RECHECK_REQUIRED"
                elif visited & (unknown | cyclic_set):
                    expected[identity] = "UNKNOWN"
                else:
                    expected[identity] = "REUSE_CANDIDATE"
            assert result == expected, (bits, changed, unknown, expected, result)
            assert observed["cyclicObligationIds"] == cyclic
            assert observed["proofReuseAdmissible"] is False


def test_recursive_proof_detection_scales_to_long_acyclic_and_cyclic_chains() -> None:
    """A large task-local graph must not require recursive or quadratic walks."""
    from ordivon_composition.verification_obligation_r1 import _cyclic_proof_members

    count = 6000
    chain = [
        {
            "id": f"proof:chain:{index}",
            "dependsOn": [] if index == 0 else [f"proof:chain:{index - 1}"],
        }
        for index in range(count)
    ]
    assert _cyclic_proof_members(chain) == set()

    # The back-edge closes exactly the chain segment [1500..5999].
    # The earlier prefix is a prerequisite, not part of the cycle.
    chain[1500]["dependsOn"].append(f"proof:chain:{count - 1}")
    expected = {f"proof:chain:{index}" for index in range(1500, count)}
    assert _cyclic_proof_members(chain) == expected
    # A self-loop is recursive even without a second member.
    assert _cyclic_proof_members([{"id": "proof:self", "dependsOn": ["proof:self"]}]) == {
        "proof:self"
    }


def test_retired_support_and_recursive_assumptions_preserve_stronger_rank():
    roots = ["source:runtime", "source:host"]
    before = [
        {"id": "proof:a", "dependsOn": ["source:runtime", "proof:b"], "dependenciesComplete": True},
        {"id": "proof:b", "dependsOn": ["proof:a"], "dependenciesComplete": True},
        {"id": "proof:independent", "dependsOn": ["source:host"], "dependenciesComplete": True},
    ]
    after = [{**before[0], "dependsOn": ["proof:b"]}, before[1], before[2]]
    result = select_impacted_obligations(
        authority_refs=["source:host"],
        obligations=after,
        changed_refs=[],
        unknown_refs=["proof:b"],
        previous_graph={"authorityRefs": roots, "obligations": before},
    )
    assert _statuses(result) == {
        "proof:a": "RECHECK_REQUIRED",
        "proof:b": "RECHECK_REQUIRED",
        "proof:independent": "REUSE_CANDIDATE",
    }
    assert result["cyclicObligationIds"] == ["proof:a", "proof:b"]
    assert result["unindexedChangeRefs"] == []
    assert {c["kind"] for c in result["resolutionFrontier"]["causes"]} == {
        "OBSERVATION_UNRESOLVED",
        "RECURSIVE_ASSUMPTION",
    }
    assert result["proofReuseAdmissible"] is False


def test_bridge_between_recursive_components_is_blocked_but_not_recursive():
    dependencies = {
        "proof:loop": ["proof:loop"],
        "proof:bridge": ["proof:loop"],
        "proof:a": ["proof:b", "proof:bridge"],
        "proof:b": ["proof:a"],
        "proof:leaf": ["proof:a"],
    }
    graph = [
        {"id": key, "dependsOn": refs, "dependenciesComplete": True}
        for key, refs in dependencies.items()
    ]
    result = _impact(graph=graph)
    assert result["cyclicObligationIds"] == ["proof:a", "proof:b", "proof:loop"]
    assert _statuses(result) == dict.fromkeys(dependencies, "UNKNOWN")
    assert result["proofReuseAdmissible"] is False


def test_previous_graph_must_resolve_its_own_edges_before_retirement():
    old = {"id": "proof:retired", "dependsOn": ["source:new"], "dependenciesComplete": True}
    with pytest.raises(CircuitContractError, match="depends on unknown"):
        select_impacted_obligations(
            authority_refs=["source:new"],
            obligations=[],
            changed_refs=[],
            previous_graph={"authorityRefs": [], "obligations": [old]},
        )
