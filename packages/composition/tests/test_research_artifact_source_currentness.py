"""Native Research carrier gate consumes one exact Git evidence cut."""

from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest
from test_cross_domain_verification_r3 import _research_inputs, research_artifact_manifest

from ordivon_composition import CircuitContractError, evaluate_gate_results
from ordivon_composition.research_artifact_gate_r3 import build_source_bound_gate_result


def test_source_bound_research_consumer_invalidates_old_result(tmp_path):
    binding, profile, dogfood = _research_inputs()
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Research source test")
    git("config", "user.email", "research-source-test@example.invalid")

    def write(relative, value):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    binding_path = repo / "binding.json"
    section = binding["researchArtifact"]
    write("binding.json", binding)
    write(section["profilePath"], profile)
    write(section["dogfoodPath"], dogfood)
    git("add", ".")
    git("commit", "-qm", "retained source inputs")
    before = git("rev-parse", "HEAD")
    manifest = research_artifact_manifest()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = build_source_bound_gate_result(manifest, repo, before, binding_path.relative_to(repo))
    assert result["standing"] == "SATISFIED"
    assert f"git-source-cut:{before}" in result["evidenceRefs"]
    assert evaluate_gate_results(manifest, [result])["domainAcceptanceEstablished"] is False
    saved = tmp_path / "old.json"
    saved.write_text(json.dumps(result), encoding="utf-8")

    changed = copy.deepcopy(dogfood)
    changed["evaluation"]["machineStanding"] = "FAIL"
    write(section["dogfoodPath"], changed)
    # A dirty mutable checkout must not affect historical source truth.
    assert (
        build_source_bound_gate_result(manifest, repo, before, binding_path.relative_to(repo))
        == result
    )
    git("add", ".")
    git("commit", "-qm", "changed carrier receipt")
    after = git("rev-parse", "HEAD")
    new_result = build_source_bound_gate_result(
        manifest, repo, after, binding_path.relative_to(repo)
    )
    assert new_result["standing"] == "UNSATISFIED"
    assert result["evidenceRefs"] != new_result["evidenceRefs"]
    command = [
        sys.executable,
        "-m",
        "ordivon_composition.research_artifact_gate_r3",
        str(manifest_path),
        "binding.json",
        "--repo-root",
        str(repo),
        "--evidence-sourcecut",
        before,
        "--check-current-result",
        str(saved),
    ]
    assert json.loads(subprocess.check_output(command, text=True)) == result
    command[command.index(before)] = after
    rejected = subprocess.run(command, text=True, capture_output=True)
    assert rejected.returncode != 0
    assert "differs from current exact source-bound result" in rejected.stderr
    assert not rejected.stdout
    with pytest.raises(CircuitContractError, match="exact Git"):
        build_source_bound_gate_result(manifest, repo, after[:8], binding_path.relative_to(repo))
