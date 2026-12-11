"""Pure projection of native verifier results onto one exact canonical Profile.

This module never runs a verifier or promotes an aggregate PASS to missing claims.
The Profile and native result are provided by their existing owner; this projection
contains no additional profile registry, provider selection or transport semantics.
"""
from __future__ import annotations

import re
from typing import Any, Literal, TypedDict

_STATUSES = frozenset({"PASS", "FAIL", "NOT_EVALUATED"})


def _at_pointer(value: dict[str, Any], pointer: str) -> object:
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ValueError("native pointer must be an absolute JSON pointer")
    if re.search(r"~(?![01])", pointer):
        raise ValueError("native pointer contains an invalid JSON pointer escape")
    # A claim cannot be its own evidence. The native observation must sit
    # outside the claimResults projection, otherwise a self-referential PASS
    # would make the evidence check vacuous.
    if pointer.split("/")[1].replace("~1", "/").replace("~0", "~") == "claimResults":
        raise ValueError("claimResults cannot witness itself")
    result: object = value
    for raw in pointer[1:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if not isinstance(result, dict) or part not in result:
            raise KeyError(pointer)
        result = result[part]
    return result



def _native_witness_covers_claim(
    pointer: str, observation: dict[str, Any], claim: str,
    *, profile_id: object, native_kind: object,
) -> bool:
    """Require a claim-specific evidence identity, not only a matching status.

    Exact path segments and a native observation's explicit supportsClaims
    declaration are the bounded structural witnesses. Whether the verifier
    honestly established the claimed fact is outside this pure projection.
    """
    last_segment = pointer.rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~")
    if last_segment == claim:
        return True
    # Frozen PNG native source uses /metadata for metadataObservation. This
    # explicit profile/kind-qualified legacy seam preserves prior consumer
    # receipts without pretending an arbitrary aggregate PASS covers a claim.
    if (
        (profile_id, native_kind, claim, pointer)
        == (
            "still-image-png-srgb-r1",
            "artifact-still-image-verification",
            "metadataObservation",
            "/metadata",
        )
    ):
        return True
    coverage = observation.get("supportsClaims")
    return (
        isinstance(coverage, list)
        and all(isinstance(item, str) and item for item in coverage)
        and claim in coverage
    )


def assess_required_evidence(
    profile: dict[str, Any],
    native_result: dict[str, Any],
) -> dict[str, Any]:
    """Return mandatory claim completeness; never infer from aggregate status.

    Only declarations with required=True are mandatory. Optional observations
    remain in raw native evidence. PASS/FAIL required claims need matching native
    pointers; NOT_EVALUATED is neither PASS nor FAIL.
    """
    required = profile.get("requiredEvidence")
    if not isinstance(required, dict) or not required:
        return {
            "status": "NOT_DECLARED",
            "complete": False,
            "expectedClaims": [],
            "claimStatuses": {},
            "issues": ["profile does not declare requiredEvidence"],
        }

    invalid = [
        str(name)
        for name, declaration in required.items()
        if not isinstance(declaration, dict)
        or type(declaration.get("required")) is not bool
    ]
    if invalid:
        return {
            "status": "INVALID_DECLARATION",
            "complete": False,
            "expectedClaims": [],
            "claimStatuses": {},
            "issues": [f"invalid requiredEvidence declaration: {name}" for name in invalid],
        }

    # A v2 Profile may declare optional observations alongside mandatory ones.
    # Optional failures remain available in raw evidence, but cannot silently
    # enlarge the mandatory gate. An all-optional gate is not a vacuous PASS.
    expected = sorted(name for name, declaration in required.items() if declaration["required"])
    if not expected:
        return {
            "status": "NOT_DECLARED",
            "complete": False,
            "expectedClaims": [],
            "claimStatuses": {},
            "issues": ["profile declares no mandatory requiredEvidence claims"],
        }
    raw = native_result.get("claimResults")
    if not isinstance(raw, dict):
        return {
            "status": "NOT_EVALUATED",
            "complete": False,
            "expectedClaims": expected,
            "claimStatuses": {name: "NOT_EVALUATED" for name in expected},
            "issues": ["native verifier does not emit claimResults"],
        }

    issues: list[str] = []
    statuses: dict[str, str] = {}
    for key in sorted(raw.keys() - required.keys()):
        issues.append(f"undeclared native claim: {key}")
    for name in expected:
        claim = raw.get(name)
        if not isinstance(claim, dict):
            statuses[name] = "NOT_EVALUATED"
            issues.append(f"required native claim absent: {name}")
            continue
        status = claim.get("status")
        if not isinstance(status, str) or status not in _STATUSES:
            statuses[name] = "NOT_EVALUATED"
            issues.append(f"invalid native claim status: {name}")
            continue
        statuses[name] = status
        if status != "PASS":
            issues.append(f"required claim not verified PASS: {name}={status}")
        pointers = claim.get("nativePointers")
        if status in {"PASS", "FAIL"}:
            if not isinstance(pointers, list) or not pointers:
                issues.append(f"native evidence pointer absent: {name}")
                continue
            # Every declared witness is part of the evidence commitment.
            # An existential match would hide a contradictory or malformed
            # sibling pointer, depending on the order of the supplied list.
            def matches(pointer: object) -> bool:
                if not isinstance(pointer, str):
                    return False
                try:
                    observed = _at_pointer(native_result, pointer)
                except (ValueError, KeyError):
                    return False
                return (
                    isinstance(observed, dict)
                    and observed.get("status") == status
                    and _native_witness_covers_claim(
                        pointer, observed, name,
                        profile_id=profile.get("id"),
                        native_kind=native_result.get("kind"),
                    )
                )

            if not all(matches(pointer) for pointer in pointers):
                issues.append(
                    f"native evidence status/pointer mismatch or not claim-specific: {name}"
                )
    return {
        "status": "COMPLETE" if not issues else "INCOMPLETE",
        "complete": not issues,
        "expectedClaims": expected,
        "claimStatuses": statuses,
        "issues": issues,
    }


VerificationStatus = Literal[
    "PASS", "FAIL", "NO_REQUIREMENTS", "EVIDENCE_REJECTED",
    "REQUIRED_EVIDENCE_MISSING", "REQUIRED_CHECKS_NOT_EVALUATED",
    "REQUIRED_EVIDENCE_MISSING_AND_NOT_EVALUATED",
]


class RequiredCoverage(TypedDict):
    required: list[str]
    passed: list[str]
    failed: list[str]
    missing: list[str]
    notEvaluated: list[str]
    invalidObservations: list[str]
    evidenceIssues: list[str]
    verificationStatus: VerificationStatus
    complete: bool
    consumerAcceptance: Literal["EXTERNAL_NOT_EVALUATED"]


def assess_required_statuses(
    required: set[str] | list[str],
    observed: dict[str, str],
    *,
    issues: tuple[str, ...] | list[str] = (),
) -> RequiredCoverage:
    """Pure required-evidence coverage for both verification entrypoints.

    This is not native tool attestation, trust, deployment, or consumer acceptance.
    The caller must independently validate the origin and identity of observations.
    An empty requirement set cannot prove a complete Profile by vacuity.
    """
    expected = sorted(set(required))
    missing = sorted(set(expected) - observed.keys())
    failed = [name for name in expected if observed.get(name) == "FAIL"]
    not_evaluated = [name for name in expected if observed.get(name) == "NOT_EVALUATED"]
    invalid = [
        name for name in expected
        if name in observed and (
            not isinstance(observed[name], str) or observed[name] not in _STATUSES
        )
    ]
    issues_list = list(issues)
    status: VerificationStatus
    if not expected:
        issues_list.append("no mandatory requirements declared")
        status = "NO_REQUIREMENTS"
    elif issues_list or invalid:
        # A disputed witness does not establish either acceptance or falsification.
        status = "EVIDENCE_REJECTED"
    elif failed:
        status = "FAIL"
    elif missing and not_evaluated:
        status = "REQUIRED_EVIDENCE_MISSING_AND_NOT_EVALUATED"
    elif missing:
        status = "REQUIRED_EVIDENCE_MISSING"
    elif not_evaluated:
        status = "REQUIRED_CHECKS_NOT_EVALUATED"
    else:
        status = "PASS"
    return {
        "required": expected,
        "passed": [name for name in expected if observed.get(name) == "PASS"],
        "failed": failed,
        "missing": missing,
        "notEvaluated": not_evaluated,
        "invalidObservations": invalid,
        "evidenceIssues": issues_list,
        "verificationStatus": status,
        "complete": status == "PASS",
        "consumerAcceptance": "EXTERNAL_NOT_EVALUATED",
    }
