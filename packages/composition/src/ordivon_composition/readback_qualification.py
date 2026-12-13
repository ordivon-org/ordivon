"""A product of independently bound, read-only predicates. No cross-sample inference."""

from typing import Any

from jsonschema import Draft202012Validator

from .interface_contract_r2 import READBACK_SCHEMA, evaluate_readback, readback_standing
from .json_evidence import CircuitContractError, _load_json, canonical_digest

type Document = dict[str, Any]

_NEXT = {
    "supported": None,
    "refuted": "review_counterexample",
    "unknown": "supply_evidence",
    "conflict": "resolve_conflict",
    "unsupported": "seek_owner_evidence",
    "stale": "refresh_observation",
}


class QualificationError(CircuitContractError):
    def __init__(self, reason: str, path: list[str | int]):
        self.reason = reason
        self.path = path
        super().__init__(f"{reason} at {path}")


def qualification_schema(*, explain: bool = False) -> Document:
    defs = _load_json(READBACK_SCHEMA)["$defs"]

    def ref(name):
        return {"$ref": f"#/$defs/{name}"}

    def record(**fields):
        return dict(
            type="object", required=list(fields), additionalProperties=False, properties=fields
        )

    def mapping(value, minimum=1):
        return dict(
            type="object",
            minProperties=minimum,
            propertyNames=ref("id"),
            additionalProperties=value,
        )

    def nullable(value):
        return {"anyOf": [value, {"type": "null"}]}

    expected = {"enum": ["supported", "refuted"]}
    digest = defs["binding"]["properties"]["sample"]
    role = record(binding=ref("binding"), facts=mapping(expected))
    demand = record(
        kind={"const": "ordivon.readback-demand"},
        schemaVersion={"type": "integer", "const": 1},
        roles=mapping(role),
    )
    request = dict(demand=demand, observations=mapping(ref("observation"), 0))
    defs["qualificationRequest"] = record(**request)
    check = record(
        expected=expected,
        observed=nullable(ref("status")),
        standing={"enum": [*_NEXT, "unbound"]},
        nextCheck={
            "enum": [
                *_NEXT.values(),
                "supply_sample",
                "match_binding",
                "require_read_only",
                "supply_fact",
            ]
        },
    )
    boolean = {"type": "boolean"}
    result = record(
        expected=ref("binding"),
        actual=nullable(ref("binding")),
        bindingMismatches=ref("result/properties/bindingMismatches"),
        effectsOutsideBudget=ref("result/properties/effectsOutsideBudget"),
        requirementsMet=boolean,
        facts=mapping(check),
    )
    no = {"const": False}
    shared = dict(
        schemaVersion={"const": 1},
        demandDigest=digest,
        observationsDigest=digest,
        requirementsMet=boolean,
        authorityGranted=no,
        automaticRetryAdmissible=no,
        domainAcceptanceEstablished=no,
        currentnessEstablished=no,
    )
    defs["qualificationResult"] = record(
        **shared,
        kind={"const": "ordivon.readback-qualification"},
        scope={"const": "individually_pinned_samples"},
        roles=mapping(result),
        samples=dict(type="array", items=digest, uniqueItems=True),
    )
    defs["explanationRequest"] = record(**request, role=ref("id"), goal=ref("id"))
    ids = dict(type="array", items=ref("id"), uniqueItems=True)
    explanation = record(
        **shared,
        kind={"const": "ordivon.readback-explanation"},
        scope={"const": "one_declared_role_and_goal"},
        role=ref("id"),
        goal=ref("id"),
        check=check,
        expectedBinding=ref("binding"),
        actualBinding=nullable(ref("binding")),
        bindingMismatches=ref("result/properties/bindingMismatches"),
        effectsOutsideBudget=ref("result/properties/effectsOutsideBudget"),
        support=nullable(digest),
        roleRequirementsMet=boolean,
        proofReuseAdmissible=no,
        whatIf=nullable(
            record(
                withdraw=digest,
                affectedRoles={**ids, "minItems": 1},
                retainedSatisfiedRoles=ids,
                standing={"const": "unbound"},
                nextCheck={"const": "supply_sample"},
            )
        ),
    )

    def branch(standings, support, withdrawal):
        return dict(
            properties=dict(
                check=dict(properties=dict(standing=dict(enum=standings))),
                support={"type": support},
                whatIf={"type": withdrawal},
            )
        )

    explanation["oneOf"] = [
        branch(["supported"], "string", "object"),
        branch(["unbound"], "null", "null"),
        branch([state for state in _NEXT if state != "supported"], "null", "object"),
    ]
    defs["explanationResult"] = explanation
    defs["qualificationError"] = record(
        error={"const": "INVALID_READBACK_DEMAND"},
        requirementsMet=no,
        reason={
            "enum": [
                "invalid_input",
                "schema_violation",
                "undeclared_role",
                "undeclared_goal",
                "invalid_sample",
            ]
        },
        path=dict(type="array", items=dict(type=["integer", "string"])),
    )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": defs,
        "$ref": "#/$defs/explanationRequest" if explain else "#/$defs/qualificationRequest",
    }


