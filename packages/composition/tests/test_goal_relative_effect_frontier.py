"""Goal-relative navigation is a projection, never a domain verdict."""

import pytest
from test_effect_reconciliation_r1 import EFFECT, OP, gateway_observation, graph

from ordivon_composition.cognitive_circuit_r1 import CircuitContractError
from ordivon_composition.effect_reconciliation_r1 import qualify_execution_effect_frontier


def qualify(goals, g=None):
    return qualify_execution_effect_frontier(
        observation=gateway_observation(),
        expected_operation_ref=OP,
        proof_graph=graph() if g is None else g,
        goal_alternatives=goals,
    )


def test_backward_and_or_projection_conserves_full_uncertainty():
    result = qualify([["proof:consumer", "proof:media"], ["proof:consumer"], ["proof:media"]])
    nav = result["goalNavigation"]
    assert nav["alternatives"][0]["goalRefs"] == ["proof:consumer"]
    assert nav["alternatives"][0]["dependencyRefs"] == sorted(
        [EFFECT, "proof:write", "proof:consumer"]
    )
    assert nav["alternatives"][0]["unresolvedObligationRefs"] == ["proof:consumer", "proof:write"]
    assert nav["alternatives"][1]["goalRefs"] == ["proof:media"]
    assert nav["alternatives"][1]["unresolvedObligationRefs"] == []
    assert nav["subsumedGoalSets"] == [["proof:consumer", "proof:media"]]
    assert nav["proofAcceptanceEstablished"] is False
    assert result["automaticRetryAdmissible"] is False
    assert result["recommendedNextRead"] == "RECONCILE_ORIGINAL_OPERATION"
    assert len(result["selection"]["standingByObligation"]) == 3


def test_equivalent_alternatives_are_canonical_and_duplicate_free():
    one = qualify([["proof:consumer", "proof:media"], ["proof:media", "proof:consumer"]])
    two = qualify([["proof:media", "proof:consumer"]])
    assert one == two


def test_unindexed_effect_preserves_global_unknown_on_every_branch():
    nav = qualify([["proof:media"], ["proof:consumer"]], graph(indexed=False))["goalNavigation"]
    assert all(x["unresolvedObligationRefs"] for x in nav["alternatives"])
    assert all(EFFECT in x["unresolvedCauseRefs"] for x in nav["alternatives"])


@pytest.mark.parametrize(
    "goals", [[], [[]], [["proof:missing"]], [["source:media"]], ["proof:media"], [[True]]]
)
def test_invalid_goal_declarations_fail_closed(goals):
    with pytest.raises(CircuitContractError):
        qualify(goals)


def test_cycle_does_not_turn_into_proof_or_infinite_search():
    g = graph()
    g["obligations"][0]["dependsOn"] = ["proof:consumer", EFFECT]
    nav = qualify([["proof:consumer"]], g)["goalNavigation"]
    assert nav["alternatives"][0]["unresolvedObligationRefs"] == ["proof:consumer", "proof:write"]
    assert nav["proofAcceptanceEstablished"] is False


def test_native_cli_goal_projection(tmp_path, capsys, monkeypatch):
    import json
    import sys

    from ordivon_composition.effect_reconciliation_r1 import main

    paths = []
    for i, obj in enumerate(
        [gateway_observation(), graph(), {"alternatives": [["proof:consumer"], ["proof:media"]]}]
    ):
        path = tmp_path / f"{i}.json"
        path.write_text(json.dumps(obj))
        paths.append(str(path))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "effect-frontier",
            *paths[:2],
            "--expected-operation-ref",
            OP,
            "--goal-alternatives",
            paths[2],
        ],
    )
    assert main() == 0
    full = json.loads(capsys.readouterr().out)
    assert full == qualify([["proof:consumer"], ["proof:media"]])
    monkeypatch.setattr(
        sys, "argv", [*sys.argv, "--actions-only", "--previous-observation", paths[0]]
    )
    assert main() == 0
    compact = json.loads(capsys.readouterr().out)
    assert compact["operationRef"] == OP
    assert compact["recommendedNextRead"] == "RECONCILE_ORIGINAL_OPERATION"
    assert compact["selectionBasisDigest"] == full["selection"]["basisDigest"]
    assert compact["navigationComparison"]["standing"] == "UNCHANGED_NAVIGATION"
    assert not compact["providerEffectEstablished"] and not compact["automaticRetryAdmissible"]
    assert not compact["proofReuseAdmissible"] and not compact["fullImpactIncluded"]
    assert compact["goalNavigation"]["alternatives"][1]["additionalActions"] == []
    assert "selection" not in compact
    monkeypatch.setattr(sys, "argv", [*sys.argv[:5], "--actions-only"])
    with pytest.raises(SystemExit, match="2"):
        main()


