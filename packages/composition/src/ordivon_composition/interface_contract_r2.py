#!/usr/bin/env python3
"""Interface Contract Evolution R2 mechanical evaluator.

R2 consumes already-observed interface identities and a caller-authored task-local
consumer expectation. It keeps compatibility, currentness, and evidence admissibility
orthogonal. It does not discover interfaces, refresh client catalogs, infer SemVer
compatibility, mint owner currentness, or establish domain success.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .cognitive_circuit_r1 import (
    CircuitContractError,
    _load_json,
    _validate_schema,
    canonical_digest,
)
from .json_evidence import JSON_INPUT_HELP, json_operand, parse_json_args

ROOT = Path(__file__).resolve().parent
OBSERVATION_SCHEMA = ROOT / "schemas" / "interface-contract-observation-v1.schema.json"
EXPECTATION_SCHEMA = ROOT / "schemas" / "interface-contract-expectation-v1.schema.json"
RESULT_SCHEMA = ROOT / "schemas" / "interface-compatibility-result-v1.schema.json"


def currentness_standing(observation: dict[str, Any]) -> str:
    source_kind = observation["sourceKind"]
    if source_kind in {"direct-owner-observation", "client-effective-surface"}:
        return "POINT_IN_TIME_OBSERVED"

    projected = observation["projectedAuthorityVersionRef"]
    live = observation["liveAuthorityVersionRef"]
    if live is None:
        return "CURRENTNESS_UNKNOWN"
    if projected == live:
        return "CURRENT_DECLARED"
    return "HISTORICAL_NOT_CURRENT"


def _compatibility(
    observation: dict[str, Any],
    expectation: dict[str, Any],
) -> tuple[str, str, list[str]]:
    observed_ref = observation["interfaceRef"]
    evidence: list[str] = [observation["sourceRef"]]

    if observed_ref["id"] != expectation["interfaceId"]:
        return "MISMATCH", "INTERFACE_ID_MISMATCH", evidence
    if observed_ref["digest"] == expectation["requiredDigest"]:
        return "EXACT_MATCH", "EXACT_DIGEST_MATCH", evidence

    accepted = {
        item["digest"]: item["compatibilityEvidenceRef"]
        for item in expectation["acceptedAlternates"]
    }
    compatibility_ref = accepted.get(observed_ref["digest"])
    if compatibility_ref is not None:
        evidence.append(compatibility_ref)
        return (
            "COMPATIBLE_BY_DECLARATION",
            "EXPLICIT_ALTERNATE_ACCEPTED",
            evidence,
        )
    return "MISMATCH", "INTERFACE_DIGEST_NOT_ACCEPTED", evidence


def _admissibility(
    *,
    source_kind: str,
    accepted_source_kinds: list[str],
    compatibility_standing: str,
    currentness: str,
) -> tuple[str, str]:
    if source_kind not in accepted_source_kinds:
        return "INADMISSIBLE", "SOURCE_KIND_NOT_ACCEPTED"
    if compatibility_standing == "MISMATCH":
        return "INADMISSIBLE", "INTERFACE_MISMATCH"
    if currentness == "HISTORICAL_NOT_CURRENT":
        return "INADMISSIBLE", "OBSERVATION_HISTORICAL"
    if currentness == "CURRENTNESS_UNKNOWN":
        return "UNKNOWN", "CURRENTNESS_UNKNOWN"
    if currentness == "CURRENT_DECLARED":
        return "ADMISSIBLE", "ACCEPTED_CURRENT_DECLARED"
    return "ADMISSIBLE", "ACCEPTED_POINT_IN_TIME"


def evaluate_interface(
    observation: dict[str, Any],
    expectation: dict[str, Any],
) -> dict[str, Any]:
    _validate_schema(observation, OBSERVATION_SCHEMA, "interface observation")
    _validate_schema(expectation, EXPECTATION_SCHEMA, "interface expectation")

    alternate_digests = [item["digest"] for item in expectation["acceptedAlternates"]]
    if len(alternate_digests) != len(set(alternate_digests)):
        raise CircuitContractError("duplicate accepted alternate interface digest")

    observation_circuit_ref = dict(observation["circuitRef"])
    expectation_circuit_ref = dict(expectation["circuitRef"])
    if observation_circuit_ref != expectation_circuit_ref:
        raise CircuitContractError("observation and expectation circuitRef mismatch")

    obs_digest = canonical_digest(observation)
    exp_digest = canonical_digest(expectation)
    observed_ref = dict(observation["interfaceRef"])
    expected_ref = {
        "id": expectation["interfaceId"],
        "digest": expectation["requiredDigest"],
    }

    compatibility_standing, compatibility_reason, evidence = _compatibility(
        observation,
        expectation,
    )
    currentness = currentness_standing(observation)
    admissibility, admissibility_reason = _admissibility(
        source_kind=observation["sourceKind"],
        accepted_source_kinds=expectation["acceptedSourceKinds"],
        compatibility_standing=compatibility_standing,
        currentness=currentness,
    )

    result: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.interface-compatibility-result",
        "circuitRef": expectation_circuit_ref,
        "observationDigest": obs_digest,
        "expectationDigest": exp_digest,
        "observedInterfaceRef": observed_ref,
        "expectedInterfaceRef": expected_ref,
        "compatibilityStanding": compatibility_standing,
        "compatibilityReasonCode": compatibility_reason,
        "currentnessStanding": currentness,
        "evidenceAdmissibility": admissibility,
        "admissibilityReasonCode": admissibility_reason,
        "evidenceRefs": sorted(set(evidence)),
        "supportScope": expectation["supportScope"],
        "domainAcceptanceEstablished": False,
        "claimBoundary": (
            "This result classifies only the named task-local interface seam against "
            "the exact circuit-bound observation and expectation. Compatibility, "
            "currentness, and evidence admissibility remain distinct. Point-in-time "
            "admissibility is not durable freshness. The result does not refresh "
            "catalogs, mint owner authority, infer compatibility outside explicit "
            "declarations, or establish domain acceptance."
        ),
    }
    result_digest = canonical_digest(result)
    result["resultDigest"] = result_digest
    result["evidenceRef"] = f"interface-compatibility:{result_digest}"
    _validate_schema(result, RESULT_SCHEMA, "interface compatibility result")
    return result


READBACK_SCHEMA = ROOT / "schemas" / "interface-readback-v1.schema.json"


def readback_standing(observed: str | None, expected: str) -> str:
    """Interpret one observed fact relative to the requested polarity, without granting trust."""
    if expected not in ("supported", "refuted"):
        raise CircuitContractError("invalid readback polarity")
    if observed is None:
        return "unknown"
    if observed in ("unknown", "stale", "unsupported", "conflict"):
        return observed
    if observed not in ("supported", "refuted"):
        raise CircuitContractError("invalid readback standing")
    return "supported" if observed == expected else "refuted"


def _binding_gaps(
    observation: dict[str, Any], expected: dict[str, str]
) -> tuple[list[str], list[str]]:
    """After the shared readback schema, check exact wire type, digest, binding and effects."""
    if type(observation["schemaVersion"]) is not int:
        raise CircuitContractError("integer schemaVersion required")
    actual = observation["binding"]
    # Hash the whole record except the self-reference. No freshness or trust follows.
    unsigned = {k: v for k, v in actual.items() if k != "sample"}
    if canonical_digest({**observation, "binding": unsigned}) != actual["sample"]:
        raise CircuitContractError("readback sample digest mismatch")
    mismatches = sorted(k for k in expected if actual[k] != expected[k])
    outside = sorted(set(observation["effects"]) - {"read"})
    return mismatches, outside


def evaluate_readback(observation: dict[str, Any], expectation: dict[str, Any]) -> dict[str, Any]:
    """Qualify one pinned sample. Intentionally independent of R2 interface currentness."""
    _validate_schema(
        {"observation": observation, "expectation": expectation},
        READBACK_SCHEMA,
        "interface readback",
    )
    mismatches, outside = _binding_gaps(observation, expectation["binding"])
    gaps = {
        name: status
        for name in sorted(expectation["requires"])
        if (status := observation["facts"].get(name, "unknown")) != "supported"
    }
    return {
        "kind": "ordivon.interface-readback-result",
        "schemaVersion": 1,
        "scope": "pinned_sample_only",
        "binding": dict(observation["binding"]),
        "expectationDigest": canonical_digest(expectation),
        "requirementsMet": not (mismatches or outside or gaps),
        "bindingMismatches": mismatches,
        "effectsOutsideBudget": outside,
        "unmet": gaps,
        "currentnessEstablished": False,
        "authorityGranted": False,
        "automaticRetryAdmissible": False,
        "domainAcceptanceEstablished": False,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(epilog=JSON_INPUT_HELP)
    sub = parser.add_subparsers(dest="command", required=True)
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("observation", type=json_operand)
    evaluate.add_argument("expectation", type=json_operand)
    readback = sub.add_parser("readback")
    readback.add_argument("observation", type=json_operand)
    readback.add_argument("expectation", type=json_operand)
    sub.add_parser("readback-schema")
    for name in ("qualify-readbacks", "explain-readback"):
        command = sub.add_parser(name)
        command.add_argument("demand", type=json_operand, metavar="REQUEST_OR_DEMAND")
        command.add_argument("observations", type=json_operand, nargs="?")
        if name == "explain-readback":
            command.add_argument("role", nargs="?")
            command.add_argument("goal", nargs="?")
        sub.add_parser(f"{name}-schema")
    sub.add_parser("compare-readbacks").add_argument("request", type=json_operand)
    sub.add_parser("compare-readbacks-schema")
    sub.add_parser("impact-readbacks").add_argument("request", type=json_operand)
    sub.add_parser("impact-readbacks-schema")
    return parser


def main() -> int:
    from .readback_qualification import (
        QualificationError,
        compare_readbacks,
        comparison_schema,
        evaluate_request,
        qualification_schema,
    )
    from .work_readback_impact import select_work_readback_impacts, work_impact_schema

    args = parse_json_args(_parser())
    if args.command == "impact-readbacks-schema":
        print(json.dumps(work_impact_schema(), sort_keys=True))
        return 0
    if args.command == "compare-readbacks-schema":
        print(json.dumps(comparison_schema(), sort_keys=True))
        return 0
    if args.command in ("qualify-readbacks-schema", "explain-readback-schema"):
        print(
            json.dumps(
                qualification_schema(explain=args.command == "explain-readback-schema"),
                sort_keys=True,
            )
        )
        return 0
    if args.command in (
        "qualify-readbacks",
        "explain-readback",
        "compare-readbacks",
        "impact-readbacks",
    ):
        compare = args.command in ("compare-readbacks", "impact-readbacks")
        explain = args.command == "explain-readback"
        path = [] if compare or args.observations is None else ["demand"]
        try:
            if compare:
                request = _load_json(args.request)
                if request.keys() != {"previous", "current"}:
                    raise QualificationError("schema_violation", [])
                evaluate = (
                    select_work_readback_impacts
                    if args.command == "impact-readbacks"
                    else compare_readbacks
                )
                result = evaluate(request["previous"], request["current"])
            else:
                request = _load_json(args.demand)
                if args.observations is not None:
                    path = ["observations"]
                    request = dict(demand=request, observations=_load_json(args.observations))
                    if explain:
                        request.update(role=args.role, goal=args.goal)
                result = evaluate_request(request, explain=explain)
        except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
            reason = "invalid_input"
            if isinstance(exc, QualificationError):
                reason, path = exc.reason, exc.path
            print(
                json.dumps(
                    {
                        "error": "INVALID_READBACK_DEMAND",
                        "requirementsMet": False,
                        "reason": reason,
                        "path": path,
                    }
                )
            )
            return 2
        print(json.dumps(result, sort_keys=True))
        return 0
    try:
        if args.command == "readback-schema":
            print(READBACK_SCHEMA.read_text(encoding="utf-8"))
            return 0
        evaluate = evaluate_readback if args.command == "readback" else evaluate_interface
        result = evaluate(
            _load_json(args.observation),
            _load_json(args.expectation),
        )
    except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
        if args.command == "readback":
            print(json.dumps({"error": "INVALID_READBACK", "requirementsMet": False}))
            return 2
        raise SystemExit(f"interface contract R2 failed: {exc}") from exc
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
