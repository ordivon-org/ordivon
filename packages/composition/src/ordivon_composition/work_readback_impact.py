"""Compose exact readback cuts and declared Work membership into native proof impact."""

from typing import Any

from jsonschema import Draft202012Validator

from .json_evidence import CircuitContractError, canonical_digest
from .readback_qualification import _compare_readback_products, comparison_schema
from .verification_impact import select_impacted_obligations

type Document = dict[str, Any]


def work_impact_schema() -> Document:
    schema = comparison_schema()
    defs = schema["$defs"]

    def ref(name):
        return {"$ref": f"#/$defs/{name}"}

    def record(**properties):
        return dict(
            type="object",
            properties=properties,
            required=list(properties),
            additionalProperties=False,
        )

    def array(item):
        return dict(type="array", items=item, uniqueItems=True)

    typed = {"type": "string", "pattern": r"^[^:]+:.+$"}
    work = {"type": "string", "pattern": r"^work:.+$"}
    digest = defs["binding"]["properties"]["sample"]
    refs = array(typed)
    work_refs = array(work)
    obligation = record(id=typed, dependsOn=refs, dependenciesComplete={"type": "boolean"})
    obligation["properties"]["obligationDigest"] = digest
    graph = record(authorityRefs=refs, obligations=array(obligation))
    pin = record(
        revision={"type": "integer", "minimum": 1, "maximum": 9007199254740991},
        snapshotDigest=digest,
        members=refs,
    )
    defs["workImpactCut"] = record(
        readbacks=ref("qualificationRequest"),
        graph=graph,
        works=dict(type="object", minProperties=1, propertyNames=work, additionalProperties=pin),
    )
    defs["workImpactRequest"] = record(previous=ref("workImpactCut"), current=ref("workImpactCut"))
    groups = dict(type="object", propertyNames=work, additionalProperties=refs)
    standings = {"enum": ["RECHECK_REQUIRED", "UNKNOWN", "REUSE_CANDIDATE"]}
    selection = {
        "type": "object",
        "required": [
            "kind",
            "standingByObligation",
            "basisDigest",
            "projectionDigest",
            "proofReuseAdmissible",
            "proofAcceptanceEstablished",
        ],
        "properties": {
            "kind": {"const": "ordivon.task-local-obligation-impact"},
            "standingByObligation": array(record(id=typed, standing=standings)),
            "basisDigest": digest,
            "projectionDigest": digest,
            "proofReuseAdmissible": {"const": False},
            "proofAcceptanceEstablished": {"const": False},
        },
    }
    defs["workImpactResult"] = record(
        kind={"const": "ordivon.work-readback-impact"},
        schemaVersion={"const": 1},
        scope={"const": "caller_declared_work_cuts"},
        previousCutDigest=digest,
        currentCutDigest=digest,
        readbackComparison=ref("comparisonResult"),
        changedReadbackRefs=refs,
        unqualifiedReadbackRefs=refs,
        unqualifiedReadbacks=dict(
            type="object",
            propertyNames=typed,
            additionalProperties={
                "allOf": [
                    ref("qualificationResult/properties/roles/additionalProperties"),
                    {"properties": {"requirementsMet": {"const": False}}},
                ]
            },
        ),
        unobservedAuthorityRefs=refs,
        changedWorkSnapshotRefs=work_refs,
        changedMembershipRefs=refs,
        crossWorkDependencies=array(
            record(dependency=typed, consumer=typed, sourceWork=work, targetWork=work)
        ),
        recheckByWork=groups,
        unknownByWork=groups,
        reuseCandidateByWork=groups,
        selection=selection,
        **{
            k: {"const": False}
            for k in (
                "authorityGranted",
                "currentnessEstablished",
                "domainAcceptanceEstablished",
                "proofReuseAdmissible",
                "automaticRetryAdmissible",
            )
        },
    )
    schema["$ref"] = "#/$defs/workImpactRequest"
    return schema