def test_exhaustive_finite_graph_antichain_matches_independent_set_oracle():
    # Independent fixed point, not the implementation's reverse traversal.
    from itertools import combinations

    nodes = ["proof:a", "proof:b", "proof:c"]
    possible_edges = [(a, b) for a in nodes for b in [EFFECT, *nodes] if a != b]
    # All 512 directed dependency graphs, including cycles.
    goals = [[x] for x in nodes] + [list(x) for x in combinations(nodes, 2)] + [nodes]
    for mask in range(1 << len(possible_edges)):
        deps = {x: set() for x in nodes}
        for i, (a, b) in enumerate(possible_edges):
            if mask & (1 << i):
                deps[a].add(b)
        g = {
            "authorityRefs": [EFFECT],
            "obligations": [
                {"id": a, "dependsOn": sorted(deps[a]), "dependenciesComplete": True} for a in nodes
            ],
        }
        closures = set()
        for group in goals:
            closure = set(group)
            for _ in range(len(nodes) + 1):
                closure |= set().union(*(deps.get(x, set()) for x in closure))
            closures.add(frozenset(closure))
        expected = {c for c in closures if not any(other < c for other in closures)}
        observed = qualify(goals, g)
        actual = {
            frozenset(x["dependencyRefs"]) for x in observed["goalNavigation"]["alternatives"]
        }
        assert actual == expected
        # Compute cycle membership independently by reachability, then
        # intersect BEFORE pruning. The consumer must reconstruct each row.
        reach = {n: set(deps[n]) for n in nodes}
        for _ in nodes:
            for n in nodes:
                reach[n] |= set().union(*(deps.get(r, set()) for r in reach[n]))

        def expected_work(closure):
            work = {
                ("DISCHARGE_RECURSIVE_OBLIGATIONS", n)
                for n in nodes
                if n in closure and n in reach[n]
            }
            if EFFECT in closure:
                work.add(("REOBSERVE_EXACT_REFERENCES", EFFECT))
            return work

        def pairs(actions):
            return {(a["nextAction"], r) for a in actions for r in a["refs"]}

        nav = observed["goalNavigation"]
        shared = pairs(nav["commonActions"])
        assert shared == set.intersection(*(expected_work(c) for c in closures))
        for row in nav["alternatives"]:
            local = pairs(row["additionalActions"])
            assert not shared & local
            assert shared | local == expected_work(row["dependencyRefs"])
        assert observed["goalNavigation"]["proofAcceptanceEstablished"] is False
        assert observed["automaticRetryAdmissible"] is False


def test_frozen_goal_navigation_comparison_distinguishes_navigation_from_effect():
    from ordivon_composition.effect_reconciliation_r1 import compare_execution_effect_navigation

    old = gateway_observation()
    new = dict(
        old,
        terminal=True,
        state="succeeded",
        delivery_disposition="committed",
        recovery_required=False,
        execution_disposition="succeeded",
        exit_code=0,
    )
    inputs = dict(
        expected_operation_ref=OP,
        proof_graph=graph(),
        goal_alternatives=[["proof:consumer"], ["proof:media"]],
    )
    same = compare_execution_effect_navigation(
        previous_observation=old, observation=dict(old, exit_code=7), **inputs
    )
    assert same["navigationComparison"]["standing"] == "UNCHANGED_NAVIGATION"
    changed = compare_execution_effect_navigation(
        previous_observation=old, observation=new, **inputs
    )
    assert changed["navigationComparison"]["standing"] == "CHANGED_NAVIGATION"
    assert changed["recommendedNextRead"] == "VERIFY_DOMAIN_EFFECT_WITH_OWNER"
    for result in (same, changed):
        assert result["navigationComparison"]["goalProgressEstablished"] is False
        assert result["navigationComparison"]["domainAcceptanceEstablished"] is False
        assert result["navigationComparison"]["effectAuthorityGranted"] is False
        assert result["providerEffectEstablished"] is False
        assert result["automaticRetryAdmissible"] is False
    with pytest.raises(CircuitContractError):
        compare_execution_effect_navigation(
            previous_observation=dict(old, operation_ref=OP + "-other"), observation=new, **inputs
        )


def test_actions_keep_both_causes_for_one_reference_and_factor_shared_work():
    g = graph(indexed=False)
    g["obligations"][0].update(dependsOn=["proof:write"], dependenciesComplete=False)
    nav = qualify([["proof:consumer"], ["proof:media"]], g)["goalNavigation"]
    assert nav["commonActions"] == [
        {
            "kind": "UNINDEXED_REFERENCE",
            "nextAction": "QUALIFY_REFERENCE_MEMBERSHIP",
            "refs": [EFFECT],
        }
    ]
    by_goal = {r["goalRefs"][0]: r["additionalActions"] for r in nav["alternatives"]}
    assert by_goal["proof:media"] == []
    assert by_goal["proof:consumer"] == [
        {
            "kind": "DEPENDENCY_READSET_INCOMPLETE",
            "nextAction": "QUALIFY_DEPENDENCY_READSET",
            "refs": ["proof:write"],
        },
        {
            "kind": "RECURSIVE_ASSUMPTION",
            "nextAction": "DISCHARGE_RECURSIVE_OBLIGATIONS",
            "refs": ["proof:write"],
        },
    ]
    assert nav["proofAcceptanceEstablished"] is False
