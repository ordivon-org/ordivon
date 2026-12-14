import json
import subprocess
import sys
from copy import deepcopy
from itertools import combinations

import pytest
from jsonschema import Draft202012Validator

from ordivon_composition import CircuitContractError, canonical_digest
from ordivon_composition.claim_explanation import explain_claim


def sample(facts, cost=1, generation=1, effects=None):
    binding = dict(owner="local", operation="get", subject="work", source="tree", context="run")
    row = dict(
        kind="ordivon.interface-readback",
        schemaVersion=1,
        binding=binding,
        effects=effects or ["read"],
        facts=facts,
        values={"createdAtMs": generation},
    )
    binding["sample"] = canonical_digest(row)
    return dict(
        observation=row, expectation=dict(binding=dict(binding), requires=sorted(facts)), cost=cost
    )


def request():
    return dict(
        goal="G",
        samples=[
            sample({"P": "supported"}, 2),
            sample({"Q": "supported"}, 2),
            sample({"P": "supported", "Q": "supported"}, 3),
        ],
        rules=[
            {"id": "combine", "when": ["P", "Q"], "then": "G"},
            {"id": "back", "when": ["H"], "then": "G"},
            {"id": "forth", "when": ["G"], "then": "H"},
        ],
    )


def ids(q):
    return [s["expectation"]["binding"]["sample"] for s in q["samples"]]


def test_explanation_uses_exact_joint_cost_and_preserves_alternatives():
    q = request()
    a, b, c = ids(q)
    out = explain_claim(q)
    assert out["standing"] == "supported"
    assert out["why"] == {"cost": 3, "samples": [c]}
    assert out["alternativeCount"] == 2
    assert out["dependents"] == ["H"]
    assert not any(
        out[k]
        for k in (
            "authorityGranted",
            "automaticRetryAdmissible",
            "domainAcceptanceEstablished",
            "currentnessEstablished",
            "proofReuseAdmissible",
        )
    )
    out = explain_claim({**q, "withdraw": [c]})
    assert out["whatIf"]["why"] == {"cost": 4, "samples": sorted([a, b])}
    assert out["whatIf"]["standing"] == "supported"
    assert explain_claim({**q, "disable": ["combine"]})["whatIf"]["standing"] == "unknown"


def test_counterevidence_precedes_minimization_and_does_not_poison_independent_routes():
    q = request()
    q["samples"].append(sample({"P": "refuted"}, 9))
    conflict = explain_claim({**q, "goal": "P"})
    assert conflict["standing"] == "conflict" and conflict["why"] is None
    assert conflict["counterevidence"]["P"] == [ids(q)[-1]]
    assert explain_claim(q)["standing"] == "unknown"
    q["samples"].append(sample({"G": "supported"}, 5))
    assert explain_claim(q)["why"]["cost"] == 5
    q["samples"].append(sample({"G": "refuted"}, 6))
    assert explain_claim(q)["standing"] == "conflict"
    q["withdraw"] = [ids(q)[-1]]
    assert explain_claim(q)["whatIf"]["standing"] == "supported"


def test_incremental_matches_clean_evaluation_even_for_cycles_and_negatives():
    q = request()
    q["samples"] += [sample({"Q": "refuted"}), sample({"X": "supported"})]
    q["rules"].append({"id": "extra", "when": ["X"], "then": "Y"})
    for k in range(1, 6):
        for removed in combinations(ids(q), k):
            out = explain_claim({**q, "withdraw": list(removed)})
            fresh = explain_claim(
                {
                    **q,
                    "samples": [
                        s for s, i in zip(q["samples"], ids(q), strict=True) if i not in removed
                    ],
                }
            )
            assert out["whatIf"]["standing"] == fresh["standing"]
            assert out["whatIf"]["why"] == fresh["why"]
            assert out["whatIf"]["alternativeCount"] == fresh["alternativeCount"]
            if ids(q)[-1] not in removed:
                assert "Y" not in out["whatIf"]["recomputed"]


def test_incomplete_evidence_and_transfer_never_grant_a_claim():
    for status in ["unknown", "stale", "unsupported", "refuted", "conflict"]:
        q = dict(goal="P", samples=[sample({"P": status})], rules=[])
        out = explain_claim(q)
        assert out["why"] is None and out["remaining"]
    q = request()
    q["transfers"] = [{"from": "G", "to": "other.domain", "requires": ["equivalence", "holdout"]}]
    assert explain_claim(q)["transfers"][0]["standing"] == "hypothesis"
    assert explain_claim({**q, "goal": "other.domain"})["standing"] == "unknown"


def test_reject_unbound_cross_generation_and_non_read_only_samples():
    q = request()
    bad = deepcopy(q["samples"][0])
    bad["expectation"]["binding"]["subject"] = "other"
    for change in (
        bad,
        sample({"P": "supported"}, generation=2),
        sample({"P": "supported"}, effects=["read", "reconcile"]),
        q["samples"][0],
        sample({"R": "supported"}, cost=True),
    ):
        with pytest.raises(CircuitContractError):
            explain_claim({**q, "samples": [*q["samples"], change]})
    for change in (
        {"authorityGranted": True},
        {"disable": ["missing"]},
        {"withdraw": ["not-bound"]},
        {"rules": [{"id": "free", "when": [], "then": "G"}]},
    ):
        with pytest.raises(CircuitContractError):
            explain_claim({**q, **change})


