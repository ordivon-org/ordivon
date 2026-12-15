#!/usr/bin/env python3
"""Task-local Successor Contract R1 mechanics.

This module binds one exact predecessor to one exact candidate successor and
summarizes caller-supplied succession-gate reports. It deliberately does not generate
candidates, choose objectives, define domain metrics, grant promotion authority,
write Git/release state, or declare that a candidate is globally better.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .cognitive_circuit_r1 import (
    CircuitContractError,
    _load_json,
    _unique_index,
    _validate_schema,
    canonical_digest,
)
from .json_evidence import (
    JSON_INPUT_HELP,
    add_schema_command,
    json_operand,
    parse_json_args,
    print_schema,
)
from .verifier_identity import check_verifier

ROOT = Path(__file__).resolve().parent
CONTRACT_SCHEMA = ROOT / "schemas" / "successor-contract-v1.schema.json"
GATE_SCHEMA = ROOT / "schemas" / "successor-gate-result-v1.schema.json"


def _derived_recursion_class(change_targets: list[str]) -> str:
    targets = set(change_targets)
    if "improvement-mechanism" in targets:
        return "IMPROVEMENT_MECHANISM_IN_CHANGE_SET"
    if "evaluator" in targets:
        return "EVALUATOR_IN_CHANGE_SET"
    return "PERSISTENT_SELF_CHANGE_NO_MECHANISM_RECURSION"


def validate_successor_contract(value: dict[str, Any]) -> None:
    _validate_schema(value, CONTRACT_SCHEMA, "successor contract")

    if value["predecessorRef"] == value["candidateRef"]:
        raise CircuitContractError("predecessorRef and candidateRef must differ")

    anchors = _unique_index(value["evaluationGrounding"]["anchors"], "evaluation anchor")
    gates = _unique_index(value["gateRequirements"], "successor gate requirement")

    anchor_ids = set(anchors)
    external_anchor_ids = {
        anchor_id
        for anchor_id, anchor in anchors.items()
        if anchor["relation"] == "EXTERNAL_TO_CANDIDATE"
    }
    candidate_owned_anchor_ids = anchor_ids - external_anchor_ids

    # Necessary R2.1 separation, not proof of independently controlled
    # evidence: a candidate cannot be named as its OWN supposedly external
    # evaluator. The distinct-ID case remains a caller declaration and does
    # not certify owner authenticity, hidden control or domain improvement.
    candidate_id = value["candidateRef"]["id"]
    for anchor in anchors.values():
        if anchor["relation"] == "EXTERNAL_TO_CANDIDATE" and anchor["ownerId"] == candidate_id:
            raise CircuitContractError(
                f"external evaluation anchor owned by candidate: {anchor['id']}"
            )

    for gate_id, gate in gates.items():
        missing = sorted(set(gate["anchorRefIds"]) - anchor_ids)
        if missing:
            raise CircuitContractError(
                f"gate {gate_id} references unknown evaluation anchors: {missing}"
            )

    mode = value["evaluationGrounding"]["mode"]
    referenced_by_required = set()
    for gate in gates.values():
        if gate["required"]:
            referenced_by_required.update(gate["anchorRefIds"])

    if mode == "EXTERNALLY_ANCHORED":
        if candidate_owned_anchor_ids:
            raise CircuitContractError(
                "EXTERNALLY_ANCHORED evaluation cannot contain candidate-owned anchors"
            )
        if not referenced_by_required.intersection(external_anchor_ids):
            raise CircuitContractError(
                "EXTERNALLY_ANCHORED evaluation requires a required gate bound to an external anchor"
            )
    elif mode == "MIXED":
        if not external_anchor_ids or not candidate_owned_anchor_ids:
            raise CircuitContractError(
                "MIXED evaluation requires both external and candidate-owned anchors"
            )
        if not referenced_by_required.intersection(external_anchor_ids):
            raise CircuitContractError(
                "MIXED evaluation requires a required gate bound to an external anchor"
            )
    else:
        if external_anchor_ids:
            raise CircuitContractError(
                "SELF_REFERENTIAL evaluation cannot contain external anchors"
            )


def compile_successor_contract(value: dict[str, Any]) -> dict[str, Any]:
    validate_successor_contract(value)
    contract_digest = canonical_digest(value)
    anchors = value["evaluationGrounding"]["anchors"]
    required_gate_ids = sorted(gate["id"] for gate in value["gateRequirements"] if gate["required"])
    projection: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.successor-contract-compiled",
        "truthRole": "task-local-non-authoritative-succession-projection",
        "contractId": value["contractId"],
        "contractDigest": contract_digest,
        "selfBoundaryRef": value["selfBoundaryRef"],
        "predecessorRef": value["predecessorRef"],
        "candidateRef": value["candidateRef"],
        "objectiveRef": value["objectiveRef"],
        "improvementProcessRef": value["improvementProcessRef"],
        "changeTargets": sorted(value["changeTargets"]),
        "recursionClass": _derived_recursion_class(value["changeTargets"]),
        "evaluationGroundingMode": value["evaluationGrounding"]["mode"],
        "externallyGrounded": any(
            anchor["relation"] == "EXTERNAL_TO_CANDIDATE" for anchor in anchors
        ),
        "evaluationAnchorIds": sorted(anchor["id"] for anchor in anchors),
        "promotionPolicyRef": value["promotionPolicyRef"],
        "requiredGateIds": required_gate_ids,
        "unresolvedAssumptions": sorted(value["unresolvedAssumptions"]),
        "authorityBoundary": (
            "This projection grants no candidate-generation, evaluation, mutation, "
            "promotion, deployment, Git, release, or domain-verdict authority."
        ),
    }
    projection["compiledDigest"] = canonical_digest(projection)
    return projection


def validate_successor_gate_result(
    contract: dict[str, Any],
    compiled: dict[str, Any],
    result: dict[str, Any],
) -> None:
    _validate_schema(result, GATE_SCHEMA, "successor gate result")

    if result["contractId"] != contract["contractId"]:
        raise CircuitContractError(f"gate {result['gateId']} binds a different contractId")
    if result["contractDigest"] != compiled["contractDigest"]:
        raise CircuitContractError(
            f"gate {result['gateId']} binds a stale/different successor contract digest"
        )

    gates = {gate["id"]: gate for gate in contract["gateRequirements"]}
    gate = gates.get(result["gateId"])
    if gate is None:
        raise CircuitContractError(f"unknown successor gate result: {result['gateId']}")
    check_verifier(gate, result, f"gate {result['gateId']} verifier")
    if result["supportScope"] != gate["supportScope"]:
        raise CircuitContractError(f"gate {result['gateId']} support scope mismatch")
    if set(result["anchorRefIds"]) != set(gate["anchorRefIds"]):
        raise CircuitContractError(f"gate {result['gateId']} evaluation anchor mismatch")


def evaluate_successor_gates(
    contract: dict[str, Any],
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    compiled = compile_successor_contract(contract)
    by_gate: dict[str, dict[str, Any]] = {}
    for result in results:
        validate_successor_gate_result(contract, compiled, result)
        gate_id = result["gateId"]
        if gate_id in by_gate:
            raise CircuitContractError(f"duplicate successor gate result: {gate_id}")
        by_gate[gate_id] = result

    required = {gate["id"]: gate for gate in contract["gateRequirements"] if gate["required"]}
    missing = sorted(set(required) - set(by_gate))
    unsatisfied = sorted(
        gate_id
        for gate_id in required
        if gate_id in by_gate and by_gate[gate_id]["standing"] == "UNSATISFIED"
    )
    unknown = sorted(
        gate_id
        for gate_id in required
        if gate_id in by_gate and by_gate[gate_id]["standing"] == "UNKNOWN"
    )
    satisfied = sorted(
        gate_id
        for gate_id in required
        if gate_id in by_gate and by_gate[gate_id]["standing"] == "SATISFIED"
    )
    unresolved = sorted(contract["unresolvedAssumptions"])

    if unsatisfied:
        standing = "SUCCESSOR_GATES_REPORTED_UNSATISFIED"
    elif not required or missing or unknown or unresolved:
        # Zero required Gates is an empty proof obligation, not verified
        # successor closure. Preserve the contract as descriptive/open.
        standing = "SUCCESSOR_GATES_OPEN"
    else:
        standing = "SUCCESSOR_GATES_REPORTED_SATISFIED"

    projection: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.successor-gate-projection",
        "truthRole": "bounded-succession-gate-projection-not-promotion-verdict",
        "contractId": contract["contractId"],
        "contractDigest": compiled["contractDigest"],
        "predecessorRef": contract["predecessorRef"],
        "candidateRef": contract["candidateRef"],
        "standing": standing,
        "recursionClass": compiled["recursionClass"],
        "evaluationGroundingMode": compiled["evaluationGroundingMode"],
        "externallyGrounded": compiled["externallyGrounded"],
        "requiredGateIds": sorted(required),
        "satisfiedGateIds": satisfied,
        "unsatisfiedGateIds": unsatisfied,
        "unknownGateIds": unknown,
        "missingGateIds": missing,
        "unresolvedAssumptions": unresolved,
        # Caller-submitted strings and IDs are not authoritative proof receipts.
        # Return a declared gate summary only; native verifier qualification
        # remains at the natural Owner/consumer boundary.
        "declaredGateClosure": standing == "SUCCESSOR_GATES_REPORTED_SATISFIED",
        "evidenceVerificationStanding": "UNKNOWN",
        "mechanicalSuccessorClosure": False,
        "promotionAuthorityEstablished": False,
        "domainImprovementEstablished": False,
        "claimBoundary": (
            "Reported gate closure requires at least one required caller-declared "
            "gate for this exact predecessor/candidate contract to be SATISFIED, all "
            "other required Gates SATISFIED, and no "
            "contract assumption remains unresolved. No native verifier is executed or "
            "its receipt validated here; proof standing remains UNKNOWN. Promotion authority and domain "
            "improvement remain with their natural owners."
        ),
    }
    projection["projectionDigest"] = canonical_digest(projection)
    return projection


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(epilog=JSON_INPUT_HELP)
    sub = parser.add_subparsers(dest="command", required=True)
    add_schema_command(sub, contract=CONTRACT_SCHEMA, result=GATE_SCHEMA)

    compile_parser = sub.add_parser("compile")
    compile_parser.add_argument("contract", type=json_operand)

    verify_parser = sub.add_parser("verify-gates")
    verify_parser.add_argument("contract", type=json_operand)
    verify_parser.add_argument("results", nargs="*", type=json_operand)

    return parser


def main() -> int:
    args = parse_json_args(_parser())
    if args.command == "schema":
        return print_schema(args)
    try:
        contract = _load_json(args.contract)
        if args.command == "compile":
            output = compile_successor_contract(contract)
        else:
            results = [_load_json(path) for path in args.results]
            output = evaluate_successor_gates(contract, results)
    except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
        raise SystemExit(f"successor contract R1 failed: {exc}") from exc
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
