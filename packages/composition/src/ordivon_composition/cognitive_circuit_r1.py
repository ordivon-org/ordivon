#!/usr/bin/env python3
"""Task-local Cognitive Circuit R1 mechanical compiler and gate evaluator.

This module deliberately does not plan work, select methods, discover capabilities,
grant authority, schedule execution, retry effects, or decide domain completion.
It validates/binds an already-authored composition and evaluates verifier-owned
composition-gate records against that exact manifest.
"""

from __future__ import annotations

import argparse
import json
from graphlib import CycleError, TopologicalSorter
from heapq import heapify, heappop, heappush
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .json_evidence import (
    CircuitContractError as CircuitContractError,
)
from .json_evidence import (
    _load_json as _load_json,
)
from .json_evidence import (
    _load_json_value as _load_json_value,
)
from .json_evidence import (
    canonical_digest as canonical_digest,
)

ROOT = Path(__file__).resolve().parent
MANIFEST_SCHEMA = ROOT / "schemas" / "cognitive-circuit-manifest-v1.schema.json"
GATE_SCHEMA = ROOT / "schemas" / "composition-gate-result-v1.schema.json"


def _schema(path: Path) -> dict[str, Any]:
    return _load_json(path)


def _validate_schema(value: dict[str, Any], schema_path: Path, label: str) -> None:
    validator = Draft202012Validator(_schema(schema_path))
    errors = sorted(validator.iter_errors(value), key=lambda item: list(item.absolute_path))
    if errors:
        first = errors[0]
        location = "/".join(str(item) for item in first.absolute_path) or "<root>"
        raise CircuitContractError(f"{label} schema violation at {location}: {first.message}")


def _unique_index(rows: list[dict[str, Any]], label: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        row_id = row["id"]
        if row_id in result:
            raise CircuitContractError(f"duplicate {label} id: {row_id}")
        result[row_id] = row
    return result


def validate_manifest(value: dict[str, Any]) -> None:
    """Check only the contract; preserve the public None-returning API."""
    _validate_manifest_and_order(value)


def _validate_manifest_and_order(value: dict[str, Any]) -> list[str]:
    """Return the linear extension while discharging the exact same checks."""
    _validate_schema(value, MANIFEST_SCHEMA, "cognitive circuit manifest")

    methods = _unique_index(value["methodBindings"], "method binding")
    capabilities = _unique_index(value["capabilityBindings"], "capability binding")
    stages = _unique_index(value["stages"], "stage")
    edges = _unique_index(value["edges"], "edge")
    gates = _unique_index(value["gateRequirements"], "gate requirement")
    del edges  # uniqueness is the only direct edge-index property needed below.

    stage_order = _topological_order(value["stages"])

    method_ids = set(methods)
    capability_ids = set(capabilities)
    for stage_id, stage in stages.items():
        missing_methods = sorted(set(stage["methodBindings"]) - method_ids)
        if missing_methods:
            raise CircuitContractError(
                f"stage {stage_id} references unknown method bindings: {missing_methods}"
            )
        missing_capabilities = sorted(set(stage["capabilityBindings"]) - capability_ids)
        if missing_capabilities:
            raise CircuitContractError(
                f"stage {stage_id} references unknown capability bindings: {missing_capabilities}"
            )

    # A typed input port has one producer; aggregation requires an explicit LEGO.
    input_sources: dict[tuple[str, str], str] = {}
    for edge in value["edges"]:
        source = edge["from"]
        target = edge["to"]
        source_stage = stages.get(source["stageId"])
        target_stage = stages.get(target["stageId"])
        if source_stage is None or target_stage is None:
            raise CircuitContractError(f"edge {edge['id']} references unknown stage")
        if source["port"] not in source_stage["outputs"]:
            raise CircuitContractError(
                f"edge {edge['id']} source port is not declared by "
                f"{source['stageId']}: {source['port']}"
            )
        if target["port"] not in target_stage["inputs"]:
            raise CircuitContractError(
                f"edge {edge['id']} target port is not declared by "
                f"{target['stageId']}: {target['port']}"
            )
        if source["stageId"] == target["stageId"]:
            raise CircuitContractError(f"edge {edge['id']} cannot self-connect a stage")
        if source["stageId"] not in target_stage["dependsOn"]:
            raise CircuitContractError(
                f"edge {edge['id']} requires {target['stageId']} to depend on {source['stageId']}"
            )
        input_port = (target["stageId"], target["port"])
        previous = input_sources.get(input_port)
        if previous is not None:
            raise CircuitContractError(
                f"edge {edge['id']} consumer {target['stageId']}.{target['port']} "
                f"already receives input from edge {previous}; use distinct inputs "
                "or an explicit merge LEGO"
            )
        input_sources[input_port] = edge["id"]

    for gate_id, gate in gates.items():
        producer = stages.get(gate["producerStageId"])
        consumer = stages.get(gate["consumerStageId"])
        if producer is None or consumer is None:
            raise CircuitContractError(
                f"gate {gate_id} references an unknown producer or consumer stage"
            )
        if gate["producerStageId"] == gate["consumerStageId"]:
            raise CircuitContractError(f"gate {gate_id} must cross a stage boundary")
        if producer["ownerId"] == consumer["ownerId"]:
            raise CircuitContractError(f"gate {gate_id} must cross an owner boundary in R1")
        if gate["producerStageId"] not in consumer["dependsOn"]:
            raise CircuitContractError(
                f"gate {gate_id} producer must be a dependency of its consumer stage"
            )

    return stage_order


def compile_manifest(value: dict[str, Any]) -> dict[str, Any]:
    stage_order = _validate_manifest_and_order(value)
    manifest_digest = canonical_digest(value)
    required_gate_ids = sorted(gate["id"] for gate in value["gateRequirements"] if gate["required"])
    compiled: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.cognitive-circuit-compiled",
        "truthRole": "task-local-non-authoritative-composition-projection",
        "circuitId": value["circuitId"],
        "manifestDigest": manifest_digest,
        "objectiveRef": value["objectiveRef"],
        "methodBindingIds": sorted(item["id"] for item in value["methodBindings"]),
        "capabilityBindingIds": sorted(item["id"] for item in value["capabilityBindings"]),
        "stageOrder": stage_order,
        "requiredGateIds": required_gate_ids,
        "unresolvedAssumptions": sorted(value["unresolvedAssumptions"]),
        "authorityBoundary": (
            "This compiled projection grants no Tool, credential, execution, network, "
            "retry, workflow, domain-verdict, or semantic-completion authority."
        ),
    }
    compiled["compiledDigest"] = canonical_digest(compiled)
    return compiled


