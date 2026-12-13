#!/usr/bin/env python3
"""Task-local verification-obligation compilation and verifier-binding resolution.

R1 deliberately compiles only existing Cognitive Circuit composition gates. It does not
invent domain properties, discover verifiers, rank providers, execute verification, grant
authority, or establish domain completion. Caller-authored task-local bindings identify the
verifier/provider that will discharge each obligation through the existing Composition Gate
result contract.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Collection
from pathlib import Path
from typing import Any, Literal, TypedDict

from .cognitive_circuit_r1 import (
    CircuitContractError,
    _load_json,
    _load_json_value,
    _validate_schema,
    canonical_digest,
    compile_manifest,
)
from .json_evidence import _canonical_bytes
from .manifest_changes import InputChange, input_change, manifest_context, scope_changes
from .verification_impact import _compare_validated_gate_source_scopes, _GateSourceIndex
from .verification_impact import (
    _cyclic_proof_members as _cyclic_proof_members,
)
from .verification_impact import (
    classify_observed_environment_delta as classify_observed_environment_delta,
)
from .verification_impact import (
    compare_gate_source_scopes as compare_gate_source_scopes,
)
from .verification_impact import (
    select_impacted_obligations as select_impacted_obligations,
)
from .verification_impact import (
    select_source_readset_impacts as select_source_readset_impacts,
)

ROOT = Path(__file__).resolve().parent
OBLIGATION_SET_SCHEMA = ROOT / "schemas" / "verification-obligation-set-v1.schema.json"
BINDING_SET_SCHEMA = ROOT / "schemas" / "verifier-binding-set-v1.schema.json"
RESOLUTION_SCHEMA = ROOT / "schemas" / "verifier-resolution-v1.schema.json"
MANIFEST_GOAL_SCHEMA = ROOT / "schemas" / "manifest-goal-navigation-v1.schema.json"


def _load_git_source_delta(path: Path) -> dict[str, Any]:
    return _load_json(
        path,
        git_byte_path_fields=frozenset(
            {"queryPrefix", "addedPaths", "removedPaths", "changedValuePaths"}
        ),
    )


def _load_task_local_json_list(path: Path) -> list[Any]:
    """Reject ambiguous proof/unknown-ref input before impact selection.

    This reuses the existing Composition JSON admission primitives; caller
    reports remain untrusted and acquire no execution or proof authority.
    """
    value = _load_json_value(path)
    if not isinstance(value, list):
        raise CircuitContractError("task-local proof input must be a JSON array")
    return value


def _immutable_git_manifest(
    repo: Path, commit: str, path: Path
) -> tuple[dict[str, Any], dict[str, str]]:
    """Read a regular Git blob at an exact commit; never consult the mutable checkout.

    This establishes only SOURCE bytes, not authenticated consumer evidence or
    installed/current verifier proof.
    """
    relative = path.as_posix()
    if (
        path.is_absolute()
        or not relative
        or any(part in ("", ".", "..") for part in relative.split("/"))
        or chr(0) in relative
    ):
        raise CircuitContractError(
            "source-bound impact needs an exact Git cut and canonical relative path"
        )

    # A caller's inherited GIT_DIR / GIT_OBJECT_DIRECTORY can redirect -C
    # to a foreign repository. Read only the explicitly supplied Git owner.
    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(*argv: str) -> bytes:
        try:
            # Exact SourceCut addresses Git's original objects, not any
            # mutable refs/replace overlay supplied by the local repository.
            return subprocess.check_output(
                ["git", "--no-replace-objects", "-C", str(repo), *argv],
                stderr=subprocess.PIPE,
                env=git_env,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            raise CircuitContractError("Git source cut or regular blob unavailable") from exc

    # Git supports both SHA-1 (40) and SHA-256 (64) storage formats.
    # Ask the repository for the actual object format rather than adopting
    # one hash algorithm as an implicit global LEGO/source-cut type.
    storage_format = git("rev-parse", "--show-object-format=storage").strip()
    if storage_format == b"sha1":
        object_id_width = 40
    elif storage_format == b"sha256":
        object_id_width = 64
    else:
        raise CircuitContractError("unsupported Git repository object format")
    if re.fullmatch(rf"[0-9a-f]{{{object_id_width}}}", commit) is None:
        raise CircuitContractError("source-bound impact needs an exact Git commit object ID")
    if git("cat-file", "-t", commit).strip() != b"commit":
        raise CircuitContractError("Git SourceCut must identify an immutable commit")
    # ls-tree rejects gitlinks, symlinks, missing path, and pathspec ambiguity.
    entries = [
        row
        for row in git("ls-tree", "-z", "--full-tree", commit, "--", relative).split(b"\x00")
        if row
    ]
    if len(entries) != 1 or b"\t" not in entries[0]:
        raise CircuitContractError("exact manifest Git path unavailable")
    meta, name = entries[0].split(b"\t", 1)
    if name.decode("utf-8", "surrogateescape") != relative:
        raise CircuitContractError("manifest pathspec did not identify an exact path")
    mode, kind, blob = meta.split()
    if kind != b"blob" or mode not in (b"100644", b"100755"):
        raise CircuitContractError("manifest must be a regular Git file")
    raw = git("cat-file", "blob", commit + ":" + relative)
    return _load_json(path, source_bytes=raw), {
        "commit": commit,
        "objectFormat": storage_format.decode("ascii"),
        "path": relative,
        "blobId": blob.decode("ascii"),
        "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "truthRole": "git-immutable-source-only-not-proof-reuse",
    }


def _unique_by(rows: list[dict[str, Any]], key: str, label: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        row_id = row[key]
        if row_id in result:
            raise CircuitContractError(f"duplicate {label}: {row_id}")
        result[row_id] = row
    return result


def _obligation_from_gate(
    *,
    circuit_ref: dict[str, str],
    gate: dict[str, Any],
) -> dict[str, Any]:
    obligation: dict[str, Any] = {
        "gateId": gate["id"],
        "sourceGateDigest": canonical_digest(gate),
        "circuitRef": dict(circuit_ref),
        "producerStageId": gate["producerStageId"],
        "consumerStageId": gate["consumerStageId"],
        "assumption": gate["assumption"],
        "guarantee": gate["guarantee"],
        "verifierOwnerId": gate["verifierOwnerId"],
        "supportScope": gate["supportScope"],
        "required": gate["required"],
        "requiredStanding": "SATISFIED",
        "resultKind": "ordivon.composition-gate-result",
        "nonClaims": [
            "This obligation is a task-local projection of an existing Composition Gate.",
            "Discharging it establishes only the named support scope, not domain acceptance.",
        ],
    }
    obligation["obligationDigest"] = canonical_digest(obligation)
    return obligation


def compile_verification_obligations(manifest: dict[str, Any]) -> dict[str, Any]:
    """Compile R1 Composition Gates into exact task-local verification obligations."""

    compiled = compile_manifest(manifest)
    return _project_validated_obligations(manifest, compiled["manifestDigest"])


def _project_validated_obligations(
    manifest: dict[str, Any], manifest_digest: str
) -> dict[str, Any]:
    """Project the manifest validated in the same synchronous call."""
    circuit_ref = {
        "id": manifest["circuitId"],
        "digest": manifest_digest,
    }
    obligations = [
        _obligation_from_gate(circuit_ref=circuit_ref, gate=gate)
        for gate in sorted(manifest["gateRequirements"], key=lambda item: item["id"])
    ]
    projection: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.verification-obligation-set",
        "truthRole": "task-local-non-authoritative-verification-obligation-projection",
        "circuitRef": circuit_ref,
        "obligations": obligations,
        "requiredGateIds": sorted(
            obligation["gateId"] for obligation in obligations if obligation["required"]
        ),
        "nonClaims": [
            "This projection does not discover, select, rank, or execute verifiers.",
            "This projection grants no Tool, credential, workflow, retry, or domain authority.",
            "Verification closure does not establish domain acceptance.",
        ],
    }
    projection["obligationSetDigest"] = canonical_digest(projection)
    _validate_schema(projection, OBLIGATION_SET_SCHEMA, "verification obligation set")
    return projection


def _validated_obligation_index(value: dict[str, Any]) -> dict[str, dict[str, Any]]:
    _validate_schema(value, OBLIGATION_SET_SCHEMA, "verification obligation set")
    obligations = _unique_by(value["obligations"], "gateId", "verification obligation gateId")

    expected_required = sorted(
        obligation["gateId"] for obligation in obligations.values() if obligation["required"]
    )
    if value["requiredGateIds"] != expected_required:
        raise CircuitContractError("verification obligation requiredGateIds mismatch")

    for obligation in obligations.values():
        if obligation["circuitRef"] != value["circuitRef"]:
            raise CircuitContractError(
                f"verification obligation circuitRef mismatch: {obligation['gateId']}"
            )
        embedded = obligation["obligationDigest"]
        base = dict(obligation)
        del base["obligationDigest"]
        if canonical_digest(base) != embedded:
            raise CircuitContractError(
                f"verification obligation digest mismatch: {obligation['gateId']}"
            )

    set_digest = value["obligationSetDigest"]
    base_set = dict(value)
    del base_set["obligationSetDigest"]
    if canonical_digest(base_set) != set_digest:
        raise CircuitContractError("verification obligation set digest mismatch")
    return obligations


def validate_obligation_set(value: dict[str, Any]) -> None:
    _validated_obligation_index(value)


def resolve_verifier_bindings(
    obligation_set: dict[str, Any],
    binding_set: dict[str, Any],
) -> dict[str, Any]:
    """Validate exact caller-authored verifier bindings against one obligation set.

    "Resolve" here means deterministic binding validation only. This function performs no
    registry lookup, provider discovery, availability probe, ranking, or verifier execution.
    """

    obligations = _validated_obligation_index(obligation_set)
    _validate_schema(binding_set, BINDING_SET_SCHEMA, "verifier binding set")

    if binding_set["circuitRef"] != obligation_set["circuitRef"]:
        raise CircuitContractError("verifier binding set circuitRef mismatch")
    if binding_set["obligationSetDigest"] != obligation_set["obligationSetDigest"]:
        raise CircuitContractError("verifier binding set targets a stale/different obligation set")

    bindings = _unique_by(binding_set["bindings"], "gateId", "verifier binding gateId")

    unknown = sorted(set(bindings) - set(obligations))
    if unknown:
        raise CircuitContractError(f"verifier bindings reference unknown obligations: {unknown}")

    resolved: list[dict[str, Any]] = []
    for gate_id in sorted(bindings):
        binding = bindings[gate_id]
        obligation = obligations[gate_id]
        if binding["obligationDigest"] != obligation["obligationDigest"]:
            raise CircuitContractError(f"verifier binding obligation digest mismatch: {gate_id}")
        if binding["verifierOwnerId"] != obligation["verifierOwnerId"]:
            raise CircuitContractError(f"verifier binding owner mismatch: {gate_id}")
        if binding["supportScope"] != obligation["supportScope"]:
            raise CircuitContractError(f"verifier binding support scope mismatch: {gate_id}")

        resolved.append(
            {
                "gateId": gate_id,
                "obligationDigest": obligation["obligationDigest"],
                "verifierOwnerId": binding["verifierOwnerId"],
                "verifierRef": dict(binding["verifierRef"]),
                "verifierClass": binding["verifierClass"],
                "nativeSpecificationRef": (
                    None
                    if binding["nativeSpecificationRef"] is None
                    else dict(binding["nativeSpecificationRef"])
                ),
                "supportScope": binding["supportScope"],
            }
        )

    missing_required = sorted(
        gate_id
        for gate_id, obligation in obligations.items()
        if obligation["required"] and gate_id not in bindings
    )
    unbound_optional = sorted(
        gate_id
        for gate_id, obligation in obligations.items()
        if not obligation["required"] and gate_id not in bindings
    )
    # An empty set of required gates cannot witness any verified cross-owner
    # contract. Binding completeness is an evidence claim, not vacuous truth.
    required_ids = {gate_id for gate_id, item in obligations.items() if item["required"]}
    mechanical_resolution = bool(required_ids) and not missing_required
    standing = "VERIFIER_BINDINGS_RESOLVED" if mechanical_resolution else "VERIFIER_BINDINGS_OPEN"

    projection: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": "ordivon.verifier-resolution",
        "truthRole": "task-local-non-authoritative-verifier-binding-projection",
        "circuitRef": dict(obligation_set["circuitRef"]),
        "obligationSetDigest": obligation_set["obligationSetDigest"],
        "bindingSetDigest": canonical_digest(binding_set),
        "standing": standing,
        "resolvedBindings": resolved,
        "missingRequiredGateIds": missing_required,
        "unboundOptionalGateIds": unbound_optional,
        "mechanicalResolution": mechanical_resolution,
        "executionAuthorityGranted": False,
        "domainAcceptanceEstablished": False,
        "claimBoundary": (
            "Resolution means only that every required task-local obligation has an exact "
            "caller-authored verifier binding whose owner, obligation digest, and support "
            "scope match. It does not prove verifier availability, execute verification, "
            "grant authority, discharge a gate, or establish domain acceptance."
        ),
    }
    projection["resolutionDigest"] = canonical_digest(projection)
    _validate_schema(projection, RESOLUTION_SCHEMA, "verifier resolution")
    return projection


type _BindingStanding = Literal[
    "NOT_COMPARED", "CALLER_BOUND", "MISSING_REQUIRED", "UNBOUND_OPTIONAL"
]


class _GateWitness(TypedDict):
    directGateChange: Literal["ADDED", "EDITED", "UNCHANGED"]
    bindingStanding: _BindingStanding
    gateId: str
    obligationDigest: str
    verifierOwnerId: str
    supportScope: str
    standing: Literal["UNKNOWN", "RECHECK_REQUIRED"]
    changedDependencyRefs: list[str]


def _manifest_goal_navigation(
    obligations: list[dict[str, Any]],
    selection: dict[str, Any],
    alternatives: list[list[str]],
    *,
    previous: dict[str, Any],
    gates: dict[str, dict[str, Any]],
    changed: set[str],
    resolution: dict[str, Any] | None,
) -> dict[str, Any]:
    """Explain the selected OR branches without weakening the global validation."""
    nav = project_goal_navigation(obligations, selection, alternatives)
    requested = {ref for branch in nav["alternatives"] for ref in branch["goalRefs"]}
    old = {g["gateId"]: g["sourceGateDigest"] for g in previous["obligations"]}
    bindings: dict[str, _BindingStanding] = {}
    if resolution is not None:
        bindings.update(dict.fromkeys(resolution["missingRequiredGateIds"], "MISSING_REQUIRED"))
        bindings.update(dict.fromkeys(resolution["unboundOptionalGateIds"], "UNBOUND_OPTIONAL"))
        for row in resolution["resolvedBindings"]:
            bindings[row["gateId"]] = "CALLER_BOUND"

    standings = {r["id"]: r["standing"] for r in selection["standingByObligation"]}
    witnesses: dict[str, _GateWitness] = {}
    for proof in obligations:
        ref = proof["id"]
        if ref not in requested:
            continue
        gate = gates[ref]
        gid = gate["gateId"]
        # A changed upstream scope does not imply an edit to the gate itself.
        # These are exact gate digests from the same two validated projections.
        witnesses[ref] = {
            "gateId": gid,
            "directGateChange": (
                "ADDED"
                if gid not in old
                else "EDITED"
                if old[gid] != gate["sourceGateDigest"]
                else "UNCHANGED"
            ),
            "bindingStanding": bindings[gid] if resolution is not None else "NOT_COMPARED",
            "obligationDigest": gate["obligationDigest"],
            "verifierOwnerId": gate["verifierOwnerId"],
            "supportScope": gate["supportScope"],
            "standing": standings[ref],
            "changedDependencyRefs": sorted(changed.intersection(proof["dependsOn"])),
        }
    return {
        **nav,
        "gateWitnesses": witnesses,
        "executionAuthorityGranted": False,
        "domainAcceptanceEstablished": False,
    }


def select_manifest_gate_impacts(
    *,
    previous_manifest: dict[str, Any],
    current_manifest: dict[str, Any],
    previous_binding_set: dict[str, Any] | None = None,
    current_binding_set: dict[str, Any] | None = None,
    goal_alternatives: list[list[str]] | None = None,
    gate_alternatives: list[list[str]] | None = None,
    include_change_evidence: bool = True,
) -> dict[str, Any]:
    """Compare exact task-local manifest property inputs through the existing selector.

    This handles only the two supplied, already-validated manifest JSON values.
    It does not certify source provenance, an Owner query/readset, installed
    currentness, or verifier assumptions outside those manifests. Unchanged
    gate proofs therefore remain UNKNOWN, never proof-reuse qualified.
    """
    previous_compiled = compile_manifest(previous_manifest)
    previous_digest = previous_compiled["manifestDigest"]
    previous = _project_validated_obligations(previous_manifest, previous_digest)
    current_compiled = compile_manifest(current_manifest)
    current_digest = current_compiled["manifestDigest"]
    current = _project_validated_obligations(current_manifest, current_digest)
    if previous_manifest["circuitId"] != current_manifest["circuitId"]:
        raise CircuitContractError("cannot compare different circuit identities")

    # Reuse the existing R2.1 source-scope operator. Its bounded upstream
    # closure already understands producer/consumer stages, incoming edges,
    # method/capability bindings and other premises of the same consumer.
    # Computing another all-non-Gate hash would invalidate unrelated branches.
    old_index, new_index = _GateSourceIndex(previous_manifest), _GateSourceIndex(current_manifest)
    scoped = _compare_validated_gate_source_scopes(
        old_index, new_index, previous_digest, current_digest
    )
    all_current = {item["gateId"] for item in current["obligations"]}
    added = scoped["addedGateIds"]
    removed = scoped["removedGateIds"]

    # Membership changes are local to the upstream gate readset of each consumer.
    old_context, new_context = (
        manifest_context(previous_manifest),
        manifest_context(current_manifest),
    )
    shared_changed = canonical_digest(old_context) != canonical_digest(new_context)
    local_changed = sorted(set(scoped["changedGateIds"]) | set(added))

    if (previous_binding_set is None) != (current_binding_set is None):
        raise CircuitContractError("both previous and current verifier binding sets are required")

    # These exact binding resolutions validate a caller-authored claim; they do
    # not authenticate a verifier installation, execution or proof. Keep the
    # binding change separate from the Gate's source/contract change.
    binding_pair = previous_binding_set is not None and current_binding_set is not None
    changed_verifier_gates: list[str] = []
    old_bindings: dict[str, dict[str, Any]] = {}
    new_bindings: dict[str, dict[str, Any]] = {}
    previous_resolution = None
    current_resolution = None
    if binding_pair:
        previous_resolution = resolve_verifier_bindings(previous, previous_binding_set)
        current_resolution = resolve_verifier_bindings(current, current_binding_set)

        # Each binding resolver already checks the exact obligation digest for
        # its own SourceCut. That digest also includes the whole manifest and
        # changes for unrelated Gates: it is NOT a verifier-identity delta.
        # Actual Gate proposition changes are handled by source:gate refs.
        def verifier_identity(row: dict[str, Any]) -> dict[str, Any]:
            return {key: value for key, value in row.items() if key != "obligationDigest"}

        old_bindings = {
            row["gateId"]: verifier_identity(row) for row in previous_resolution["resolvedBindings"]
        }
        new_bindings = {
            row["gateId"]: verifier_identity(row) for row in current_resolution["resolvedBindings"]
        }
        changed_verifier_gates = sorted(
            gate_id
            for gate_id in all_current
            if old_bindings.get(gate_id) != new_bindings.get(gate_id)
        )

    shared_ref = "source:manifest-shared"

    def gate_ref(gate_id: str) -> str:
        return f"source:gate:{gate_id}"

    def verifier_ref(gate_id: str) -> str:
        return f"binding:verifier:{gate_id}"

    authority_refs = [shared_ref] + [gate_ref(key) for key in sorted(all_current)]
    if binding_pair:
        authority_refs.extend(verifier_ref(key) for key in sorted(all_current))
    proof_gates = {f"proof:gate:{g['gateId']}": g for g in current["obligations"]}
    obligations = [
        {
            "id": ref,
            "dependsOn": [shared_ref, gate_ref(gate["gateId"])]
            + ([verifier_ref(gate["gateId"])] if binding_pair else []),
            # A syntactically complete manifest does NOT account for verifier,
            # installed code, authorization, environment or dynamic consumer reads.
            "dependenciesComplete": False,
        }
        for ref, gate in proof_gates.items()
    ]
    changed_refs = [gate_ref(gate_id) for gate_id in local_changed]
    changed_refs.extend(verifier_ref(gate_id) for gate_id in changed_verifier_gates)
    if shared_changed:
        changed_refs.append(shared_ref)
    selection = select_impacted_obligations(
        authority_refs=authority_refs,
        obligations=obligations,
        changed_refs=changed_refs,
    )
    projection = {
        "kind": "ordivon.task-local-manifest-gate-impact",
        "truthRole": "source-manifest-projection-not-proof-admission",
        "previousObligationSetDigest": previous["obligationSetDigest"],
        "currentObligationSetDigest": current["obligationSetDigest"],
        "sharedManifestContextChanged": shared_changed,
        "changedLocalGateIds": local_changed,
        "addedGateIds": added,
        "removedGateIds": removed,
        "selection": selection,
        "proofReuseAdmissible": False,
        "nonClaims": [
            "The manifest objects are caller supplied; source query provenance is not certified.",
            "Shared context covers global manifest premises and Gate membership only.",
            "Gate source deltas reuse existing scoped upstream closure.",
            "An unchanged gate with unresolved verifier/environment deps stays UNKNOWN.",
            "Removed gates need separate actual consumer and proof-retirement qualification.",
        ],
    }
    if binding_pair:
        projection.update(
            {
                "changedVerifierBindingGateIds": changed_verifier_gates,
                "previousVerifierResolutionDigest": previous_resolution["resolutionDigest"],
                "currentVerifierResolutionDigest": current_resolution["resolutionDigest"],
                "verifierBindingComparisonQualification": "CALLER_AUTHORED_BINDINGS_ONLY",
            }
        )
        projection["nonClaims"].append(
            "Verifier/artifact/native specification references are caller-authored; "
            "their digest equality or binding resolution is not a verified runtime readset."
        )
    if gate_alternatives is not None:
        if goal_alternatives is not None:
            raise CircuitContractError("choose gate IDs or proof references, not both")
        # Both namespaces permit colons. Resolve by exact lookup in this cut.
        by_gate = {gate["gateId"]: ref for ref, gate in proof_gates.items()}
        _validate_alternatives(gate_alternatives, by_gate, "gate IDs")
        goal_alternatives = [[by_gate[gid] for gid in group] for group in gate_alternatives]
    if goal_alternatives is not None:
        nav = _manifest_goal_navigation(
            obligations,
            selection,
            goal_alternatives,
            previous=previous,
            gates=proof_gates,
            changed=set(changed_refs),
            resolution=current_resolution,
        )
        if include_change_evidence:
            evidence: dict[str, list[InputChange]] = {}
            for witness in nav["gateWitnesses"].values():
                gid = witness["gateId"]
                triggers = witness["changedDependencyRefs"]
                if shared_ref in triggers and shared_ref not in evidence:
                    evidence[shared_ref] = [
                        input_change(
                            "manifest", current_manifest["circuitId"], old_context, new_context
                        )
                    ]
                if gate_ref(gid) in triggers:
                    evidence[gate_ref(gid)] = (
                        scope_changes(old_index.scope(gid), new_index.scope(gid))
                        if gid in old_index.gates
                        else [input_change("gateRequirements", gid, None, new_index.gates[gid])]
                    )
                if verifier_ref(gid) in triggers:
                    evidence[verifier_ref(gid)] = [
                        input_change(
                            "verifierIdentity", gid, old_bindings.get(gid), new_bindings.get(gid)
                        )
                    ]
            nav["changeEvidence"] = evidence
        projection["goalNavigation"] = nav
    return projection


def _requalify_git_source_delta(repo: Path, delta: dict[str, Any]) -> dict[str, Any]:
    """Recompute one caller-supplied Git delta through the native source owner."""

    if not isinstance(delta, dict) or delta.get("kind") != "ordivon.git-source-membership-delta":
        raise CircuitContractError("select-impact needs an exact Git source delta")
    if (
        delta.get("gitSourceQueryComplete") is not True
        or delta.get("proofReuseAdmissible") is not False
    ):
        raise CircuitContractError("select-impact cannot promote unqualified Git source evidence")
    try:
        cuts = delta.get("sourceCuts")
        if not isinstance(cuts, dict):
            raise ValueError("sourceCuts must specify immutable Git commits")
        owner_tool = Path(__file__).resolve().parents[4] / "tools/repo/source_history_legos.py"
        if not owner_tool.is_file() or owner_tool.is_symlink():
            raise ValueError("Git owner query entrypoint unavailable")

        def require_qualified_owner_tool() -> None:
            # Exact provenance covers the finite direct local producer readset.
            relatives = (
                "tools/repo/source_history_legos.py",
                "tools/repo/affected_owners.py",
                "tools/repo/source_content_facets.py",
            )
            tree_entry = subprocess.run(
                [
                    "git",
                    "--no-replace-objects",
                    "-C",
                    str(owner_tool.parents[2]),
                    "ls-tree",
                    "-z",
                    "--full-tree",
                    "HEAD",
                    "--",
                    *relatives,
                ],
                capture_output=True,
                check=False,
            )
            # Share a native tree observation within this qualification only.
            # Before/after checks and exact committed/worktree bytes stay independent.
            records = tree_entry.stdout.split(b"\x00")
            for relative in relatives:
                producer = owner_tool.parents[2] / relative
                expected = rb"(100644|100755) blob [0-9a-f]{40,64}\t" + re.escape(
                    relative.encode("utf-8")
                )
                if (
                    tree_entry.returncode != 0
                    or records[-1] != b""
                    or len(records) != len(relatives) + 1
                    or sum(re.fullmatch(expected, record) is not None for record in records) != 1
                ):
                    raise CircuitContractError(
                        "native Git query producer Git tree mode is not regular: " + relative
                    )
                committed = subprocess.run(
                    [
                        "git",
                        "--no-replace-objects",
                        "-C",
                        str(owner_tool.parents[2]),
                        "show",
                        "HEAD:" + relative,
                    ],
                    capture_output=True,
                    check=False,
                )
                if (
                    committed.returncode != 0
                    or not producer.is_file()
                    or producer.is_symlink()
                    or committed.stdout != producer.read_bytes()
                ):
                    raise CircuitContractError(
                        "native Git query producer differs from its Git SourceCut: " + relative
                    )

        require_qualified_owner_tool()
        native_query = subprocess.run(
            [
                sys.executable,
                str(owner_tool),
                "--repo",
                str(repo),
                "--left",
                cuts.get("previous"),
                "--right",
                cuts.get("current"),
                "--impact-prefix",
                delta.get("queryPrefix"),
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        require_qualified_owner_tool()
        if native_query.returncode != 0:
            raise ValueError("native Git source query failed")
        qualified = json.loads(native_query.stdout)
    except CircuitContractError:
        raise
    except (ValueError, OSError, TypeError) as exc:
        raise CircuitContractError(
            "select-impact requires independently recomputable native Git scope"
        ) from exc
    if qualified != delta:
        raise CircuitContractError(
            "select-impact Git report differs from exact native source delta"
        )
    roots, changes = qualified["authorityRefs"], qualified["changedRefs"]
    if (
        not isinstance(roots, list)
        or not isinstance(changes, list)
        or any(not isinstance(ref, str) for ref in roots + changes)
        or not set(changes).issubset(set(roots))
    ):
        raise CircuitContractError(
            "Git impact changed refs must belong to same scoped authority set"
        )
    return qualified


def action_view(result: dict[str, Any]) -> dict[str, Any]:
    """Read-only CLI view. Keep operation constraints outside the caller's OR."""
    nav = result["goalNavigation"]
    selection = result.get("selection", result)
    return {
        "kind": "ordivon.task-local-goal-actions",
        "fullImpactIncluded": False,
        "selectionBasisDigest": selection["basisDigest"],
        "proofReuseAdmissible": False,
        **{
            k: result[k]
            for k in (
                "operationRef",
                "effectRef",
                "recommendedNextRead",
                "automaticRetryAdmissible",
                "providerEffectEstablished",
                "navigationComparison",
                # Equal changed refs need not have equal source or verifier identities.
                "previousObligationSetDigest",
                "currentObligationSetDigest",
                "previousVerifierResolutionDigest",
                "currentVerifierResolutionDigest",
                "verifierBindingComparisonQualification",
                "gitSourceCuts",
                "addedGateIds",
                "removedGateIds",
            )
            if k in result
        },
        "goalNavigation": {
            **{key: value for key, value in nav.items() if key != "changeEvidence"},
            "alternatives": [
                {"goalRefs": row["goalRefs"], "additionalActions": row["additionalActions"]}
                for row in nav["alternatives"]
            ],
        },
    }


