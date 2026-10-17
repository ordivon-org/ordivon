from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]

SPEC = importlib.util.spec_from_file_location(
    "artifact_agent_surface", ROOT / "scripts/artifact_agent_surface.py"
)
SURFACE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(SURFACE)


def test_agent_surface_names_artifact_semantic_truth_and_runtime_job_artifact_nonownership() -> None:
    surface = SURFACE.surface_projection()
    assert surface["truthRole"] == "artifact-semantic-standing"
    assert surface["semanticOwner"] == "Artifact"
    assert "Runtime Job Artifact" in surface["boundary"]
    assert "not the Artifact semantic subsystem" in surface["boundary"]


def test_artifact_work_skill_routes_semantic_surface_without_stale_source_revision() -> None:
    skill = (REPO / ".agents/skills/artifact-work/SKILL.md").read_text(encoding="utf-8")
    assert "source-revision:" not in skill
    assert "Runtime Job Artifact" in skill
    assert "scripts/artifact_agent_surface.py" in skill
    assert "artifact_family_status" in skill
    assert "artifact_profile_coverage" in skill


def test_unsigned_evidence_semantics_do_not_depend_on_trust_implementation() -> None:
    evidence_source = (ROOT / "artifact_verification/evidence.py").read_text(encoding="utf-8")
    assert "artifact_trust" not in evidence_source

    from artifact_evidence.vsa import (
        verification_summary_statement,
        verify_verification_summary,
    )

    assert callable(verification_summary_statement)
    assert callable(verify_verification_summary)