def test_cli_schema_and_strict_json(tmp_path):
    cmd = [sys.executable, "-m", "ordivon_composition.cognitive_circuit_r1"]
    schema = json.loads(subprocess.check_output([*cmd, "claim-schema"]))
    Draft202012Validator.check_schema(schema)
    q = request()
    Draft202012Validator(schema).validate(q)
    streamed = subprocess.check_output(
        [*cmd, "explain-claim", "-"], input=json.dumps(q).encode(), cwd=tmp_path
    )
    assert json.loads(streamed) == explain_claim(q)
    path = tmp_path / "q.json"
    path.write_text(json.dumps(q))
    assert json.loads(subprocess.check_output([*cmd, "explain-claim", str(path)])) == explain_claim(
        q
    )
    path.write_text('{"goal":"duplicate",' + json.dumps(q)[1:])
    bad = subprocess.run([*cmd, "explain-claim", str(path)], capture_output=True)
    assert bad.returncode == 2 and json.loads(bad.stdout)["error"] == "INVALID_CLAIM"


def test_restore_blocked_rule_without_cached_premise():
    q = dict(
        goal="G",
        samples=[sample({"G": "refuted"})],
        rules=[dict(id="make", when=["missing"], then="G")],
    )
    restored = explain_claim({**q, "withdraw": ids(q)})["whatIf"]
    assert restored["standing"] == "unknown"
    assert restored["remaining"][-1]["predicate"] == "missing"


def test_expected_predicates_are_the_only_positive_roots():
    q = dict(goal="P", samples=[sample({"P": "supported", "X": "unknown"})], rules=[])
    q["samples"][0]["expectation"]["requires"] = ["X"]
    out = explain_claim(q)
    assert out["standing"] == "unknown"
    assert out["receipts"][ids(q)[0]]["unmet"] == {"X": "unknown"}


def test_explain_only_selected_derivation_and_keep_alternate_gap_optional():
    q = request()
    q["rules"].append(dict(id="different", when=["K"], then="G"))
    out = explain_claim(q)
    assert out["remaining"] == []
    assert [step["id"] for step in out["how"]] == ["combine"]
    assert out["alternativeGaps"] == ["K"]


def test_reject_identity_change_even_when_false_and_zero_compare_equal():
    q = request()
    q["samples"][0] = sample({"P": "supported"}, generation=False)
    q["samples"][1] = sample({"Q": "supported"}, generation=0)
    q["samples"].pop()
    with pytest.raises(CircuitContractError):
        explain_claim(q)


@pytest.mark.parametrize(
    "observed,want",
    [
        ("refuted", "supported"),
        ("supported", "refuted"),
        ("conflict", "conflict"),
        ("unknown", "unknown"),
        ("stale", "unknown"),
        ("unsupported", "unknown"),
        (None, "unknown"),
    ],
)
def test_negative_goal_needs_observed_refutation(observed, want):
    facts = {"complete": "supported"}
    if observed:
        facts["truncated"] = observed
    row = sample(facts)
    row["expectation"]["requires"] = ["truncated"]
    q = dict(goal="truncated", polarities={"truncated": "refuted"}, samples=[row], rules=[])
    out = explain_claim(q)
    assert out["standing"] == want
    assert out["polarities"] == q["polarities"]
    receipt = out["receipts"][ids(q)[0]]
    assert receipt["unmet"] == (
        {}
        if want == "supported"
        else {"truncated": "refuted" if observed == "supported" else observed or "unknown"}
    )
    assert receipt["observed"] == {"truncated": observed or "unknown"}


def test_negative_evidence_retraction_and_conflicting_alternate():
    q = dict(
        goal="clean",
        samples=[sample({"dirty": "refuted"}), sample({"dirty": "supported"})],
        rules=[dict(id="negative", when=["dirty"], then="clean")],
        polarities={"dirty": "refuted"},
    )
    a, b = ids(q)
    q["samples"][1]["expectation"]["requires"] = ["other"]
    out = explain_claim({**q, "withdraw": [b]})
    assert out["standing"] == "unknown" and out["counterevidence"] == {"dirty": [b]}
    assert out["whatIf"]["why"] == {"samples": [a], "cost": 1}
    assert out["whatIf"]["basis"] == "declared_rule"
    with pytest.raises(CircuitContractError):
        explain_claim({**q, "polarities": {"typo": "refuted"}})


def test_transfer_has_explicit_local_basis_and_no_target_acceptance():
    q = request()
    q.update(transfers=[{"from": "G", "to": "Target", "requires": ["X"]}], disable=["combine"])
    out = explain_claim(q)
    assert out["transfers"][0]["sourceStanding"] == "supported"
    assert out["transfers"][0]["sourceWitness"] == out["why"]
    assert out["whatIf"]["transfers"][0]["sourceStanding"] == "unknown"
    assert out["whatIf"]["transfers"][0]["sourceWitness"] is None
    assert out["transfers"][0]["targetAcceptanceEstablished"] is False
