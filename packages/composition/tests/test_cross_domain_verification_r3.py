from __future__ import annotations

import copy
import json
import tomllib
from pathlib import Path

import pytest

from ordivon_composition import (
    CircuitContractError,
    canonical_digest,
    evaluate_gate_results,
    validate_manifest,
)
from ordivon_composition.cross_domain_binding_r3 import (
    load_binding,
    resolve_repo_file,
    validate_binding,
)
from ordivon_composition.research_artifact_gate_r3 import (
    build_gate_result as research_artifact_gate,
)
from ordivon_composition.web_security_gate_r3 import build_gate_result as web_security_gate
from ordivon_composition.web_security_gate_r3 import read_linked_store_sources

ROOT = Path(__file__).resolve().parents[3]
BINDING_PATH = (
    ROOT / "packages/composition/tests/fixtures/cross-domain-verification-r3-bindings.json"
)


def _digest(label: str) -> str:
    return canonical_digest({"fixture": label})


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _binding() -> dict:
    return load_binding(BINDING_PATH)


def research_artifact_manifest() -> dict:
    manifest = {
        "schemaVersion": 1,
        "kind": "ordivon.cognitive-circuit-manifest",
        "circuitId": "circuit:research-artifact-publication-r3",
        "objectiveRef": {
            "id": "objective:publication-carrier-seam",
            "digest": _digest("publication-carrier-seam"),
        },
        "methodBindings": [],
        "capabilityBindings": [],
        "stages": [
            {
                "id": "stage:research-profile",
                "ownerId": "research",
                "responsibility": "Bind study-owned publication closure profile.",
                "dependsOn": [],
                "methodBindings": [],
                "capabilityBindings": [],
                "inputs": [],
                "outputs": ["publication-profile"],
            },
            {
                "id": "stage:artifact-carrier",
                "ownerId": "artifact",
                "responsibility": "Evaluate publication carrier mechanics.",
                "dependsOn": ["stage:research-profile"],
                "methodBindings": [],
                "capabilityBindings": [],
                "inputs": ["publication-profile"],
                "outputs": ["carrier-evaluation"],
            },
            {
                "id": "stage:research-closure",
                "ownerId": "research",
                "responsibility": "Consume bounded carrier evidence without lifting truth.",
                "dependsOn": ["stage:artifact-carrier"],
                "methodBindings": [],
                "capabilityBindings": [],
                "inputs": ["carrier-evaluation"],
                "outputs": ["carrier-stage-standing"],
            },
        ],
        "edges": [
            {
                "id": "edge:research-to-artifact",
                "from": {
                    "stageId": "stage:research-profile",
                    "port": "publication-profile",
                },
                "to": {
                    "stageId": "stage:artifact-carrier",
                    "port": "publication-profile",
                },
                "contractRef": "contract:research-publication-profile",
            },
            {
                "id": "edge:artifact-to-research",
                "from": {
                    "stageId": "stage:artifact-carrier",
                    "port": "carrier-evaluation",
                },
                "to": {
                    "stageId": "stage:research-closure",
                    "port": "carrier-evaluation",
                },
                "contractRef": "contract:artifact-publication-carrier",
            },
        ],
        "gateRequirements": [
            {
                "id": "gate:research-artifact-carrier",
                "producerStageId": "stage:artifact-carrier",
                "consumerStageId": "stage:research-closure",
                "assumption": (
                    "Artifact carrier evidence is bounded to carrier mechanics and "
                    "preserves external scientific and Human authority."
                ),
                "guarantee": (
                    "Research may consume the carrier-machine result without treating "
                    "it as scientific, perceptual, venue, or submission closure."
                ),
                "verifierOwnerId": "research",
                "supportScope": (
                    "Artifact publication carrier machine mechanics may satisfy the "
                    "Research carrier stage without establishing scientific, Human "
                    "perceptual, venue-policy, or submission authority."
                ),
                "required": True,
            }
        ],
        "unresolvedAssumptions": [],
        "nonClaims": [
            "Publication carrier closure is not scientific correctness.",
            "Machine carrier closure is not Human perceptual signoff.",
        ],
    }
    validate_manifest(manifest)
    return manifest


