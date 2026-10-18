from __future__ import annotations

from pathlib import Path
from typing import Any

from artifact_core.contracts import file_fact
from artifact_core.json_validation import load_json, validate_json_document
from artifact_core.profile_v1 import validate_profile_v1 as validate_profile
from artifact_evidence.vsa import (
    IN_TOTO_STATEMENT_V1,
    SLSA_VERIFICATION_SUMMARY_V1,
    SLSA_VERSION,
    ni_sha256_uri,
    verification_summary_statement,
    verify_verification_summary,
)
from artifact_trust.cosign import (
    COSIGN_STANDARD_BUNDLE_MIN_VERSION,
    TrustToolchainConfig,
    _version_at_least,
    cosign_tool_fact,
    default_trust_toolchain_config,
    verify_vsa_attestation,
)
from artifact_trust.policy import (
    DEFAULT_VSA_TRUST_POLICY_SCHEMA,
    validate_vsa_trust_policy,
)
from artifact_trust.sigstore import (
    INTOTO_DSSE_PAYLOAD_TYPE,
    SIGSTORE_BUNDLE_V03,
    verify_sigstore_vsa_bundle_shape,
)

LOCAL_VSA_VERIFIER_ID = "https://ordivon.local/verifiers/artifact-delivery-v1"
VSA_GATE_NAMES = frozenset(
    {
        "profileSchema",
        "structural",
        "dependency",
        "semantic",
        "visual",
        "target",
        "accessibility",
        "conformance",
        "deliveryReadback",
    }
)
ASSEMBLY_GATE_NAMES = frozenset({"companionPdf", "releaseProvenance"})

__all__ = (
    "ASSEMBLY_GATE_NAMES",
    "COSIGN_STANDARD_BUNDLE_MIN_VERSION",
    "DEFAULT_VSA_TRUST_POLICY_SCHEMA",
    "INTOTO_DSSE_PAYLOAD_TYPE",
    "IN_TOTO_STATEMENT_V1",
    "LOCAL_VSA_VERIFIER_ID",
    "SIGSTORE_BUNDLE_V03",
    "SLSA_VERIFICATION_SUMMARY_V1",
    "SLSA_VERSION",
    "TrustToolchainConfig",
    "VSA_GATE_NAMES",
    "aggregate_vsa_gates",
    "cosign_tool_fact",
    "default_trust_toolchain_config",
    "load_json",
    "ni_sha256_uri",
    "validate_json_document",
    "validate_vsa_trust_policy",
    "verification_summary_statement",
    "trust_contract_fact",
    "verify_signed_verification_summary",
    "verify_sigstore_vsa_bundle_shape",
    "verify_verification_summary",
)


def trust_contract_fact() -> dict[str, Any]:
    """Project the current public VSA trust contract for diagnostics and callers."""
    return {
        "schemaVersion": 1,
        "kind": "artifact-vsa-trust-contract",
        "standardBundleMediaType": SIGSTORE_BUNDLE_V03,
        "minimumCosignVersion": list(COSIGN_STANDARD_BUNDLE_MIN_VERSION),
        "legacyBundlePolicy": "REJECT",
        "verifyBlobClaimsChecked": True,
        "keylessPolicy": {
            "certificateIdentityRequired": True,
            "certificateOidcIssuerRequired": True,
            "transparencyLogRequired": True,
        },
        "boundary": (
            "This is a diagnostic projection of the currently supported trust contract; "
            "it is not a cryptographic verification result or release standing."
        ),
    }

def verify_signed_verification_summary(
    statement_path: Path,
    bundle_path: Path,
    subject: Path,
    profile_path: Path,
    trust_policy_path: Path,
    signer_id: str,
    toolchain: TrustToolchainConfig | None = None,
) -> dict[str, Any]:
    failures: list[str] = []
    policy_result = validate_vsa_trust_policy(trust_policy_path)
    if policy_result.get("status") != "PASS":
        failures.append("VSA trust policy did not PASS validation")
    signer = policy_result.get("resolvedSigners", {}).get(signer_id)
    if not isinstance(signer, dict):
        failures.append(f"trusted signer id is absent from policy: {signer_id}")
        signer = {}
    semantic = verify_verification_summary(statement_path, subject, profile_path)
    if semantic.get("status") != "PASS":
        failures.append("VSA semantic/digest binding validation failed")
    verifier_id = semantic.get("verifier", {}).get("id") if isinstance(semantic.get("verifier"), dict) else None
    if signer and verifier_id not in set(signer.get("allowedVerifierIds", [])):
        failures.append("VSA verifier.id is not authorized for the selected signer")
    accepted = policy_result.get("policy", {}).get("acceptedBundleMediaTypes", []) if isinstance(policy_result.get("policy"), dict) else []
    mode = str(signer.get("mode", ""))
    bundle_shape = verify_sigstore_vsa_bundle_shape(bundle_path, statement_path, accepted, mode) if bundle_path.is_file() else {
        "status": "FAIL", "failures": ["Sigstore bundle is absent"]
    }
    if bundle_shape.get("status") != "PASS":
        failures.append("Sigstore bundle shape/statement binding validation failed")
    if signer.get("requireTransparencyLog") is True and bundle_shape.get("tlogEntryCount", 0) < 1:
        failures.append("trust policy requires transparency-log evidence but bundle has no tlog entry")

    tool = cosign_tool_fact(toolchain)
    if tool.get("status") != "PASS":
        failures.append("cosign verifier provenance/version/digest validation failed")
    version_tuple = tuple(tool.get("versionTuple") or [])
    minimum = COSIGN_STANDARD_BUNDLE_MIN_VERSION
    if version_tuple and not _version_at_least(version_tuple, minimum):
        failures.append(
            f"cosign {tool.get('version')} is below the minimum allowed for standardized bundle verification: "
            + ".".join(str(item) for item in minimum)
        )
    cosign_result: dict[str, Any] = {"status": "NOT_RUN"}
    if not failures and tool.get("status") == "PASS":
        cosign_result, cosign_failures = verify_vsa_attestation(
            tool,
            bundle_path,
            subject,
            SLSA_VERIFICATION_SUMMARY_V1,
            signer,
        )
        failures.extend(cosign_failures)
    return {
        "status": "PASS" if not failures else "FAIL",
        "authenticity": "VERIFIED" if not failures else "NOT_VERIFIED",
        "signerId": signer_id,
        "signerMode": mode,
        "verifierId": verifier_id,
        "trustPolicy": policy_result,
        "bundleShape": bundle_shape,
        "semantic": semantic,
        "cosign": cosign_result,
        "tool": tool,
        "failures": failures,
        "boundary": "PASS requires a standardized Sigstore v0.3 DSSE bundle, exact signed-statement equality, an authorized signer->verifier.id mapping, exact VSA subject/policy/resource bindings, a provenance-verified digest/version-pinned Cosign verifier, and successful cosign verification with --check-claims=true. Keyless verification additionally requires identity/issuer policy plus transparency-log evidence. Legacy bundles are rejected before cosign verification.",
    }


