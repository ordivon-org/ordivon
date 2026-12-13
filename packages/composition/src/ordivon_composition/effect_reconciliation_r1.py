#!/usr/bin/env python3
"""Task-local effect uncertainty fence over the existing Gateway observation.

R2.1 contract: classify what must be observed/reconciled and send UNKNOWN to
the existing incremental proof selector. No dispatch, retry, new effect store
or authority. Only Gateway/Runtime owns execution truth; only the effect owner
can certify provider-side completion.
"""

from __future__ import annotations

import argparse
import json
import re
from typing import Any, Literal, TypedDict

from jsonschema import Draft202012Validator

from .cognitive_circuit_r1 import CircuitContractError, _load_json
from .json_evidence import JSON_INPUT_HELP, json_operand, parse_json_args
from .verification_obligation_r1 import (
    action_view,
    load_goal_alternatives,
    project_goal_navigation,
    select_impacted_obligations,
)

# Match the live Gateway execution-reference owner universe. Historical
# external.pull observations are not current execution routes.
OWNERS = frozenset({"runtime.linux", "runtime.windows", "runtime.harness"})
# Must match the actual Runtime/Gateway northbound delivery vocabulary. An
# uncertain completion with reconciliation_required is an actionable *read*
# of the original operation, not a protocol error and never retry authority.
DELIVERY = frozenset({"unknown", "in_progress", "committed", "reconciliation_required"})


def _native_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip()
        and value.isprintable()
        and ":" not in value
    )


def _validate_receipt(observation: dict[str, Any]) -> None:
    if type(observation.get("terminal")) is not bool:
        raise CircuitContractError("Gateway terminality requires JSON boolean")
    delivery = observation.get("delivery_disposition")
    if delivery is not None and (not isinstance(delivery, str) or delivery not in DELIVERY):
        raise CircuitContractError("Gateway delivery disposition is unqualified")
    for field in ("state", "capability"):
        v = observation.get(field)
        if not isinstance(v, str) or not v or v != v.strip():
            raise CircuitContractError(f"Gateway {field} is missing")


def _next_read(observation: dict[str, Any], expected_operation_ref: str) -> str:
    if (
        not isinstance(observation, dict)
        or observation.get("kind") != "ordivon.gateway-execution-observation"
        or type(observation.get("schema_version")) is not int
        or observation["schema_version"] != 1
    ):
        raise CircuitContractError("Gateway observation kind/version required")
    owner, native_id = observation.get("owner_id"), observation.get("native_id")
    ref = observation.get("operation_ref")
    if (
        not isinstance(owner, str)
        or owner not in OWNERS
        or not _native_id(native_id)
        or ref != f"ordivon-exec:v1:{owner}:{native_id}"
        or ref != expected_operation_ref
    ):
        raise CircuitContractError("Gateway observation identity mismatch")
    _validate_receipt(observation)
    delivery = observation.get("delivery_disposition")
    recovery = observation.get("recovery_required")
    if recovery is not None and type(recovery) is not bool:
        raise CircuitContractError("Gateway recovery_required requires JSON boolean")
    disposition = observation.get("execution_disposition")
    if disposition is not None and (not isinstance(disposition, str) or not disposition.strip()):
        raise CircuitContractError("Gateway execution disposition invalid")
    exit_code = observation.get("exit_code")
    if exit_code is not None and type(exit_code) is not int:
        raise CircuitContractError("Gateway exit_code must be integer")
    state = observation["state"]
    if recovery is not False or state in {"reconcile_required", "lost", "orphaned"}:
        return "RECONCILE_ORIGINAL_OPERATION"
    if not observation["terminal"]:
        # Job status may summarize multiple Attempt states. Only a pending
        # JobResolution with in-progress delivery supports ordinary polling.
        if delivery == "in_progress" and disposition is None:
            return "OBSERVE_ORIGINAL_OPERATION"
        return "RECONCILE_ORIGINAL_OPERATION"
    if (
        delivery == "committed"
        and disposition == state
        and state in {"succeeded", "failed", "timed_out", "cancelled"}
        and (state != "succeeded" or exit_code == 0)
    ):
        return "VERIFY_DOMAIN_EFFECT_WITH_OWNER"
    return "RECONCILE_ORIGINAL_OPERATION"


type Standing = Literal[
    "proposed", "hidden", "conflict", "absent", "ambiguous", "snapshot_supplied", "unbound"
]
type ReadName = Literal["execution.inspect", "execution.resolve"]


