from itertools import product

import pytest

from ordivon_composition import CircuitContractError, canonical_digest, project_operation

OP = "sample:op42"
LEFT, RIGHT, OTHER = (f"effect:{OP}:{role}" for role in ("first", "second", "extra"))
EFFECTS = {key: canonical_digest({"effectRef": key}) for key in (LEFT, RIGHT)}
DIFFERENT = canonical_digest({"effectRef": OTHER})


def project(**kwargs):
    args = dict(
        operation_ref=OP,
        expected_operation_ref=OP,
        effects=EFFECTS,
        observed=EFFECTS,
        goal_refs=[LEFT],
    )
    return project_operation(**(args | kwargs))


@pytest.mark.parametrize("a,b", list(product(("absent", "none", "conflict", "match"), repeat=2)))
def test_complete_observed_pair_matrix_including_sibling_outside_goal(a, b):
    states = {LEFT: a, RIGHT: b}
    observed = {
        ref: {"none": None, "conflict": DIFFERENT, "match": EFFECTS[ref]}[state]
        for ref, state in states.items()
        if state != "absent"
    }
    p = project(observed=observed)
    missing = [ref for ref, s in states.items() if s in ("none", "absent")]
    conflicts = [ref for ref, s in states.items() if s == "conflict"]
    assert p["missingEvidence"] == missing
    assert p["conflictingEvidence"] == conflicts
    assert p["proposalStanding"] == (
        "CONFLICTING" if conflicts else "MISSING" if missing else "MATCHED"
    )
    assert p["automaticRetryAdmissible"] is p["domainAcceptanceEstablished"] is False
    assert p["executionAuthorityGranted"] is p["proofReuseAdmissible"] is False
    assert p["goalNavigation"]["proofAcceptanceEstablished"] is False
    actions = p["availableActions"]
    assert actions == [
        {
            "operationRef": OP,
            "effectRef": ref,
            "effect": "READ",
            "kind": "OBSERVE_WITH_OWNER" if ref in missing else "RECONCILE_WITH_OWNER",
        }
        for ref in sorted(missing + conflicts)
    ]
    goals = p["goalNavigation"]["alternatives"][0]
    assert bool(goals["unresolvedObligationRefs"]) == bool(actions)


def test_non_declared_effect_is_conservative_even_if_goals_match():
    p = project(observed=EFFECTS | {OTHER: DIFFERENT})
    assert p["proposalStanding"] == "CONFLICTING"
    assert p["conflictingEvidence"] == [OTHER]
    assert p["availableActions"][0]["effectRef"] == OTHER
    assert OTHER in p["goalNavigation"]["alternatives"][0]["unresolvedCauseRefs"]


def test_binding_canonical_across_order_but_changes_with_witness():
    a = project(goal_refs=[LEFT, RIGHT])
    b = project(effects=dict(reversed(EFFECTS.items())), goal_refs=[RIGHT, LEFT])
    assert a == b
    assert project(effects={**EFFECTS, RIGHT: DIFFERENT})["contractDigest"] != a["contractDigest"]
    assert project(goal_refs=[LEFT, RIGHT], observed={})["contractDigest"] == a["contractDigest"]


@pytest.mark.parametrize(
    "params",
    [
        dict(operation_ref="sample:else"),
        dict(expected_operation_ref="sample:else"),
        dict(operation_ref=None, expected_operation_ref=None),
        dict(effects={}),
        dict(observed=[]),
        dict(goal_refs=[]),
        dict(goal_refs=[LEFT, LEFT]),
        dict(goal_refs=[OTHER]),
        dict(observed={LEFT: True}),
        dict(observed={LEFT: EFFECTS[LEFT] + "\n"}),
        dict(observed={f"{LEFT}:other": None}),
        dict(observed={"effect:sample:op420:first": DIFFERENT}),
        dict(effects={LEFT: None}),
        dict(effects={LEFT: EFFECTS[LEFT] + "\n"}),
        dict(effects={"effect:sample:op42X:first": DIFFERENT}),
    ],
)
def test_foreign_bindings_and_ill_formed_claims_are_not_evidence(params):
    with pytest.raises(CircuitContractError):
        project(**params)