def web_security_manifest() -> dict:
    manifest = {
        "schemaVersion": 1,
        "kind": "ordivon.cognitive-circuit-manifest",
        "circuitId": "circuit:web-security-agent-authority-r3",
        "objectiveRef": {
            "id": "objective:web-security-agent-authority-seam",
            "digest": _digest("web-security-agent-authority-seam"),
        },
        "methodBindings": [],
        "capabilityBindings": [],
        "stages": [
            {
                "id": "stage:security-contract",
                "ownerId": "security",
                "responsibility": (
                    "Verify delegated-Agent request identity and evaluate bounded "
                    "Agent/Effect admission contracts."
                ),
                "dependsOn": [],
                "methodBindings": [],
                "capabilityBindings": [],
                "inputs": [],
                "outputs": ["security-contract-result"],
            },
            {
                "id": "stage:web-effect",
                "ownerId": "web",
                "responsibility": (
                    "Own local replay, Grant, approval, effect transaction, and receipt semantics."
                ),
                "dependsOn": ["stage:security-contract"],
                "methodBindings": [],
                "capabilityBindings": [],
                "inputs": ["security-contract-result"],
                "outputs": ["web-effect-receipt"],
            },
        ],
        "edges": [
            {
                "id": "edge:security-to-web",
                "from": {
                    "stageId": "stage:security-contract",
                    "port": "security-contract-result",
                },
                "to": {
                    "stageId": "stage:web-effect",
                    "port": "security-contract-result",
                },
                "contractRef": "contract:security-public-agent-authority",
            }
        ],
        "gateRequirements": [
            {
                "id": "gate:web-security-agent-authority",
                "producerStageId": "stage:security-contract",
                "consumerStageId": "stage:web-effect",
                "assumption": (
                    "Web consumes only Security public verifier/admission contracts "
                    "for the delegated-Agent security seam."
                ),
                "guarantee": (
                    "Web retains its local replay, Grant, approval, effect, and "
                    "receipt semantics while Security retains protocol/admission truth."
                ),
                "verifierOwnerId": "web",
                "supportScope": (
                    "Web may consume Security public request-verification and admission "
                    "contracts while Web retains local replay, Grant, approval, effect, "
                    "and receipt state."
                ),
                "required": True,
            }
        ],
        "unresolvedAssumptions": [],
        "nonClaims": [
            "Security admission is not Web effect completion.",
            "Web effect success is not OAuth/DPoP protocol authority.",
        ],
    }
    validate_manifest(manifest)
    return manifest


def _research_inputs() -> tuple[dict, dict, dict]:
    binding = _binding()
    section = binding["researchArtifact"]
    return (
        binding,
        _load_json(resolve_repo_file(ROOT, section["profilePath"])),
        _load_json(resolve_repo_file(ROOT, section["dogfoodPath"])),
    )


def _web_inputs() -> tuple[dict, dict, dict, str, str, str]:
    binding = _binding()
    paths = binding["webSecurity"]["paths"]
    with resolve_repo_file(ROOT, paths["dependencyContracts"]).open("rb") as handle:
        dependencies = tomllib.load(handle)
    return (
        binding,
        dependencies,
        _load_json(resolve_repo_file(ROOT, paths["nativeE2e"])),
        resolve_repo_file(ROOT, paths["requestSource"]).read_text(encoding="utf-8"),
        resolve_repo_file(ROOT, paths["admissionSource"]).read_text(encoding="utf-8"),
        read_linked_store_sources(ROOT, binding),
    )


def test_task_local_binding_schema_and_repo_relative_paths_are_valid() -> None:
    binding = _binding()
    validate_binding(binding)
    research = binding["researchArtifact"]
    web_paths = binding["webSecurity"]["paths"]
    paths = [
        research["profilePath"],
        research["dogfoodPath"],
        *web_paths.values(),
    ]
    assert all(resolve_repo_file(ROOT, relative).is_file() for relative in paths)


def test_task_local_binding_path_traversal_fails_closed() -> None:
    with pytest.raises(CircuitContractError, match="repo-relative"):
        resolve_repo_file(ROOT, "../outside-owner")


def test_task_local_binding_nul_path_fails_closed() -> None:
    binding = _binding()
    binding["researchArtifact"]["profilePath"] = "profiles/research/\x00invalid.json"
    with pytest.raises(CircuitContractError, match="schema violation"):
        validate_binding(binding)
    with pytest.raises(CircuitContractError, match="NUL"):
        resolve_repo_file(ROOT, "profiles/research/\x00invalid.json")


def test_research_artifact_real_paper3_dogfood_satisfies_bounded_gate() -> None:
    binding, profile, dogfood = _research_inputs()
    manifest = research_artifact_manifest()

    result = research_artifact_gate(manifest, binding, profile, dogfood)
    projection = evaluate_gate_results(manifest, [result])

    assert result["standing"] == "SATISFIED"
    assert projection["mechanicalClosure"] is False
    assert projection["reportedGateClosure"] is True
    assert projection["evidenceVerificationStanding"] == "UNKNOWN"
    assert projection["domainAcceptanceEstablished"] is False