def load_goal_alternatives(path: Path) -> list[list[str]]:
    document = _load_json(path)
    if set(document) != {"alternatives"} or not isinstance(document["alternatives"], list):
        raise CircuitContractError("goal document requires exactly alternatives")
    return document["alternatives"]


def _validate_alternatives(
    alternatives: list[list[str]], known: Collection[str], label: str
) -> None:
    if not isinstance(alternatives, list) or not alternatives:
        raise CircuitContractError("goal alternatives must be a nonempty array")
    for group in alternatives:
        if (
            not isinstance(group, list)
            or not group
            or any(not isinstance(ref, str) or ref not in known for ref in group)
        ):
            raise CircuitContractError(f"each goal alternative needs known {label}")


def project_goal_navigation(
    obligations: list[dict[str, Any]],
    impact: dict[str, Any],
    alternatives: list[list[str]],
) -> dict[str, Any]:
    """Reverse closure of caller-declared OR alternatives of AND obligations.

    The full graph has already been validated by the existing impact selector.
    Subsumption is only over declared prerequisite sets, never proof standing,
    owner authority or permission to omit an actual effect reconciliation.
    """
    claims = {row["id"]: row for row in obligations}
    _validate_alternatives(alternatives, claims, "obligation references")
    groups = {tuple(sorted(set(group))) for group in alternatives}

    closures: dict[tuple[str, ...], frozenset[str]] = {}
    for group in sorted(groups):
        seen: set[str] = set()
        pending = list(group)
        while pending:
            ref = pending.pop()
            if ref in seen:
                continue
            seen.add(ref)
            if ref in claims:
                pending.extend(claims[ref]["dependsOn"])
        closures[group] = frozenset(seen)

    # Exact equality of prerequisite closures is navigation-equivalence only.
    # Keep a stable representative; strict supersets require at least the
    # prerequisites of another caller-declared alternative.
    minimal: list[tuple[str, ...]] = []
    for group in sorted(groups, key=lambda g: (len(closures[g]), g)):
        if not any(closures[other] <= closures[group] for other in minimal):
            minimal.append(group)

    standing = {row["id"]: row["standing"] for row in impact["standingByObligation"]}
    cause_rows = impact["resolutionFrontier"]["causes"]
    # Factor by typed cause, action AND reference. A single proof may
    # need both cycle discharge and readset qualification. Rechecking a
    # changed proof never resolves an independent uncertainty.
    actions: list[set[tuple[str, str, str]]] = []
    rows = []
    for group in sorted(minimal):
        refs = closures[group]
        unresolved = sorted(
            ref for ref in refs if ref in standing and standing[ref] != "REUSE_CANDIDATE"
        )
        items = {
            (cause["kind"], cause["nextAction"], ref)
            for cause in cause_rows
            for ref in cause["refs"]
            if ref in refs or cause.get("scope") == "ALL_OBLIGATIONS"
        }
        causes = {ref for _, _, ref in items}
        items.update(
            ("RECHECK_REQUIRED", "RECHECK_OBLIGATIONS", ref)
            for ref in unresolved
            if standing[ref] == "RECHECK_REQUIRED"
        )
        actions.append(items)
        rows.append(
            {
                "goalRefs": list(group),
                "dependencyRefs": sorted(refs),
                "unresolvedObligationRefs": unresolved,
                "unresolvedCauseRefs": sorted(causes),
            }
        )

    def grouped(items: set[tuple[str, str, str]]) -> list[dict[str, Any]]:
        by_kind: dict[tuple[str, str], list[str]] = {}
        for kind, action, ref in sorted(items):
            by_kind.setdefault((kind, action), []).append(ref)
        return [
            {"kind": kind, "nextAction": action, "refs": refs}
            for (kind, action), refs in by_kind.items()
        ]

    common = set.intersection(*actions)
    for row, items in zip(rows, actions, strict=True):
        row["additionalActions"] = grouped(items - common)
    return {
        "commonActions": grouped(common),
        "truthRole": "caller-declared-goal-relative-navigation",
        "alternatives": rows,
        "subsumedGoalSets": [list(group) for group in sorted(groups - set(minimal))],
        "proofAcceptanceEstablished": False,
        "nonClaims": [
            "OR equivalence is declared by the caller, not authenticated.",
            "REUSE_CANDIDATE is not proof acceptance.",
            "Subsumption is navigation only; the complete impact and effect fence remain.",
        ],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    compile_parser = sub.add_parser("compile-obligations")
    compile_parser.add_argument("manifest", type=Path)

    resolve_parser = sub.add_parser("resolve-bindings")
    resolve_parser.add_argument("obligation_set", type=Path)
    resolve_parser.add_argument("binding_set", type=Path)

    observed_parser = sub.add_parser("impact-observations")
    observed_parser.add_argument("previous_observations", type=Path)
    observed_parser.add_argument("current_observations", type=Path)
    observed_parser.add_argument("task_local_graph", type=Path)

    impact_parser = sub.add_parser("select-impact")
    impact_parser.add_argument("git_source_delta", type=Path)
    impact_parser.add_argument("obligations", type=Path)
    # A caller-supplied JSON report is not native Git evidence. Verify it
    # against the exact immutable source cuts before using it for scheduling.
    impact_parser.add_argument("--repo", type=Path, required=True)
    impact_parser.add_argument("--unknown-refs", type=Path)
    readset_parser = sub.add_parser("impact-readsets")
    readset_parser.add_argument("git_source_delta", type=Path)
    readset_parser.add_argument("source_readset_evidence", type=Path)
    readset_parser.add_argument("--repo", type=Path, required=True)

    sub.add_parser("manifest-goal-schema", help="JSON Schema of impact-manifests goalNavigation")
    manifest_parser = sub.add_parser("impact-manifests")
    manifest_parser.add_argument("previous_manifest", type=Path)
    manifest_parser.add_argument("current_manifest", type=Path)
    manifest_parser.add_argument("--previous-bindings", type=Path)
    manifest_parser.add_argument("--current-bindings", type=Path)
    manifest_parser.add_argument("--git-repo", type=Path)
    manifest_parser.add_argument("--previous-sourcecut")
    manifest_parser.add_argument("--current-sourcecut")
    manifest_parser.add_argument(
        "--expect-result",
        type=Path,
        metavar="FILE",
        help="Compare an earlier complete JSON result with this recomputation; fail on difference. "
        "No proof acceptance or execution authority.",
    )
    for command in (impact_parser, observed_parser, manifest_parser):
        command.add_argument(
            "--actions-only",
            action="store_true",
            help=(
                "Require --gate or --goal-alternatives. Omit field changes and full impact."
                if command is manifest_parser
                else "Show only goal actions. Requires --goal-alternatives."
            ),
        )
        targets = command.add_mutually_exclusive_group()
        if command is manifest_parser:
            targets.add_argument(
                "--gate",
                dest="gate_alternatives",
                action="append",
                nargs="+",
                metavar="GATE_ID",
                help="Require all listed manifest gate IDs together. Repeat --gate for alternatives.",
            )
        targets.add_argument(
            "--goal-alternatives",
            type=Path,
            metavar="FILE",
            help='JSON {"alternatives":[["ID"],["ID","ID"]]} with OR of AND groups of obligation IDs',
        )

    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if getattr(args, "actions_only", False) and not args.goal_alternatives:
        if args.command != "impact-manifests":
            parser.error("--actions-only requires --goal-alternatives")
        if not args.gate_alternatives:
            parser.error("--actions-only requires --gate or --goal-alternatives")
    try:
        if args.command == "manifest-goal-schema":
            result = _load_json(MANIFEST_GOAL_SCHEMA)
        elif args.command == "compile-obligations":
            result = compile_verification_obligations(_load_json(args.manifest))
        elif args.command == "resolve-bindings":
            result = resolve_verifier_bindings(
                _load_json(args.obligation_set),
                _load_json(args.binding_set),
            )
        elif args.command == "impact-manifests":
            requested = (
                args.git_repo is not None,
                args.previous_sourcecut is not None,
                args.current_sourcecut is not None,
            )
            if any(requested) and not all(requested):
                raise CircuitContractError(
                    "Git source mode requires repository and both exact commits"
                )
            if all(requested):
                before, before_source = _immutable_git_manifest(
                    args.git_repo, args.previous_sourcecut, args.previous_manifest
                )
                after, after_source = _immutable_git_manifest(
                    args.git_repo, args.current_sourcecut, args.current_manifest
                )
            else:
                before, after = (
                    _load_json(args.previous_manifest),
                    _load_json(args.current_manifest),
                )
            result = select_manifest_gate_impacts(
                previous_manifest=before,
                current_manifest=after,
                previous_binding_set=(
                    None if args.previous_bindings is None else _load_json(args.previous_bindings)
                ),
                current_binding_set=(
                    None if args.current_bindings is None else _load_json(args.current_bindings)
                ),
                gate_alternatives=args.gate_alternatives,
                include_change_evidence=not args.actions_only,
                goal_alternatives=(
                    load_goal_alternatives(args.goal_alternatives)
                    if args.goal_alternatives
                    else None
                ),
            )
            if all(requested):
                result["gitSourceCuts"] = {"previous": before_source, "current": after_source}
        elif args.command == "impact-observations":
            # Natural owners still own the observations and physical receipts.
            # This is a task-local, non-executing source-to-proof adapter.
            graph = _load_json(args.task_local_graph)
            if not isinstance(graph, dict) or set(graph) != {"authorityRefs", "obligations"}:
                raise CircuitContractError(
                    "impact-observations requires task-local authorityRefs and obligations"
                )
            observed_before = _load_json(args.previous_observations)
            observed_after = _load_json(args.current_observations)
            if set(observed_before) != {"observations"} or set(observed_after) != {"observations"}:
                raise CircuitContractError(
                    "impact-observations requires exact observations envelopes"
                )
            # The graph supplies the *known finite* dependency scope. Missing
            # in both snapshots must not become a false reuse candidate.
            if not isinstance(graph["authorityRefs"], list):
                raise CircuitContractError("authorityRefs must be a JSON array")
            declared_environment_refs = [
                ref
                for ref in graph["authorityRefs"]
                if isinstance(ref, str)
                and ref.partition(":")[0]
                in {
                    "config",
                    "environment",
                    "installed",
                    "authority",
                    "provider",
                    "external",
                    "effect",
                }
            ]
            delta = classify_observed_environment_delta(
                previous=observed_before["observations"],
                current=observed_after["observations"],
                required_refs=declared_environment_refs,
            )
            selected = select_impacted_obligations(
                authority_refs=graph["authorityRefs"],
                obligations=graph["obligations"],
                changed_refs=delta["changedRefs"],
                unknown_refs=delta["unknownRefs"],
            )
            result = {
                "kind": "ordivon.task-local-environment-effect-impact",
                "truthRole": "caller-supplied-observations-not-owner-certified",
                "observationDelta": delta,
                "selection": selected,
                "proofReuseAdmissible": False,
            }
            if args.goal_alternatives:
                result["goalNavigation"] = project_goal_navigation(
                    graph["obligations"], selected, load_goal_alternatives(args.goal_alternatives)
                )
        elif args.command == "select-impact":
            qualified = _requalify_git_source_delta(
                args.repo, _load_git_source_delta(args.git_source_delta)
            )
            obligations = _load_task_local_json_list(args.obligations)
            unknown = _load_task_local_json_list(args.unknown_refs) if args.unknown_refs else None
            result = select_impacted_obligations(
                authority_refs=qualified["authorityRefs"],
                obligations=obligations,
                changed_refs=qualified["changedRefs"],
                unknown_refs=unknown,
            )
            if args.goal_alternatives:
                result["goalNavigation"] = project_goal_navigation(
                    obligations, result, load_goal_alternatives(args.goal_alternatives)
                )
        elif args.command == "impact-readsets":
            # Repo's path members are Git byte strings, not necessarily UTF-8.
            # Keep all non-path JSON values on the strict Unicode-scalar lane.
            qualified = _requalify_git_source_delta(
                args.repo,
                _load_git_source_delta(args.git_source_delta),
            )
            evidence = _load_json(
                args.source_readset_evidence,
                git_byte_path_fields=frozenset({"scopePrefix", "sourcePaths"}),
            )
            result = select_source_readset_impacts(
                git_source_delta=qualified,
                source_readset_evidence=evidence,
            )
        else:
            raise CircuitContractError(f"unknown verification command: {args.command}")
        if getattr(args, "actions_only", False):
            result = action_view(result)
        if args.command == "impact-manifests" and "goalNavigation" in result:
            _validate_schema(
                result["goalNavigation"], MANIFEST_GOAL_SCHEMA, "manifest goal navigation"
            )
        if args.command == "impact-manifests" and args.expect_result is not None:
            # The report is only an expectation, never an input to the compiler.
            # Compare canonical bytes, not Python equality or an asserted digest.
            if _canonical_bytes(_load_json(args.expect_result)) != _canonical_bytes(result):
                raise CircuitContractError(
                    "manifest impact result differs from independently recomputed report"
                )
    except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
        raise SystemExit(f"verification obligation R1 failed: {exc}") from exc

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