class ReadCall(TypedDict):
    name: ReadName
    arguments: dict[str, str]


def read_request_schema() -> dict[str, Any]:
    """The original public coordinates, never the executable or its environment."""
    text = {"type": "string", "pattern": r"\S", "not": {"pattern": r"[\x00-\x1f\x7f-\x9f]"}}
    # Only the fields observed by the resolution/inspection join.
    optional = {"anyOf": [text, {"type": "null"}]}
    identity = {"schema_version": {"const": 1}, "owner_id": text}
    operation = {"operation_ref": text, "native_id": text}
    return {
        "$defs": {
            "resolvedBy": {
                "type": "object",
                "required": [*identity, "kind", "request_id", "capability", "resolution"],
                "properties": {
                    **identity,
                    "kind": {"const": "ordivon.gateway-execution-resolution"},
                    "request_id": text,
                    "capability": text,
                    "resolution": {"enum": ["found", "absent", "ambiguous"]},
                    "workspace_id": optional,
                },
                "if": {"properties": {"resolution": {"const": "found"}}},
                "then": {"required": list(operation), "properties": operation},
                "else": {"properties": {k: {"type": "null"} for k in (*operation, "workspace_id")}},
            },
            "inspection": {
                "type": "object",
                "required": [
                    *identity,
                    *operation,
                    "kind",
                    "workspace_id",
                    "mechanically_converged",
                    "semantic_completion_evaluated",
                ],
                "properties": {
                    **identity,
                    **operation,
                    "kind": {"const": "ordivon.gateway-execution-inspection"},
                    "workspace_id": text,
                    "mechanically_converged": {"type": "boolean"},
                    "semantic_completion_evaluated": {"const": False},
                },
            },
        },
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["capability", "requestId"],
        "properties": {
            "capability": text,
            "requestId": text,
            "operationRef": text,
            "visibleActions": {"type": "array", "items": text},
        },
        "oneOf": [
            {
                "properties": {
                    "capability": {"const": owner.replace("runtime.", "execution.")},
                    "operationRef": {
                        "pattern": rf"^ordivon-exec:v1:{re.escape(owner)}:[^:\s](?:[^:]*[^:\s])?$"
                    },
                }
            }
            for owner in sorted(OWNERS)
        ],
    }


def _reads(
    standing: Standing,
    call: ReadCall | None = None,
    recommendation: str | None = None,
    *,
    blocked_on: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": "ordivon.task-local-execution-reads",
        "schemaVersion": 1,
        "truthRole": "caller-supplied-gateway-shape-not-owner-authenticated",
        "standing": standing,
        "blockedOn": blocked_on,
        "effects": ["read"],
        "actions": [call] if call else [],
        "recommendedNextRead": recommendation,
        "authorityGranted": False,
        "automaticRetryAdmissible": False,
        "providerEffectEstablished": False,
        "currentnessEstablished": False,
        "domainAcceptanceEstablished": False,
    }