def _topological_order(rows: list[dict[str, Any]]) -> list[str]:
    """Native graphlib DAG proof with stable, lexically prioritized ready nodes."""
    stages = {row["id"]: row for row in rows}
    known = set(stages)
    sorter = TopologicalSorter()
    for stage_id in sorted(stages):
        dependencies = stages[stage_id]["dependsOn"]
        unknown = sorted(set(dependencies) - known)
        if unknown:
            raise CircuitContractError(f"stage {stage_id} depends on unknown stages: {unknown}")
        if stage_id in dependencies:
            raise CircuitContractError(f"stage {stage_id} cannot depend on itself")
        sorter.add(stage_id, *sorted(dependencies))
    try:
        sorter.prepare()
    except CycleError as exc:
        raise CircuitContractError(f"stage dependency cycle includes {exc.args[1][0]}") from exc

    # A priority heap retains the accepted source-independent ordering of
    # ready nodes; graphlib owns cycle detection and dependency resolution.
    ready = list(sorter.get_ready())
    heapify(ready)
    order: list[str] = []
    while ready:
        stage_id = heappop(ready)
        order.append(stage_id)
        sorter.done(stage_id)
        for newly_ready in sorter.get_ready():
            heappush(ready, newly_ready)
    return order


def validate_gate_result(
    manifest: dict[str, Any],
    compiled: dict[str, Any],
    result: dict[str, Any],
) -> None:
    _validate_schema(result, GATE_SCHEMA, "composition gate result")
    actual_manifest_digest = canonical_digest(manifest)
    compiled_manifest_digest = compiled.get("manifestDigest")
    if compiled_manifest_digest != actual_manifest_digest:
        raise CircuitContractError(
            f"gate {result['gateId']} compiled manifest digest does not match current manifest"
        )
    gates = {gate["id"]: gate for gate in manifest["gateRequirements"]}
    _validate_gate_binding(manifest["circuitId"], actual_manifest_digest, gates, result)


def _validate_gate_binding(
    circuit_id: str,
    manifest_digest: str,
    gates: dict[str, dict[str, Any]],
    result: dict[str, Any],
) -> None:
    """Match one schema-validated result to the current synchronous Manifest cut."""
    if result["circuitId"] != circuit_id:
        raise CircuitContractError(f"gate {result['gateId']} binds a different circuitId")
    if result["manifestDigest"] != manifest_digest:
        raise CircuitContractError(
            f"gate {result['gateId']} binds a stale/different manifest digest"
        )
    gate = gates.get(result["gateId"])
    if gate is None:
        raise CircuitContractError(f"unknown composition gate result: {result['gateId']}")
    if result["verifierOwnerId"] != gate["verifierOwnerId"]:
        raise CircuitContractError(f"gate {result['gateId']} verifier owner mismatch")
    if result["supportScope"] != gate["supportScope"]:
        raise CircuitContractError(f"gate {result['gateId']} support scope mismatch")


