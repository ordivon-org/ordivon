"""Bounded, read-only Production operation dependency impact projection.

Like a Nix derivation/Bazel action declaration only in *shape*: this file never
constructs a complete action digest or grants a cache hit. Historical receipts
remain distinct from present file observations and from execution policy.
"""

from __future__ import annotations

import json
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .assets import UnstableBlobError, hash_file
from .production_source_io import canonical_relative_file_path, read_bound_object, relative_child

_KIND = "ordivon.media.operation-lineage"
_NAME = "operation-lineage.json"


def _read_production_file(root: Path, relative: str) -> Path:
    """Resolve one canonical Production file, not the Production directory."""
    if not canonical_relative_file_path(relative):
        raise ValueError(f"operation lineage path is not safely relative: {relative}")
    candidate = relative_child(root, relative)
    if candidate == root.resolve():
        raise ValueError(f"operation lineage path escapes Production root: {relative}")
    return candidate


def _file_observation(
    root: Path,
    record: dict[str, str],
    observed_digests: dict[Path, tuple[str | None, str]],
) -> dict[str, Any]:
    path = _read_production_file(root, record["path"])
    expected = record["digest"]
    # One observed stream per resolved local carrier, scoped to this projection.
    # The digest is independent of the declaration; no cross-request cache or
    # atomic filesystem snapshot is implied.
    if path not in observed_digests:
        try:
            blob = hash_file(path)
        except (OSError, ValueError):
            observed_digests[path] = (None, "UNKNOWN_FILE_UNAVAILABLE")
        except UnstableBlobError:
            observed_digests[path] = (None, "UNKNOWN_FILE_UNSTABLE")
        else:
            observed_digests[path] = (blob.digest, "OBSERVED")
    observed, relation = observed_digests[path]
    if observed is not None:
        relation = (
            "MATCHES_DECLARED_DIGEST" if observed == expected else "DIFFERS_FROM_DECLARED_DIGEST"
        )
    return {
        "path": record["path"],
        "declaredDigest": expected,
        "observedDigest": observed,
        "relation": relation,
    }


def _unresolved_byte_evidence(row: dict[str, Any]) -> dict[str, str] | None:
    relation = row["relation"]
    if relation in {"MATCHES_DECLARED_DIGEST", "DIFFERS_FROM_DECLARED_DIGEST"}:
        return None
    if relation in {"UNKNOWN_FILE_UNAVAILABLE", "UNKNOWN_SELECTED_FILE_UNAVAILABLE"}:
        next_observation = "restore-or-select-readable-declared-file-and-reobserve"
    elif relation in {"UNKNOWN_FILE_UNSTABLE", "UNKNOWN_SELECTED_FILE_UNSTABLE"}:
        next_observation = "wait-for-stable-file-and-reobserve"
    elif relation == "UNKNOWN_NO_SELECTED_BYTES":
        next_observation = "select-output-file-and-reobserve"
    elif relation == "UNKNOWN_NO_VALID_DECLARED_DIGEST":
        next_observation = "supply-valid-declared-digest-and-reobserve"
    elif relation.startswith("INVALID_"):
        next_observation = "repair-declared-carrier-binding-and-reobserve"
    else:
        raise ValueError(f"unrecognized byte observation relation: {relation}")
    subject = {"path": row["path"]} if "path" in row else {"outputId": row["outputId"]}
    return {**subject, "relation": relation, "nextObservation": next_observation}


def _order(steps: list[dict[str, Any]]) -> list[str]:
    """Use Python's native graphlib, not a hand-rolled dependency walker."""
    by_id = {step["id"]: step for step in steps}
    if len(by_id) != len(steps):
        raise ValueError("operation lineage has duplicate step ids")
    graph: dict[str, list[str]] = {}
    for step_id in sorted(by_id):
        dependencies = by_id[step_id]["dependsOn"]
        if len(dependencies) != len(set(dependencies)):
            raise ValueError(f"operation lineage repeats a dependency: {step_id}")
        for dependency in dependencies:
            if dependency not in by_id:
                raise ValueError(f"operation lineage references unknown step: {dependency}")
        graph[step_id] = sorted(dependencies)
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise ValueError(f"operation lineage has a dependency cycle: {exc}") from exc


