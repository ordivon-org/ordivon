#!/usr/bin/env python3
from __future__ import annotations

import json
from importlib.resources import files
from typing import Any, NamedTuple, Never

from jsonschema import Draft202012Validator

SCHEMA = files("ordivon_composition").joinpath(
    "schemas", "standard-native-profile-projection-v1.schema.json"
)
RECEIPT = files("ordivon_composition").joinpath(
    "evidence", "standard-native-enterprise-r2-dogfood-20260914.json"
)


class ProfileValidationError(ValueError):
    """Invalid historical profile evidence; callers retain control of their process."""


def fail(message: str) -> Never:
    raise ProfileValidationError(message)


def _validated_dogfood() -> tuple[dict[str, Any], dict[str, Any]]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    try:
        receipt = json.loads(RECEIPT.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ProfileValidationError("invalid profile receipt JSON") from exc
    if not isinstance(receipt, dict):
        fail("profile receipt must be an object")

    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    if receipt.get("kind") != "ordivon.standard-native.enterprise-r2-cross-domain-dogfood":
        fail("wrong dogfood receipt kind")

    cases = receipt.get("cases", [])
    if not isinstance(cases, list) or len(cases) != 3:
        fail("dogfood must contain exactly research, runtime, and game")
    by_id = {}
    for index, case in enumerate(cases):
        errors = sorted(validator.iter_errors(case), key=lambda error: tuple(map(str, error.path)))
        if errors:
            detail = "; ".join(
                f"cases[{index}]:{'.'.join(map(str, error.path)) or '$'}: {error.message}"
                for error in errors
            )
            fail(detail)
        case_id = case["caseId"]
        by_id[case_id] = case
        req = case["requirementIdentity"]
        if req["count"] != len(req["uids"]):
            fail(f"{case_id}: requirement count does not match stable UID set")

    if set(by_id) != {"research", "runtime", "game"}:
        fail("dogfood must contain exactly research, runtime, and game")
    obs = receipt.get("observations", {})
    if not isinstance(obs, dict):
        fail("profile observations must be an object")
    for key in (
        "allHaveExternalAuthorityDecisions",
        "allHaveStableRequirementIdentity",
        "allHaveExplicitClaimBoundary",
        "domainVerdictVocabulariesDistinct",
    ):
        if obs.get(key) is not True:
            fail(f"dogfood invariant false: {key}")
    if obs.get("universalVerdictNormalizationApplied") is not False:
        fail("universal verdict normalization must remain false")
    vocabularies = [set(case["verdict"]["summary"]) for case in by_id.values()]
    shared = set.intersection(*vocabularies)
    union = set.union(*vocabularies)
    if len({frozenset(vocabulary) for vocabulary in vocabularies}) != len(vocabularies):
        fail("domain verdict vocabularies are not distinct")
    if shared != {"PASS"} or obs.get("sharedVerdictStatuses") != sorted(shared):
        fail("unexpected cross-domain verdict intersection")

    statuses = obs.get("unionVerdictStatuses", [])
    if not isinstance(statuses, list) or not all(isinstance(v, str) for v in statuses):
        fail("unionVerdictStatuses must be a list of strings")
    if len(statuses) != len(union) or set(statuses) != union:
        fail("recorded verdict union differs from domain summaries")
    expected_distinctive = {
        "EXTERNAL_ASSERTION_REQUIRED",
        "NOT_CLAIMED",
        "PINNED_NOT_LATEST",
        "DEFERRED_NOT_APPLICABLE_CURRENT_PHASE",
    }
    if not expected_distinctive.issubset(union):
        fail("dogfood lost distinctive domain verdict semantics")

    return by_id, obs


class AuthorityDecisionIds(NamedTuple):
    required: frozenset[str]
    deferred: frozenset[str]


def authority_decision_ids() -> AuthorityDecisionIds:
    """Read the validated historical profile's external-standard references."""
    by_id, _ = _validated_dogfood()
    required: set[str] = set()
    deferred: set[str] = set()
    for case in by_id.values():
        for row in case["authorityDecisions"]:
            target = deferred if row["disposition"] == "DEFERRED" else required
            target.add(row["id"])
    return AuthorityDecisionIds(frozenset(required), frozenset(deferred))


def main() -> int:
    try:
        by_id, obs = _validated_dogfood()
    except ProfileValidationError as exc:
        raise SystemExit(str(exc)) from exc
    result = {
        "schemaVersion": 1,
        "kind": "ordivon.standard-native.enterprise-r2-acceptance",
        "standing": "PASS_CROSS_DOMAIN_DOGFOOD",
        "cases": [
            {
                "caseId": case_id,
                "authorities": len(by_id[case_id]["authorityDecisions"]),
                "requirements": by_id[case_id]["requirementIdentity"]["count"],
                "verdictStatuses": sorted(by_id[case_id]["verdict"]["summary"]),
            }
            for case_id in ("research", "runtime", "game")
        ],
        "sharedVerdictStatuses": obs["sharedVerdictStatuses"],
        "universalVerdictNormalizationApplied": False,
        "boundary": (
            "Acceptance proves the R2 projection/integration mechanics across three real "
            "domain profiles. It is not certification or domain semantic completion."
        ),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