def test_research_artifact_truth_owner_drift_is_unsatisfied() -> None:
    binding, profile, dogfood = _research_inputs()
    profile = copy.deepcopy(profile)
    profile["ownerBindings"]["scientificTruth"] = "wrong-owner"

    result = research_artifact_gate(
        research_artifact_manifest(),
        binding,
        profile,
        dogfood,
    )

    assert result["standing"] == "UNSATISFIED"


def test_research_artifact_binding_expectation_drift_is_unsatisfied() -> None:
    binding, profile, dogfood = _research_inputs()
    binding = copy.deepcopy(binding)
    binding["researchArtifact"]["expectedScientificTruth"] = "unexpected-owner"

    result = research_artifact_gate(
        research_artifact_manifest(),
        binding,
        profile,
        dogfood,
    )

    assert result["standing"] == "UNSATISFIED"


def test_research_artifact_machine_failure_is_unsatisfied() -> None:
    binding, profile, dogfood = _research_inputs()
    dogfood = copy.deepcopy(dogfood)
    dogfood["evaluation"]["machineStanding"] = "FAIL"

    result = research_artifact_gate(
        research_artifact_manifest(),
        binding,
        profile,
        dogfood,
    )

    assert result["standing"] == "UNSATISFIED"


def test_research_artifact_missing_truth_boundary_nonclaims_is_unsatisfied() -> None:
    binding, profile, dogfood = _research_inputs()
    dogfood = copy.deepcopy(dogfood)
    dogfood["nonClaims"] = ["Carrier observation only."]

    result = research_artifact_gate(
        research_artifact_manifest(),
        binding,
        profile,
        dogfood,
    )

    assert result["standing"] == "UNSATISFIED"


def test_web_security_real_native_e2e_satisfies_bounded_gate() -> None:
    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    manifest = web_security_manifest()

    result = web_security_gate(
        manifest,
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )
    projection = evaluate_gate_results(manifest, [result])

    assert result["standing"] == "SATISFIED"
    assert projection["mechanicalClosure"] is False
    assert projection["reportedGateClosure"] is True
    assert projection["evidenceVerificationStanding"] == "UNKNOWN"
    assert projection["domainAcceptanceEstablished"] is False


def test_web_security_missing_public_seam_declaration_is_unsatisfied() -> None:
    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    dependencies = copy.deepcopy(dependencies)
    target = binding["webSecurity"]["requiredSeams"][1]["sourceGlob"]
    dependencies["seams"] = [
        row for row in dependencies["seams"] if row.get("source_glob") != target
    ]

    result = web_security_gate(
        web_security_manifest(),
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )

    assert result["standing"] == "UNSATISFIED"


def test_web_security_direct_policy_import_is_unsatisfied() -> None:
    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    forbidden = binding["webSecurity"]["forbiddenSourceFragments"][0]
    admission_source += f"\n// {forbidden}\n"

    result = web_security_gate(
        web_security_manifest(),
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )

    assert result["standing"] == "UNSATISFIED"


def test_web_security_binding_contract_marker_drift_is_unsatisfied() -> None:
    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    binding = copy.deepcopy(binding)
    binding["webSecurity"]["admissionContractImport"] = "missing-contract-marker"

    result = web_security_gate(
        web_security_manifest(),
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )

    assert result["standing"] == "UNSATISFIED"


def test_web_security_missing_local_replay_owner_is_unsatisfied() -> None:
    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    store_source = store_source.replace("consumeDpopProof(", "removedReplayMethod(")

    result = web_security_gate(
        web_security_manifest(),
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )

    assert result["standing"] == "UNSATISFIED"


def test_web_security_e2e_failure_matrix_drift_is_unsatisfied() -> None:
    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    e2e = copy.deepcopy(e2e)
    e2e["matrix"]["proofReplay"] = 200

    result = web_security_gate(
        web_security_manifest(),
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )

    assert result["standing"] == "UNSATISFIED"


def test_web_security_production_claim_cannot_be_smuggled_into_dogfood() -> None:
    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    e2e = copy.deepcopy(e2e)
    e2e["productionEligible"] = True

    result = web_security_gate(
        web_security_manifest(),
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )

    assert result["standing"] == "UNSATISFIED"