def _qualify_role(role: Document, observation: Document | None) -> Document:
    binding, facts = role["binding"], role["facts"]
    mismatches, outside = [], []
    gap = "supply_sample"
    if observation is not None:
        # The original positive-only evaluator owns digest integrity and binding.
        # Its unmet map is relative to positive demands, so never invert that map.
        receipt = evaluate_readback(observation, dict(binding=binding, requires=sorted(facts)))
        mismatches = receipt["bindingMismatches"]
        outside = receipt["effectsOutsideBudget"]
        gap = "match_binding" if mismatches else "require_read_only" if outside else None
    checks = {}
    for name, expected in facts.items():
        if gap is not None:
            checks[name] = dict(expected=expected, observed=None, standing="unbound", nextCheck=gap)
            continue
        observed = observation["facts"].get(name)
        standing = readback_standing(observed, expected)
        checks[name] = dict(
            expected=expected,
            observed=observed,
            standing=standing,
            nextCheck="supply_fact" if observed is None else _NEXT[standing],
        )
    return dict(
        expected=dict(binding),
        actual=None if observation is None else dict(observation["binding"]),
        bindingMismatches=mismatches,
        effectsOutsideBudget=outside,
        facts=checks,
        requirementsMet=all(c["standing"] == "supported" for c in checks.values()),
    )


def qualify_readbacks(demand: Document, observations: Document) -> Document:
    """Qualify every named role independently, including explicitly negative predicates."""
    return evaluate_request(dict(demand=demand, observations=observations), explain=False)


def explain_readback(demand: Document, observations: Document, role: str, goal: str) -> Document:
    return evaluate_request(
        dict(demand=demand, observations=observations, role=role, goal=goal), explain=True
    )


def evaluate_request(request: Document, *, explain: bool) -> Document:
    demand_digest = canonical_digest(request.get("demand"))
    observations_digest = canonical_digest(request.get("observations"))
    schema = qualification_schema(explain=explain)
    error = next(Draft202012Validator(schema).iter_errors(request), None)
    if error:
        raise QualificationError("schema_violation", list(error.absolute_path))
    demand, observations = request["demand"], request["observations"]
    if type(demand["schemaVersion"]) is not int:
        raise QualificationError("schema_violation", ["demand", "schemaVersion"])
    extra = observations.keys() - demand["roles"].keys()
    if extra:
        raise QualificationError("undeclared_role", ["observations", min(extra)])
    roles = {}
    for name in sorted(demand["roles"]):
        try:
            roles[name] = _qualify_role(demand["roles"][name], observations.get(name))
        except CircuitContractError as exc:
            raise QualificationError("invalid_sample", ["observations", name]) from exc
    shared = dict(
        schemaVersion=1,
        demandDigest=demand_digest,
        observationsDigest=observations_digest,
        requirementsMet=all(row["requirementsMet"] for row in roles.values()),
        authorityGranted=False,
        automaticRetryAdmissible=False,
        currentnessEstablished=False,
        domainAcceptanceEstablished=False,
    )
    if explain:
        return _explanation(roles, shared, request["role"], request["goal"])
    samples = sorted(
        {
            row["actual"]["sample"]
            for row in roles.values()
            if row["actual"] is not None
            and not row["bindingMismatches"]
            and not row["effectsOutsideBudget"]
        }
    )
    return dict(
        **shared,
        kind="ordivon.readback-qualification",
        scope="individually_pinned_samples",
        roles=roles,
        samples=samples,
    )


def _explanation(roles: Document, shared: Document, role: str, goal: str) -> Document:
    """Project one requested fact and the effect of withdrawing its pinned sample."""
    if role not in roles:
        raise QualificationError("undeclared_role", ["role"])
    row = roles[role]
    if goal not in row["facts"]:
        raise QualificationError("undeclared_goal", ["goal"])
    check = row["facts"][goal]
    change = None
    sample = None
    if check["standing"] != "unbound":
        sample = row["expected"]["sample"]
        affected = []
        retained = []
        for name, other in roles.items():
            if other["actual"] is not None and other["actual"]["sample"] == sample:
                affected.append(name)
            elif other["requirementsMet"]:
                retained.append(name)
        change = dict(
            withdraw=sample,
            affectedRoles=affected,
            retainedSatisfiedRoles=retained,
            standing="unbound",
            nextCheck="supply_sample",
        )
    return {
        **shared,
        "kind": "ordivon.readback-explanation",
        "scope": "one_declared_role_and_goal",
        "role": role,
        "goal": goal,
        "check": check,
        "expectedBinding": row["expected"],
        "actualBinding": row["actual"],
        "bindingMismatches": row["bindingMismatches"],
        "effectsOutsideBudget": row["effectsOutsideBudget"],
        "support": sample if check["standing"] == "supported" else None,
        "roleRequirementsMet": row["requirementsMet"],
        "whatIf": change,
        "proofReuseAdmissible": False,
    }
