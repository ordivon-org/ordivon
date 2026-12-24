from __future__ import annotations

import hashlib
import subprocess
from unittest.mock import patch

import pytest

from scripts import agent_automation_release as release


def test_plan_observes_exact_git_candidate_without_materializing_or_mutating(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True)
    source = repo / "services/harness/scripts/agent_automation_mcp.py"
    source.parent.mkdir(parents=True)
    original = b"# immutable source bytes\r\n"
    source.write_bytes(original)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Fixture",
         "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"],
        check=True,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    # The live checkout is not authority for the planned Git commit.
    source.write_bytes(b"# unrelated checkout change\n")
    evidence = {
        "status": "BREAKING_NAME_OR_FIELD_SUBTRACTION_DETECTED",
        "removedLiveToolNames": ["fixture.read"],
        "releaseQualified": False,
    }
    binding = {"kind": "mismatch", "pid": 42, "invocationId": "fixture",
               "interpreter": "/fixture/old", "executableMatches": False}
    with (
        patch.object(release, "RELEASE_ROOT", tmp_path / "releases"),
        patch.object(release, "current_release", return_value=None),
        patch.object(release, "running_workflows", return_value=[]),
        patch.object(release, "active", return_value=True),
        patch.object(release, "worker_runtime_binding", return_value=binding),
        patch.object(release, "operator_carrier_available", return_value=True),
        patch.object(release, "materialize", side_effect=AssertionError("not a plan effect")),
        patch.object(release, "observe_live_mcp_surface", return_value=evidence) as inspect,
    ):
        default = release.plan(repo, commit)
        assert default["candidateMcpSurface"] == {"kind": "not_requested"}
        inspect.assert_not_called()
        plan = release.plan(repo, commit, verify_live_surface=True)
        inspect.assert_called_once_with(original)
        assert plan["workerRuntimeBinding"] == binding
    assert not (tmp_path / "releases").exists()
    assert source.read_bytes() == b"# unrelated checkout change\n"
    assert plan["candidateMaterialized"] is False
    surface = plan["candidateMcpSurface"]
    assert surface["kind"] == "observed"
    assert surface["source"]["commit"] == commit
    assert surface["source"]["digest"] == "sha256:" + hashlib.sha256(original).hexdigest()
    assert surface["diagnostic"] == evidence
    assert surface["diagnostic"]["releaseQualified"] is False


def test_activation_holds_but_preserves_existing_comparison_diagnostic(tmp_path):
    source = tmp_path / "scripts/agent_automation_mcp.py"
    source.parent.mkdir()
    raw = b"# fixture\n"
    source.write_bytes(raw)
    evidence = {"status": "BREAKING_NAME_OR_FIELD_SUBTRACTION_DETECTED",
                "removedLiveToolNames": ["fixture.read"], "releaseQualified": False}
    with patch.object(release, "observe_live_mcp_surface", return_value=evidence) as observe:
        with pytest.raises(release.McpSurfaceHold, match="breaking or UNKNOWN") as caught:
            release.require_live_mcp_surface_compatibility(tmp_path)
    observe.assert_called_once_with(raw)
    assert caught.value.diagnostic["removedLiveToolNames"] == ["fixture.read"]
    assert caught.value.diagnostic["releaseQualified"] is False


@pytest.mark.parametrize("oversized", [False, True])
def test_missing_or_oversized_git_source_never_queries_live_mcp(tmp_path, oversized):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    (repo / "fixture").write_text("fixture")
    if oversized:
        source = repo / "services/harness/scripts/agent_automation_mcp.py"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"x" * (release.MAX_MCP_SOURCE_BYTES + 1))
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Fixture",
         "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"],
        check=True,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    with patch.object(release, "observe_live_mcp_surface") as observe:
        result = release.candidate_mcp_surface_status(repo, commit)
    assert result["kind"] == "unavailable"
    observe.assert_not_called()
    assert "diagnostic" not in result


@pytest.mark.parametrize("status", [
    "BREAKING_NAME_OR_FIELD_SUBTRACTION_DETECTED",
    "INDETERMINATE_INSTALLED_SOURCE_LIVE_MISMATCH",
    "INDETERMINATE_TOOL_OR_FIELD_SHAPE_CHANGED",
    "UNKNOWN",
])
def test_every_nonaccepted_observed_status_remains_a_hold(tmp_path, status):
    source = tmp_path / "scripts/agent_automation_mcp.py"
    source.parent.mkdir()
    source.write_bytes(b"# fixture\n")
    evidence = {"status": status, "releaseQualified": False}
    with patch.object(release, "observe_live_mcp_surface", return_value=evidence):
        with pytest.raises(release.McpSurfaceHold) as caught:
            release.require_live_mcp_surface_compatibility(tmp_path)
    assert caught.value.diagnostic == evidence


@pytest.mark.parametrize("other_args", [[], ["--plan"], ["--materialize"]])
def test_cli_rejects_retired_activate_without_release_effect(tmp_path, capsys, other_args):
    import sys

    assert not hasattr(release, "activate")
    with (
        patch.object(sys, "argv", ["release", "--repo", str(tmp_path), *other_args, "--activate"]),
        patch.object(release, "plan") as plan,
        patch.object(release, "materialize") as materialize,
        patch.object(release, "observe_live_mcp_surface") as observe,
        patch.object(release, "release_admission_fence") as fence,
        pytest.raises(SystemExit) as rejected,
    ):
        release.main()
    assert rejected.value.code == 2
    assert capsys.readouterr().out == ""
    plan.assert_not_called()
    materialize.assert_not_called()
    observe.assert_not_called()
    fence.assert_not_called()


def test_cli_plan_hold_exposes_diagnostic_without_claiming_success(tmp_path, capsys):
    import json
    import sys

    evidence = {"status": "BREAKING_NAME_OR_FIELD_SUBTRACTION_DETECTED",
                "releaseQualified": False, "removedLiveToolNames": ["fixture.read"]}
    with (
        patch.object(sys, "argv", ["release", "--repo", str(tmp_path), "--plan", "--verify-live-surface"]),
        patch.object(release, "plan", side_effect=release.McpSurfaceHold(evidence)) as plan,
        patch.object(release, "materialize") as materialize,
    ):
        assert release.main() == 75
    plan.assert_called_once_with(tmp_path, "main", verify_live_surface=True)
    materialize.assert_not_called()
    result = json.loads(capsys.readouterr().out)
    assert result["standing"] == "HOLD"
    assert result["mcpSurface"] == evidence