def _task_local_verifier_binding_set(
    obligation_set: dict,
    *,
    verifier_id: str,
    verifier_path: Path,
) -> dict:
    import hashlib

    obligation = obligation_set["obligations"][0]
    verifier_digest = "sha256:" + hashlib.sha256(verifier_path.read_bytes()).hexdigest()
    return {
        "schemaVersion": 1,
        "kind": "ordivon.task-local-verifier-binding-set",
        "circuitRef": copy.deepcopy(obligation_set["circuitRef"]),
        "obligationSetDigest": obligation_set["obligationSetDigest"],
        "bindings": [
            {
                "gateId": obligation["gateId"],
                "obligationDigest": obligation["obligationDigest"],
                "verifierOwnerId": obligation["verifierOwnerId"],
                "verifierRef": {
                    "id": verifier_id,
                    "digest": verifier_digest,
                },
                "verifierClass": "owner-native",
                "nativeSpecificationRef": None,
                "supportScope": obligation["supportScope"],
                "nonClaims": [
                    "The exact source binding identifies the verifier implementation only."
                ],
            }
        ],
        "nonClaims": [
            "This binding set is task-local and does not create a verifier registry.",
            "Binding resolution does not execute or certify the verifier.",
        ],
    }


def test_research_artifact_gate_runs_through_verification_obligation_r1() -> None:
    from ordivon_composition import (
        compile_verification_obligations,
        resolve_verifier_bindings,
    )

    binding, profile, dogfood = _research_inputs()
    manifest = research_artifact_manifest()
    obligations = compile_verification_obligations(manifest)
    resolution = resolve_verifier_bindings(
        obligations,
        _task_local_verifier_binding_set(
            obligations,
            verifier_id="verifier:research-artifact-gate-r3",
            verifier_path=ROOT
            / "packages"
            / "composition"
            / "src"
            / "ordivon_composition"
            / "research_artifact_gate_r3.py",
        ),
    )
    result = research_artifact_gate(manifest, binding, profile, dogfood)
    projection = evaluate_gate_results(manifest, [result])

    assert resolution["standing"] == "VERIFIER_BINDINGS_RESOLVED"
    assert resolution["executionAuthorityGranted"] is False
    assert result["standing"] == "SATISFIED"
    assert projection["mechanicalClosure"] is False
    assert projection["reportedGateClosure"] is True
    assert projection["evidenceVerificationStanding"] == "UNKNOWN"
    assert projection["domainAcceptanceEstablished"] is False


def test_web_security_gate_runs_through_verification_obligation_r1() -> None:
    from ordivon_composition import (
        compile_verification_obligations,
        resolve_verifier_bindings,
    )

    binding, dependencies, e2e, request_source, admission_source, store_source = _web_inputs()
    manifest = web_security_manifest()
    obligations = compile_verification_obligations(manifest)
    resolution = resolve_verifier_bindings(
        obligations,
        _task_local_verifier_binding_set(
            obligations,
            verifier_id="verifier:web-security-gate-r3",
            verifier_path=ROOT
            / "packages"
            / "composition"
            / "src"
            / "ordivon_composition"
            / "web_security_gate_r3.py",
        ),
    )
    result = web_security_gate(
        manifest,
        binding,
        dependencies,
        e2e,
        request_source,
        admission_source,
        store_source,
    )
    projection = evaluate_gate_results(manifest, [result])

    assert resolution["standing"] == "VERIFIER_BINDINGS_RESOLVED"
    assert resolution["executionAuthorityGranted"] is False
    assert result["standing"] == "SATISFIED"
    assert projection["mechanicalClosure"] is False
    assert projection["reportedGateClosure"] is True
    assert projection["evidenceVerificationStanding"] == "UNKNOWN"
    assert projection["domainAcceptanceEstablished"] is False


@pytest.mark.parametrize(
    ("manifest_factory", "inputs", "adapter", "identifier"),
    [
        (
            research_artifact_manifest,
            _research_inputs,
            research_artifact_gate,
            "verifier:research-artifact-gate-r3",
        ),
        (web_security_manifest, _web_inputs, web_security_gate, "verifier:web-security-gate-r3"),
    ],
)
def test_adapters_report_their_own_source_instead_of_echoing_an_arbitrary_pin(
    manifest_factory, inputs, adapter, identifier
):
    import hashlib
    import inspect

    manifest = manifest_factory()
    gate = manifest["gateRequirements"][0]
    del gate["verifierOwnerId"]
    source = Path(inspect.getfile(adapter)).read_bytes()
    gate["verifierRef"] = {
        "id": identifier,
        "digest": "sha256:" + hashlib.sha256(source).hexdigest(),
    }
    args = inputs()
    result = adapter(manifest, *args)
    assert result["verifierRef"] == gate["verifierRef"]
    assert result["standing"] == "SATISFIED" and "verifierOwnerId" not in result
    gate["verifierRef"]["digest"] = _digest("foreign verifier")
    with pytest.raises(CircuitContractError, match="reference mismatch"):
        adapter(manifest, *args)
