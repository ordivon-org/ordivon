"""OCI 1.1 package plugin for Artifact release assembly.

Artifact Core, Evidence, and Trust retain semantic ownership. This module owns package
input admission, exact staging, ORAS-backed OCI layout mechanics, and release-decision
composition without inventing a second package manifest or registry.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

from artifact_capabilities.presentation import admit_presentation_source, admit_semantic_svg_source
from artifact_core.admission import AdmissionHooks, admit_delivery_request
from artifact_core.contracts import file_fact, sha256_file
from artifact_core.json_validation import validate_json_document
from artifact_core.profile_v1 import validate_profile_v1
from artifact_evidence.delivery import verify_file_fact
from artifact_trust.provenance import slsa_statement, verify_release_provenance
from artifact_trust.vsa import (
    aggregate_vsa_gates,
)

DEFAULT_ORAS = Path(os.environ.get("ARTIFACT_ORAS", "/opt/ordivon/external/oras/1.3.4/bin/oras"))
DEFAULT_OPA = Path(os.environ.get("ARTIFACT_OPA", "/opt/ordivon/external/opa/1.20.2/bin/opa"))
DEFAULT_RELEASE_POLICY = Path(
    os.environ.get(
        "ARTIFACT_RELEASE_POLICY",
        str(ROOT / "artifact-delivery/policy/release.rego"),
    )
)
RELEASE_ARTIFACT_TYPE = "application/vnd.ordivon.release.v2"
GATE_ARTIFACT_TYPE = "application/vnd.ordivon.verification.v1+json"
VERIFY_RUN_ARTIFACT_TYPE = "application/vnd.ordivon.verification-run.v1+json"
PROVENANCE_ARTIFACT_TYPE = "application/vnd.in-toto+json"
OCI_REFERENCE = "ordivon.invalid/artifact:release"

FORMAT_MEDIA_TYPES = {
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".html": "text/html",
    ".htm": "text/html",
    ".json": "application/json",
}
FORMAT_SUFFIXES = {
    "pptx": ".pptx",
    "docx": ".docx",
    "xlsx": ".xlsx",
    "html": ".html",
    "pdf": ".pdf",
    "pdf-a-4": ".pdf",
    "pdf-ua-2": ".pdf",
}


DEFAULT_PROFILE_SCHEMA = ROOT / "artifact-delivery/profile-v1.schema.json"
DEFAULT_REQUEST_SCHEMA = ROOT / "artifact-delivery/request-v1.schema.json"


def _admit_presentation_source(
    source_path: Path,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    return admit_presentation_source(
        source_path,
        validate_json_document=validate_json_document,
    )


def _admit_semantic_svg_source(
    source_path: Path,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    return admit_semantic_svg_source(
        source_path,
        validate_json_document=validate_json_document,
    )


def validate_delivery_request(
    request_path: Path,
    request_schema_path: Path = DEFAULT_REQUEST_SCHEMA,
    profile_schema_path: Path = DEFAULT_PROFILE_SCHEMA,
) -> dict[str, Any]:
    return admit_delivery_request(
        request_path,
        request_schema_path=request_schema_path,
        profile_schema_path=profile_schema_path,
        hooks=AdmissionHooks(
            validate_json_document=validate_json_document,
            validate_profile=validate_profile_v1,
            source_validators={
                "presentation-source-v1": _admit_presentation_source,
                "presentation-semantic-svg-source-v1": _admit_semantic_svg_source,
            },
            file_fact=file_fact,
            sha256_file=sha256_file,
        ),
    )


def media_type(path: Path) -> str:
    return FORMAT_MEDIA_TYPES.get(path.suffix.casefold(), "application/octet-stream")


def run_oras(args: list[str], *, cwd: Path, timeout: int = 120) -> dict[str, Any]:
    if not DEFAULT_ORAS.is_file() or not os.access(DEFAULT_ORAS, os.X_OK):
        raise RuntimeError(f"ORAS carrier is unavailable: {DEFAULT_ORAS}")
    proc = subprocess.run(
        [str(DEFAULT_ORAS), *args],
        cwd=cwd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=timeout,
        env=dict(os.environ),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"ORAS command failed ({proc.returncode}): {' '.join(args)}\n"
            f"stdout={proc.stdout[-4000:]}\nstderr={proc.stderr[-4000:]}"
        )
    text = proc.stdout.strip()
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"ORAS returned non-JSON output: {error}: {text[-4000:]}") from error
    if not isinstance(value, dict):
        raise RuntimeError("ORAS JSON output is not an object")
    return value


def evaluate_release_policy(policy_input: dict[str, Any]) -> dict[str, Any]:
    if not DEFAULT_OPA.is_file() or not os.access(DEFAULT_OPA, os.X_OK):
        raise RuntimeError(f"OPA carrier is unavailable: {DEFAULT_OPA}")
    if not DEFAULT_RELEASE_POLICY.is_file():
        raise RuntimeError(f"Artifact release policy is unavailable: {DEFAULT_RELEASE_POLICY}")
    proc = subprocess.run(
        [
            str(DEFAULT_OPA), "eval", "--format", "raw",
            "--data", str(DEFAULT_RELEASE_POLICY), "--stdin-input",
            "data.artifact.release.ready",
        ],
        input=json.dumps(policy_input, separators=(",", ":")),
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=False, timeout=30, env=dict(os.environ),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"OPA release policy evaluation failed ({proc.returncode}): {proc.stderr[-4000:]}")
    raw = proc.stdout.strip()
    if raw not in {"true", "false"}:
        raise RuntimeError(f"OPA release policy returned unexpected result: {raw!r}")
    return {
        "status": "PASS",
        "ready": raw == "true",
        "query": "data.artifact.release.ready",
        "input": policy_input,
        "policy": {
            "path": str(DEFAULT_RELEASE_POLICY.resolve()),
            "sha256": sha256_file(DEFAULT_RELEASE_POLICY),
        },
        "tool": {
            "path": str(DEFAULT_OPA.resolve()),
            "sha256": sha256_file(DEFAULT_OPA),
            "version": "1.20.2",
        },
    }


def copy_exact(source: Path, destination: Path, expected: dict[str, Any] | None = None) -> dict[str, Any]:
    before = file_fact(source)
    if expected is not None:
        if expected.get("name") != before.get("name"):
            raise RuntimeError(f"staging source name drift: {source}")
        if expected.get("size") != before.get("size"):
            raise RuntimeError(f"staging source size drift: {source}")
        if expected.get("digest", {}).get("sha256") != before.get("digest", {}).get("sha256"):
            raise RuntimeError(f"staging source digest drift: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    after = file_fact(source)
    staged = file_fact(destination)
    if before["digest"]["sha256"] != after["digest"]["sha256"] or before["size"] != after["size"]:
        raise RuntimeError(f"source changed during OCI staging: {source}")
    if staged["digest"]["sha256"] != before["digest"]["sha256"] or staged["size"] != before["size"]:
        raise RuntimeError(f"OCI staging copy mismatch: {source}")
    return staged


def parse_named(values: Iterable[str], label: str, *, paths: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for value in values:
        if "=" not in value:
            raise ValueError(f"{label} requires name=value")
        name, raw = value.split("=", 1)
        if not name or name in result:
            raise ValueError(f"duplicate/invalid {label} name: {name!r}")
        result[name] = Path(raw) if paths else raw
    return result


def required_companion_failures(profile: dict[str, Any], companions: list[Path]) -> list[str]:
    failures: list[str] = []
    observed = [p.suffix.casefold() for p in companions]
    for item in profile.get("companions", []):
        if not isinstance(item, dict) or item.get("required") is not True:
            continue
        fmt = str(item.get("format", ""))
        suffix = FORMAT_SUFFIXES.get(fmt)
        if suffix is not None and suffix not in observed:
            failures.append(f"required companion format absent: {fmt}")
    return failures


def _admit_package_inputs(
    profile_path: Path,
    primary: Path,
    verify_report_path: Path,
    companions: Iterable[Path] = (),
    request_path: Path | None = None,
    provenance_path: Path | None = None,
    allow_local_unsigned: bool = False,
    gate_bundles: dict[str, Path] | None = None,
    trust_policy_path: Path | None = None,
    signer_ids: dict[str, str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    failures: list[str] = []
    profile_result = validate_profile_v1(profile_path, ROOT / "artifact-delivery/profile-v1.schema.json")
    profile = profile_result.get("profile", {})
    if profile_result.get("status") != "PASS":
        failures.append("delivery profile did not PASS validation")
    if not primary.is_file():
        failures.append("primary artifact is absent")
    if not verify_report_path.is_file():
        failures.append("verify report is absent")
    if failures:
        return None, {"schemaVersion": 1, "kind": "artifact-oci-package-stage", "status": "FAIL", "failures": failures, "packageCreated": False, "releaseReady": False}

    verify_report_fact = file_fact(verify_report_path)
    verify_report = json.loads(verify_report_path.read_text(encoding="utf-8"))
    if verify_report.get("kind") != "artifact-delivery-verify-stage":
        failures.append("verify report kind is not artifact-delivery-verify-stage")
    report_artifact = verify_report.get("artifact", {}) if isinstance(verify_report.get("artifact"), dict) else {}
    primary_fact = file_fact(primary)
    if report_artifact.get("digest", {}).get("sha256") != primary_fact["digest"]["sha256"]:
        failures.append("verify report artifact digest does not bind the primary artifact")
    if report_artifact.get("name") != primary.name:
        failures.append("verify report artifact name does not bind the primary artifact")

    receipts = verify_report.get("receipts", {}) if isinstance(verify_report.get("receipts"), dict) else {}
    raw_paths: dict[str, Path] = {}
    vsa_paths: dict[str, Path] = {}
    raw_facts: dict[str, dict[str, Any]] = {}
    vsa_facts: dict[str, dict[str, Any]] = {}
    receipt_checks: dict[str, Any] = {}
    for gate, receipt in sorted(receipts.items()):
        if not isinstance(receipt, dict):
            failures.append(f"invalid verify receipt object: {gate}")
            continue
        raw_fact = receipt.get("rawEvidence", {}) if isinstance(receipt.get("rawEvidence"), dict) else {}
        vsa_fact = receipt.get("vsa", {}) if isinstance(receipt.get("vsa"), dict) else {}
        raw_check = verify_file_fact(raw_fact)
        vsa_check = verify_file_fact(vsa_fact)
        receipt_checks[gate] = {"raw": raw_check, "vsa": vsa_check}
        if raw_check.get("status") != "PASS":
            failures.append(f"raw evidence file fact failed: {gate}")
        else:
            raw_paths[gate] = Path(raw_check["path"])
            raw_facts[gate] = raw_fact
        if vsa_check.get("status") != "PASS":
            failures.append(f"VSA file fact failed: {gate}")
        else:
            vsa_paths[gate] = Path(vsa_check["path"])
            vsa_facts[gate] = vsa_fact

    bundle_paths = gate_bundles or {}
    selected_signers = signer_ids or {}
    gate_aggregation = aggregate_vsa_gates(
        profile_path,
        primary,
        vsa_paths,
        allow_local_unsigned,
        bundle_paths,
        trust_policy_path,
        selected_signers,
    )
    if gate_aggregation.get("status") != "PASS":
        failures.append("required VSA gate aggregation did not PASS")

    companion_paths = list(companions)
    names = {primary.name}
    for companion in companion_paths:
        if not companion.is_file():
            failures.append(f"companion artifact is absent: {companion}")
            continue
        if companion.name in names:
            failures.append(f"artifact basename collision: {companion.name}")
        names.add(companion.name)
    failures.extend(required_companion_failures(profile, companion_paths))

    generated_provenance: dict[str, Any] | None = None
    provenance_source = provenance_path
    if provenance_source is not None:
        checked = verify_release_provenance(provenance_source, [primary, *companion_paths])
        if checked.get("status") != "PASS":
            failures.extend(f"release provenance: {item}" for item in checked.get("failures", []))
    elif profile.get("gates", {}).get("releaseProvenance") is True:
        if request_path is None:
            failures.append("release provenance required but neither request nor provenance was supplied")
        else:
            request_validation = validate_delivery_request(request_path)
            if request_validation.get("status") != "PASS":
                failures.append("delivery request did not PASS validation for provenance generation")
            else:
                request = request_validation["request"]
                profile_ref = request.get("profile", {})
                if profile_ref.get("id") != profile.get("id") or profile_ref.get("sha256") != sha256_file(profile_path):
                    failures.append("delivery request profile binding does not match package profile")
                else:
                    materials = [Path(request_validation["resolved"]["source"]["path"])]
                    materials.extend(Path(item["path"]) for item in request_validation["resolved"].get("materials", []))
                    generated_provenance = slsa_statement(
                        [primary, *companion_paths],
                        materials,
                        profile_path,
                        request["builder"]["id"],
                        request["builder"]["buildType"],
                    )

    if failures:
        return None, {
            "schemaVersion": 1,
            "kind": "artifact-oci-package-stage",
            "status": "FAIL",
            "profileId": profile.get("id"),
            "primary": primary_fact,
            "verifyReport": verify_report_fact,
            "receiptChecks": receipt_checks,
            "gateAggregation": gate_aggregation,
            "packageCreated": False,
            "releaseReady": False,
            "failures": failures,
            "boundary": "OCI package preflight failed before layout creation. Verification/authenticity failures cannot be converted into package PASS.",
        }
    return {
        "profile": profile,
        "primaryFact": primary_fact,
        "verifyReportFact": verify_report_fact,
        "reportArtifact": report_artifact,
        "receiptChecks": receipt_checks,
        "gateAggregation": gate_aggregation,
        "companionPaths": companion_paths,
        "rawPaths": raw_paths,
        "vsaPaths": vsa_paths,
        "rawFacts": raw_facts,
        "vsaFacts": vsa_facts,
        "bundlePaths": bundle_paths,
        "generatedProvenance": generated_provenance,
        "provenanceSource": provenance_source,
    }, None

def _stage_package_inputs(
    context: dict[str, Any],
    profile_path: Path,
    primary: Path,
    verify_report_path: Path,
    output_dir: Path,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    profile = context["profile"]
    report_artifact = context["reportArtifact"]
    verify_report_fact = context["verifyReportFact"]
    companion_paths = context["companionPaths"]
    raw_paths = context["rawPaths"]
    vsa_paths = context["vsaPaths"]
    raw_facts = context["rawFacts"]
    vsa_facts = context["vsaFacts"]
    bundle_paths = context["bundlePaths"]
    gate_aggregation = context["gateAggregation"]
    generated_provenance = context["generatedProvenance"]
    provenance_source = context["provenanceSource"]
    if output_dir.exists() and any(output_dir.iterdir()):
        return None, {
            "schemaVersion": 1,
            "kind": "artifact-oci-package-stage",
            "status": "FAIL",
            "profileId": profile.get("id"),
            "packageCreated": False,
            "releaseReady": False,
            "failures": ["OCI package output directory already exists and is not empty"],
        }
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = output_dir / ".staging"
    layout = output_dir / "layout"
    staging.mkdir()
    artifact_stage = staging / "artifacts"
    primary_staged = artifact_stage / primary.name
    copy_exact(primary, primary_staged, report_artifact)
    companion_staged: list[Path] = []
    for companion in companion_paths:
        target = artifact_stage / companion.name
        copy_exact(companion, target)
        companion_staged.append(target)

    provenance_staged: Path | None = None
    if provenance_source is not None:
        provenance_staged = staging / "provenance" / "slsa-provenance.json"
        copy_exact(provenance_source, provenance_staged)
    elif generated_provenance is not None:
        provenance_staged = staging / "provenance" / "slsa-provenance.json"
        provenance_staged.parent.mkdir(parents=True, exist_ok=True)
        provenance_staged.write_text(json.dumps(generated_provenance, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")

    gate_staged: dict[str, dict[str, Path]] = {}
    for gate in sorted(vsa_paths):
        gd = staging / "gates" / gate
        raw_target = gd / "raw-evidence.json"
        vsa_target = gd / "verification-summary.json"
        copy_exact(raw_paths[gate], raw_target, raw_facts[gate])
        copy_exact(vsa_paths[gate], vsa_target, vsa_facts[gate])
        gate_staged[gate] = {"raw": raw_target, "vsa": vsa_target}
        if gate in bundle_paths:
            bundle_target = gd / "sigstore-bundle.json"
            expected_bundle = gate_aggregation.get("bundles", {}).get(gate)
            copy_exact(bundle_paths[gate], bundle_target, expected_bundle)
            gate_staged[gate]["bundle"] = bundle_target

    verify_staged = staging / "verify" / "verify-stage.json"
    copy_exact(verify_report_path, verify_staged, verify_report_fact)
    return {
        "staging": staging,
        "layout": layout,
        "artifactStage": artifact_stage,
        "primaryStaged": primary_staged,
        "companionStaged": companion_staged,
        "provenanceStaged": provenance_staged,
        "gateStaged": gate_staged,
        "verifyStaged": verify_staged,
    }, None

def _write_oci_layout(
    context: dict[str, Any],
    staged: dict[str, Any],
    profile_path: Path,
    primary: Path,
    allow_local_unsigned: bool,
) -> dict[str, Any]:
    profile = context["profile"]
    companion_paths = context["companionPaths"]
    artifact_stage = staged["artifactStage"]
    primary_staged = staged["primaryStaged"]
    companion_staged = staged["companionStaged"]
    provenance_staged = staged["provenanceStaged"]
    gate_staged = staged["gateStaged"]
    verify_staged = staged["verifyStaged"]
    layout = staged["layout"]
    staging = staged["staging"]
    subject_args = [
        "push",
        OCI_REFERENCE,
        "--oci-layout-path",
        str(layout.resolve()),
        "--artifact-type",
        RELEASE_ARTIFACT_TYPE,
        "--annotation",
        f"io.ordivon.profile={profile.get('id')}",
        "--annotation",
        f"io.ordivon.profile.sha256={sha256_file(profile_path)}",
        "--annotation",
        f"io.ordivon.trust-standing={'LOCAL_UNSIGNED_DEVELOPMENT' if allow_local_unsigned else 'CRYPTOGRAPHICALLY_VERIFIED'}",
        "--format",
        "json",
    ]
    subject_args.extend([f"{primary_staged.name}:{media_type(primary_staged)}"])
    subject_args.extend(f"{p.name}:{media_type(p)}" for p in companion_staged)
    subject = run_oras(subject_args, cwd=artifact_stage)

    gate_referrers: list[dict[str, Any]] = []
    for gate, files in sorted(gate_staged.items()):
        args = [
            "attach",
            OCI_REFERENCE,
            "--oci-layout-path",
            str(layout.resolve()),
            "--artifact-type",
            GATE_ARTIFACT_TYPE,
            "--annotation",
            f"io.ordivon.gate={gate}",
            "--annotation",
            f"io.ordivon.trust-standing={'LOCAL_UNSIGNED_DEVELOPMENT' if allow_local_unsigned else 'CRYPTOGRAPHICALLY_VERIFIED'}",
            "--format",
            "json",
            "raw-evidence.json:application/json",
            "verification-summary.json:application/vnd.in-toto+json",
        ]
        if "bundle" in files:
            args.append("sigstore-bundle.json:application/vnd.dev.sigstore.bundle.v0.3+json")
        gate_referrers.append(run_oras(args, cwd=files["raw"].parent))

    verify_referrer = run_oras(
        [
            "attach",
            OCI_REFERENCE,
            "--oci-layout-path",
            str(layout.resolve()),
            "--artifact-type",
            VERIFY_RUN_ARTIFACT_TYPE,
            "--annotation",
            "io.ordivon.evidence.role=verify-stage",
            "--format",
            "json",
            "verify-stage.json:application/json",
        ],
        cwd=verify_staged.parent,
    )

    provenance_referrer: dict[str, Any] | None = None
    if provenance_staged is not None:
        provenance_referrer = run_oras(
            [
                "attach",
                OCI_REFERENCE,
                "--oci-layout-path",
                str(layout.resolve()),
                "--artifact-type",
                PROVENANCE_ARTIFACT_TYPE,
                "--annotation",
                "io.ordivon.evidence.role=slsa-provenance",
                "--format",
                "json",
                "slsa-provenance.json:application/vnd.in-toto+json",
            ],
            cwd=provenance_staged.parent,
        )

    manifest = run_oras(
        ["manifest", "fetch", OCI_REFERENCE, "--oci-layout-path", str(layout.resolve())],
        cwd=staging,
    )
    discover = run_oras(
        ["discover", OCI_REFERENCE, "--oci-layout-path", str(layout.resolve()), "--format", "json"],
        cwd=staging,
    )

    layer_by_title = {
        item.get("annotations", {}).get("org.opencontainers.image.title"): item
        for item in manifest.get("layers", [])
        if isinstance(item, dict)
    }
    expected_release_files = [primary, *companion_paths]
    for source in expected_release_files:
        observed = layer_by_title.get(source.name)
        expected_digest = "sha256:" + sha256_file(source)
        if not isinstance(observed, dict) or observed.get("digest") != expected_digest or observed.get("size") != source.stat().st_size:
            raise RuntimeError(f"OCI subject layer does not exactly bind release file: {source.name}")

    expected_referrers = len(gate_staged) + 1 + (1 if provenance_referrer is not None else 0)
    refs = discover.get("referrers", []) if isinstance(discover.get("referrers"), list) else []
    if len(refs) != expected_referrers:
        raise RuntimeError(f"OCI referrer count mismatch: expected {expected_referrers}, observed {len(refs)}")
    return {
        "subject": subject,
        "manifest": manifest,
        "discover": discover,
        "gateReferrers": gate_referrers,
        "verifyRunReferrer": verify_referrer,
        "provenanceReferrer": provenance_referrer,
    }

def _decide_release(
    context: dict[str, Any],
    staged: dict[str, Any],
    layout_observation: dict[str, Any],
    profile_path: Path,
    allow_local_unsigned: bool,
) -> dict[str, Any]:
    profile = context["profile"]
    companion_paths = context["companionPaths"]
    gate_aggregation = context["gateAggregation"]
    provenance_staged = staged["provenanceStaged"]
    subject = layout_observation["subject"]
    required_assembly = sorted(set(gate_aggregation.get("assemblyGates", [])))
    satisfied_assembly: list[str] = []
    if "companionPdf" in required_assembly and any(p.suffix.casefold() == ".pdf" for p in companion_paths):
        satisfied_assembly.append("companionPdf")
    if "releaseProvenance" in required_assembly and provenance_staged is not None:
        satisfied_assembly.append("releaseProvenance")
    unresolved_assembly = sorted(set(required_assembly) - set(satisfied_assembly))
    trust_standing = "LOCAL_UNSIGNED_DEVELOPMENT" if allow_local_unsigned else "CRYPTOGRAPHICALLY_VERIFIED"
    verified_gates = sorted(
        gate for gate, component in gate_aggregation.get("components", {}).items()
        if isinstance(component, dict)
        and component.get("status") == "PASS"
        and component.get("authenticity") == "VERIFIED"
    )
    release_policy_input = {
        "package_status": "PASS",
        "local_unsigned": allow_local_unsigned,
        "trust_standing": trust_standing,
        "subject": {"digest": subject.get("digest")},
        "profile": {"id": profile.get("id"), "sha256": sha256_file(profile_path)},
        "verification": {
            "required_gates": sorted(gate_aggregation.get("requiredGates", [])),
            "passed_gates": verified_gates,
        },
        "assembly": {
            "required_gates": required_assembly,
            "satisfied_gates": sorted(satisfied_assembly),
        },
    }
    release_policy = evaluate_release_policy(release_policy_input)
    release_ready = release_policy["ready"]
    return {
        "trustStanding": trust_standing,
        "unresolvedAssemblyGates": unresolved_assembly,
        "releasePolicy": release_policy,
        "releaseReady": release_ready,
    }

def execute_oci_package_stage(
    profile_path: Path,
    primary: Path,
    verify_report_path: Path,
    output_dir: Path,
    companions: Iterable[Path] = (),
    request_path: Path | None = None,
    provenance_path: Path | None = None,
    allow_local_unsigned: bool = False,
    gate_bundles: dict[str, Path] | None = None,
    trust_policy_path: Path | None = None,
    signer_ids: dict[str, str] | None = None,
) -> dict[str, Any]:
    context, failure = _admit_package_inputs(
        profile_path,
        primary,
        verify_report_path,
        companions,
        request_path,
        provenance_path,
        allow_local_unsigned,
        gate_bundles,
        trust_policy_path,
        signer_ids,
    )
    if failure is not None:
        return failure
    assert context is not None

    staged: dict[str, Any] | None = None
    try:
        staged, failure = _stage_package_inputs(
            context,
            profile_path,
            primary,
            verify_report_path,
            output_dir,
        )
        if failure is not None:
            return failure
        assert staged is not None

        layout_observation = _write_oci_layout(
            context,
            staged,
            profile_path,
            primary,
            allow_local_unsigned,
        )
        decision = _decide_release(
            context,
            staged,
            layout_observation,
            profile_path,
            allow_local_unsigned,
        )

        profile = context["profile"]
        primary_fact = context["primaryFact"]
        verify_report_fact = context["verifyReportFact"]
        receipt_checks = context["receiptChecks"]
        gate_aggregation = context["gateAggregation"]
        companion_paths = context["companionPaths"]
        layout = staged["layout"]
        subject = layout_observation["subject"]
        manifest = layout_observation["manifest"]
        discover = layout_observation["discover"]
        gate_referrers = layout_observation["gateReferrers"]
        verify_referrer = layout_observation["verifyRunReferrer"]
        provenance_referrer = layout_observation["provenanceReferrer"]
        trust_standing = decision["trustStanding"]
        unresolved_assembly = decision["unresolvedAssemblyGates"]
        release_policy = decision["releasePolicy"]
        release_ready = decision["releaseReady"]
        blobs = sorted((layout / "blobs" / "sha256").glob("*"))
        result = {
            "schemaVersion": 1,
            "kind": "artifact-oci-package-stage",
            "status": "PASS",
            "profileId": profile.get("id"),
            "profileSha256": sha256_file(profile_path),
            "primary": primary_fact,
            "companions": [file_fact(p) for p in companion_paths],
            "verifyReport": verify_report_fact,
            "receiptChecks": receipt_checks,
            "gateAggregation": gate_aggregation,
            "oras": {
                "path": str(DEFAULT_ORAS.resolve()),
                "sha256": sha256_file(DEFAULT_ORAS),
                "version": "1.3.4",
            },
            "oci": {
                "layoutPath": str(layout.resolve()),
                "reference": OCI_REFERENCE,
                "subject": subject,
                "manifest": manifest,
                "discover": discover,
                "gateReferrers": gate_referrers,
                "verifyRunReferrer": verify_referrer,
                "provenanceReferrer": provenance_referrer,
                "blobCount": len(blobs),
                "blobDigests": ["sha256:" + p.name for p in blobs],
            },
            "trustStanding": trust_standing,
            "unresolvedAssemblyGates": unresolved_assembly,
            "releasePolicy": release_policy,
            "releaseReady": release_ready,
            "packageCreated": True,
            "failures": [],
            "boundary": "PASS means ORAS created a standards-based OCI 1.1 layout whose release subject exactly binds the release artifact bytes and whose verification/provenance relationships are OCI referrers. Artifact validators/VSA/Sigstore produce evidence; OPA decides releaseReady from verification/trust/assembly facts; OCI identity/relationship mechanics are not reimplemented here.",
        }
        return result
    except Exception:
        shutil.rmtree(output_dir, ignore_errors=True)
        raise
    finally:
        if staged is not None:
            shutil.rmtree(staged["staging"], ignore_errors=True)