def evaluate_gate_results(
    manifest: dict[str, Any],
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    compiled = compile_manifest(manifest)
    # The current synchronous call already validated and hashed the Manifest.
    # Reuse its exact cut and index, never a caller-supplied compiled projection.
    gates = {gate["id"]: gate for gate in manifest["gateRequirements"]}
    by_gate: dict[str, dict[str, Any]] = {}
    for result in results:
        _validate_schema(result, GATE_SCHEMA, "composition gate result")
        _validate_gate_binding(manifest["circuitId"], compiled["manifestDigest"], gates, result)
        gate_id = result["gateId"]
        if gate_id in by_gate:
            raise CircuitContractError(f"duplicate composition gate result: {gate_id}")
        by_gate[gate_id] = result

    required = {gate_id: gate for gate_id, gate in gates.items() if gate["required"]}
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
    unresolved = sorted(manifest["unresolvedAssumptions"])

    if unsatisfied:
        standing = "COMPOSITION_GATES_REPORTED_UNSATISFIED"
    elif not required or missing or unknown or unresolved:
        # An empty required Gate set contains no verified cross-owner property.
        standing = "COMPOSITION_GATES_OPEN"
    else:
        standing = "COMPOSITION_GATES_REPORTED_SATISFIED"

    projection: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.cognitive-circuit-gate-projection",
        "truthRole": "bounded-composition-gate-projection-not-domain-verdict",
        "circuitId": manifest["circuitId"],
        "manifestDigest": compiled["manifestDigest"],
        "standing": standing,
        "requiredGateIds": sorted(required),
        "satisfiedGateIds": satisfied,
        "unsatisfiedGateIds": unsatisfied,
        "unknownGateIds": unknown,
        "missingGateIds": missing,
        "unresolvedAssumptions": unresolved,
        # The caller controls the statuses, verifierOwnerId and evidence refs.
        # Matching manifest metadata is not evidence that an Owner verified it.
        "reportedGateClosure": standing == "COMPOSITION_GATES_REPORTED_SATISFIED",
        "evidenceVerificationStanding": "UNKNOWN",
        "mechanicalClosure": False,
        "domainAcceptanceEstablished": False,
        "claimBoundary": (
            "Reported gate closure means only that all required task-local composition "
            "obligations have caller-declared SATISFIED records and no unresolved "
            "manifest assumptions remain. Owner authentication, native verifier "
            "execution, evidence verification, domain success and effects are NOT established."
        ),
    }
    projection["projectionDigest"] = canonical_digest(projection)
    return projection


def explain_workflow(manifest: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any]:
    """Join native workflow declarations to original, bound reports; never fetch evidence."""
    projection = evaluate_gate_results(manifest, results)
    reported = {result["gateId"]: result for result in results}
    return {
        "schemaVersion": 1,
        "kind": "ordivon.cognitive-circuit-explanation",
        "truthRole": "declared-workflow-and-reported-references-not-execution-evidence",
        "circuitId": manifest["circuitId"],
        "objectiveRef": manifest["objectiveRef"],
        "manifestDigest": projection["manifestDigest"],
        "stages": manifest["stages"],
        "edges": manifest["edges"],
        "obligations": [
            {"requirement": gate, "reportedResult": reported.get(gate["id"])}
            for gate in manifest["gateRequirements"]
        ],
        "gateProjection": projection,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    compile_parser = sub.add_parser("compile")
    compile_parser.add_argument("manifest", type=Path)

    for command in ("verify-gates", "explain"):
        result_parser = sub.add_parser(command)
        result_parser.add_argument("manifest", type=Path)
        result_parser.add_argument("results", nargs="*", type=Path)

    sub.add_parser("claim-schema")
    sub.add_parser("explain-claim").add_argument("request", type=Path)
    compare = sub.add_parser("compare-claims")
    compare.add_argument("previous", type=Path)
    compare.add_argument("current", type=Path)
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.command in ("claim-schema", "explain-claim", "compare-claims"):
        from .claim_explanation import claim_schema, compare_claims, explain_claim

        try:
            if args.command == "claim-schema":
                output = claim_schema()
            elif args.command == "compare-claims":
                output = compare_claims(_load_json(args.previous), _load_json(args.current))
            else:
                output = explain_claim(_load_json(args.request))
        except (OSError, CircuitContractError) as exc:
            print(json.dumps({"error": "INVALID_CLAIM", "detail": str(exc)}))
            return 2
        print(json.dumps(output, sort_keys=True))
        return 0
    try:
        manifest = _load_json(args.manifest)
        if args.command == "compile":
            output = compile_manifest(manifest)
        else:
            results = [_load_json(path) for path in args.results]
            evaluator = explain_workflow if args.command == "explain" else evaluate_gate_results
            output = evaluator(manifest, results)
    except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
        raise SystemExit(f"cognitive circuit R1 failed: {exc}") from exc
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