def project_operation_impact(
    root: Path,
    production: dict[str, Any],
    byte_observations: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Compare actual local bytes with declared snapshots, then close dependencies.

    A changed upstream input requires downstream *revalidation*, not necessarily
    recomputation. UNKNOWN propagates without becoming a false assertion.
    This is no action cache, scheduler, deterministic-execution proof or CAS.
    """
    source_documents = production.get("sources", {}).get("sourceDocuments", [])
    if _NAME not in source_documents:
        return None
    lineage_path = _read_production_file(root, _NAME)
    lineage, source_digest = read_bound_object(lineage_path)
    schema = json.loads(
        (Path(__file__).resolve().parents[2] / "schemas/operation-lineage.schema.json").read_text(
            encoding="utf-8"
        )
    )
    Draft202012Validator(schema).validate(lineage)
    if lineage["kind"] != _KIND or lineage["productionId"] != production["id"]:
        raise ValueError("operation lineage does not match selected Production identity")
    steps = lineage["operations"]
    ordered = _order(steps)
    by_id = {step["id"]: step for step in steps}
    declared_outputs = {row["id"]: row for row in production["outputs"]}
    observations = {row["outputId"]: row for row in byte_observations}
    owned_outputs: set[str] = set()
    results: dict[str, dict[str, Any]] = {}
    produced_refs: dict[str, set[tuple[str, str]]] = {}
    observed_digests: dict[Path, tuple[str | None, str]] = {}

    for step_id in ordered:
        step = by_id[step_id]
        output_ids = step["outputIds"]
        if not output_ids and "retainedFile" not in step:
            raise ValueError(f"operation lineage step has no declared output: {step_id}")
        for output_id in output_ids:
            if output_id not in declared_outputs:
                raise ValueError(f"operation lineage names unknown output: {output_id}")
            if output_id in owned_outputs:
                raise ValueError(f"operation lineage claims output twice: {output_id}")
            owned_outputs.add(output_id)
        inputs = step["inputFiles"]
        input_paths = [record["path"] for record in inputs]
        if len(input_paths) != len(set(input_paths)):
            raise ValueError(f"operation lineage repeats an input path: {step_id}")
        observed_files = [_file_observation(root, record, observed_digests) for record in inputs]
        observed_by_path = {row["path"]: row for row in observed_files}
        input_refs = {(record["path"], record["digest"]) for record in inputs}
        dependency_links: list[dict[str, Any]] = []
        for predecessor in step["dependsOn"]:
            # A declared dataflow edge is not enough: the selected downstream
            # input must match a specific predecessor artifact by path + digest.
            selected_refs = sorted(produced_refs[predecessor] & input_refs)
            if not selected_refs:
                raise ValueError(
                    f"operation lineage dependency {predecessor!r} -> {step_id!r} "
                    "has no matching input artifact carrier/digest"
                )
            for path, digest in selected_refs:
                observed = observed_by_path[path]
                dependency_links.append({
                    "fromStep": predecessor,
                    "path": path,
                    "declaredDigest": digest,
                    "observedRelation": observed["relation"],
                    "historicalExecutionUseProven": False,
                })
        if "retainedFile" in step:
            observed_files.append(_file_observation(root, step["retainedFile"], observed_digests))
        result_refs: set[tuple[str, str]] = set()
        if "retainedFile" in step:
            retained = step["retainedFile"]
            result_refs.add((retained["path"], retained["digest"]))
        for output_id in output_ids:
            output = declared_outputs[output_id]
            carrier = output.get("outputCarrier") or output.get("sourceCarrier")
            digest = output.get("blobDigest")
            if isinstance(carrier, str) and isinstance(digest, str):
                _read_production_file(root, carrier)
                result_refs.add((carrier, digest))
        produced_refs[step_id] = result_refs
        output_relations = [
            {"outputId": output_id, "relation": observations[output_id]["relation"]}
            for output_id in output_ids
        ]
        relations = [row["relation"] for row in (*observed_files, *output_relations)]
        # Match the formal impact lattice: known drift dominates incomplete
        # evidence, while the individual invalid/unknown observations remain visible.
        if "DIFFERS_FROM_DECLARED_DIGEST" in relations:
            own_standing = "BYTE_DRIFT_OBSERVED"
        elif any(relation.startswith("INVALID_") for relation in relations):
            own_standing = "UNKNOWN_INVALID_BYTE_BINDING"
        elif any(relation != "MATCHES_DECLARED_DIGEST" for relation in relations):
            own_standing = "UNKNOWN_BYTE_EVIDENCE"
        else:
            own_standing = "MATCHES_DECLARED_BYTES"
        direct_gaps = [
            gap for row in (*observed_files, *output_relations)
            if (gap := _unresolved_byte_evidence(row)) is not None
        ]
        # Keep missing evidence independent of known drift. A diamond shares
        # the same root identity rather than duplicating the original cause.
        unresolved_roots = {step_id} if direct_gaps else set()
        for predecessor in step["dependsOn"]:
            unresolved_roots.update(results[predecessor]["unresolvedByteEvidenceStepIds"])
        upstream = [results[dep]["impactStanding"] for dep in step["dependsOn"]]
        if own_standing == "BYTE_DRIFT_OBSERVED" or "REVALIDATE_REQUIRED" in upstream:
            impact = "REVALIDATE_REQUIRED"
        elif own_standing.startswith("UNKNOWN_") or "UNKNOWN_UPSTREAM" in upstream:
            impact = "UNKNOWN_UPSTREAM"
        else:
            impact = "NO_BYTE_DRIFT_OBSERVED"
        results[step_id] = {
            "stepId": step_id,
            "dependsOn": step["dependsOn"],
            "toolFamily": step["toolFamily"],
            "directByteStanding": own_standing,
            "impactStanding": impact,
            "fileObservations": observed_files,
            "dependencyByteLinks": dependency_links,
            "dependencyStanding": "DECLARED_CARRIER_MATCH_ONLY",
            "outputObservations": output_relations,
            "actionKey": None,
            "cacheReuseAuthorized": False,
            "unresolvedByteEvidence": direct_gaps,
            "unresolvedByteEvidenceStepIds": sorted(unresolved_roots),
        }
    return {
        "schemaVersion": 1,
        "kind": "ordivon.media.operation-impact-projection",
        "productionId": production["id"],
        "sourceManifestSha256": source_digest,
        "truthRole": "bounded-point-in-time-local-dependency-observation",
        "qualificationScope": {
            "evaluated": ["declared-local-byte-comparison", "declared-carrier-dependency-identity"],
            "notEvaluated": ["tool-and-environment-identity", "complete-recipe-identity", "historical-execution-use"],
            "requiredForActionQualification": ["exact-tool-and-environment-evidence", "complete-command-and-input-identity", "native-execution-evidence"],
        },
        "actionCachePresent": False,
        "cacheReuseAuthorized": False,
        "executionOrPublicationAuthorized": False,
        "rule": (
            "Dependency impacts are revalidation candidates, not build/rebuild obligations. "
            "A path+digest link validates declared carrier identity, not historical execution use. "
            "A matching byte cut is not an action cache hit; unknown inputs never imply unchanged."
        ),
        "steps": [results[step_id] for step_id in ordered],
        "revalidateStepIds": [
            step_id
            for step_id in ordered
            if results[step_id]["impactStanding"] == "REVALIDATE_REQUIRED"
        ],
        "unresolvedStepIds": [
            step_id
            for step_id in ordered
            if results[step_id]["unresolvedByteEvidenceStepIds"]
        ],
    }
