"""Project native Work reference membership and supplied Runtime Artifact read receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ordivon_host_v2.canonical_json import canonical_digest
from ordivon_host_v2.postgres_bounds import HOST_WIRE_INT_MAX

if __package__:
    from .host_checkpoint_verify import parse_object, require, verify_work_pin
else:
    from host_checkpoint_verify import parse_object, require, verify_work_pin

Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
Index = Annotated[int, Field(ge=0, le=HOST_WIRE_INT_MAX)]
ReferenceKind = Literal[
    "artifact",
    "digest",
    "git_commit",
    "job",
    "job_ref",
    "message",
    "other",
    "pull_request",
    "space",
    "topic",
    "work",
]


class WorkPin(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    workRef: str
    revision: Annotated[int, Field(ge=1, le=HOST_WIRE_INT_MAX)]
    snapshotDigest: Digest


class ArtifactPage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    jobId: str
    artifactId: str
    digest: Digest
    content: str
    offset: Index
    nextOffset: Index
    eof: bool


class PinnedWork(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    pin: WorkPin
    work: dict[str, Any]


class Request(PinnedWork):
    artifacts: list[ArtifactPage]
    referencedWorks: list[PinnedWork] = Field(default_factory=list)


def input_schema() -> dict[str, Any]:
    return Request.model_json_schema()


def _kind(ref: str) -> ReferenceKind:
    if any(
        ref.startswith(prefix) and len(ref) > len(prefix) for prefix in ("attempt-", "artifact-")
    ):
        return "artifact"
    if ref.startswith("job-") and len(ref) > 4:
        return "job"
    if (
        ref.startswith("sha256:")
        and len(ref) == 71
        and all(c in "0123456789abcdef" for c in ref[7:])
    ):
        return "digest"
    if ref.startswith("runtime:job:job-") and len(ref) > len("runtime:job:job-"):
        return "job_ref"
    if re.fullmatch(r"git:commit:(?:[0-9a-f]{40}|[0-9a-f]{64})", ref):
        return "git_commit"
    if re.fullmatch(r"github:pr:[^:]+/[^:]+:[1-9][0-9]*", ref):
        return "pull_request"
    for kind in ("message", "topic", "work", "space"):
        if ref.startswith(kind + ":") and len(ref) > len(kind) + 1:
            return kind
    return "other"


def discover_work_evidence(value: dict[str, Any]) -> dict[str, Any]:
    """Check exact membership and full byte identity; never infer consumption."""
    request = Request.model_validate(value)
    pin = request.pin.model_dump()
    snapshot = verify_work_pin(pin, request.work)
    refs = set(snapshot["referenceRefs"])
    records = sorted(
        ({"ref": ref, "kind": _kind(ref)} for ref in refs),
        key=lambda row: (row["kind"], row["ref"]),
    )
    rows, roles, observations = [], {}, {}
    covered: set[str] = set()
    seen: set[str] = set()

    def add_readback(role, context, facts, values, required):
        observation = dict(
            kind="ordivon.interface-readback",
            schemaVersion=1,
            binding=dict(
                owner="ordivon.host.reference-consumer",
                operation="work.referenceRefs+owner.read",
                subject=role,
                source=pin["snapshotDigest"],
                context=canonical_digest(context),
            ),
            effects=["read"],
            facts=dict(
                **facts, consumerDependencyEstablished="unsupported", domainAccepted="unsupported"
            ),
            values=values,
        )
        # Fixed ASCII field names, strings and safe integers only.
        observation["binding"]["sample"] = canonical_digest(observation)
        roles[role] = dict(
            binding=observation["binding"], facts={fact: "supported" for fact in required}
        )
        observations[role] = observation

    for page in sorted(request.artifacts, key=lambda p: (p.jobId, p.artifactId)):
        require(
            _kind(page.jobId) == "job"
            and _kind(page.artifactId) == "artifact"
            and page.jobId.isprintable()
            and page.artifactId.isprintable()
            and page.jobId == page.jobId.strip()
            and page.artifactId == page.artifactId.strip(),
            "invalid artifact identity",
        )
        require(page.artifactId not in seen, "duplicate artifact identity")
        seen.add(page.artifactId)
        raw = page.content.encode("utf-8")
        require(page.nextOffset == page.offset + len(raw), "artifact byte offsets differ")
        complete = page.offset == 0 and page.eof
        if complete:
            require(
                "sha256:" + hashlib.sha256(raw).hexdigest() == page.digest,
                "complete artifact digest differs",
            )
        identity = dict(jobId=page.jobId, artifactId=page.artifactId, digest=page.digest)
        missing = sorted(set(identity.values()) - refs)
        row = dict(
            **identity,
            byteCount=len(raw),
            offset=page.offset,
            eof=page.eof,
            missingRefs=missing,
            standing="unmatched" if missing else "bound" if complete else "partial",
        )
        rows.append(row)
        if missing:
            continue
        if complete:
            covered.update(identity.values())
        role = "readback:work-reference:" + canonical_digest(
            [pin["workRef"], page.jobId, page.artifactId]
        )
        add_readback(
            role,
            {"pin": pin, **identity},
            dict(
                referenceTriplePresent="supported",
                retainedBytesBound="supported" if complete else "unknown",
            ),
            dict(pin=pin, **row),
            ("referenceTriplePresent", "retainedBytesBound"),
        )
    work_rows = []
    seen_works = set()
    for target in sorted(request.referencedWorks, key=lambda item: item.pin.workRef):
        target_pin = target.pin.model_dump()
        ref = target_pin["workRef"]
        require(_kind(ref) == "work" and ref != pin["workRef"], "invalid referenced Work identity")
        require(ref not in seen_works, "duplicate referenced Work identity")
        seen_works.add(ref)
        verify_work_pin(target_pin, target.work)
        matched = ref in refs
        row = dict(
            target=target_pin,
            standing="bound" if matched else "unmatched",
            missingRefs=[] if matched else [ref],
        )
        work_rows.append(row)
        if matched:
            covered.add(ref)
            role = "readback:work-reference:" + canonical_digest([pin["workRef"], ref])
            add_readback(
                role,
                {"pin": pin, "target": target_pin},
                dict(referencePresent="supported", targetSnapshotBound="supported"),
                dict(pin=pin, **row),
                ("referencePresent", "targetSnapshotBound"),
            )
    return dict(
        kind="ordivon.work-reference-discovery",
        schemaVersion=1,
        pin=pin,
        references=records,
        duplicateReferenceCount=len(snapshot["referenceRefs"]) - len(refs),
        artifacts=rows,
        workReferences=work_rows,
        unresolvedRefs=sorted(refs - covered),
        readbacks=dict(
            demand=dict(kind="ordivon.readback-demand", schemaVersion=1, roles=roles),
            observations=observations,
        )
        if roles
        else None,
        authorityGranted=False,
        consumerDependencyEstablished=False,
        proofReuseAdmissible=False,
        currentnessEstablished=False,
        domainAcceptanceEstablished=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", action="store_true")
    args = parser.parse_args()
    if args.schema:
        print(json.dumps(input_schema(), sort_keys=True))
        return 0
    try:
        result = discover_work_evidence(parse_object(sys.stdin.read()))
    except ValueError, TypeError, UnicodeError:
        print(
            json.dumps(
                {
                    "kind": "ordivon.work-reference-discovery-error",
                    "reason": "invalid_pinned_evidence",
                    "authorityGranted": False,
                }
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
