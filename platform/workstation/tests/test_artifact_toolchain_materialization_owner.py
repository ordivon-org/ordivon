from __future__ import annotations

from pathlib import Path

from workstation.providers.artifact_registry import doctor as registry_doctor
from workstation.providers.artifact_toolchain import openxml_environment, python_environment

REPO_ROOT = Path(__file__).resolve().parents[3]
ARTIFACT_ROOT = REPO_ROOT / "capabilities/artifact"


def test_artifact_toolchain_materializers_consume_artifact_spec_from_workstation_owner() -> None:
    for module in (python_environment, openxml_environment):
        assert module.ARTIFACT_ROOT == ARTIFACT_ROOT
        assert module.ROOT == ARTIFACT_ROOT
        assert module.CANONICAL_REPO == Path("/root/projects/ordivon")


def test_artifact_toolchain_materializers_publish_explicit_owner_contract() -> None:
    for module in (python_environment, openxml_environment):
        assert module.NATURAL_OWNER == "Workstation"
        assert module.SEMANTIC_OWNER == "Artifact"


def test_local_artifact_registry_observer_is_workstation_owned() -> None:
    assert registry_doctor.ARTIFACT_ROOT == ARTIFACT_ROOT
    assert registry_doctor.NATURAL_OWNER == "Workstation"
    assert registry_doctor.SEMANTIC_OWNER == "Artifact"
    assert registry_doctor.BASE_URL == "http://127.0.0.1:5080"
