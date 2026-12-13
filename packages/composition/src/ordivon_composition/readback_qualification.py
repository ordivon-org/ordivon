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


def qualification_schema() -> Document:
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
    defs["qualificationRequest"] = record(
        demand=demand, observations=mapping(ref("observation"), 0)
    )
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
    defs["qualificationResult"] = record(
        kind={"const": "ordivon.readback-qualification"},
        schemaVersion={"const": 1},
        scope={"const": "individually_pinned_samples"},
        demandDigest=digest,
        observationsDigest=digest,
        roles=mapping(result),
        samples=dict(type="array", items=digest, uniqueItems=True),
        requirementsMet=boolean,
        authorityGranted=no,
        automaticRetryAdmissible=no,
        domainAcceptanceEstablished=no,
        currentnessEstablished=no,
    )
    defs["qualificationError"] = record(
        error={"const": "INVALID_READBACK_DEMAND"},
        requirementsMet=no,
        reason={"enum": ["invalid_input", "schema_violation", "undeclared_role", "invalid_sample"]},
        path=dict(type="array", items=dict(type=["integer", "string"])),
    )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": defs,
        "$ref": "#/$defs/qualificationRequest",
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
    demand_digest = canonical_digest(demand)
    observations_digest = canonical_digest(observations)
    request = dict(demand=demand, observations=observations)
    error = next(Draft202012Validator(qualification_schema()).iter_errors(request), None)
    if error:
        raise QualificationError("schema_violation", list(error.absolute_path))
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
        kind="ordivon.readback-qualification",
        schemaVersion=1,
        scope="individually_pinned_samples",
        demandDigest=demand_digest,
        observationsDigest=observations_digest,
        roles=roles,
        samples=samples,
        requirementsMet=all(row["requirementsMet"] for row in roles.values()),
        authorityGranted=False,
        automaticRetryAdmissible=False,
        currentnessEstablished=False,
        domainAcceptanceEstablished=False,
    )
