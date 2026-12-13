"""Compare a task-local operation's declared effect witnesses without dispatch."""

import re
from typing import Any, Literal, TypedDict

from .json_evidence import CircuitContractError, canonical_digest
from .verification_obligation_r1 import project_goal_navigation, select_impacted_obligations


class ReadAction(TypedDict):
    operationRef: str
    effectRef: str
    effect: Literal["READ"]
    kind: Literal["OBSERVE_WITH_OWNER", "RECONCILE_WITH_OWNER"]


class OperationProjection(TypedDict):
    operationRef: str
    contractDigest: str
    proposalStanding: Literal["MATCHED", "MISSING", "CONFLICTING"]
    missingEvidence: list[str]
    conflictingEvidence: list[str]
    availableActions: list[ReadAction]
    goalNavigation: dict[str, Any]
    automaticRetryAdmissible: Literal[False]
    executionAuthorityGranted: Literal[False]
    domainAcceptanceEstablished: Literal[False]
    proofReuseAdmissible: Literal[False]


def project_operation(
    *,
    operation_ref: str,
    expected_operation_ref: str,
    effects: dict[str, str],
    observed: dict[str, str | None],
    goal_refs: list[str],
) -> OperationProjection:
    """MATCHED means digest agreement only. The owner verifies provenance and freshness."""
    if (
        not isinstance(operation_ref, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._/-]*(?::[A-Za-z0-9][A-Za-z0-9._/-]*)+", operation_ref
        )
        or operation_ref != expected_operation_ref
    ):
        raise CircuitContractError("operation identity mismatch")
    if not isinstance(effects, dict) or not effects or not isinstance(observed, dict):
        raise CircuitContractError("expected a nonempty declaration and an evidence map")
    name = re.compile(rf"effect:{re.escape(operation_ref)}:[A-Za-z0-9][A-Za-z0-9._/-]*")
    for witnesses, optional in ((effects, False), (observed, True)):
        for key, value in witnesses.items():
            if not isinstance(key, str) or not name.fullmatch(key):
                raise CircuitContractError("effect must bind the exact operation and one role")
            if value is None and optional:
                continue
            if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
                raise CircuitContractError("invalid effect witness digest")
    if (
        not isinstance(goal_refs, list)
        or not goal_refs
        or not all(isinstance(ref, str) and ref in effects for ref in goal_refs)
        or len(set(goal_refs)) != len(goal_refs)
    ):
        raise CircuitContractError("expected distinct declared effect goals")

    scope = sorted(effects)
    missing = [key for key in scope if observed.get(key) is None]
    conflicts = sorted(
        key
        for key, value in observed.items()
        if key not in effects or (value is not None and value != effects[key])
    )

    # Goal projection cannot discard sibling effects of the same operation.
    # Unexpected effects intentionally reach the selector as unindexed changes.
    fence = f"proof:operation:{operation_ref}"
    obligations = [
        {
            "id": f"proof:{key}",
            "dependsOn": [key],
            "dependenciesComplete": True,
            "obligationDigest": effects[key],
        }
        for key in scope
    ] + [{"id": fence, "dependsOn": scope, "dependenciesComplete": True}]
    selection = select_impacted_obligations(
        authority_refs=scope, obligations=obligations, unknown_refs=missing, changed_refs=conflicts
    )
    navigation = project_goal_navigation(
        obligations, selection, [[fence, *(f"proof:{key}" for key in goal_refs)]]
    )
    return OperationProjection(
        operationRef=operation_ref,
        contractDigest=canonical_digest({"operationRef": operation_ref, "effects": effects}),
        proposalStanding="CONFLICTING" if conflicts else "MISSING" if missing else "MATCHED",
        missingEvidence=missing,
        conflictingEvidence=conflicts,
        availableActions=[
            ReadAction(
                operationRef=operation_ref,
                effectRef=key,
                effect="READ",
                kind="OBSERVE_WITH_OWNER"
                if key in effects and observed.get(key) is None
                else "RECONCILE_WITH_OWNER",
            )
            for key in sorted(missing + conflicts)
        ],
        goalNavigation=navigation,
        automaticRetryAdmissible=False,
        executionAuthorityGranted=False,
        domainAcceptanceEstablished=False,
        proofReuseAdmissible=False,
    )