def aggregate_vsa_gates(
    profile_path: Path,
    subject: Path,
    gate_paths: dict[str, Path],
    allow_local_unsigned: bool = False,
    bundles: dict[str, Path] | None = None,
    trust_policy_path: Path | None = None,
    signer_ids: dict[str, str] | None = None,
    toolchain: TrustToolchainConfig | None = None,
) -> dict[str, Any]:
    profile_result = validate_profile(profile_path)
    profile = profile_result.get("profile", {})
    required_all = {name for name, flag in profile.get("gates", {}).items() if flag is True}
    required = required_all & VSA_GATE_NAMES
    assembly_required = required_all & ASSEMBLY_GATE_NAMES
    components: dict[str, Any] = {}
    failures: list[str] = []
    bundle_paths = bundles or {}
    selected_signers = signer_ids or {}
    for gate in sorted(set(bundle_paths) - set(gate_paths)):
        failures.append(f"Sigstore bundle supplied without a corresponding VSA gate: {gate}")
    for gate in sorted(set(selected_signers) - set(gate_paths)):
        failures.append(f"trusted signer supplied without a corresponding VSA gate: {gate}")
    for gate, path in sorted(gate_paths.items()):
        if gate not in profile.get("gates", {}):
            failures.append(f"VSA supplied for undeclared gate: {gate}")
            continue
        if gate not in VSA_GATE_NAMES:
            failures.append(f"gate is assembly/provenance policy and must not be represented as a VSA gate: {gate}")
            continue
        checked = verify_verification_summary(path, subject, profile_path)
        verification_result = checked.get("verificationResult")
        signature_result: dict[str, Any] | None = None
        if checked.get("status") != "PASS":
            failures.append(f"VSA binding/shape validation failed: {gate}")
        elif verification_result != "PASSED":
            failures.append(f"VSA verificationResult is not PASSED: {gate}")
        if not allow_local_unsigned:
            bundle_path = bundle_paths.get(gate)
            signer_id = selected_signers.get(gate)
            if trust_policy_path is None:
                failures.append(f"VSA authenticity trust policy missing for production gate: {gate}")
            elif bundle_path is None:
                failures.append(f"VSA authenticity Sigstore bundle missing for production gate: {gate}")
            elif not signer_id:
                failures.append(f"VSA authenticity trusted signer id missing for production gate: {gate}")
            else:
                signature_result = verify_signed_verification_summary(
                    path, bundle_path, subject, profile_path, trust_policy_path, signer_id, toolchain=toolchain
                )
                if signature_result.get("status") != "PASS":
                    failures.append(f"VSA authenticity verification failed: {gate}")
        component = dict(checked)
        component["signature"] = signature_result
        component["authenticity"] = (
            "LOCAL_UNSIGNED_DEVELOPMENT" if allow_local_unsigned
            else "VERIFIED" if signature_result and signature_result.get("status") == "PASS"
            else "NOT_VERIFIED"
        )
        components[gate] = component
    for gate in sorted(required):
        if gate not in components:
            failures.append(f"required gate VSA missing: {gate}")
    if profile_result.get("status") != "PASS":
        failures.append("profile schema did not PASS")
    return {
        "schemaVersion": 1,
        "kind": "artifact-delivery-vsa-gate-aggregation",
        "status": "PASS" if not failures else "FAIL",
        "profileId": profile.get("id"),
        "subject": file_fact(subject),
        "requiredGates": sorted(required),
        "assemblyGates": sorted(assembly_required),
        "components": components,
        "allowLocalUnsigned": allow_local_unsigned,
        "trustPolicy": file_fact(trust_policy_path) if trust_policy_path is not None and trust_policy_path.is_file() else None,
        "bundles": {gate: file_fact(path) for gate, path in sorted(bundle_paths.items()) if path.is_file()},
        "selectedSigners": dict(sorted(selected_signers.items())),
        "failures": failures,
        "boundary": "Production aggregation requires a standardized Sigstore bundle plus a policy-authorized signer for every required VSA gate. Local unsigned mode is only for same-workspace development evidence and must not be presented as external trust.",
    }