def project_execution_reads(
    request: dict[str, Any],
    evidence: dict[str, Any] | None = None,
    *,
    resolved_by: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reattach a snapshot read to one original request, without a proof graph."""
    schema = read_request_schema()
    if not Draft202012Validator(schema).is_valid(request):
        raise CircuitContractError("invalid original request coordinates")
    cap, rid = request["capability"], request["requestId"]
    owner = cap.replace("execution.", "runtime.")
    pin = request.get("operationRef")
    if pin is not None and not _native_id(pin.rsplit(":", 1)[1]):
        raise CircuitContractError("invalid original operationRef")
    recommendation = None
    records = () if evidence is None else (evidence,)
    if resolved_by is not None:
        for role, record in (("resolvedBy", resolved_by), ("inspection", evidence)):
            if not Draft202012Validator(schema["$defs"][role]).is_valid(record):
                raise CircuitContractError(f"invalid {role}")
        records = (resolved_by, evidence)
    for evidence in records:
        if (
            not isinstance(evidence, dict)
            or type(evidence.get("schema_version")) is not int
            or evidence["schema_version"] != 1
        ):
            raise CircuitContractError("Gateway record version required")
        kind = evidence.get("kind")
        snapshot = kind == "ordivon.gateway-execution-inspection"
        resolution = kind == "ordivon.gateway-execution-resolution"
        observation = kind == "ordivon.gateway-execution-observation"
        if not (
            snapshot or resolution or observation or kind == "ordivon.gateway-execution-receipt"
        ):
            raise CircuitContractError("unsupported Gateway record")
        echo = evidence.get("request_id")
        if (resolution or echo is not None) and (not isinstance(echo, str) or not echo.strip()):
            raise CircuitContractError("invalid Gateway request_id")
        if evidence.get("owner_id") != owner:
            return _reads("conflict", blocked_on="owner_id")
        if evidence.get("capability", cap if snapshot else None) != cap:
            return _reads("conflict", blocked_on="capability")
        if echo is not None and echo != rid:
            return _reads("conflict", blocked_on="request_id")
        actual, native = evidence.get("operation_ref"), evidence.get("native_id")
        if resolution and evidence.get("resolution") != "found":
            outcome = evidence.get("resolution")
            if outcome not in ("absent", "ambiguous") or actual is not None or native is not None:
                raise CircuitContractError("inconsistent Gateway resolution")
            return _reads(outcome)
        if not _native_id(native):
            raise CircuitContractError("invalid Gateway native_id")
        if actual != f"ordivon-exec:v1:{owner}:{native}" or (pin is not None and pin != actual):
            return _reads("conflict", blocked_on="operation_ref")
        if snapshot:
            if (
                evidence.get("semantic_completion_evaluated") is not False
                or type(evidence.get("mechanically_converged")) is not bool
            ):
                raise CircuitContractError("invalid Gateway inspection")
            if resolved_by is not None:
                workspace = resolved_by.get("workspace_id")
                if workspace is None:
                    return _reads("unbound", blocked_on="workspace_id")
                if workspace != evidence["workspace_id"]:
                    return _reads("conflict", blocked_on="workspace_id")
            if pin is not None:
                return _reads("snapshot_supplied")
        else:
            # A legacy record alone does not connect its operation to the request.
            if echo is not None:
                pin = actual
            if observation:
                decision = _next_read(evidence, actual)
                if pin is not None:
                    recommendation = decision
            elif not resolution:
                _validate_receipt(evidence)
    arguments = {"capability": cap, "requestId": rid}
    name: ReadName = "execution.resolve"
    if pin is not None:
        name = "execution.inspect"
        arguments["operationRef"] = pin
    if "visibleActions" in request and name not in request["visibleActions"]:
        return _reads("hidden", recommendation=recommendation, blocked_on=name)
    return _reads("proposed", {"name": name, "arguments": arguments}, recommendation)


def qualify_execution_effect_frontier(
    *,
    observation: dict[str, Any],
    expected_operation_ref: str,
    proof_graph: dict[str, Any],
    goal_alternatives: list[list[str]] | None = None,
) -> dict[str, Any]:
    """Read-only task-local projection; supplied JSON is not owner-authenticated."""
    next_read = _next_read(observation, expected_operation_ref)
    ref = expected_operation_ref
    if not isinstance(proof_graph, dict) or set(proof_graph) != {"authorityRefs", "obligations"}:
        raise CircuitContractError("task-local proof graph needs exact fields")

    effect_ref = f"effect:{ref}"
    # Missing reference => selector unindexed change => conservative UNKNOWN
    # for all nodes, not incorrect zero impact.
    impact = select_impacted_obligations(
        authority_refs=proof_graph["authorityRefs"],
        obligations=proof_graph["obligations"],
        changed_refs=[],
        unknown_refs=[effect_ref],
    )
    result = {
        "kind": "ordivon.task-local-external-effect-reconciliation-frontier",
        "truthRole": "caller-supplied-gateway-shape-not-owner-authenticated",
        "operationRef": ref,
        "effectRef": effect_ref,
        "recommendedNextRead": next_read,
        "automaticRetryAdmissible": False,
        "providerEffectEstablished": False,
        "proofReuseAdmissible": False,
        "selection": impact,
        "nonClaims": [
            "This adapter neither dispatches nor retries an operation.",
            "Gateway-shaped JSON does not authenticate an owner readback.",
            "Runtime result and committed delivery are not external effect receipts.",
            "External provider idempotency and effect completion remain unknown.",
            "Unindexed effect reference broadens UNKNOWN, never narrows impact.",
        ],
    }
    if goal_alternatives is not None:
        result["goalNavigation"] = project_goal_navigation(
            proof_graph["obligations"], impact, goal_alternatives
        )
    return result


def compare_execution_effect_navigation(
    *,
    previous_observation: dict[str, Any],
    observation: dict[str, Any],
    expected_operation_ref: str,
    proof_graph: dict[str, Any],
    goal_alternatives: list[list[str]],
) -> dict[str, Any]:
    """Compare navigation for one exact operation and frozen caller-declared goal.

    This quotient describes the recommended read and obligation frontier only.
    Equality does not imply identical physical effects, owner evidence, or
    acceptance. A changed frontier is likewise not proof of goal progress.
    """
    inputs = {
        "expected_operation_ref": expected_operation_ref,
        "proof_graph": proof_graph,
        "goal_alternatives": goal_alternatives,
    }
    # With one frozen graph and operation the selector always receives the
    # same unknown effect. Only the required read can differ across observations.
    previous_read = _next_read(previous_observation, expected_operation_ref)
    current = qualify_execution_effect_frontier(observation=observation, **inputs)
    unchanged = previous_read == current["recommendedNextRead"]
    current["navigationComparison"] = {
        "standing": "UNCHANGED_NAVIGATION" if unchanged else "CHANGED_NAVIGATION",
        "previousRecommendedRead": previous_read,
        "goalProgressEstablished": False,
        "domainAcceptanceEstablished": False,
        "effectAuthorityGranted": False,
        "truthRole": "same-operation-frozen-caller-declared-navigation-only",
    }
    return current


class _BindOnce(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise argparse.ArgumentError(self, "duplicate binding")
        setattr(namespace, self.dest, values)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only external-effect frontier", epilog=JSON_INPUT_HELP
    )
    parser.add_argument("gateway_observation", type=json_operand, nargs="?")
    parser.add_argument("proof_graph", type=json_operand, nargs="?")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expected-operation-ref", action=_BindOnce)
    mode.add_argument("--reads", action=_BindOnce, type=json_operand, metavar="REQUEST")
    mode.add_argument("--reads-schema", action="store_true")
    parser.add_argument("--resolved-by", action=_BindOnce, type=json_operand, metavar="RESOLUTION")
    parser.add_argument(
        "--goal-alternatives",
        action=_BindOnce,
        type=json_operand,
        help="JSON object with alternatives array",
    )
    parser.add_argument("--previous-observation", action=_BindOnce, type=json_operand)
    parser.add_argument(
        "--actions-only", action="store_true", help="Keep operation read and goal actions only"
    )
    args = parse_json_args(parser)
    if args.resolved_by and not (args.reads and args.gateway_observation):
        parser.error("--resolved-by requires --reads REQUEST INSPECTION")
    if args.reads_schema or args.reads:
        if (
            args.proof_graph
            or args.previous_observation
            or args.goal_alternatives
            or args.actions_only
            or (args.reads_schema and args.gateway_observation)
        ):
            parser.error("read projection accepts only REQUEST and optional Gateway evidence")
        try:
            result = (
                read_request_schema()
                if args.reads_schema
                else project_execution_reads(
                    _load_json(args.reads),
                    _load_json(args.gateway_observation) if args.gateway_observation else None,
                    resolved_by=_load_json(args.resolved_by) if args.resolved_by else None,
                )
            )
        except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
            raise SystemExit(
                json.dumps({"error": "invalid_read_input", "detail": str(exc)})
            ) from exc
        print(json.dumps(result, sort_keys=True))
        return 0
    if args.gateway_observation is None or args.proof_graph is None:
        parser.error("proof impact requires an observation and a proof graph")
    if args.actions_only and not args.goal_alternatives:
        parser.error("--actions-only requires --goal-alternatives")
    if args.previous_observation is not None and args.goal_alternatives is None:
        parser.error("--previous-observation requires --goal-alternatives")
    try:
        goals = load_goal_alternatives(args.goal_alternatives) if args.goal_alternatives else None
        observation = _load_json(args.gateway_observation)
        proof_graph = _load_json(args.proof_graph)
        if args.previous_observation is not None:
            result = compare_execution_effect_navigation(
                previous_observation=_load_json(args.previous_observation),
                observation=observation,
                expected_operation_ref=args.expected_operation_ref,
                proof_graph=proof_graph,
                goal_alternatives=goals,
            )
        else:
            result = qualify_execution_effect_frontier(
                observation=observation,
                expected_operation_ref=args.expected_operation_ref,
                proof_graph=proof_graph,
                goal_alternatives=goals,
            )
    except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
        raise SystemExit(f"effect reconciliation refused: {exc}") from exc
    if args.actions_only:
        result = action_view(result)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
