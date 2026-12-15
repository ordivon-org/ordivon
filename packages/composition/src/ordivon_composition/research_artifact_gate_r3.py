#!/usr/bin/env python3
"""Research <-> Artifact publication seam verifier for Cross-domain R3.

The adapter understands a task-local seam binding, not repository topology.
It verifies only that a Research publication composition profile consumes
Artifact-owned carrier mechanics without lifting carrier PASS into scientific
truth, Human perceptual closure, venue authority, or submission completion.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ordivon_composition import (
    CircuitContractError,
    canonical_digest,
    compile_manifest,
    validate_gate_result,
)
from ordivon_composition.cross_domain_binding_r3 import resolve_repo_file, validate_binding

from .cognitive_circuit_r1 import _load_json as _load
from .verification_obligation_r1 import _immutable_git_manifest
from .verifier_identity import SourceVerifier

VERIFIER = SourceVerifier("verifier:research-artifact-gate-r3", Path(__file__))


def _evidence_ref(prefix: str, value: dict[str, Any]) -> str:
    return f"{prefix}:{canonical_digest(value)}"


def _profile_boundary_ok(
    profile: dict[str, Any],
    section: dict[str, Any],
) -> bool:
    bindings = profile.get("ownerBindings")
    if not isinstance(bindings, dict):
        return False
    return (
        profile.get("schemaVersion") == 1
        and profile.get("kind") == "research-publication-closure-composition-profile"
        and profile.get("truthRole") == "composition-profile-not-scientific-truth"
        and profile.get("runtimeOwner") is None
        and bindings.get("scientificTruth") == section["expectedScientificTruth"]
        and bindings.get("carrierMechanics") == section["expectedCarrierMechanics"]
        and bindings.get("distributionEffect") == section["expectedDistributionEffect"]
    )


def _dogfood_boundary_ok(dogfood: dict[str, Any]) -> bool:
    evaluation = dogfood.get("evaluation")
    nonclaims = dogfood.get("nonClaims")
    if not isinstance(evaluation, dict) or not isinstance(nonclaims, list):
        return False
    text = "\n".join(str(item) for item in nonclaims)
    machine_pass = evaluation.get("machineStanding") == "PASS"
    standing = evaluation.get("standing")
    human_gate_consistent = standing in {"PASS", "PENDING_HUMAN"}
    if standing == "PENDING_HUMAN":
        human_gate_consistent = "HUMAN_PERCEPTUAL_SIGNOFF" in evaluation.get("humanGates", [])
    return (
        dogfood.get("schemaVersion") == 1
        and dogfood.get("kind") == "research-publication-carrier-dogfood-receipt"
        and machine_pass
        and human_gate_consistent
        and "does not establish scientific correctness" in text
        and "does not satisfy Human perceptual signoff" in text
    )


def build_gate_result(
    manifest: dict[str, Any],
    binding: dict[str, Any],
    profile: dict[str, Any],
    dogfood: dict[str, Any],
    *,
    gate_id: str = "gate:research-artifact-carrier",
) -> dict[str, Any]:
    validate_binding(binding)
    section = binding["researchArtifact"]
    compiled = compile_manifest(manifest)
    gates = {row["id"]: row for row in manifest["gateRequirements"]}
    gate = gates.get(gate_id)
    if gate is None:
        raise CircuitContractError(f"manifest does not declare {gate_id}")

    profile_ok = _profile_boundary_ok(profile, section)
    dogfood_ok = _dogfood_boundary_ok(dogfood)
    standing = "SATISFIED" if profile_ok and dogfood_ok else "UNSATISFIED"

    result = {
        "schemaVersion": 1,
        "kind": "ordivon.composition-gate-result",
        "circuitId": manifest["circuitId"],
        "manifestDigest": compiled["manifestDigest"],
        "gateId": gate_id,
        **VERIFIER.result_fields(gate),
        "standing": standing,
        "evidenceRefs": [
            f"r3-binding:{canonical_digest(binding)}",
            _evidence_ref("research-profile", profile),
            _evidence_ref("artifact-publication-dogfood", dogfood),
        ],
        "supportScope": gate["supportScope"],
        "nonClaims": [
            "Artifact carrier machine PASS is not scientific correctness.",
            "Artifact carrier machine PASS is not Human perceptual signoff.",
            "Artifact does not become venue-policy or submission authority.",
        ],
    }
    validate_gate_result(manifest, compiled, result)
    return result


def build_source_bound_gate_result(
    manifest: dict[str, Any],
    repo_root: Path,
    source_commit: str,
    binding_path: Path,
) -> dict[str, Any]:
    """Recompute the bounded gate from one immutable Git cut.

    Exact source provenance does not authenticate the historical carrier
    receipt, certify an installed verifier, or establish publication closure.
    """
    binding, binding_source = _immutable_git_manifest(repo_root, source_commit, binding_path)
    validate_binding(binding)
    section = binding["researchArtifact"]
    profile, profile_source = _immutable_git_manifest(
        repo_root, source_commit, Path(section["profilePath"])
    )
    dogfood, dogfood_source = _immutable_git_manifest(
        repo_root, source_commit, Path(section["dogfoodPath"])
    )
    result = build_gate_result(manifest, binding, profile, dogfood)
    result["evidenceRefs"].extend(
        [
            f"git-source-cut:{source_commit}",
            _evidence_ref("binding-source", binding_source),
            _evidence_ref("research-profile-source", profile_source),
            _evidence_ref("artifact-dogfood-source", dogfood_source),
        ]
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    VERIFIER.add_argument(parser)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("binding", type=Path)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument(
        "--evidence-sourcecut",
        help="Exact Git commit for repo-relative binding and referenced evidence inputs",
    )
    parser.add_argument(
        "--check-current-result",
        type=Path,
        help="Require an existing result to equal the freshly recomputed source-bound report",
    )
    args = parser.parse_args()
    if args.check_current_result is not None and args.evidence_sourcecut is None:
        parser.error("--check-current-result requires --evidence-sourcecut")
    try:
        manifest = _load(args.manifest)
        if args.evidence_sourcecut is not None:
            result = build_source_bound_gate_result(
                manifest,
                args.repo_root,
                args.evidence_sourcecut,
                args.binding,
            )
            if args.check_current_result is not None and canonical_digest(
                _load(args.check_current_result)
            ) != canonical_digest(result):
                raise CircuitContractError(
                    "reported gate result differs from current exact source-bound result"
                )
        else:
            binding = _load(args.binding)
            validate_binding(binding)
            section = binding["researchArtifact"]
            result = build_gate_result(
                manifest,
                binding,
                _load(resolve_repo_file(args.repo_root, section["profilePath"])),
                _load(resolve_repo_file(args.repo_root, section["dogfoodPath"])),
            )
    except (OSError, json.JSONDecodeError, CircuitContractError) as exc:
        raise SystemExit(f"research-artifact gate R3 failed: {exc}") from exc
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
