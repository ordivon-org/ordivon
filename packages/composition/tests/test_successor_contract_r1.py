from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest

from ordivon_composition import (
    CircuitContractError,
    canonical_digest,
    compile_successor_contract,
    evaluate_successor_gates,
    validate_successor_contract,
)


def _digest(label: str) -> str:
    return canonical_digest({"fixture": label})


def valid_contract() -> dict:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.successor-contract",
        "contractId": "successor:harness-rsi-r1",
        "selfBoundaryRef": {
            "id": "self:ordivon-harness",
            "digest": _digest("self-boundary"),
        },
        "predecessorRef": {
            "id": "system:harness-predecessor",
            "digest": _digest("predecessor"),
        },
        "candidateRef": {
            "id": "system:harness-candidate",
            "digest": _digest("candidate"),
        },
        "objectiveRef": {
            "id": "objective:improve-discovery",
            "digest": _digest("objective"),
        },
        "improvementProcessRef": {
            "id": "improvement-process:rsi-p5",
            "digest": _digest("process"),
        },
        "changeTargets": ["harness", "improvement-mechanism"],
        "evaluationGrounding": {
            "mode": "EXTERNALLY_ANCHORED",
            "anchors": [
                {
                    "id": "anchor:hidden-heldout",
                    "ownerId": "study:rsi",
                    "ref": "benchmark:hidden-heldout-v1",
                    "digest": _digest("hidden-heldout"),
                    "relation": "EXTERNAL_TO_CANDIDATE",
                }
            ],
        },
        "promotionPolicyRef": {
            "id": "policy:source-promotion-r1",
            "digest": _digest("promotion-policy"),
        },
        "gateRequirements": [
            {
                "id": "gate:heldout-transfer",
                "verifierOwnerId": "study:rsi",
                "supportScope": "held-out transfer under the frozen evaluation anchor only",
                "required": True,
                "anchorRefIds": ["anchor:hidden-heldout"],
            }
        ],
        "unresolvedAssumptions": [],
        "nonClaims": [
            "Mechanical closure is not promotion authority.",
            "Held-out transfer is not global intelligence improvement.",
        ],
    }


def gate_result(contract: dict, standing: str = "SATISFIED") -> dict:
    compiled = compile_successor_contract(contract)
    return {
        "schemaVersion": 1,
        "kind": "ordivon.successor-gate-result",
        "contractId": contract["contractId"],
        "contractDigest": compiled["contractDigest"],
        "gateId": "gate:heldout-transfer",
        "verifierOwnerId": "study:rsi",
        "standing": standing,
        "anchorRefIds": ["anchor:hidden-heldout"],
        "evidenceRefs": [] if standing == "UNKNOWN" else ["evidence:heldout-r1"],
        "supportScope": "held-out transfer under the frozen evaluation anchor only",
        "nonClaims": ["This verifier does not grant promotion authority."],
    }


def test_compile_is_deterministic_and_marks_recursive_mechanism_change() -> None:
    contract = valid_contract()
    first = compile_successor_contract(contract)
    second = compile_successor_contract(copy.deepcopy(contract))

    assert first == second
    assert first["recursionClass"] == "IMPROVEMENT_MECHANISM_IN_CHANGE_SET"
    assert first["evaluationGroundingMode"] == "EXTERNALLY_ANCHORED"
    assert first["externallyGrounded"] is True
    assert "grants no candidate-generation" in first["authorityBoundary"]


def test_candidate_must_differ_from_predecessor() -> None:
    contract = valid_contract()
    contract["candidateRef"] = copy.deepcopy(contract["predecessorRef"])

    with pytest.raises(CircuitContractError, match="must differ"):
        validate_successor_contract(contract)


def test_external_grounding_rejects_candidate_owned_anchor() -> None:
    contract = valid_contract()
    contract["evaluationGrounding"]["anchors"][0]["relation"] = "CANDIDATE_OWNED"

    with pytest.raises(CircuitContractError, match="cannot contain candidate-owned"):
        validate_successor_contract(contract)


def test_mixed_grounding_requires_both_anchor_relations() -> None:
    contract = valid_contract()
    contract["evaluationGrounding"]["mode"] = "MIXED"

    with pytest.raises(CircuitContractError, match="requires both"):
        validate_successor_contract(contract)


def test_unknown_gate_anchor_fails_closed() -> None:
    contract = valid_contract()
    contract["gateRequirements"][0]["anchorRefIds"] = ["anchor:missing"]

    with pytest.raises(CircuitContractError, match="unknown evaluation anchors"):
        validate_successor_contract(contract)


def test_reported_satisfied_gate_is_not_a_verified_proof_or_promotion() -> None:
    contract = valid_contract()
    projection = evaluate_successor_gates(contract, [gate_result(contract)])

    assert projection["standing"] == "SUCCESSOR_GATES_REPORTED_SATISFIED"
    assert projection["mechanicalSuccessorClosure"] is False
    assert projection["declaredGateClosure"] is True
    assert projection["evidenceVerificationStanding"] == "UNKNOWN"
    assert projection["promotionAuthorityEstablished"] is False
    assert projection["domainImprovementEstablished"] is False


