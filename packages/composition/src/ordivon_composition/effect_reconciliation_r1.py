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
from pathlib import Path
from typing import Any

from .cognitive_circuit_r1 import CircuitContractError, _load_json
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
        or not isinstance(native_id, str)
        or not native_id
        or native_id != native_id.strip()
        or not native_id.isprintable()
        or ":" in native_id
        or ref != f"ordivon-exec:v1:{owner}:{native_id}"
        or ref != expected_operation_ref
    ):
        raise CircuitContractError("Gateway observation identity mismatch")
    if type(observation.get("terminal")) is not bool:
        raise CircuitContractError("Gateway terminality requires JSON boolean")
    recovery = observation.get("recovery_required")
    if recovery is not None and type(recovery) is not bool:
        raise CircuitContractError("Gateway recovery_required requires JSON boolean")
    delivery = observation.get("delivery_disposition")
    if delivery is not None and (not isinstance(delivery, str) or delivery not in DELIVERY):
        raise CircuitContractError("Gateway delivery disposition is unqualified")
    for field in ("state", "capability"):
        v = observation.get(field)
        if not isinstance(v, str) or not v or v != v.strip():
            raise CircuitContractError(f"Gateway {field} is missing")
    disposition = observation.get("execution_disposition")
    if disposition is not None and (not isinstance(disposition, str) or not disposition.strip()):
        raise CircuitContractError("Gateway execution disposition invalid")
    exit_code = observation.get("exit_code")
    if exit_code is not None and type(exit_code) is not int:
        raise CircuitContractError("Gateway exit_code must be integer")
    if (
        recovery is True
        or delivery in {None, "unknown", "reconciliation_required"}
        or (observation["terminal"] and delivery == "in_progress")
        # An older installed PG owner may still project a durable LOST
        # control record as committed despite having no Runner result.
        # Trust neither the label nor exit code as a domain effect witness.
        or observation["state"] in {"reconcile_required", "lost", "orphaned"}
        or disposition in {"lost", "orphaned"}
    ):
        next_read = "RECONCILE_ORIGINAL_OPERATION"
    elif not observation["terminal"]:
        next_read = "OBSERVE_ORIGINAL_OPERATION"
    else:
        # A terminal process with exit code zero and committed delivery
        # is still NOT evidence of a successful external effect.
        next_read = "VERIFY_DOMAIN_EFFECT_WITH_OWNER"
    return next_read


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only external-effect frontier")
    parser.add_argument("gateway_observation", type=Path)
    parser.add_argument("proof_graph", type=Path)
    parser.add_argument("--expected-operation-ref", required=True)
    parser.add_argument(
        "--goal-alternatives", type=Path, help="JSON object with alternatives array"
    )
    parser.add_argument("--previous-observation", type=Path)
    parser.add_argument(
        "--actions-only", action="store_true", help="Keep operation read and goal actions only"
    )
    args = parser.parse_args()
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
