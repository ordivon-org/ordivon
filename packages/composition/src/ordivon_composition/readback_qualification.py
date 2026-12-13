"""A product of independently bound, read-only predicates. No cross-sample inference."""

from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from .interface_contract_r2 import READBACK_SCHEMA, evaluate_readback, readback_standing
from .json_evidence import CircuitContractError, _canonical_bytes, _load_json, canonical_digest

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


@dataclass(frozen=True)
class _PreparedReadbacks:
    demand: Document
    observations: Document
    demand_digest: str
    observations_digest: str

    def qualify(self, name: str) -> Document:
        try:
            return _qualify_role(self.demand["roles"][name], self.observations.get(name))
        except CircuitContractError as exc:
            raise QualificationError("invalid_sample", ["observations", name]) from exc

    def role_input(self, name: str) -> bytes:
        return _canonical_bytes([self.demand["roles"][name], self.observations.get(name)])

    def summary(self, roles: Document) -> Document:
        return dict(
            demandDigest=self.demand_digest,
            observationsDigest=self.observations_digest,
            requirementsMet=all(row["requirementsMet"] for row in roles.values()),
            samples=sorted(
                {
                    row["actual"]["sample"]
                    for row in roles.values()
                    if row["actual"] is not None
                    and not row["bindingMismatches"]
                    and not row["effectsOutsideBudget"]
                }
            ),
        )


def _prepare(request: Document, validator: Draft202012Validator) -> _PreparedReadbacks:
    if not isinstance(request, dict):
        raise QualificationError("schema_violation", [])
    demand_digest = canonical_digest(request.get("demand"))
    observations_digest = canonical_digest(request.get("observations"))
    error = next(validator.iter_errors(request), None)
    if error:
        raise QualificationError("schema_violation", list(error.absolute_path))
    demand, observations = request["demand"], request["observations"]
    if type(demand["schemaVersion"]) is not int:
        raise QualificationError("schema_violation", ["demand", "schemaVersion"])
    extra = observations.keys() - demand["roles"].keys()
    if extra:
        raise QualificationError("undeclared_role", ["observations", min(extra)])
    return _PreparedReadbacks(demand, observations, demand_digest, observations_digest)


def evaluate_request(request: Document, *, explain: bool) -> Document:
    prepared = _prepare(request, Draft202012Validator(qualification_schema(explain=explain)))
    roles = {name: prepared.qualify(name) for name in sorted(prepared.demand["roles"])}
    summary = prepared.summary(roles)
    samples = summary.pop("samples")
    shared = dict(
        schemaVersion=1,
        **summary,
        authorityGranted=False,
        automaticRetryAdmissible=False,
        currentnessEstablished=False,
        domainAcceptanceEstablished=False,
    )
    if explain:
        return _explanation(roles, shared, request["role"], request["goal"])
    return dict(
        **shared,
        kind="ordivon.readback-qualification",
        scope="individually_pinned_samples",
        roles=roles,
        samples=samples,
    )


def comparison_schema() -> Document:
    schema = qualification_schema()
    defs = schema["$defs"]
    qualification = defs["qualificationResult"]["properties"]

    def record(**properties):
        return dict(
            type="object",
            properties=properties,
            required=list(properties),
            additionalProperties=False,
        )

    def ref(name):
        return {"$ref": f"#/$defs/{name}"}

    summary = record(
        **{
            key: qualification[key]
            for key in ("demandDigest", "observationsDigest", "requirementsMet", "samples")
        }
    )
    row = ref("qualificationResult/properties/roles/additionalProperties")
    absent = {"type": "null"}
    change = {
        "oneOf": [
            record(kind={"const": "added"}, previous=absent, current=row),
            record(kind={"const": "removed"}, previous=row, current=absent),
            record(kind={"const": "changed"}, previous=row, current=row),
        ]
    }
    defs["comparisonRequest"] = record(
        previous=ref("qualificationRequest"), current=ref("qualificationRequest")
    )
    defs["comparisonResult"] = record(
        kind={"const": "ordivon.readback-comparison"},
        schemaVersion={"const": 1},
        scope={"const": "declared_snapshot_difference"},
        previous=summary,
        current=summary,
        retainedRoles=dict(type="array", items=ref("id"), uniqueItems=True),
        changes=dict(type="object", propertyNames=ref("id"), additionalProperties=change),
        withdrawnSamples=qualification["samples"],
        introducedSamples=qualification["samples"],
        **{
            key: {"const": False}
            for key in (
                "authorityGranted",
                "automaticRetryAdmissible",
                "domainAcceptanceEstablished",
                "currentnessEstablished",
                "proofReuseAdmissible",
            )
        },
    )
    schema["$ref"] = "#/$defs/comparisonRequest"
    return schema


def compare_readbacks(previous: Document, current: Document) -> Document:
    """Compare two supplied cuts; only exact unchanged role inputs share computation."""
    result, _ = _compare_readback_products(previous, current)
    return result


def _compare_readback_products(previous: Document, current: Document) -> tuple[Document, Document]:
    """Share the validated role product with task-local downstream composition."""
    validator = Draft202012Validator(qualification_schema())
    prepared = {}
    for label, request in (("previous", previous), ("current", current)):
        try:
            prepared[label] = _prepare(request, validator)
        except QualificationError as exc:
            raise QualificationError(exc.reason, [label, *exc.path]) from exc
        except CircuitContractError as exc:
            raise QualificationError("invalid_input", [label]) from exc
    old, new = prepared["previous"], prepared["current"]
    old_roles, new_roles = {}, {}
    retained, changes = [], {}

    def checked(cut: _PreparedReadbacks, name: str, label: str) -> Document:
        try:
            return cut.qualify(name)
        except QualificationError as exc:
            raise QualificationError(exc.reason, [label, *exc.path]) from exc

    for name in sorted(old.demand["roles"].keys() | new.demand["roles"].keys()):
        before = after = None
        if name in old.demand["roles"]:
            before = old_roles[name] = checked(old, name, "previous")
        if name in new.demand["roles"]:
            if before is not None and old.role_input(name) == new.role_input(name):
                new_roles[name] = before
                retained.append(name)
                continue
            after = new_roles[name] = checked(new, name, "current")
        changes[name] = dict(
            kind="added" if before is None else "removed" if after is None else "changed",
            previous=before,
            current=after,
        )
    old_summary, new_summary = old.summary(old_roles), new.summary(new_roles)
    result = dict(
        kind="ordivon.readback-comparison",
        schemaVersion=1,
        scope="declared_snapshot_difference",
        previous=old_summary,
        current=new_summary,
        retainedRoles=retained,
        changes=changes,
        withdrawnSamples=sorted(set(old_summary["samples"]) - set(new_summary["samples"])),
        introducedSamples=sorted(set(new_summary["samples"]) - set(old_summary["samples"])),
        authorityGranted=False,
        automaticRetryAdmissible=False,
        domainAcceptanceEstablished=False,
        currentnessEstablished=False,
        proofReuseAdmissible=False,
    )

    return result, new_roles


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