def test_unknown_missing_or_unresolved_gate_keeps_successor_open() -> None:
    contract = valid_contract()

    missing = evaluate_successor_gates(contract, [])
    assert missing["standing"] == "SUCCESSOR_GATES_OPEN"
    assert missing["missingGateIds"] == ["gate:heldout-transfer"]

    unknown = evaluate_successor_gates(contract, [gate_result(contract, "UNKNOWN")])
    assert unknown["standing"] == "SUCCESSOR_GATES_OPEN"
    assert unknown["unknownGateIds"] == ["gate:heldout-transfer"]

    contract_with_assumption = valid_contract()
    contract_with_assumption["unresolvedAssumptions"] = ["Cross-model transfer remains unknown."]
    result = gate_result(contract_with_assumption)
    unresolved = evaluate_successor_gates(contract_with_assumption, [result])
    assert unresolved["standing"] == "SUCCESSOR_GATES_OPEN"
    assert unresolved["mechanicalSuccessorClosure"] is False


def test_unsatisfied_gate_fails_successor_closure() -> None:
    contract = valid_contract()
    projection = evaluate_successor_gates(
        contract,
        [gate_result(contract, "UNSATISFIED")],
    )
    assert projection["standing"] == "SUCCESSOR_GATES_REPORTED_UNSATISFIED"
    assert projection["mechanicalSuccessorClosure"] is False


def test_stale_gate_digest_and_anchor_mismatch_fail_closed() -> None:
    contract = valid_contract()
    stale = gate_result(contract)
    stale["contractDigest"] = _digest("stale")

    with pytest.raises(CircuitContractError, match="stale/different"):
        evaluate_successor_gates(contract, [stale])

    wrong_anchor = gate_result(contract)
    wrong_anchor["anchorRefIds"] = ["anchor:other"]
    with pytest.raises(CircuitContractError, match="evaluation anchor mismatch"):
        evaluate_successor_gates(contract, [wrong_anchor])


def test_optional_only_successor_gates_never_claim_vacuous_mechanical_closure() -> None:
    # A self-referential successor may be described with no required Gate.
    # An empty set of verified obligations is not a proof of improvement.
    contract = valid_contract()
    contract["evaluationGrounding"] = {
        "mode": "SELF_REFERENTIAL",
        "anchors": [
            {
                "id": "anchor:self-judge",
                "ownerId": "system:harness-candidate",
                "ref": "judge:self-v1",
                "digest": _digest("self-judge"),
                "relation": "CANDIDATE_OWNED",
            }
        ],
    }
    contract["gateRequirements"][0]["anchorRefIds"] = ["anchor:self-judge"]
    contract["gateRequirements"][0]["required"] = False

    no_observations = evaluate_successor_gates(contract, [])
    assert no_observations["requiredGateIds"] == []
    assert no_observations["standing"] == "SUCCESSOR_GATES_OPEN"
    assert no_observations["mechanicalSuccessorClosure"] is False

    optional_evidence = gate_result(contract)
    optional_evidence["anchorRefIds"] = ["anchor:self-judge"]
    observed_optional = evaluate_successor_gates(contract, [optional_evidence])
    assert observed_optional["standing"] == "SUCCESSOR_GATES_OPEN"
    assert observed_optional["mechanicalSuccessorClosure"] is False
    assert observed_optional["promotionAuthorityEstablished"] is False
    assert observed_optional["domainImprovementEstablished"] is False


def test_self_referential_contract_is_descriptive_not_externally_grounded() -> None:
    contract = valid_contract()
    contract["evaluationGrounding"] = {
        "mode": "SELF_REFERENTIAL",
        "anchors": [
            {
                "id": "anchor:self-judge",
                "ownerId": "system:harness-candidate",
                "ref": "judge:self-v1",
                "digest": _digest("self-judge"),
                "relation": "CANDIDATE_OWNED",
            }
        ],
    }
    contract["gateRequirements"][0]["anchorRefIds"] = ["anchor:self-judge"]

    compiled = compile_successor_contract(contract)
    assert compiled["evaluationGroundingMode"] == "SELF_REFERENTIAL"
    assert compiled["externallyGrounded"] is False


