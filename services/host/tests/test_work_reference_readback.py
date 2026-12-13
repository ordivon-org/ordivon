from __future__ import annotations

import copy
import hashlib
from itertools import permutations, product

import pytest

from ordivon_host_v2.canonical_json import canonical_digest
from ordivon_host_v2.work_inputs import WorkSnapshotInput
from tools.work_reference_readback import discover_work_evidence, input_schema


def page(content="证据🙂", *, job="job-a", artifact="attempt-a.stdout"):
    raw = content.encode("utf-8")
    return {
        "jobId": job,
        "artifactId": artifact,
        "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "content": content,
        "offset": 0,
        "nextOffset": len(raw),
        "eof": True,
    }


def request(pages=None, refs=None):
    pages = [page()] if pages is None else pages
    if refs is None:
        refs = [ref for p in pages for ref in (p["jobId"], p["artifactId"], p["digest"])]
    snapshot = WorkSnapshotInput(
        objective="Verify selected native references",
        frontier="Read only",
        referenceRefs=refs,
    ).canonical_payload()
    pin = {
        "workRef": "work:reference",
        "revision": 2,
        "snapshotDigest": canonical_digest(snapshot),
    }
    return {
        "pin": pin,
        "work": {
            "kind": "ordivon.host-work",
            "schemaVersion": 1,
            **pin,
            "snapshot": snapshot,
        },
        "artifacts": pages,
    }


def test_exact_triple_emits_native_role_and_never_grants_consumer_truth():
    req = request()
    out = discover_work_evidence(req)
    row = out["artifacts"][0]
    assert row["standing"] == "bound"
    assert row["byteCount"] == len(req["artifacts"][0]["content"].encode())
    assert row["missingRefs"] == []
    readback = out["readbacks"]
    name, obs = next(iter(readback["observations"].items()))
    assert name.startswith("readback:")
    assert readback["demand"]["roles"][name]["binding"] == obs["binding"]
    assert obs["facts"] == {
        "referenceTriplePresent": "supported",
        "retainedBytesBound": "supported",
        "consumerDependencyEstablished": "unsupported",
        "domainAccepted": "unsupported",
    }
    assert readback["demand"]["roles"][name]["facts"] == {
        "referenceTriplePresent": "supported",
        "retainedBytesBound": "supported",
    }
    assert not out["authorityGranted"]
    assert not out["consumerDependencyEstablished"]
    assert not out["proofReuseAdmissible"]
    assert "content" not in row


def test_no_pairing_from_order_or_prose_and_unmatched_receipt():
    p = page()
    req = request([], refs=[p["artifactId"], p["digest"], p["jobId"], "work:other", "free text"])
    assert discover_work_evidence(req)["readbacks"] is None
    req["work"]["snapshot"]["established"] = ["job-other attempt-other.stdout"]
    req["pin"]["snapshotDigest"] = canonical_digest(req["work"]["snapshot"])
    req["work"]["snapshotDigest"] = req["pin"]["snapshotDigest"]
    result = discover_work_evidence(req)
    assert [r["kind"] for r in result["references"]] == [
        "artifact",
        "digest",
        "job",
        "other",
        "work",
    ]
    assert len(result["references"]) == 5
    req["artifacts"] = [dict(p, jobId="job-other")]
    result = discover_work_evidence(req)
    assert result["artifacts"][0]["standing"] == "unmatched"
    assert result["artifacts"][0]["missingRefs"] == ["job-other"]
    assert result["readbacks"] is None


def test_partial_and_utf8_bytes_not_full_artifact():
    p = page()
    for changed in (
        dict(p, content="证", nextOffset=3, eof=False),
        dict(p, content="据🙂", offset=3, eof=True),
    ):
        out = discover_work_evidence(request([changed]))
        assert out["artifacts"][0]["standing"] == "partial"
        obs = next(iter(out["readbacks"]["observations"].values()))
        assert obs["facts"]["retainedBytesBound"] == "unknown"
        assert obs["facts"]["referenceTriplePresent"] == "supported"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda x: x["work"]["snapshot"].update(frontier="changed"),
        lambda x: x["pin"].update(revision=3),
        lambda x: x["work"].update(schemaVersion=True),
        lambda x: x["artifacts"][0].update(nextOffset=1),
        lambda x: x["artifacts"][0].update(eof=1),
        lambda x: x["artifacts"][0].update(content="abcdefghi", nextOffset=9),
        lambda x: x["artifacts"].append(copy.deepcopy(x["artifacts"][0])),
    ],
)
def test_invalid_evidence_is_rejected(mutation):
    req = request()
    mutation(req)
    with pytest.raises(ValueError):
        discover_work_evidence(req)


def test_permutations_and_shared_digest_keep_artifact_identity():
    pages = [
        page("same", job="job-a", artifact="attempt-a.stdout"),
        page("same", job="job-b", artifact="attempt-b.stdout"),
    ]
    req = request(pages)
    first = discover_work_evidence(req)
    assert len(first["readbacks"]["observations"]) == 2
    for order in permutations(pages):
        req["artifacts"] = list(order)
        assert discover_work_evidence(req) == first
    assert first["duplicateReferenceCount"] == 1


def test_schema_is_native_and_requires_exact_fields():
    schema = input_schema()
    assert set(schema["properties"]) == {"pin", "work", "artifacts", "referencedWorks"}
    req = request()
    req["grantAuthority"] = True
    with pytest.raises(ValueError):
        discover_work_evidence(req)


def test_exact_referenced_work_pin_is_not_consumer_qualification():
    old = request([], refs=["work:target"])
    target = request([], refs=[])
    target["pin"]["workRef"] = target["work"]["workRef"] = "work:target"
    old["referencedWorks"] = [{k: target[k] for k in ("pin", "work")}]
    out = discover_work_evidence(old)
    assert out["workReferences"][0]["standing"] == "bound"
    assert not out["consumerDependencyEstablished"]
    role = next(iter(out["readbacks"]["observations"].values()))
    assert role["facts"]["targetSnapshotBound"] == "supported"
    assert role["facts"]["consumerDependencyEstablished"] == "unsupported"
    old["referencedWorks"][0]["pin"]["revision"] += 1
    with pytest.raises(ValueError):
        discover_work_evidence(old)


def test_typed_reference_discovery_does_not_collapse_raw_membership():
    p = page()
    refs = [
        "runtime:job:" + p["jobId"],
        p["artifactId"],
        p["digest"],
        "git:commit:" + "a" * 40,
        "github:pr:org/repo:42",
    ]
    out = discover_work_evidence(request([p], refs=refs))
    assert out["artifacts"][0]["standing"] == "unmatched"
    assert out["artifacts"][0]["missingRefs"] == [p["jobId"]]
    assert {r["kind"] for r in out["references"]} == {
        "job_ref",
        "artifact",
        "digest",
        "git_commit",
        "pull_request",
    }
    assert out["readbacks"] is None


def test_membership_and_completeness_finite_product():
    p = page("abc")
    triple = [p["jobId"], p["artifactId"], p["digest"]]
    for bits in product((False, True), repeat=3):
        refs = [r for r, keep in zip(triple, bits, strict=True) if keep]
        for complete in (False, True):
            read = p if complete else dict(p, content="a", nextOffset=1, eof=False)
            result = discover_work_evidence(request([read], refs=refs))
            row = result["artifacts"][0]
            assert (row["standing"] == "bound") == (all(bits) and complete)
            assert (result["readbacks"] is not None) == all(bits)
            assert set(row["missingRefs"]) == set(triple) - set(refs)
            assert not result["consumerDependencyEstablished"]