def _members(cut: Document) -> dict[str, str]:
    graph = cut["graph"]
    roots = set(graph["authorityRefs"])
    obligations = {row["id"] for row in graph["obligations"]}
    if roots & obligations or len(obligations) != len(graph["obligations"]):
        raise CircuitContractError("ambiguous graph identity")
    memberships = {}
    for work, pin in cut["works"].items():
        if work != work.strip() or not work.isprintable() or type(pin["revision"]) is not int:
            raise CircuitContractError("invalid Work cut")
        for member in pin["members"]:
            if member in memberships:
                raise CircuitContractError("ambiguous Work membership")
            memberships[member] = work
    if set(memberships) != roots | obligations:
        raise CircuitContractError("Work membership must partition the declared graph")
    if any(root.startswith("work:") and memberships[root] != root for root in roots):
        raise CircuitContractError("Work snapshot dependency must bind its own Work")
    roles = set(cut["readbacks"]["demand"]["roles"])
    if not roles <= roots or any(not role.startswith("readback:") for role in roles):
        raise CircuitContractError("readback roles must be explicit readback authority refs")
    return memberships


def select_work_readback_impacts(previous: Document, current: Document) -> Document:
    """Only declared edges propagate; this never reads Host or grants proof reuse."""
    previous_digest, current_digest = canonical_digest(previous), canonical_digest(current)
    request = dict(previous=previous, current=current)
    error = next(Draft202012Validator(work_impact_schema()).iter_errors(request), None)
    if error:
        raise CircuitContractError(f"Work impact schema violation: {error.json_path}")
    old_members, new_members = _members(previous), _members(current)
    old_works, new_works = previous["works"], current["works"]
    for work in old_works.keys() & new_works.keys():
        old, new = old_works[work], new_works[work]
        if old["revision"] == new["revision"] and old["snapshotDigest"] != new["snapshotDigest"]:
            raise CircuitContractError("same Work revision has conflicting snapshot digests")
    work_changes = sorted(
        work
        for work in old_works.keys() | new_works.keys()
        if any(
            old_works.get(work, {}).get(k) != new_works.get(work, {}).get(k)
            for k in ("revision", "snapshotDigest")
        )
    )
    membership_changes = sorted(
        ref
        for ref in old_members.keys() & new_members.keys()
        if old_members[ref] != new_members[ref]
    )
    comparison, current_roles = _compare_readback_products(
        previous["readbacks"], current["readbacks"]
    )
    graph = current["graph"]
    roots = set(graph["authorityRefs"])
    changed_readbacks = sorted(comparison["changes"])
    # A declared source without a qualifying observation is unresolved, not removed.
    # Work roots are exact declared Host references, not domain observations.
    unqualified = {name: row for name, row in current_roles.items() if not row["requirementsMet"]}
    unobserved = sorted(roots - current_roles.keys() - new_works.keys())
    unknown = sorted(set(unqualified) | set(unobserved))
    changed = sorted(set(changed_readbacks) | (set(work_changes) & roots) | set(membership_changes))
    selection = select_impacted_obligations(
        authority_refs=graph["authorityRefs"],
        obligations=graph["obligations"],
        changed_refs=changed,
        unknown_refs=unknown,
        previous_graph=previous["graph"],
    )
    cross = [
        dict(
            dependency=dep,
            consumer=row["id"],
            sourceWork=new_members[dep],
            targetWork=new_members[row["id"]],
        )
        for row in sorted(graph["obligations"], key=lambda x: x["id"])
        for dep in sorted(row["dependsOn"])
        if new_members[dep] != new_members[row["id"]]
    ]
    groups = {state: {} for state in ("RECHECK_REQUIRED", "UNKNOWN", "REUSE_CANDIDATE")}
    for row in selection["standingByObligation"]:
        groups[row["standing"]].setdefault(new_members[row["id"]], []).append(row["id"])
    return dict(
        kind="ordivon.work-readback-impact",
        schemaVersion=1,
        scope="caller_declared_work_cuts",
        previousCutDigest=previous_digest,
        currentCutDigest=current_digest,
        readbackComparison=comparison,
        changedReadbackRefs=changed_readbacks,
        unqualifiedReadbackRefs=sorted(root for root in unknown if root.startswith("readback:")),
        unqualifiedReadbacks=unqualified,
        unobservedAuthorityRefs=unobserved,
        changedWorkSnapshotRefs=work_changes,
        changedMembershipRefs=membership_changes,
        crossWorkDependencies=cross,
        recheckByWork=groups["RECHECK_REQUIRED"],
        unknownByWork=groups["UNKNOWN"],
        reuseCandidateByWork=groups["REUSE_CANDIDATE"],
        selection=selection,
        authorityGranted=False,
        currentnessEstablished=False,
        domainAcceptanceEstablished=False,
        proofReuseAdmissible=False,
        automaticRetryAdmissible=False,
    )
