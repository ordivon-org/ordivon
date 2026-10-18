from __future__ import annotations

import json
from pathlib import Path

from artifact_core.bindings import CapabilityBindingRegistry
from artifact_verification.plugins import resolve_verifier_plugin

ARTIFACT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ARTIFACT_ROOT.parents[1]


def test_environment_materialization_effects_are_owned_by_workstation() -> None:
    wrapper_to_owner = {
        "scripts/artifact_python_environment.py": (
            "platform/workstation/workstation/providers/artifact_toolchain/python_environment.py"
        ),
        "scripts/artifact_openxml_environment.py": (
            "platform/workstation/workstation/providers/artifact_toolchain/openxml_environment.py"
        ),
    }
    for wrapper_rel, owner_rel in wrapper_to_owner.items():
        wrapper = (ARTIFACT_ROOT / wrapper_rel).read_text(encoding="utf-8")
        owner_path = REPO_ROOT / owner_rel
        assert owner_path.is_file(), owner_rel
        owner = owner_path.read_text(encoding="utf-8")

        assert "workstation.providers.artifact_toolchain" in wrapper
        assert "def apply(" not in wrapper
        assert "def build_generation(" not in wrapper
        assert 'NATURAL_OWNER = "Workstation"' in owner
        assert 'SEMANTIC_OWNER = "Artifact"' in owner


def test_publication_provider_scripts_are_artifact_capability_adapters_not_transport() -> None:
    scripts = (
        "publication_carrier_verify.py",
        "publication_perceptual_probe.py",
        "publication_perceptual_verify.py",
        "publication_perceptual_provider_exec.py",
    )
    forbidden = ("requests.", "urllib.request", "boto3", "cloudflare", "presign", "sigv4")
    for name in scripts:
        source = (ARTIFACT_ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert "artifact_capabilities.publication" in source
        assert not any(token in source.casefold() for token in forbidden), name


def test_registered_verify_bindings_already_resolve_formal_verifier_plugins() -> None:
    registry = CapabilityBindingRegistry(ARTIFACT_ROOT / "artifact-delivery")
    bindings = registry.list(operation="verify")
    registry_value = json.loads(
        (ARTIFACT_ROOT / "artifact-delivery/capability-bindings-v1.json").read_text(
            encoding="utf-8"
        )
    )
    expected_count = sum(
        1 for row in registry_value["bindings"] if row.get("operation") == "verify"
    )
    assert expected_count > 0
    assert len(bindings) == expected_count
    for binding in bindings:
        plugin = resolve_verifier_plugin(binding, artifact_root=ARTIFACT_ROOT)
        identity = plugin.identity()
        assert identity["capabilityId"] == binding.capability_id
        assert identity["profileId"] == binding.profile_id
        assert identity["operation"] == "verify"
        assert identity["implementationSha256"]


def test_local_registry_carrier_runtime_observation_is_owned_by_workstation() -> None:
    wrapper = (ARTIFACT_ROOT / "scripts/artifact_registry_doctor.py").read_text(encoding="utf-8")
    owner = (
        REPO_ROOT
        / "platform/workstation/workstation/providers/artifact_registry/doctor.py"
    )
    assert owner.is_file()
    owner_source = owner.read_text(encoding="utf-8")

    assert "workstation.providers.artifact_registry.doctor" in wrapper
    assert "urllib.request" not in wrapper
    assert '"systemctl"' not in wrapper
    assert '"podman"' not in wrapper
    assert 'NATURAL_OWNER = "Workstation"' in owner_source
    assert 'SEMANTIC_OWNER = "Artifact"' in owner_source