@pytest.mark.parametrize("mode", ["EXTERNALLY_ANCHORED", "MIXED"])
def test_external_anchor_owner_cannot_be_the_candidate_being_evaluated(mode: str) -> None:
    """R2.1 independent evaluator: explicit self ownership contradicts external tag.

    This is only a necessary consistency condition on caller-supplied source,
    not a proof that another declared owner is genuinely independent.
    """
    contract = valid_contract()
    external = contract["evaluationGrounding"]["anchors"][0]
    external["ownerId"] = contract["candidateRef"]["id"]
    contract["evaluationGrounding"]["mode"] = mode
    if mode == "MIXED":
        contract["evaluationGrounding"]["anchors"].append(
            {
                "id": "anchor:candidate-owned",
                "ownerId": contract["candidateRef"]["id"],
                "ref": "report:candidate-own-judge",
                "digest": _digest("candidate-own-judge"),
                "relation": "CANDIDATE_OWNED",
            }
        )
    with pytest.raises(CircuitContractError, match="external evaluation anchor owned by candidate"):
        compile_successor_contract(contract)


def test_candidate_owned_anchor_and_distinct_external_anchor_still_admit_mixed_mode() -> None:
    """Avoid overconstraining R2.1 valid mixed/source-only evaluation models."""
    contract = valid_contract()
    contract["evaluationGrounding"]["mode"] = "MIXED"
    contract["evaluationGrounding"]["anchors"].append(
        {
            "id": "anchor:candidate-owned",
            "ownerId": contract["candidateRef"]["id"],
            "ref": "report:candidate-own-judge",
            "digest": _digest("candidate-own-judge"),
            "relation": "CANDIDATE_OWNED",
        }
    )
    result = compile_successor_contract(contract)
    assert result["externallyGrounded"] is True
    assert result["evaluationGroundingMode"] == "MIXED"


def test_self_referential_candidate_owned_anchor_remains_valid_but_not_external() -> None:
    contract = valid_contract()
    contract["evaluationGrounding"] = {
        "mode": "SELF_REFERENTIAL",
        "anchors": [
            {
                "id": "anchor:owned",
                "ownerId": contract["candidateRef"]["id"],
                "ref": "report:candidate-own-judge",
                "digest": _digest("self-judge"),
                "relation": "CANDIDATE_OWNED",
            }
        ],
    }
    contract["gateRequirements"][0]["anchorRefIds"] = ["anchor:owned"]
    result = compile_successor_contract(contract)
    assert result["externallyGrounded"] is False
    assert result["evaluationGroundingMode"] == "SELF_REFERENTIAL"


@pytest.mark.parametrize("command", ["compile", "verify-gates"])
def test_native_successor_cli_refuses_selfowned_external_claim(tmp_path, command: str) -> None:
    """Both real consumer entrypoints must reject the same forged source claim."""
    contract = valid_contract()
    # A pre-existing gate receipt cannot authorize a now-contradictory source.
    previous_gate = gate_result(contract) if command == "verify-gates" else None
    contract["evaluationGrounding"]["anchors"][0]["ownerId"] = contract["candidateRef"]["id"]
    contract_file = tmp_path / "successor.json"
    contract_file.write_text(json.dumps(contract), encoding="utf-8")
    args = [
        sys.executable,
        "-m",
        "ordivon_composition.successor_contract_r1",
        command,
        str(contract_file),
    ]
    if command == "verify-gates":
        result_file = tmp_path / "gate.json"
        result_file.write_text(json.dumps(previous_gate), encoding="utf-8")
        args.append(str(result_file))
    result = subprocess.run(args, text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "external evaluation anchor owned by candidate" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


def test_unverified_caller_authored_gate_cannot_become_verified_closure() -> None:
    """A perfectly shaped, invented evidence ref is not a verifier receipt."""
    contract = valid_contract()
    invented = gate_result(contract)
    invented["evidenceRefs"] = ["evidence:invented-without-real-verifier"]
    projection = evaluate_successor_gates(contract, [invented])

    assert projection["declaredGateClosure"] is True
    assert projection["evidenceVerificationStanding"] == "UNKNOWN"
    assert projection["standing"] == "SUCCESSOR_GATES_REPORTED_SATISFIED"
    assert projection["mechanicalSuccessorClosure"] is False
    assert projection["promotionAuthorityEstablished"] is False


def test_successor_binds_named_verifier_bytes_and_retains_independent_anchors() -> None:
    contract = valid_contract()
    gate = contract["gateRequirements"][0]
    del gate["verifierOwnerId"]
    ref = {"id": "verifier:heldout", "digest": _digest("transfer")}
    gate["verifierRef"] = ref
    result = gate_result(contract)
    with pytest.raises(CircuitContractError, match="mismatch"):
        evaluate_successor_gates(contract, [result])
    del result["verifierOwnerId"]
    result["verifierRef"] = dict(ref)
    projected = evaluate_successor_gates(contract, [result])
    assert projected["declaredGateClosure"] is True
    assert projected["mechanicalSuccessorClosure"] is False
    result["verifierRef"]["digest"] = _digest("different")
    with pytest.raises(CircuitContractError, match="reference mismatch"):
        evaluate_successor_gates(contract, [result])
    contract["evaluationGrounding"]["anchors"][0]["ownerId"] = contract["candidateRef"]["id"]
    with pytest.raises(CircuitContractError, match="owned by candidate"):
        validate_successor_contract(contract)
