"""Evidence-reuse consumer tests: no owner jobs, CI replays or fake claims."""

from __future__ import annotations

import importlib.util
import itertools
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import evidence_github_checks as github_checks

SOURCE = Path(__file__).with_name("evidence_validity.py")
SPEC = importlib.util.spec_from_file_location("evidence_validity", SOURCE)
assert SPEC is not None and SPEC.loader is not None
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)

def test_check_evidence_uses_native_reader_without_ci_telemetry():
    # Check evidence must not load the unrelated CI economic/phase projection.
    # Block its import in an independent interpreter, not a warmed test module.
    subprocess.run(
        [
            sys.executable, "-c",
            ("import sys; sys.modules['ci_telemetry'] = None; "
            "import evidence_validity, evidence_github_checks; "
            "from github_workflow_observation import GitHubWorkflowReader; "
            "assert evidence_validity.GitHubWorkflowReader is GitHubWorkflowReader; "
            "assert evidence_github_checks.GitHubWorkflowReader is GitHubWorkflowReader"),
        ],
        cwd=SOURCE.parent, check=True,
    )


def test_native_read_timeout_is_not_a_provider_absence(tmp_path, monkeypatch):
    # Exercise the actual subprocess timeout, not a fake Python transport.
    import github_workflow_observation as reader
    from queue_telemetry import Gh

    fake_gh = tmp_path / "gh"
    fake_gh.write_text("#!/bin/sh\nexec /usr/bin/sleep 10\n")
    fake_gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + ":/usr/bin:/bin")
    monkeypatch.setattr(reader, "GITHUB_REQUEST_TIMEOUT_SECONDS", 0.2)
    for call in (
        lambda: reader.GitHubWorkflowReader("ordivon-org/ordivon").api("repo"),
        lambda: Gh("ordivon-org/ordivon").paginated_list("repo"),
    ):
        with pytest.raises(subprocess.TimeoutExpired):
            call()

    root = SOURCE.parents[2]
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    result = module.decide_with_optional_formal_source_delta(
        repo="ordivon-org/ordivon", current_sha=sha, prior_sha=None,
        check_name="root-verification", include_formal_source_delta=False,
        git_repo=root,
    )
    assert result["disposition"] == "UNKNOWN_CURRENT_CHECK_PROVIDER"
    assert result["errorType"] == "TimeoutExpired"
    assert not result["existingCheckReceiptReusable"]
    assert not result["proofReuseAdmissible"]


PREVIOUS = "a" * 40
CURRENT = "b" * 40
GOOD = {
    "id": 101,
    "name": "root-verification",
    "head_sha": CURRENT,
    "app": {"slug": "github-actions"},
    "status": "completed",
    "conclusion": "success",
    "completed_at": "2026-11-14T00:00:00Z",
    "details_url": "https://github.com/ordivon-org/ordivon/actions/runs/3",
}


class FixtureGh:
    def __init__(self, rows: dict[str, list[dict]]):
        self.rows = rows
        self.calls: list[str] = []

    def api(self, endpoint: str):
        self.calls.append(endpoint)
        sha = endpoint.split("/commits/", 1)[1].split("/", 1)[0]
        page = int(endpoint.rsplit("&page=", 1)[1])
        records = self.rows.get(sha, [])
        return {
            "total_count": len(records),
            "check_runs": records[(page - 1) * 100 : page * 100],
        }

_NATIVE_SUITE_COUNT = github_checks._check_suite_count
_NATIVE_ATTEMPT_SELECTION = github_checks._native_attempt_selection


@pytest.fixture
def native_provider_protocol(monkeypatch, source_id):
    monkeypatch.setattr(github_checks, "_check_suite_count", _NATIVE_SUITE_COUNT)
    monkeypatch.setattr(github_checks, "_native_attempt_selection", _NATIVE_ATTEMPT_SELECTION)


@pytest.fixture(autouse=True)
def source_id(monkeypatch):
    actual_policy = module._cut_tool_inventory
    def fixture_policy(repo, cut):
        if cut in (PREVIOUS, CURRENT):
            return frozenset(_synthetic_formal_report()[1]["toolBinaries"])
        return actual_policy(repo, cut)
    monkeypatch.setattr(module, "_cut_tool_inventory", fixture_policy)
    # Unit tests assert provider and decision logic. One external read-only
    # smoke uses actual Git objects and live GitHub metadata separately.
    monkeypatch.setattr(module, "_exact_commit", lambda sha, **kwargs: sha)
    monkeypatch.setattr(module, "require_ancestral_source_cuts", lambda *a: None)
    monkeypatch.setattr(module, "qualify_current_selector", lambda *a: None)
    # Decision and Formal fixtures exercise their own seams. The native
    # provider protocol cases below use the real qualification operators.
    monkeypatch.setattr(github_checks, "_check_suite_count", lambda *a: (1, 1))

    def fixture_attempt(gh, repo, sha, name, rows):
        current = [row for row in rows if row.get("fixtureCurrentAttempt")]
        if len(rows) == 1:
            chosen = rows[0]
        else:
            assert len(current) == 1, "fixture must explicitly identify current attempt"
            chosen = current[0]
        match = re.search(r"/actions/runs/([0-9]+)", chosen.get("details_url") or "")
        return chosen, {
            "workflowRunId": int(match.group(1)) if match else 1,
            "workflowRunAttempt": 1,
            "checkSuiteId": 1,
        }

    monkeypatch.setattr(github_checks, "_native_attempt_selection", fixture_attempt)


def provider(row: dict | None = None, *, previous: list[dict] | None = None):
    return FixtureGh({CURRENT: [row] if row else [], PREVIOUS: previous or []})


def test_actual_current_pass_is_reused_without_rescheduling(monkeypatch):
    selection = Mock(side_effect=AssertionError("must not select or rerun native CI"))
    monkeypatch.setattr(module.convergence_plan, "build_plan", selection)
    gh = provider(dict(GOOD))
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=gh,
    )
    assert result["disposition"] == "REUSE_CURRENT_RECEIPT"
    assert result["existingCheckReceiptReusable"] is True
    assert result["proofReuseAdmissible"] is False
    assert result["reuseScope"] == "EXACT_COMMIT_NAMED_PROVIDER_CHECK_OUTCOME"
    assert result["currentApplicability"] == "UNKNOWN_EXTERNAL_ASSUMPTIONS"
    assert result["currentSecurityStanding"] == "NOT_ASSESSED_BY_CHECK_RECEIPT"
    assert result["currentEvidence"]["checkRunId"] == GOOD["id"]
    assert len(gh.calls) == 1
    selection.assert_not_called()


@pytest.mark.parametrize(
    "new_status,new_conclusion,expected",
    [
        ("in_progress", None, "OBSERVE_EXISTING_RUN"),
        ("queued", None, "OBSERVE_EXISTING_RUN"),
        ("completed", "failure", "INVESTIGATE_EXISTING_RESULT"),
        ("completed", "cancelled", "INVESTIGATE_EXISTING_RESULT"),
        ("completed", "skipped", "INVESTIGATE_EXISTING_RESULT"),
    ],
)
def test_pending_failed_or_skipped_check_never_recurs_as_pass(
    monkeypatch, new_status, new_conclusion, expected
):
    monkeypatch.setattr(
        module.convergence_plan,
        "build_plan",
        Mock(side_effect=AssertionError("never schedule old PASS over new run")),
    )
    current = dict(GOOD, status=new_status, conclusion=new_conclusion)
    old = dict(GOOD, id=95, head_sha=PREVIOUS)
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=provider(current, previous=[old]),
    )
    assert result["disposition"] == expected
    assert result["proofReuseAdmissible"] is False


def test_later_failed_rerun_overrides_older_success():
    gh = provider()
    newer_failure = dict(GOOD, id=110, conclusion="failure", fixtureCurrentAttempt=True)
    gh.rows[CURRENT] = [dict(GOOD), newer_failure]
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY, current_sha=CURRENT, github=gh
    )
    assert result["currentEvidence"]["checkRunId"] == 110
    assert result["disposition"] == "INVESTIGATE_EXISTING_RESULT"
    assert not result["proofReuseAdmissible"]


def test_fake_app_or_mismatching_check_identity_cannot_grant_reuse():
    gh = provider(dict(GOOD, app={"slug": "untrusted-robot"}))
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY, current_sha=CURRENT, github=gh
    )
    assert result["disposition"] == "UNKNOWN_NO_ACCEPTED_EVIDENCE"
    assert not result["proofReuseAdmissible"]
    gh.rows[CURRENT] = [dict(GOOD, head_sha=PREVIOUS)]
    with pytest.raises(ValueError, match="contradicts"):
        module.decide(repo=module.DEFAULT_REPOSITORY, current_sha=CURRENT, github=gh)


def test_partial_provider_listing_is_not_a_pass():
    class Truncated:
        def api(self, endpoint):
            page = int(endpoint.rsplit("&page=", 1)[1])
            return {"total_count": 101, "check_runs": [dict(GOOD)] if page == 1 else []}

    with pytest.raises(ValueError, match="truncated"):
        module.decide(
            repo=module.DEFAULT_REPOSITORY,
            current_sha=CURRENT,
            github=Truncated(),
        )


def test_complete_multi_page_check_run_listing():
    gh = provider()
    gh.rows[CURRENT] = [{"name": "other-check", "id": i} for i in range(1, 101)] + [
        dict(GOOD, id=110)
    ]
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY, current_sha=CURRENT, github=gh
    )
    assert result["disposition"] == "REUSE_CURRENT_RECEIPT"
    assert len(gh.calls) == 2


@pytest.mark.parametrize("count", [0, 1, 99, 100, 101, 199, 200, 201, 2000])
def test_native_page_geometry_preserves_exact_membership(count):
    class NativePages:
        def api(self, endpoint):
            page = int(endpoint.rsplit("=", 1)[1])
            start = (page - 1) * 100
            return {
                "total_count": count,
                "rows": [{"id": i + 1} for i in range(start, min(start + 100, count))],
            }

    rows = github_checks.bounded_provider_rows(
        NativePages(), "fixture", key="rows", label="native"
    )
    assert [row["id"] for row in rows] == list(range(1, count + 1))


@pytest.mark.parametrize("first_size", range(1, 100))
def test_equal_cardinality_cannot_repair_a_short_native_page(first_size):
    # Independent offset semantics: page two starts at index 100, even
    # when page one is malformed. The aggregate still has 101 unique IDs.
    class InconsistentPages:
        def api(self, endpoint):
            page = int(endpoint.rsplit("=", 1)[1])
            ids = (
                range(1, first_size + 1)
                if page == 1
                else range(101, 101 + 101 - first_size)
            )
            return {"total_count": 101, "rows": [{"id": i} for i in ids]}

    with pytest.raises(ValueError, match="truncated or inconsistent"):
        github_checks.bounded_provider_rows(
            InconsistentPages(), "fixture", key="rows", label="native"
        )


def test_provider_requests_all_attempts_not_completed_only_view():
    class DefaultFiltered:
        def api(self, endpoint):
            rows = [dict(GOOD)]
            if "filter=all" in endpoint:
                rows.append(dict(GOOD, id=102, status="queued", conclusion=None, fixtureCurrentAttempt=True))
            return {"total_count": len(rows), "check_runs": rows}

    result = module.decide(
        repo=module.DEFAULT_REPOSITORY, current_sha=CURRENT, github=DefaultFiltered()
    )
    assert result["disposition"] == "OBSERVE_EXISTING_RUN"


def test_provider_page_count_change_is_not_complete_evidence():
    class MovingPages:
        def api(self, endpoint):
            page = int(endpoint.rsplit("&page=", 1)[1])
            if page == 1:
                return {"total_count": 101, "check_runs": [
                    {"name": "other-check", "id": i} for i in range(1, 101)
                ]}
            return {"total_count": 102, "check_runs": [
                dict(GOOD, id=101), {"name": "other-check", "id": 102}
            ]}

    with pytest.raises(ValueError, match="changed"):
        module.decide(
            repo=module.DEFAULT_REPOSITORY, current_sha=CURRENT, github=MovingPages()
        )



class NativeProviderFixture:
    """Controlled native REST protocol, not real workflow execution."""

    def __init__(self):
        self.repo = module.DEFAULT_REPOSITORY
        self.sha = CURRENT
        self.run_id = 731
        self.suite_id = 812
        self.attempt = 2
        self.suite_count = 1
        self.run_reads = 0
        self.suite_reads = 0
        self.suite_count_after = None
        self.suite_drift_persistent = False
        self.attempt_after = None
        self.calls = []
        self.checks = [
            self.check(999, "completed", "success"),
            self.check(101, "completed", "failure"),
        ]
        self.jobs = [self.job(self.checks[1])]
        self.workflow_path = ".github/workflows/ci.yml"

    def check(self, identifier, status, conclusion, *, run_id=None, suite_id=None):
        return dict(
            GOOD, id=identifier, head_sha=self.sha, status=status,
            conclusion=conclusion, check_suite={"id": suite_id or self.suite_id},
            details_url=f"https://github.com/{self.repo}/actions/runs/{run_id or self.run_id}/job/{identifier}",
        )

    def job(self, check):
        return {
            "id": check["id"], "name": check["name"], "run_id": self.run_id,
            "run_attempt": self.attempt, "head_sha": self.sha,
            "check_run_url": f"https://api.github.com/repos/{self.repo}/check-runs/{check['id']}",
            "status": check["status"], "conclusion": check["conclusion"],
        }

    def api(self, endpoint):
        self.calls.append(endpoint)
        if "/check-suites?" in endpoint:
            self.suite_reads += 1
            count = (self.suite_count_after if self.suite_reads > 1
                     and self.suite_count_after is not None else self.suite_count)
            if self.suite_drift_persistent:
                count = 1 + (self.suite_reads + 1) % 2
            return {
                "total_count": count, "check_suites": [
                    {"id": self.suite_id, "head_sha": self.sha},
                ] if count else [],
            }
        if "/check-runs?" in endpoint:
            assert "filter=all" in endpoint
            return {"total_count": len(self.checks), "check_runs": self.checks}
        if endpoint.endswith(f"/actions/runs/{self.run_id}"):
            self.run_reads += 1
            attempt = (self.attempt_after if self.run_reads > 1
                       and self.attempt_after is not None else self.attempt)
            return {
                "id": self.run_id, "head_sha": self.sha, "check_suite_id": self.suite_id,
                "run_attempt": attempt, "repository": {"full_name": self.repo},
                "path": self.workflow_path, "event": "pull_request",
                "status": "completed", "conclusion": "failure",
            }
        if f"/attempts/{self.attempt}/jobs?" in endpoint:
            return {"total_count": len(self.jobs), "jobs": self.jobs}
        if "/artifacts?" in endpoint:
            return {"total_count": 0, "artifacts": []}
        raise AssertionError(endpoint)


def _native_provider_decision(fixture, *, run_id=None):
    return module.decide_with_optional_formal_source_delta(
        repo=fixture.repo, current_sha=fixture.sha, prior_sha=None,
        check_name="root-verification", include_formal_source_delta=False,
        github=fixture, current_workflow_run_id=run_id,
    )


@pytest.mark.parametrize("status,conclusion,disposition", [
    ("completed", "failure", "INVESTIGATE_EXISTING_RESULT"),
    ("completed", "success", "REUSE_CURRENT_RECEIPT"),
    ("queued", None, "OBSERVE_EXISTING_RUN"),
])
def test_transient_suite_drift_reobserves_native_provider_and_resolves(
    native_provider_protocol, status, conclusion, disposition,
):
    fixture = NativeProviderFixture()
    fixture.suite_count_after = 2
    fixture.checks[1] = fixture.check(101, status, conclusion)
    fixture.jobs = [fixture.job(fixture.checks[1])]
    result = _native_provider_decision(fixture)
    assert result["disposition"] == disposition
    assert result["currentEvidence"]["checkRunId"] == 101
    assert fixture.suite_reads == 4
    assert sum("/check-runs?" in endpoint for endpoint in fixture.calls) == 2
    assert result["proofReuseAdmissible"] is False


def test_persistent_suite_drift_exhausts_bounded_observation(native_provider_protocol):
    fixture = NativeProviderFixture()
    fixture.suite_drift_persistent = True
    result = _native_provider_decision(fixture)
    assert result["providerQualification"] == "UNKNOWN_CHECK_SUITE_COVERAGE"
    assert "complete observation budget exhausted" in result["providerDetail"]
    assert result["providerDetail"].count("Check Suite listing changed during observation") == 2
    assert result["nextOperation"] == "inspect-native-check-suite-coverage"
    assert fixture.suite_reads == 4
    assert sum("/check-runs?" in endpoint for endpoint in fixture.calls) == 2
    assert result["existingCheckReceiptReusable"] is False


@pytest.mark.parametrize("persistent", [False, True])
def test_native_page_count_drift_reacquires_from_page_one(native_provider_protocol, persistent):
    class Paging(NativeProviderFixture):
        def __init__(self):
            super().__init__()
            self.pages = []
            self.checks = [self.check(101, "completed", "failure")] + [
                dict(GOOD, id=1000+i, name="other-check") for i in range(101)
            ]
            self.jobs = [self.job(self.checks[0])]

        def api(self, endpoint):
            if "/check-runs?" in endpoint:
                page = int(endpoint.rsplit("=", 1)[1])
                self.pages.append(page)
                if page == 1:
                    return {"total_count": 101 if len(self.pages) == 1 or persistent else 102,
                            "check_runs": self.checks[:100]}
                return {"total_count": 102, "check_runs": self.checks[100:]}
            return super().api(endpoint)

    fixture = Paging()
    result = _native_provider_decision(fixture)
    assert fixture.pages == [1, 2, 1, 2]
    if persistent:
        assert result["providerQualification"] == "UNKNOWN_PROVIDER_PAGE_DRIFT"
        assert not result["existingCheckReceiptReusable"]
    else:
        assert result["disposition"] == "INVESTIGATE_EXISTING_RESULT"
        assert result["currentEvidence"]["checkRunId"] == 101


@pytest.mark.parametrize("persistent", [False, True])
def test_native_attempt_drift_reacquires_latest_generation(native_provider_protocol, persistent):
    class Rerunning(NativeProviderFixture):
        def api(self, endpoint):
            if endpoint.endswith(f"/actions/runs/{self.run_id}") and (
                self.run_reads == 1 or (persistent and self.run_reads == 3)
            ):
                self.attempt += 1
                self.checks = [self.check(900+self.attempt, "queued", None)]
                self.jobs = [self.job(self.checks[0])]
            return super().api(endpoint)

    fixture = Rerunning()
    result = _native_provider_decision(fixture)
    assert fixture.run_reads == 4
    assert sum("/check-runs?" in endpoint for endpoint in fixture.calls) == 2
    if persistent:
        assert result["providerQualification"] == "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"
        assert not result["existingCheckReceiptReusable"]
    else:
        assert result["disposition"] == "OBSERVE_EXISTING_RUN"
        assert result["currentEvidence"]["workflowRunAttempt"] == 3
        assert result["currentEvidence"]["checkRunId"] == 903
    assert not result["proofReuseAdmissible"]


def test_mixed_suite_and_attempt_drift_share_one_retry_budget(native_provider_protocol):
    fixture = NativeProviderFixture()
    fixture.suite_count_after = 2
    fixture.attempt_after = 3
    result = _native_provider_decision(fixture)
    assert result["providerQualification"] == "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"
    assert "First observation: Check Suite listing changed" in result["providerDetail"]
    assert "second observation: workflow attempt changed" in result["providerDetail"]
    assert fixture.suite_reads == 4
    assert fixture.run_reads == 2
    assert not result["existingCheckReceiptReusable"]


@pytest.mark.parametrize("second_cut", ["older-pass", "absent"])
def test_observed_generation_floor_cannot_be_forgotten(native_provider_protocol, second_cut):
    class RegressingRead(NativeProviderFixture):
        def api(self, endpoint):
            if "/check-runs?" in endpoint and self.run_reads == 2:
                self.attempt_after = None
                if second_cut == "absent":
                    self.checks = []
            return super().api(endpoint)

    fixture = RegressingRead()
    fixture.attempt_after = 3
    fixture.checks[1] = fixture.check(101, "completed", "success")
    fixture.jobs = [fixture.job(fixture.checks[1])]
    result = _native_provider_decision(fixture)
    assert result["disposition"] == "UNKNOWN_CURRENT_CHECK_PROVIDER"
    assert result["providerQualification"] == "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"
    assert not result["existingCheckReceiptReusable"]
    assert sum("/check-runs?" in endpoint for endpoint in fixture.calls) == 2


@pytest.mark.parametrize("gap", ["job", "check"])
@pytest.mark.parametrize("persistent", [False, True])
def test_native_missing_witness_reacquires_without_losing_generation(
    native_provider_protocol, gap, persistent,
):
    class Gap(NativeProviderFixture):
        def __init__(self):
            super().__init__()
            self.rounds = 0
            self.latest = self.check(102, "queued", None)
            self.jobs = [self.job(self.latest)]

        def api(self, endpoint):
            if "/check-runs?" in endpoint:
                self.rounds += 1
                self.checks = [self.check(999, "completed", "success")]
                if gap == "job" or (self.rounds == 2 and not persistent):
                    self.checks.append(self.latest)
            if "/attempts/2/jobs?" in endpoint and gap == "job" and (
                self.rounds == 1 or persistent
            ):
                self.calls.append(endpoint)
                return {"total_count": 0, "jobs": []}
            return super().api(endpoint)

    fixture = Gap()
    result = _native_provider_decision(fixture)
    assert fixture.rounds == 2
    assert not result["proofReuseAdmissible"]
    assert not result["existingCheckReceiptReusable"]
    if persistent:
        assert result["providerQualification"] == "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"
        assert "complete observation budget exhausted" in result["providerDetail"]
    else:
        assert result["disposition"] == "OBSERVE_EXISTING_RUN"
        assert result["currentEvidence"]["checkRunId"] == 102
        assert result["currentEvidence"]["workflowRunAttempt"] == 2


def test_missing_job_reobservation_cannot_erase_witness(native_provider_protocol):
    class GapThenAbsent(NativeProviderFixture):
        def api(self, endpoint):
            if "/check-runs?" in endpoint and self.run_reads:
                self.checks = []
            return super().api(endpoint)

    fixture = GapThenAbsent()
    fixture.jobs = []
    result = _native_provider_decision(fixture)
    assert result["providerQualification"] == "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"
    assert "minimum attempt 2" in result["providerDetail"]
    assert not result["existingCheckReceiptReusable"]


def test_regressed_attempt_is_not_retried(native_provider_protocol):
    fixture = NativeProviderFixture()
    fixture.attempt_after = 1
    result = _native_provider_decision(fixture)
    assert result["providerQualification"] == "UNKNOWN_WORKFLOW_CONTEXT"
    assert fixture.run_reads == 2
    assert fixture.suite_reads == 2
    assert not result["existingCheckReceiptReusable"]


def test_native_provider_current_attempt_not_numeric_id(native_provider_protocol):
    fixture = NativeProviderFixture()
    result = _native_provider_decision(fixture)
    assert result["disposition"] == "INVESTIGATE_EXISTING_RESULT"
    assert result["currentEvidence"]["checkRunId"] == 101
    assert result["currentEvidence"]["workflowRunAttempt"] == 2
    assert result["currentEvidence"]["selectionBasis"] == "NATIVE_WORKFLOW_RUN_ATTEMPT_JOB"
    assert result["currentEvidence"]["observationAtomic"] is False
    assert fixture.run_reads == 2
    assert not result["proofReuseAdmissible"]


def test_native_provider_current_pending_attempt_not_old_pass(native_provider_protocol):
    fixture = NativeProviderFixture()
    fixture.checks[1] = fixture.check(101, "queued", None)
    fixture.jobs = [fixture.job(fixture.checks[1])]
    result = _native_provider_decision(fixture)
    assert result["disposition"] == "OBSERVE_EXISTING_RUN"
    assert result["currentEvidence"]["checkRunId"] == 101


def test_native_provider_qualified_pass_has_exact_run_job_and_attempt(native_provider_protocol):
    fixture = NativeProviderFixture()
    fixture.checks[1] = fixture.check(101, "completed", "success")
    fixture.jobs = [fixture.job(fixture.checks[1])]
    result = _native_provider_decision(fixture)
    assert result["disposition"] == "REUSE_CURRENT_RECEIPT"
    assert result["currentEvidence"]["workflowRunId"] == 731
    assert result["currentEvidence"]["checkSuiteId"] == 812
    assert result["currentEvidence"]["workflowRunAttempt"] == 2
    assert not result["proofReuseAdmissible"]


@pytest.mark.parametrize("mutation,reason", [
    ("suite-cap", "UNKNOWN_CHECK_SUITE_COVERAGE"),
    ("suite-drift", "UNKNOWN_CHECK_SUITE_COVERAGE"),
    ("distinct-context", "UNKNOWN_AMBIGUOUS_WORKFLOW_CONTEXT"),
    ("different-workflow", "UNKNOWN_WORKFLOW_CONTEXT"),
    ("wrong-job-url", "UNKNOWN_WORKFLOW_CONTEXT"),
    ("missing-attempt-job", "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"),
    ("mismatched-job-status", "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"),
    ("mismatched-job-identity", "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"),
    ("attempt-drift", "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"),
    ("duplicate-named-job", "UNKNOWN_WORKFLOW_ATTEMPT_CHECK"),
])
def test_native_provider_ambiguity_and_incomplete_observation_fail_closed(mutation, reason, native_provider_protocol):
    fixture = NativeProviderFixture()
    if mutation == "suite-cap":
        fixture.suite_count = 1001
    elif mutation == "suite-drift":
        fixture.suite_drift_persistent = True
    elif mutation == "distinct-context":
        fixture.checks[0] = fixture.check(999, "completed", "success", run_id=732, suite_id=813)
    elif mutation == "different-workflow":
        fixture.workflow_path = ".github/workflows/other.yml"
    elif mutation == "wrong-job-url":
        fixture.checks[1]["details_url"] = fixture.checks[0]["details_url"]
    elif mutation == "missing-attempt-job":
        fixture.jobs = []
    elif mutation == "mismatched-job-status":
        fixture.jobs[0]["conclusion"] = "success"
    elif mutation == "mismatched-job-identity":
        fixture.jobs[0]["check_run_url"] = "https://api.github.com/repos/ordivon-org/ordivon/check-runs/999"
    elif mutation == "attempt-drift":
        fixture.attempt_after = 3
        original_api = fixture.api

        def missing_generation(endpoint):
            if "/attempts/3/jobs?" in endpoint:
                return {"total_count": 0, "jobs": []}
            return original_api(endpoint)

        fixture.api = missing_generation
    elif mutation == "duplicate-named-job":
        fixture.jobs.append(fixture.job(fixture.checks[0]))
    result = _native_provider_decision(fixture)
    assert result["disposition"] == "UNKNOWN_CURRENT_CHECK_PROVIDER"
    assert result["providerQualification"] == reason
    assert not result["existingCheckReceiptReusable"]
    assert not result["proofReuseAdmissible"]



def test_native_provider_explicit_run_resolves_ambiguous_context_without_id_guess(native_provider_protocol):
    fixture = NativeProviderFixture()
    fixture.checks[0] = fixture.check(999, "completed", "success", run_id=732, suite_id=813)
    ambiguous = _native_provider_decision(fixture)
    assert ambiguous["nextOperation"] == "select-explicit-workflow-run-id"
    assert ambiguous["observedWorkflowContextCount"] == 2
    assert ambiguous["observedWorkflowContextsComplete"]
    assert {row["workflowRunId"] for row in ambiguous["observedWorkflowContexts"]} == {731, 732}
    # Reset the independent provider observation for the explicit lookup.
    fixture = NativeProviderFixture()
    fixture.checks[0] = fixture.check(999, "completed", "success", run_id=732, suite_id=813)
    result = _native_provider_decision(fixture, run_id=731)
    assert result["disposition"] == "INVESTIGATE_EXISTING_RESULT"
    assert result["currentEvidence"]["workflowRunId"] == 731
    assert result["currentEvidence"]["checkRunId"] == 101


def test_native_provider_missing_requested_run_is_unknown_not_absence(native_provider_protocol):
    fixture = NativeProviderFixture()
    result = _native_provider_decision(fixture, run_id=10000)
    assert result["providerQualification"] == "UNKNOWN_REQUESTED_WORKFLOW_CONTEXT"
    assert result["nextOperation"] == "inspect-requested-workflow-run"
    assert not result["existingCheckReceiptReusable"]


def test_native_provider_rerun_artifact_attempt_is_unqualified(native_provider_protocol):
    fixture = NativeProviderFixture()
    fixture.checks[1] = fixture.check(101, "completed", "success")
    fixture.jobs = [fixture.job(fixture.checks[1])]
    with pytest.raises(github_checks.CheckObservationError) as exc:
        module.fetch_original_formal_report(
            repo=fixture.repo, source_sha=fixture.sha, github=fixture,
        )
    assert exc.value.reason == "UNKNOWN_FORMAL_ARTIFACT_ATTEMPT"
    assert any("/artifacts?" in endpoint for endpoint in fixture.calls)


def test_cross_sha_prior_pass_uses_native_owner_impact_not_false_reuse(monkeypatch):
    native = module.convergence_plan.build_plan(
        changed_files=["services/runtime/formal/toolchain.lock.json"]
    )
    assert "//services/gateway" in native["verificationOwners"]
    assert "gateway" not in native["verificationOwners"]
    assert native["queueVerifyTasks"].count("gateway:verify") == 1
    assert "//services/harness:queue" in native["queueVerifyTasks"]
    called = Mock(return_value=native)
    monkeypatch.setattr(module.convergence_plan, "build_plan", called)
    past = dict(GOOD, id=93, head_sha=PREVIOUS)
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=provider(previous=[past]),
    )
    assert result["disposition"] == "SOURCE_AFFECTED"
    assert result["sourceImpact"]["verificationOwners"] == native["verificationOwners"]
    assert result["sourceImpact"]["queueVerifyTasks"] == native["queueVerifyTasks"]
    assert result["proofReuseAdmissible"] is False
    called.assert_called_once_with(base=PREVIOUS, head=CURRENT)


def test_cross_sha_policy_mismatch_cannot_emit_source_affected(monkeypatch):
    past = dict(GOOD, head_sha=PREVIOUS)
    plan = Mock(side_effect=AssertionError("mixed policy must not execute"))
    monkeypatch.setattr(module.convergence_plan, "build_plan", plan)
    monkeypatch.setattr(
        module, "qualify_current_selector",
        Mock(side_effect=ValueError("selector policy checkout differs")),
    )
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY, current_sha=CURRENT,
        prior_sha=PREVIOUS, github=provider(previous=[past]),
    )
    assert result["disposition"] == "UNKNOWN_SOURCE_RELATION"
    assert result["sourceImpact"] is None
    plan.assert_not_called()


def test_selector_control_inputs_use_actual_git_blobs(monkeypatch, tmp_path):
    import subprocess

    import evidence_validity as policy
    from selector_source_contract import control_inputs

    repo = tmp_path.resolve()
    monkeypatch.setattr(
        policy, "__file__", str(repo / "tools/repo/evidence_validity.py")
    )

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Evidence Test")
    git("config", "user.email", "evidence-test@example.invalid")
    for relative in control_inputs("evidence"):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("control input " + relative + "\n")
    (repo / "tools/repo/dependency_contracts.toml").write_text("seams = []\n")
    (repo / "docs/architecture/structure-r2-transition-r1.json").write_text('{"mappings":[]}')
    git("add", ".")
    git("commit", "-qm", "exact policy fixture")
    cut = git("rev-parse", "HEAD")
    policy.qualify_current_selector(repo, cut)
    for relative in control_inputs("evidence"):
        path = repo / relative
        original = path.read_bytes()
        path.write_bytes(original + b"changed")
        with pytest.raises(ValueError, match="differs from exact Git SourceCut"):
            policy.qualify_current_selector(repo, cut)
        path.write_bytes(original)
    policy.qualify_current_selector(repo, cut)
    executable = repo / control_inputs("evidence")[0]
    original_mode = executable.stat().st_mode
    executable.chmod(original_mode | 0o100)
    with pytest.raises(ValueError, match="differs from exact Git SourceCut"):
        policy.qualify_current_selector(repo, cut)
    executable.chmod(original_mode)
    policy.qualify_current_selector(repo, cut)
    with pytest.raises(ValueError, match="SourceCut mismatch"):
        policy.qualify_current_selector(repo, "0" * len(cut))
    path = repo / control_inputs("evidence")[0]
    original = path.read_bytes()
    path.unlink()
    with pytest.raises(ValueError, match="not a regular Git file"):
        policy.qualify_current_selector(repo, cut)
    path.write_bytes(original)
    policy.qualify_current_selector(repo, cut)


def test_shared_selector_contract_qualifies_membership_presence_and_modes(tmp_path):
    """All three real consumers reject the same bounded Git input mutations."""
    import json
    import subprocess

    from pg_issuer_consumer import RUNTIME_PG_CORE_ROOT
    from selector_source_contract import control_inputs, qualify_selector_source

    repo = tmp_path.resolve()
    scopes = ("ci", "projection", "evidence")

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True
        ).strip()

    def write(relative, contents):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    git("init", "-q")
    git("config", "user.name", "Shared selector test")
    git("config", "user.email", "selector-fixture@example.invalid")
    for relative in sorted({p for scope in scopes for p in control_inputs(scope)}):
        write(relative, "bounded fixture source\n")
    issuer = "services/harness/tests/original_pg_issuer_native_fixture.py"
    write("tools/repo/dependency_contracts.toml", f"""
[[seams]]
kind = "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"
from_owner = "//services/runtime"
to_owner = "//services/harness"
source_glob = "{RUNTIME_PG_CORE_ROOT}"
contract_ref = "{issuer}"
""")
    write("docs/architecture/structure-r2-transition-r1.json", json.dumps({"mappings": [{
        "mode": "move", "standing": "DEPLOYED", "sourcePaths": ["old/root/"],
        "targetPaths": [RUNTIME_PG_CORE_ROOT],
    }]}))
    # Lexicographically adjacent paths are not descendants of the old root.
    write("old/root-other/neighbor.txt", "not a descendant")
    write("old/root0/neighbor.txt", "not a descendant")
    write(RUNTIME_PG_CORE_ROOT.rstrip("/") + "-other/outside.rs", "// outside scanner root")
    rust = write(RUNTIME_PG_CORE_ROOT + "issuer.rs", "// original test\n")
    odd = write(RUNTIME_PG_CORE_ROOT + "数据\nsecond line.rs", "// exact path\n")
    # Exercise more than one bounded native hash batch, with a late
    # member that cannot be accepted based on the earlier batch.
    for index in range(65):
        write(RUNTIME_PG_CORE_ROOT + f"member_{index:02d}.rs", f"// member {index}\n")
    late = repo / RUNTIME_PG_CORE_ROOT / "member_64.rs"
    reader = write("tools/repo/source_content_facets.py", "# native Git reader\n")
    write(issuer, "# witness\n")
    git("add", ".")
    git("commit", "-qm", "qualified source fixture")
    cut = git("rev-parse", "HEAD")

    def all_clean():
        for scope in scopes:
            qualify_selector_source(repo, cut, scope=scope)

    def all_reject(message):
        for scope in scopes:
            with pytest.raises(ValueError, match=message):
                qualify_selector_source(repo, cut, scope=scope)

    all_clean()
    reader_bytes = reader.read_bytes()
    reader.write_bytes(reader_bytes + b"# dirty reader")
    for scope in ("projection", "evidence"):
        with pytest.raises(ValueError, match="differs from exact Git SourceCut: .*source_content_facets"):
            qualify_selector_source(repo, cut, scope=scope)
    qualify_selector_source(repo, cut, scope="ci")  # Does not execute this reader.
    reader.write_bytes(reader_bytes)
    odd_bytes = odd.read_bytes()
    odd.unlink()
    odd.symlink_to(rust)
    all_reject("not a regular Git file")
    odd.unlink()
    odd.write_bytes(odd_bytes)
    import selector_source_contract as selector
    from unittest.mock import patch
    with patch.object(selector, "_native", wraps=selector._native) as calls:
        qualify_selector_source(repo, cut, scope="ci")
    batches = [call.args[4:] for call in calls.call_args_list if call.args[1] == "hash-object"]
    self_path = odd.relative_to(repo).as_posix()
    assert sum(self_path in batch for batch in batches) == 1
    assert len(batches) == 2  # this fixture has 65-128 qualified files
    original = rust.read_bytes()
    rust.write_bytes(original + b"changed")
    all_reject("differs from exact Git SourceCut")
    rust.write_bytes(original)
    late_original = late.read_bytes()
    late.write_bytes(late_original + b"changed")
    all_reject("differs from exact Git SourceCut")
    late.write_bytes(late_original)
    extra = write(RUNTIME_PG_CORE_ROOT + "extra.rs", "// new member\n")
    all_reject("Rust membership differs")
    extra.unlink()
    rust.unlink()
    all_reject("Rust membership differs")
    rust.write_bytes(original)
    mode = rust.stat().st_mode
    rust.chmod(mode ^ 0o100)
    all_reject("differs from exact Git SourceCut")
    rust.chmod(mode)
    old = repo / "old/root"
    old.mkdir(parents=True)
    all_reject("source presence differs")
    old.rmdir()
    all_clean()

    # Valid committed bytes alone cannot widen the native directory scanner.
    manifest = repo / "tools/repo/dependency_contracts.toml"
    original_seam = manifest.read_text()
    for original_value, other_value in (
        ("//services/runtime", "runtime"),
        ("//services/runtime", "//services/other"),
        ("//services/harness", "harness"),
        ("//services/harness", "//services/other"),
        (RUNTIME_PG_CORE_ROOT, RUNTIME_PG_CORE_ROOT.rstrip("/") + "-other/"),
        (issuer, "tools/repo/source_content_facets.py"),
    ):
        manifest.write_text(original_seam.replace(original_value, other_value))
        git("add", ".")
        git("commit", "-qm", "Change the registered scanner binding")
        cut = git("rev-parse", "HEAD")
        all_reject("unqualified selector directory readset")


def test_no_known_source_impact_does_not_prove_cross_cut_reuse(monkeypatch):
    monkeypatch.setattr(
        module.convergence_plan,
        "build_plan",
        lambda **kw: {
            "changedPaths": [],
            "verificationOwners": [],
            "queueVerifyTasks": [],
        },
    )
    past = dict(GOOD, head_sha=PREVIOUS)
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=provider(previous=[past]),
    )
    assert result["disposition"] == "UNKNOWN_CROSS_CUT_READSET"
    assert not result["proofReuseAdmissible"]


def test_absent_or_unqualified_prior_check_does_not_spawn_ci(monkeypatch):
    monkeypatch.setattr(
        module.convergence_plan, "build_plan", Mock(side_effect=AssertionError)
    )
    actual = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=provider(),
    )
    assert actual["disposition"] == "UNKNOWN_NO_ACCEPTED_EVIDENCE"


def test_nonancestor_or_invalid_impact_stays_unknown(monkeypatch):
    past = dict(GOOD, head_sha=PREVIOUS)
    monkeypatch.setattr(
        module.convergence_plan,
        "build_plan",
        Mock(side_effect=ValueError("not comparable source cuts")),
    )
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=provider(previous=[past]),
    )
    assert result["disposition"] == "UNKNOWN_SOURCE_RELATION"
    assert not result["proofReuseAdmissible"]


# Independent finite contract for the exact-Check consumer. Each row fixes the
# public disposition AND its next operation. Source selection is not a verifier.
@pytest.mark.parametrize(
    "now,past,impact_kind,expected_disposition,expected_operation",
    [
        (now, past, impact, disposition, operation)
        for now, disposition, operation in (
            ("PASS", "REUSE_CURRENT_RECEIPT", "consume-existing-check"),
            ("IN_PROGRESS", "OBSERVE_EXISTING_RUN", "inspect-existing-check"),
            ("NOT_PASS", "INVESTIGATE_EXISTING_RESULT", "inspect-existing-check"),
        )
        for past, impact in itertools.product(
            ("ABSENT", "IN_PROGRESS", "PASS", "NOT_PASS"),
            ("UNKNOWN", "CLEAR", "AFFECTED"),
        )
    ] + [
        ("ABSENT", past, impact, "UNKNOWN_NO_ACCEPTED_EVIDENCE", "find-real-evidence")
        for past, impact in itertools.product(
            ("ABSENT", "IN_PROGRESS", "NOT_PASS"),
            ("UNKNOWN", "CLEAR", "AFFECTED"),
        )
    ] + [
        ("ABSENT", "PASS", "UNKNOWN", "UNKNOWN_SOURCE_RELATION", "inspect-source-lineage"),
        ("ABSENT", "PASS", "CLEAR", "UNKNOWN_CROSS_CUT_READSET", "inspect-proof-readset"),
        ("ABSENT", "PASS", "AFFECTED", "SOURCE_AFFECTED", "inspect-affected-proof-obligations"),
    ],
)
def test_exact_check_consumer_finite_contract(
    now, past, impact_kind, expected_disposition, expected_operation,
):
    def check(standing, sha):
        if standing == "ABSENT":
            return None
        return {
            "headSha": sha,
            "status": "completed" if standing in {"PASS", "NOT_PASS"} else "in_progress",
            "conclusion": "success" if standing == "PASS" else "failure",
        }

    affected = impact_kind == "AFFECTED"
    impact = None if impact_kind == "UNKNOWN" else {
        "changedPaths": ["services/gateway/foo.py"] if affected else [],
        "verificationOwners": ["//services/gateway"] if affected else [],
        "queueVerifyTasks": ["gateway:verify"] if affected else [],
    }
    current, prior = check(now, CURRENT), check(past, PREVIOUS)
    decision = module._decision(
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        check_name="root-verification",
        current_check=current,
        prior_check=prior,
        source_impact=impact,
    )
    assert decision["disposition"] == expected_disposition
    assert decision["nextOperation"] == expected_operation
    assert decision["currentSourceCut"] == CURRENT
    assert decision["priorSourceCut"] == PREVIOUS
    assert decision["currentEvidence"] == current
    assert decision["priorEvidence"] == prior
    assert decision["claim"] == {"kind": "GITHUB_ACTIONS_CHECK_RESULT", "name": "root-verification"}
    assert decision["proofReuseAdmissible"] is False
    assert decision["currentApplicability"] == "UNKNOWN_EXTERNAL_ASSUMPTIONS"
    assert decision["currentSecurityStanding"] == "NOT_ASSESSED_BY_CHECK_RECEIPT"
    assert decision["existingCheckReceiptReusable"] is (now == "PASS")
    assert decision["reuseScope"] == (
        "EXACT_COMMIT_NAMED_PROVIDER_CHECK_OUTCOME" if now == "PASS" else None
    )
    assert decision["sourceImpact"] == (
        impact if now == "ABSENT" and past == "PASS" else None
    )


def test_invalid_repo_and_check_name_refuse_injection():
    for value in ("../../x", "owner/repo?token=secret", "", "a/b/c"):
        with pytest.raises(ValueError, match="repository"):
            module.decide(repo=value, current_sha=CURRENT, github=provider())
    with pytest.raises(ValueError, match="name"):
        module.decide(
            repo=module.DEFAULT_REPOSITORY,
            current_sha=CURRENT,
            check_name="",
            github=provider(),
        )


def test_sibling_git_tips_do_not_admit_impact_evolution(monkeypatch):
    prior = dict(GOOD, head_sha=PREVIOUS)

    def refuse_ancestry(*args):
        raise ValueError("sourceCut ancestry not established")

    monkeypatch.setattr(module, "require_ancestral_source_cuts", refuse_ancestry)
    monkeypatch.setattr(
        module.convergence_plan,
        "build_plan",
        Mock(side_effect=AssertionError("must not compare sibling tips")),
    )
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=provider(previous=[prior]),
    )
    assert result["disposition"] == "UNKNOWN_SOURCE_RELATION"
    assert result["proofReuseAdmissible"] is False


def test_success_with_missing_provenance_cannot_be_reused():
    variants = (
        {"completed_at": None},
        {"completed_at": "not-a-time"},
        {"completed_at": "2026-11-14T00:00:00"},
        {"details_url": "http://github.com/ordivon-org/ordivon/actions/runs/1"},
        {"details_url": "https://other.example/ordivon-org/ordivon/actions/runs/1"},
    )
    for fields in variants:
        check = dict(GOOD, **fields)
        with pytest.raises(ValueError, match="provenance|completion time"):
            module.decide(
                repo=module.DEFAULT_REPOSITORY,
                current_sha=CURRENT,
                github=provider(check),
            )


def test_duplicated_provider_page_id_fails_closed():
    gh = provider()
    gh.rows[CURRENT] = [dict(GOOD), dict(GOOD)]
    with pytest.raises(ValueError, match="duplicate"):
        module.decide(
            repo=module.DEFAULT_REPOSITORY,
            current_sha=CURRENT,
            github=gh,
        )


def test_other_repo_with_matching_git_oid_is_not_a_valid_issuer():
    with pytest.raises(ValueError, match="canonical Ordivon"):
        module.decide(repo="untrusted/repo", current_sha=CURRENT, github=provider())


def test_existing_nonpass_never_needs_older_provider_lookup():
    class CurrentOnly:
        calls = 0

        def api(self, endpoint):
            self.calls += 1
            if PREVIOUS in endpoint:
                raise AssertionError("current failure must not depend on old provider")
            return {
                "total_count": 1,
                "check_runs": [dict(GOOD, status="in_progress", conclusion=None)],
            }

    github = CurrentOnly()
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        github=github,
    )
    assert result["disposition"] == "OBSERVE_EXISTING_RUN"
    assert github.calls == 1


def test_formal_source_delta_unchanged_despite_unrelated_source_change(monkeypatch):
    declaration = "SOURCE_FILES = ('tools/formal/verify.py', 'a/source.lean')"
    monkeypatch.setattr(module, "git_native", lambda repo, *args: "" if "ls-tree" in args else declaration)
    tree = {
        "tools/formal/verify.py": "100644:blob:" + "1" * 40,
        "a/source.lean": "100644:blob:" + "2" * 40,
    }
    monkeypatch.setattr(module, "current_tree", lambda repo, sha, *, paths=None: dict(tree))
    result = module.declared_formal_source_delta(
        repo=Path("/unused"),
        prior_sha=PREVIOUS,
        current_sha=CURRENT,
    )
    assert result["standing"] == "UNCHANGED_DECLARED_SOURCE_INPUTS"
    assert result["declaredSourceReadsetComparisonComplete"]
    assert result["changedDeclaredPaths"] == []
    assert result["proofReuseAdmissible"] is False


def test_formal_source_delta_exact_change_and_declaration_change(monkeypatch):
    old_declaration = "SOURCE_FILES = ('tools/formal/verify.py', 'a/source.lean')"
    new_declaration = (
        "SOURCE_FILES = ('tools/formal/verify.py', 'a/source.lean', 'new/model.lean')"
    )
    monkeypatch.setattr(
        module,
        "git_native",
        lambda repo, *args: "" if "ls-tree" in args else old_declaration if PREVIOUS in args[2] else new_declaration,
    )

    def tree(repo, sha, *, paths=None):
        if sha == PREVIOUS:
            return {
                "tools/formal/verify.py": "100644:blob:" + "1" * 40,
                "a/source.lean": "100644:blob:" + "2" * 40,
                "new/model.lean": "100644:blob:" + "3" * 40,
            }
        return {
            "tools/formal/verify.py": "100644:blob:" + "9" * 40,
            "a/source.lean": "100644:blob:" + "4" * 40,
            "new/model.lean": "100644:blob:" + "3" * 40,
        }

    monkeypatch.setattr(module, "current_tree", tree)
    result = module.declared_formal_source_delta(
        repo=Path("/unused"),
        prior_sha=PREVIOUS,
        current_sha=CURRENT,
    )
    assert result["standing"] == "CHANGED_DECLARED_SOURCE_INPUTS"
    assert result["declarationChanged"]
    assert result["changedDeclaredPaths"] == [
        "a/source.lean", "new/model.lean", "tools/formal/verify.py"
    ]
    assert result["proofReuseAdmissible"] is False


def test_formal_sourcecut_uses_explicit_git_repo_outside_cwd(tmp_path, monkeypatch):
    import subprocess

    # This regression exercises real Git, not the autouse source-ID mocks.
    monkeypatch.undo()
    repo = Path(__file__).resolve().parents[2]
    sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    monkeypatch.chdir(tmp_path)
    temporal = module.declared_formal_source_delta(
        repo=repo, prior_sha=sha, current_sha=sha
    )
    snapshot = module.compare_formal_execution_inputs_to_candidate(
        repo=repo, execution_sha=sha, candidate_sha=sha
    )
    assert temporal["changedDeclaredPaths"] == snapshot["changedDeclaredPaths"] == []
    assert temporal["proofReuseAdmissible"] is False
    assert snapshot["proofReuseAdmissible"] is False


def test_declared_membership_changes_even_when_git_bytes_do_not(tmp_path):
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Formal fixture")
    git("config", "user.email", "fixture@example.invalid")
    (repo / "tools/formal").mkdir(parents=True)
    verifier = repo / "tools/formal/verify.py"
    for name in ("old.lean", "new.lean"):
        (repo / name).write_text("def identity (n : Nat) := n\n")
    verifier.write_text("SOURCE_FILES = ('tools/formal/verify.py', 'old.lean')\n")
    git("add", ".")
    git("commit", "-qm", "old membership")
    old = git("rev-parse", "HEAD")
    verifier.write_text("SOURCE_FILES = ('tools/formal/verify.py', 'new.lean')\n")
    git("add", ".")
    git("commit", "-qm", "new membership")
    new = git("rev-parse", "HEAD")
    for name in ("old.lean", "new.lean"):
        assert git("rev-parse", f"{old}:{name}") == git("rev-parse", f"{new}:{name}")
    temporal = module.declared_formal_source_delta(
        repo=repo, prior_sha=old, current_sha=new)
    snapshot = module.compare_formal_execution_inputs_to_candidate(
        repo=repo, execution_sha=old, candidate_sha=new)
    expected = ["new.lean", "old.lean", "tools/formal/verify.py"]
    assert snapshot["changedDeclaredPaths"] == expected
    assert temporal["changedDeclaredPaths"] == expected
    assert not temporal["proofReuseAdmissible"]
    assert not snapshot["proofReuseAdmissible"]


def test_formal_member_projection_exhaustive_two_path_oracle(monkeypatch):
    # State: absent, present undeclared (two blobs), declared (two blobs
    # and one executable-mode change). The separate oracle ignores bytes
    # outside the declaration; it compares membership before identity.
    states = (None, (False, "100644:blob:" + "1"*40),
              (False, "100644:blob:" + "2"*40),
              (True, "100644:blob:" + "1"*40),
              (True, "100644:blob:" + "2"*40),
              (True, "100755:blob:" + "1"*40))
    names = ("a.lean", "b.lean")
    verifier = "tools/formal/verify.py"
    cuts = {}

    def declared(sha):
        return (verifier,) + tuple(name for name, state in zip(names, cuts[sha])
                                   if state is not None and state[0])

    def tree(sha):
        return {verifier: "100644:blob:" + "f"*40,
                **{name: state[1] for name, state in zip(names, cuts[sha])
                   if state is not None}}

    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: declared(sha))
    monkeypatch.setattr(module, "current_tree", lambda repo, sha, *, paths=None: tree(sha))
    cases = 0
    for before, after in itertools.product(itertools.product(states, repeat=2), repeat=2):
        cuts.update({PREVIOUS: before, CURRENT: after})
        expected = []
        for name, a, b in zip(names, before, after):
            a_member = a is not None and a[0]
            b_member = b is not None and b[0]
            if a_member != b_member or (a_member and b_member and a[1] != b[1]):
                expected.append(name)
        temporal = module.declared_formal_source_delta(
            repo=Path("/unused"), prior_sha=PREVIOUS, current_sha=CURRENT)
        snapshot = module.compare_formal_execution_inputs_to_candidate(
            repo=Path("/unused"), execution_sha=PREVIOUS, candidate_sha=CURRENT)
        assert temporal["changedDeclaredPaths"] == snapshot["changedDeclaredPaths"] == expected
        assert not temporal["proofReuseAdmissible"] and not snapshot["proofReuseAdmissible"]
        cases += 1
    assert cases == 1296


def test_formal_declaration_refuses_arbitrary_dynamic_code(monkeypatch):
    monkeypatch.setattr(
        module,
        "git_native",
        lambda repo, *args: "" if "ls-tree" in args else "SOURCE_FILES = tuple(__import__('os').listdir('/'))",
    )
    with pytest.raises(ValueError, match="literal"):
        module._formal_declared_files(Path("/unused"), PREVIOUS)


def test_formal_readset_refuses_nonregular_git_object(monkeypatch):
    monkeypatch.setattr(
        module,
        "git_native",
        lambda repo, *args: "" if "ls-tree" in args else "SOURCE_FILES = ('tools/formal/verify.py',)",
    )
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {"tools/formal/verify.py": "120000:blob:" + "1" * 40},
    )
    with pytest.raises(ValueError, match="non-regular"):
        module.declared_formal_source_delta(
            repo=Path("/unused"),
            prior_sha=PREVIOUS,
            current_sha=CURRENT,
        )


def test_formal_readset_requires_native_ancestry(monkeypatch):
    monkeypatch.setattr(
        module,
        "require_ancestral_source_cuts",
        Mock(side_effect=ValueError("sibling tip")),
    )
    with pytest.raises(ValueError, match="sibling"):
        module.declared_formal_source_delta(
            repo=Path("/unused"),
            prior_sha=PREVIOUS,
            current_sha=CURRENT,
        )


def test_failed_formal_delta_cannot_erase_successful_github_receipt(monkeypatch):
    monkeypatch.setattr(
        module,
        "declared_formal_source_delta",
        Mock(side_effect=ValueError("unqualified unrelated git input")),
    )
    result = module.decide_with_optional_formal_source_delta(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        check_name="root-verification",
        include_formal_source_delta=True,
        github=provider(dict(GOOD)),
    )
    assert result["disposition"] == "REUSE_CURRENT_RECEIPT"
    assert result["existingCheckReceiptReusable"] is True
    assert (
        result["formalDeclaredSourceDelta"]["standing"]
        == "UNKNOWN_DECLARED_SOURCE_INPUTS"
    )
    assert result["formalDeclaredSourceDelta"]["proofReuseAdmissible"] is False


def test_newly_declared_formal_file_is_affected_not_unqualified(monkeypatch):
    old = "SOURCE_FILES = ('tools/formal/verify.py',)"
    new = "SOURCE_FILES = ('tools/formal/verify.py', 'new/proof.lean')"
    monkeypatch.setattr(
        module,
        "git_native",
        lambda repo, *args: "" if "ls-tree" in args else old if PREVIOUS in args[2] else new,
    )
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {
            "tools/formal/verify.py": "100644:blob:"
            + ("1" * 40 if sha == PREVIOUS else "2" * 40),
            **(
                {} if sha == PREVIOUS else {"new/proof.lean": "100644:blob:" + "3" * 40}
            ),
        },
    )
    result = module.declared_formal_source_delta(
        repo=Path("/unused"),
        prior_sha=PREVIOUS,
        current_sha=CURRENT,
    )
    assert result["standing"] == "CHANGED_DECLARED_SOURCE_INPUTS"
    assert "new/proof.lean" in result["changedDeclaredPaths"]
    assert result["proofReuseAdmissible"] is False


def _synthetic_formal_report():
    names = ("tools/formal/verify.py", "proof.lean")
    report = {
        "kind": "source-scoped-native-formal-toolchain-check",
        "sourceCut": PREVIOUS,
        "status": "PASS",
        "sourceQualification": "EXACT_GIT_BLOBS_CHECKED_PRE_AND_POST",
        "toolQualification": "MISE_RESOLVED_EXECUTABLE_SHA256_PRE_AND_POST",
        "proofReuseAdmissible": False,
        "sourceBlobs": {names[0]: "1" * 40, names[1]: "2" * 40},
        "probes": [{"probe": "Lean kernel R2.1", "result": "PASS", "rc": 0}],
        "count": 1,
        "toolBinaries": {
            name: {
                "path": "/opt/verified/" + name,
                "version": "1.0",
                "sha256": "a" * 64,
            }
            for name in (
                "lean",
                "z3",
                "cvc5",
                "verus",
                "dafny",
                "kani",
                "quint",
                "alloy",
            )
        },
    }
    return names, report


def test_historical_formal_content_matches_exact_git_source_but_never_proof(
    monkeypatch,
):
    names, report = _synthetic_formal_report()
    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: names)
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {
            names[0]: "100644:blob:" + "1" * 40,
            names[1]: "100755:blob:" + "2" * 40,
        },
    )
    result = module.inspect_historical_formal_report(
        repo=Path("/repo"), source_sha=PREVIOUS, report=report
    )
    assert result["standing"] == "CONTENT_MATCHES_DECLARED_GIT_SOURCE"
    assert result["reportedProbeCount"] == 1
    assert result["reportedToolEntrypoints"] == 8
    assert result["artifactProvenance"] == "UNVERIFIED_LOCAL_INPUT"
    assert result["proofReuseAdmissible"] is False


def test_historical_formal_content_refuses_mutated_inputs_and_false_proof(monkeypatch):
    names, good = _synthetic_formal_report()
    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: names)
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {
            names[0]: "100644:blob:" + "1" * 40,
            names[1]: "100644:blob:" + "2" * 40,
        },
    )
    import copy

    for mutation in (
        {"sourceCut": CURRENT},
        {"status": "FAILED"},
        {"proofReuseAdmissible": True},
        {"count": 2},
        {"sourceBlobs": {names[0]: "1" * 40}},
        {"sourceBlobs": {names[0]: "1" * 40, names[1]: "3" * 40}},
        {"probes": [{"probe": "Lean", "result": "FAIL"}]},
        {"probes": [{"probe": "", "result": "PASS"}]},
        {"probes": [{"probe": "  ", "result": "PASS"}]},
        {"probes": [{"probe": " Lean", "result": "PASS"}]},
        {
            "probes": [
                {"probe": "Lean", "result": "PASS"},
                {"probe": "Lean", "result": "PASS"},
            ],
            "count": 2,
        },
        {"toolBinaries": {"z3": {"path": "x", "version": "v", "sha256": "a" * 64}}},
    ):
        altered = copy.deepcopy(good)
        altered.update(mutation)
        with pytest.raises(ValueError, match="historical Formal report"):
            module.inspect_historical_formal_report(
                repo=Path("/repo"), source_sha=PREVIOUS, report=altered
            )


def test_historical_formal_reader_refuses_symlink_and_large_file(monkeypatch, tmp_path):
    report = tmp_path / "receipt.json"
    report.write_text("{}", encoding="utf-8")
    (tmp_path / "link.json").symlink_to(report)
    with pytest.raises(ValueError, match="bounded regular file"):
        module.inspect_historical_formal_report_file(
            repo=tmp_path, source_sha=PREVIOUS, path=tmp_path / "link.json"
        )
    report.write_text("x" * 1048577, encoding="utf-8")
    with pytest.raises(ValueError, match="bounded regular file"):
        module.inspect_historical_formal_report_file(
            repo=tmp_path, source_sha=PREVIOUS, path=report
        )


def test_ci_formal_receipt_published_only_after_existing_scoped_validator():
    workflow = (
        Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
    ).read_text()
    validation = (
        'print("Native Formal scoped verifier PASS; proof reuse remains unadmitted")'
    )
    publishing = "- name: Publish scoped native Formal evidence receipt"
    assert workflow.count(publishing) == 1
    assert workflow.index(validation) < workflow.index(publishing)
    selected = workflow.split(publishing, 1)[1].split("- name:", 1)[0]
    assert "if: steps.affected.outputs.formal == 'true'" in selected
    assert (
        "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9" in selected
    )
    assert "name: ordivon-core-formal-" + chr(36) + "{{ github.sha }}-attempt-" + chr(36) + "{{ github.run_attempt }}" in selected
    origin = 'git --no-replace-objects show "$cut:tools/repo/formal_github_origin.py"'
    assert workflow.count(origin) == 2
    early = workflow.index(origin)
    late = workflow.index(origin, early + len(origin))
    assert early < workflow.index("mise install", early) < workflow.index(validation) < late < workflow.index(publishing)
    assert "python3 - --execution-cut --check-only" in workflow[early:workflow.index("mise install", early)]
    assert "ordivon-core-formal-report.json" in selected
    assert "if-no-files-found: error" in selected


def _formal_zip(report):
    import hashlib
    import io
    import json
    import zipfile

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("ordivon-core-formal-report.json", json.dumps(report))
    raw = stream.getvalue()
    return raw, "sha256:" + hashlib.sha256(raw).hexdigest()



@pytest.fixture
def original_event_git(tmp_path):
    """Real immutable Git merge DAG; provider and proof results remain fixtures."""
    import json
    import subprocess

    from formal_github_origin import PRODUCER, WORKFLOW

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE,
        ).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Origin fixture")
    git("config", "user.email", "origin-fixture@example.invalid")
    for relative in (PRODUCER, WORKFLOW):
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((SOURCE.parents[2] / relative).read_bytes())
    names, report = _synthetic_formal_report()
    report["toolBinaries"]["leanchecker"] = dict(report["toolBinaries"]["lean"], path="/opt/verified/leanchecker")
    for relative in names:
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "SOURCE_FILES = " + repr(tuple(names)) + "\n"
            if relative == "tools/formal/verify.py" else "fixture source\n",
            encoding="utf-8",
        )
    git("add", ".")
    git("commit", "-m", "origin source")
    initial = git("rev-parse", "HEAD")
    git("checkout", "-b", "pr")
    (repo / "pr").write_text("pr")
    git("add", "pr")
    git("commit", "-m", "PR head")
    head = git("rev-parse", "HEAD")
    git("checkout", "main")
    (repo / "base").write_text("base")
    git("add", "base")
    git("commit", "-m", "PR base")
    base = git("rev-parse", "HEAD")
    git("merge", "--no-ff", "-m", "synthetic merge fixture", head)
    cut = git("rev-parse", "HEAD")
    report["sourceCut"] = cut
    report["sourceBlobs"] = {relative: git("rev-parse", cut + ":" + relative) for relative in names}
    event = {
        "repository": {"full_name": module.DEFAULT_REPOSITORY},
        "number": 2182,
        "pull_request": {"number": 2182, "head": {"sha": head}, "base": {"sha": base}},
    }
    env = {
        "GITHUB_SHA": cut, "GITHUB_WORKFLOW_SHA": cut,
        "GITHUB_REPOSITORY": module.DEFAULT_REPOSITORY,
        "GITHUB_WORKFLOW_REF": module.DEFAULT_REPOSITORY + "/.github/workflows/ci.yml@refs/pull/2182/merge",
        "GITHUB_EVENT_NAME": "pull_request", "GITHUB_RUN_ID": "731",
        "GITHUB_RUN_ATTEMPT": "2", "GITHUB_JOB": "root-preflight",
        "GITHUB_REF": "refs/pull/2182/merge",
    }
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event))
    env["GITHUB_EVENT_PATH"] = str(event_path)
    return repo, git, initial, base, head, cut, report, env, event


def test_formal_origin_precheck_rejects_stale_event_before_proof(original_event_git, tmp_path):
    import json
    import os
    import subprocess
    import sys

    from formal_github_origin import PRODUCER

    repo, git, initial, _base, _head, cut, report, env, event = original_event_git
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    code = git("show", cut + ":" + PRODUCER)
    command = [sys.executable, "-", "--check-only"]
    result = subprocess.run(command, input=code, cwd=repo, env={**os.environ, **env},
                            text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(path.read_text()) == report
    stale = dict(event, pull_request=dict(event["pull_request"], base={"sha": initial}))
    stale_path = tmp_path / "stale.json"
    stale_path.write_text(json.dumps(stale))
    result = subprocess.run(command, input=code, cwd=repo,
                            env={**os.environ, **env, "GITHUB_EVENT_PATH": str(stale_path)},
                            text=True, capture_output=True, check=False)
    assert result.returncode != 0
    assert "original PR event and native Git parents disagree" in result.stderr
    assert json.loads(path.read_text()) == report


def test_advanced_execution_cut_keeps_original_attestation_distinct(original_event_git, tmp_path):
    import json
    import os

    from formal_github_origin import (
        PRODUCER, EXECUTION_CUT_KIND, capture_origin, git_witness, qualify_origin,
    )

    repo, git, initial, base, head, cut, report, env, event = original_event_git
    stale = dict(event, pull_request=dict(event["pull_request"], base={"sha": initial}))
    event_path = tmp_path / "advanced-event.json"
    event_path.write_text(json.dumps(stale))
    report_path = tmp_path / "advanced-report.json"
    report_path.write_text(json.dumps(report))
    code = git("show", cut + ":" + PRODUCER)
    argv = [sys.executable, "-", "--execution-cut"]
    runtime_env = dict(os.environ, **env)
    runtime_env["GITHUB_EVENT_PATH"] = str(event_path)
    result = subprocess.run(argv + ["--check-only"], input=code, cwd=repo,
                            env=runtime_env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(report_path.read_text()) == report
    result = subprocess.run(argv + [str(report_path)], input=code, cwd=repo,
                            env=runtime_env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    actual = json.loads(report_path.read_text())
    witness = actual.pop("githubExecutionCutWitness")
    assert actual == report
    assert "githubExecutionOrigin" not in actual
    assert actual["proofReuseAdmissible"] is False
    assert witness["kind"] == EXECUTION_CUT_KIND
    assert witness["eventBase"] == initial
    assert witness["sourceParents"] == [base, head]
    with pytest.raises(ValueError):
        qualify_origin(witness, source_cut=cut, provider_head=head, run_id=731,
                       attempt=2, event_name="pull_request", git_inputs=git_witness(repo, cut, cut))
    with pytest.raises(ValueError):
        capture_origin(repo, env, stale)
    # An unrelated or descendant event base, or wrong PR head, cannot qualify.
    for event_base, event_head in ((head, head), (cut, head), (initial, base)):
        bad = dict(event, pull_request=dict(event["pull_request"],
                   base={"sha": event_base}, head={"sha": event_head}))
        with pytest.raises(ValueError):
            capture_origin(repo, env, bad, execution_cut=True)
    duplicate = subprocess.run(argv + [str(report_path)], input=code, cwd=repo,
                               env=runtime_env, text=True, capture_output=True)
    assert duplicate.returncode != 0


def test_formal_origin_executes_committed_producer_preserves_report(original_event_git, tmp_path):
    import json
    import os
    import subprocess
    import sys

    from formal_github_origin import PRODUCER, git_witness, qualify_origin

    repo, git, _initial, base, head, cut, report, env, _event = original_event_git
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    code = git("show", cut + ":" + PRODUCER)
    completed = subprocess.run(
        [sys.executable, "-", str(path)], input=code, cwd=repo,
        env={**os.environ, **env}, text=True, capture_output=True, check=True,
    )
    assert completed.returncode == 0
    updated = json.loads(path.read_text())
    origin = updated.pop("githubExecutionOrigin")
    assert updated == report
    assert origin["sourceParents"] == [base, head]
    assert origin["eventBase"] == base and origin["eventHead"] == head
    assert origin["runAttempt"] == 2
    assert qualify_origin(
        origin, source_cut=cut, provider_head=head, run_id=731, attempt=2,
        event_name="pull_request", git_inputs=git_witness(repo, cut, cut),
    ) == origin
    # A second invocation may never overwrite an already bound original receipt.
    duplicate = subprocess.run(
        [sys.executable, "-", str(path)], input=code, cwd=repo,
        env={**os.environ, **env}, text=True, capture_output=True, check=False,
    )
    assert duplicate.returncode != 0


@pytest.mark.parametrize("mutation", ["base", "head", "run", "attempt", "source", "producer",
                                      "workflow", "job", "ref", "event", "number", "parents"])
def test_formal_origin_identity_and_real_git_relationship_red(original_event_git, mutation):
    from formal_github_origin import capture_origin, git_witness, qualify_origin

    repo, _git, initial, base, head, cut, _report, env, event = original_event_git
    origin = capture_origin(repo, env, event)
    changes = {
        "base": ("eventBase", initial), "head": ("eventHead", initial),
        "run": ("runId", 732), "attempt": ("runAttempt", 1),
        "source": ("sourceCut", initial), "producer": ("producerBlob", "f" * 40),
        "workflow": ("workflowBlob", "f" * 40), "job": ("job", "root-verification"),
        "ref": ("ref", "refs/heads/main"), "event": ("event", "push"),
        "number": ("pullRequestNumber", 2183), "parents": ("sourceParents", [head, base]),
    }
    field, value = changes[mutation]
    with pytest.raises(ValueError):
        qualify_origin(
            dict(origin, **{field: value}), source_cut=cut, provider_head=head,
            run_id=731, attempt=2, event_name="pull_request",
            git_inputs=git_witness(repo, cut, cut),
        )


@pytest.mark.parametrize("event_name", ["push", "merge_group", "workflow_dispatch", "schedule"])
def test_formal_origin_direct_native_events(original_event_git, event_name):
    from formal_github_origin import capture_origin

    repo, _git, _initial, base, _head, cut, _report, env, _event = original_event_git
    env = dict(env, GITHUB_EVENT_NAME=event_name, GITHUB_REF="refs/heads/main")
    payload = {
        "push": {"before": base, "after": cut},
        "merge_group": {"action": "checks_requested", "merge_group": {"base_sha": base, "head_sha": cut}},
        "workflow_dispatch": {}, "schedule": {},
    }[event_name]
    origin = capture_origin(repo, env, payload)
    assert origin["eventHead"] == cut and origin["pullRequestNumber"] is None
    assert origin["eventBase"] == (base if event_name in ("push", "merge_group") else None)


@pytest.mark.parametrize("mutation", ["none", "missing-origin", "wrong-attempt", "wrong-base",
                                      "wrong-producer-job", "skipped-publication", "old-only",
                                      "advanced-only", "mixed-origin"])
def test_attempt_specific_artifact_qualifies_real_git_not_old_attempt(
    original_event_git, mutation, monkeypatch, native_provider_protocol,
):
    from formal_github_origin import capture_origin

    repo, _git, initial, base, head, cut, report, env, event = original_event_git
    monkeypatch.chdir(repo)
    fixture = NativeProviderFixture()
    fixture.sha = head
    fixture.checks = [fixture.check(999, "completed", "success"), fixture.check(101, "completed", "success")]
    fixture.jobs = [fixture.job(fixture.checks[1])]
    producer = {
        **fixture.job(fixture.check(102, "completed", "success")),
        "name": "repo-preflight",
        "steps": [{"name": "Publish scoped native Formal evidence receipt", "status": "completed", "conclusion": "success"}],
    }
    if mutation == "wrong-producer-job":
        producer["run_attempt"] = 1
    elif mutation == "skipped-publication":
        producer["steps"][0]["conclusion"] = "skipped"
    fixture.jobs.append(producer)
    origin = capture_origin(repo, env, event)
    if mutation != "missing-origin":
        report["githubExecutionOrigin"] = origin
    if mutation in ("advanced-only", "mixed-origin"):
        stale = dict(event, pull_request=dict(event["pull_request"], base={"sha": initial}))
        report["githubExecutionCutWitness"] = capture_origin(repo, env, stale, execution_cut=True)
        if mutation == "advanced-only":
            report.pop("githubExecutionOrigin")
    if mutation == "wrong-attempt":
        origin["runAttempt"] = 1
    elif mutation == "wrong-base":
        origin["eventBase"] = initial
    raw, digest = _formal_zip(report)
    artifact = {
        "id": 72, "name": "ordivon-core-formal-" + cut + "-attempt-2",
        "size_in_bytes": len(raw), "digest": digest, "expired": False,
        "workflow_run": {"id": fixture.run_id, "head_sha": head},
    }
    old = dict(artifact, id=71, name="ordivon-core-formal-" + cut + "-attempt-1")
    native_api = fixture.api

    def api(endpoint):
        if "/artifacts?" in endpoint:
            rows = [old] if mutation == "old-only" else [old, artifact]
            return {"total_count": len(rows), "artifacts": rows}
        value = native_api(endpoint)
        if endpoint.endswith("/actions/runs/731"):
            value["pull_requests"] = []
        return value

    fixture.api = api
    # Mock only archive transfer. All Git commit/tree/blob queries are native.
    from evidence_formal_archive import read_formal_archive
    download = Mock(side_effect=lambda repo, row: read_formal_archive(
        raw, expected_size=row["size_in_bytes"], expected_digest=row["digest"],
    ))
    monkeypatch.setattr(module, "download_formal_archive", download)
    if mutation != "none":
        with pytest.raises(github_checks.CheckObservationError) as exc:
            module.fetch_original_formal_report(
                repo=fixture.repo, source_sha=head, github=fixture, candidate_sha=cut,
            )
        assert exc.value.reason == "UNKNOWN_FORMAL_ARTIFACT_ATTEMPT"
        if mutation == "old-only":
            download.assert_not_called()
        return
    result = module.fetch_original_formal_report(
        repo=fixture.repo, source_sha=head, github=fixture, candidate_sha=cut,
    )
    assert result["sourceRelationship"] == "PR_SYNTHETIC_MERGE_CAPTURED_EVENT_BASE_AND_HEAD"
    assert result["sourceRelationshipWitness"] == {
        "observedBase": base, "observedHead": head, "providerBaseAttested": False,
        "producerEventCaptured": True,
    }
    assert result["originalArtifactProducerJobId"] == 102
    assert result["originalWorkflowRunAttempt"] == 2
    assert result["githubArtifactId"] == 72
    assert result["originQualification"] == module.ORIGIN_QUALIFICATION
    claim = module.assess_formal_evidence_claim(
        claim_kind=module.FORMAL_SOURCE_INPUT_CLAIM, consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
        target_source_cut=cut, historical_receipt=result,
    )
    assert claim["decision"] == "SUPPORTED_SCOPED_SOURCE_INPUT_FACT"
    assert claim["proofReuseAdmissible"] is False
    proof = module.assess_formal_evidence_claim(
        claim_kind=module.FORMAL_PROOF_APPLICABILITY_CLAIM, consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
        target_source_cut=cut, historical_receipt=result,
    )
    assert not proof["claimSupported"] and not proof["proofReuseAdmissible"]


@pytest.mark.parametrize("mutation", [
    "digest", "size", "wrong-name", "extra-member", "symlink",
    "oversized", "duplicate-json", "nonfinite-json", "non-object-json",
])
def test_formal_archive_exact_identity_and_single_bounded_report(mutation):
    import hashlib
    import io
    import stat
    import zipfile

    from evidence_formal_archive import MAX_BYTES, read_formal_archive

    stream = io.BytesIO()
    member = "ordivon-core-formal-report.json"
    payload = b'{"status":"PASS"}'
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if mutation == "wrong-name":
            member = "../ordivon-core-formal-report.json"
        elif mutation == "duplicate-json":
            payload = b'{"status":"PASS","status":"FAIL"}'
        elif mutation == "nonfinite-json":
            payload = b'{"number":NaN}'
        elif mutation == "non-object-json":
            payload = b'[]'
        elif mutation == "oversized":
            payload = b"x" * (MAX_BYTES + 1)
        elif mutation == "symlink":
            member = zipfile.ZipInfo(member)
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(member, payload)
        if mutation == "extra-member":
            archive.writestr("unexpected.txt", "unqualified")
    raw = stream.getvalue()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    size = len(raw)
    if mutation == "digest":
        digest = "sha256:" + "0" * 64
    elif mutation == "size":
        size += 1
    with pytest.raises(ValueError):
        read_formal_archive(raw, expected_size=size, expected_digest=digest)


def test_formal_archive_positive_exact_native_content():
    from evidence_formal_archive import read_formal_archive

    payload = {"status": "PASS", "sourceCut": PREVIOUS}
    raw, digest = _formal_zip(payload)
    assert read_formal_archive(raw, expected_size=len(raw), expected_digest=digest) == payload


def test_formal_artifact_listing_moving_page_count_is_unqualified():
    class MovingArtifactPages:
        def api(self, endpoint):
            if endpoint.endswith("page=1"):
                return {"total_count": 101, "artifacts": [{"id": i} for i in range(1, 101)]}
            return {"total_count": 102, "artifacts": [{"id": 101}, {"id": 102}]}

    with pytest.raises(ValueError, match="changed"):
        module._workflow_formal_artifact(
            gh=MovingArtifactPages(), repo=module.DEFAULT_REPOSITORY, run_id="731",
            head_sha=PREVIOUS, run={}, git_repo=Path("/unused"),
        )


def test_fetch_original_formal_report_uses_github_run_and_native_gh(monkeypatch):
    names, report = _synthetic_formal_report()
    raw, digest = _formal_zip(report)
    check = dict(
        GOOD,
        head_sha=PREVIOUS,
        details_url=("https://github.com/ordivon-org/ordivon/actions/runs/731/job/101"),
    )

    class VerifiedRunProvider:
        def __init__(self):
            self.queries = []

        def api(self, endpoint):
            self.queries.append(endpoint)
            if "/commits/" in endpoint:
                return {"total_count": 1, "check_runs": [check]}
            if endpoint == "repos/ordivon-org/ordivon/actions/runs/731":
                return {
                    "id": 731,
                    "head_sha": PREVIOUS,
                    "check_suite_id": 1, "run_attempt": 1, "path": ".github/workflows/ci.yml",
                    "repository": {"full_name": module.DEFAULT_REPOSITORY},
                }
            assert endpoint == (
                "repos/ordivon-org/ordivon/actions/runs/731/artifacts?per_page=100&page=1"
            )
            return {
                "total_count": 1,
                "artifacts": [
                    {
                        "id": 19,
                        "name": "ordivon-core-formal-" + PREVIOUS,
                        "size_in_bytes": len(raw),
                        "expired": False,
                        "digest": digest,
                        "workflow_run": {"id": 731, "head_sha": PREVIOUS},
                    }
                ],
            }

    provider = VerifiedRunProvider()
    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: names)
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {
            names[0]: "100644:blob:" + "1" * 40,
            names[1]: "100644:blob:" + "2" * 40,
        },
    )
    cmds = []

    def download(cmd, **kwargs):
        cmds.append(cmd)
        assert kwargs["check"] is True and kwargs["timeout"] == 75
        assert cmd == ["gh", "api", "repos/ordivon-org/ordivon/actions/artifacts/19/zip"]
        return Mock(returncode=0, stdout=raw)


    monkeypatch.setattr(module.subprocess, "run", download)
    result = module.fetch_original_formal_report(
        repo=module.DEFAULT_REPOSITORY,
        source_sha=PREVIOUS,
        github=provider,
    )
    assert result["standing"] == "CONTENT_MATCHES_DECLARED_GIT_SOURCE"
    assert result["originalCheckRunId"] == 101
    assert result["originalWorkflowRunId"] == "731"
    assert result["githubArtifactName"] == "ordivon-core-formal-" + PREVIOUS
    assert result["proofReuseAdmissible"] is False
    assert result["artifactProvenance"] == module.ARCHIVE_PROVENANCE
    assert cmds[0] == ["gh", "api", "repos/ordivon-org/ordivon/actions/artifacts/19/zip"]
    assert result["sourceRelationship"] == "DIRECT_WORKFLOW_HEAD"
    assert result["githubArtifactId"] == 19
    assert len(provider.queries) == 4
    assert result["archiveQualification"] == "EXACT_ARTIFACT_ID_SHA256_AND_SIZE"


def test_fetch_formal_report_rejects_mismatched_provider_run_before_download(
    monkeypatch,
):
    check = dict(
        GOOD,
        head_sha=PREVIOUS,
        details_url=("https://github.com/ordivon-org/ordivon/actions/runs/731/job/101"),
    )

    class WrongRun:
        def api(self, endpoint):
            if "/commits/" in endpoint:
                return {"total_count": 1, "check_runs": [check]}
            return {
                "id": 731,
                "head_sha": CURRENT,
                "repository": {"full_name": module.DEFAULT_REPOSITORY},
            }

    monkeypatch.setattr(
        module.subprocess,
        "run",
        Mock(side_effect=AssertionError("must not download wrong run")),
    )
    with pytest.raises(ValueError, match="workflow run SourceCut mismatch"):
        module.fetch_original_formal_report(
            repo=module.DEFAULT_REPOSITORY,
            source_sha=PREVIOUS,
            github=WrongRun(),
        )


def test_fetch_formal_report_requires_prior_success_before_download(monkeypatch):
    monkeypatch.setattr(
        module.subprocess,
        "run",
        Mock(side_effect=AssertionError("must not download unverified run")),
    )
    with pytest.raises(ValueError, match="prior successful check"):
        module.fetch_original_formal_report(
            repo=module.DEFAULT_REPOSITORY,
            source_sha=PREVIOUS,
            github=provider(),
        )


def test_real_pr_merge_formal_artifact_needs_both_exact_git_parents(monkeypatch):
    names, report = _synthetic_formal_report()
    merge_sha = "c" * 40
    base_sha = "d" * 40
    report["sourceCut"] = merge_sha
    raw, digest = _formal_zip(report)
    original = dict(
        GOOD,
        head_sha=PREVIOUS,
        details_url="https://github.com/ordivon-org/ordivon/actions/runs/731/job/101",
    )

    class PrProvider:
        associations = True

        def api(self, endpoint):
            if "/commits/" in endpoint:
                return {"total_count": 1, "check_runs": [original]}
            if endpoint.endswith("/actions/runs/731"):
                return {
                    "id": 731,
                    "head_sha": PREVIOUS,
                    "check_suite_id": 1, "run_attempt": 1, "path": ".github/workflows/ci.yml",
                    "event": "pull_request",
                    "repository": {"full_name": module.DEFAULT_REPOSITORY},
                    "pull_requests": [
                        {
                            "number": 2182,
                            "head": {"sha": PREVIOUS},
                            "base": {"sha": base_sha},
                        }
                    ] if self.associations else [],
                }
            assert endpoint.endswith("/actions/runs/731/artifacts?per_page=100&page=1")
            return {
                "total_count": 1,
                "artifacts": [
                    {
                        "id": 222,
                        "name": "ordivon-core-formal-" + merge_sha,
                        "size_in_bytes": len(raw),
                        "expired": False,
                        "digest": digest,
                        "workflow_run": {"id": 731, "head_sha": PREVIOUS},
                    }
                ],
            }

    monkeypatch.setattr(module, "_cut_tool_inventory", lambda repo, cut: frozenset(report["toolBinaries"]))
    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: names)
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {
            names[0]: "100644:blob:" + "1" * 40,
            names[1]: "100644:blob:" + "2" * 40,
        },
    )
    monkeypatch.setattr(
        module,
        "git_native",
        lambda repo, *args: merge_sha + " " + base_sha + " " + PREVIOUS + chr(10),
    )

    def download(cmd, **kwargs):
        assert cmd == ["gh", "api", "repos/ordivon-org/ordivon/actions/artifacts/222/zip"]
        return Mock(returncode=0, stdout=raw)


    monkeypatch.setattr(module.subprocess, "run", download)
    result = module.fetch_original_formal_report(
        repo=module.DEFAULT_REPOSITORY,
        source_sha=PREVIOUS,
        github=PrProvider(),
    )
    assert result["requestedWorkflowHeadSha"] == PREVIOUS
    assert result["verifiedExecutionSourceCut"] == merge_sha
    assert result["sourceRelationship"] == "PR_SYNTHETIC_MERGE_BASE_AND_HEAD"
    assert result["sourceCut"] == merge_sha
    assert result["proofReuseAdmissible"] is False
    assert result["sourceRelationshipWitness"]["providerBaseAttested"] is True
    provider = PrProvider()
    provider.associations = False
    partial = module.fetch_original_formal_report(
        repo=module.DEFAULT_REPOSITORY, source_sha=PREVIOUS, github=provider,
    )
    assert partial["archiveQualification"] == "EXACT_ARTIFACT_ID_SHA256_AND_SIZE"
    assert partial["standing"] == "CONTENT_MATCHES_DECLARED_GIT_SOURCE"
    assert partial["sourceRelationship"] == "PR_SYNTHETIC_MERGE_HEAD_MATCH_BASE_UNATTESTED"
    assert partial["sourceRelationshipWitness"] == {
        "observedBase": base_sha, "observedHead": PREVIOUS, "providerBaseAttested": False,
    }
    assert partial["sourceRelationshipObligation"] == "RECOVER_ORIGINAL_PROVIDER_PR_BASE_ATTESTATION"
    assert not partial["proofReuseAdmissible"]

    def wrong_parents(repo, *args):
        return merge_sha + " " + "e" * 40 + " " + PREVIOUS + chr(10)

    monkeypatch.setattr(module, "git_native", wrong_parents)
    monkeypatch.setattr(
        module.subprocess,
        "run",
        Mock(side_effect=AssertionError("must not download unqualified merge")),
    )
    with pytest.raises(ValueError, match="synthetic merge parents mismatch"):
        module.fetch_original_formal_report(
            repo=module.DEFAULT_REPOSITORY,
            source_sha=PREVIOUS,
            github=PrProvider(),
        )


def test_unqualified_artifact_missing_duplicate_expired_or_wrong_run_is_not_reused(
    monkeypatch,
):
    check = dict(
        GOOD,
        head_sha=PREVIOUS,
        details_url="https://github.com/ordivon-org/ordivon/actions/runs/731/job/101",
    )
    valid = {
        "id": 30,
        "name": "ordivon-core-formal-" + PREVIOUS,
        "size_in_bytes": 300,
        "expired": False,
        "digest": "sha256:" + "a" * 64,
        "workflow_run": {"id": 731, "head_sha": PREVIOUS},
    }

    class FixtureProvider:
        def __init__(self, rows):
            self.rows = rows

        def api(self, endpoint):
            if "/commits/" in endpoint:
                return {"total_count": 1, "check_runs": [check]}
            if endpoint.endswith("/actions/runs/731"):
                return {
                    "id": 731,
                    "head_sha": PREVIOUS,
                    "check_suite_id": 1, "run_attempt": 1, "path": ".github/workflows/ci.yml",
                    "repository": {"full_name": module.DEFAULT_REPOSITORY},
                }
            return {"total_count": len(self.rows), "artifacts": self.rows}

    monkeypatch.setattr(
        module.subprocess,
        "run",
        Mock(side_effect=AssertionError("must not download unqualified artifact")),
    )
    variants = [
        [],
        [dict(valid), dict(valid, id=31)],
        [dict(valid, expired=True)],
        [dict(valid, workflow_run={"id": 999, "head_sha": PREVIOUS})],
        [dict(valid, workflow_run={"id": 731, "head_sha": CURRENT})],
        [dict(valid, digest="sha256:bad")],
        [dict(valid, size_in_bytes=9999999)],
        [dict(valid, name="ordivon-core-formal-" + "f" * 40)],
    ]
    for variant in variants:
        with pytest.raises(ValueError):
            module.fetch_original_formal_report(
                repo=module.DEFAULT_REPOSITORY,
                source_sha=PREVIOUS,
                github=FixtureProvider(variant),
            )


def test_original_formal_merge_and_head_snapshot_green_never_grants_proof(monkeypatch):
    original = "c" * 40
    candidate = "b" * 40
    files = ("tools/formal/verify.py", "formal/source.lean")
    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: files)
    tree = {
        files[0]: "100644:blob:" + "1" * 40,
        files[1]: "100644:blob:" + "2" * 40,
    }
    monkeypatch.setattr(module, "current_tree", lambda repo, sha, *, paths=None: dict(tree))
    monkeypatch.setattr(
        module,
        "require_ancestral_source_cuts",
        Mock(side_effect=AssertionError("PR synthetic merge is not ancestor of Head")),
    )
    result = module.compare_formal_execution_inputs_to_candidate(
        repo=Path("/repo"),
        execution_sha=original,
        candidate_sha=candidate,
    )
    assert result["standing"] == "UNCHANGED_DECLARED_SOURCE_INPUTS"
    assert result["changedDeclaredPaths"] == []
    assert result["comparisonBasis"] == (
        "TWO_IMMUTABLE_GIT_SNAPSHOTS_NOT_TEMPORAL_PROOF"
    )
    assert result["proofReuseAdmissible"] is False


def test_original_formal_source_snapshot_red_for_blob_mode_and_membership(monkeypatch):
    original = "c" * 40
    candidate = "b" * 40
    old_files = ("tools/formal/verify.py", "proof.lean", "removed.lean")
    new_files = ("tools/formal/verify.py", "proof.lean", "added.lean")
    monkeypatch.setattr(
        module,
        "_formal_declared_files",
        lambda repo, sha: old_files if sha == original else new_files,
    )
    old_tree = {
        old_files[0]: "100644:blob:" + "1" * 40,
        old_files[1]: "100644:blob:" + "2" * 40,
        old_files[2]: "100644:blob:" + "3" * 40,
    }
    new_tree = {
        new_files[0]: "100644:blob:" + "1" * 40,
        new_files[1]: "100755:blob:" + "2" * 40,
        new_files[2]: "100644:blob:" + "4" * 40,
    }
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: old_tree if sha == original else new_tree,
    )
    result = module.compare_formal_execution_inputs_to_candidate(
        repo=Path("/repo"),
        execution_sha=original,
        candidate_sha=candidate,
    )
    assert result["standing"] == "CHANGED_DECLARED_SOURCE_INPUTS"
    assert result["changedDeclaredPaths"] == [
        "added.lean",
        "proof.lean",
        "removed.lean",
    ]
    assert result["proofReuseAdmissible"] is False


def test_formal_original_snapshot_refuses_nonregular_or_missing_git_member(monkeypatch):
    original, candidate = "c" * 40, "b" * 40
    filenames = ("tools/formal/verify.py",)
    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: filenames)
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {
            filenames[0]: "120000:blob:" + "1" * 40
            if sha == original
            else "100644:blob:" + "1" * 40
        },
    )
    with pytest.raises(ValueError, match="unqualified Git member"):
        module.compare_formal_execution_inputs_to_candidate(
            repo=Path("/repo"),
            execution_sha=original,
            candidate_sha=candidate,
        )


def test_historical_formal_declaration_uses_original_git_blob_not_replace_overlay(
    monkeypatch,
):
    calls = []

    def original_git(repo, *args):
        calls.append(args)
        return "" if "ls-tree" in args else "SOURCE_FILES = ('tools/formal/verify.py',)"

    monkeypatch.setattr(module, "git_native", original_git)
    files = module._formal_declared_files(Path("/repo"), PREVIOUS)
    assert files == ("tools/formal/verify.py",)
    assert calls == [
        ("--no-replace-objects", "ls-tree", PREVIOUS, "--", module.FORMAL_SCOPE),
        ("--no-replace-objects", "show", PREVIOUS + ":tools/formal/verify.py")
    ]


def test_historical_formal_declaration_resists_actual_git_replace_ref(tmp_path):
    """Native Git replacement ref must not rewrite an older proof readset."""
    import subprocess

    repo = tmp_path / "source_repo"
    repo.mkdir()

    def git(*argv):
        return subprocess.check_output(
            ["git", "-C", str(repo), *argv],
            text=True,
            stderr=subprocess.PIPE,
        ).strip()

    git("init", "--quiet")
    git("config", "user.name", "Evidence Test")
    git("config", "user.email", "evidence-test@example.invalid")
    formal = repo / "tools/formal/verify.py"
    formal.parent.mkdir(parents=True)
    formal.write_text("SOURCE_FILES = ('tools/formal/verify.py', 'old.lean')\n")
    git("add", ".")
    git("commit", "--quiet", "-m", "Old Formal input declaration")
    original = git("rev-parse", "HEAD")
    formal.write_text("SOURCE_FILES = ('tools/formal/verify.py', 'new.lean')\n")
    git("add", ".")
    git("commit", "--quiet", "-m", "Changed Formal input declaration")
    newer = git("rev-parse", "HEAD")
    git("replace", original, newer)
    assert "new.lean" in git("show", original + ":tools/formal/verify.py")
    assert module._formal_declared_files(repo, original) == (
        "tools/formal/verify.py",
        "old.lean",
    )


def test_unpushed_candidate_github_unknown_does_not_erase_original_readset(
    monkeypatch,
):
    import subprocess

    monkeypatch.setattr(
        module,
        "decide",
        Mock(side_effect=subprocess.CalledProcessError(1, "gh api")),
    )
    original = {
        "standing": "UNCHANGED_DECLARED_SOURCE_INPUTS",
        "proofReuseAdmissible": False,
        "declaredSourceReadsetComparisonComplete": True,
    }
    monkeypatch.setattr(
        module,
        "declared_formal_source_delta",
        Mock(return_value=original),
    )
    result = module.decide_with_optional_formal_source_delta(
        repo=module.DEFAULT_REPOSITORY,
        current_sha=CURRENT,
        prior_sha=PREVIOUS,
        check_name="root-verification",
        include_formal_source_delta=True,
        github=provider(),
    )
    assert result["disposition"] == "UNKNOWN_CURRENT_CHECK_PROVIDER"
    assert result["existingCheckReceiptReusable"] is False
    assert result["proofReuseAdmissible"] is False
    assert result["formalDeclaredSourceDelta"] is original
    assert result["formalDeclaredSourceDelta"]["standing"] == (
        "UNCHANGED_DECLARED_SOURCE_INPUTS"
    )


def _qualified_typed_formal_receipt(
    *,
    status="UNCHANGED_DECLARED_SOURCE_INPUTS",
    changed=None,
    target=CURRENT,
):
    if changed is None:
        changed = [] if status == "UNCHANGED_DECLARED_SOURCE_INPUTS" else ["proof.lean"]
    return {
        "standing": "CONTENT_MATCHES_DECLARED_GIT_SOURCE",
        "sourceCut": PREVIOUS,
        "verifiedExecutionSourceCut": PREVIOUS,
        "sourceRelationship": "PR_SYNTHETIC_MERGE_BASE_AND_HEAD",
        "artifactProvenance": module.ARCHIVE_PROVENANCE,
        "archiveQualification": "EXACT_ARTIFACT_ID_SHA256_AND_SIZE",
        "originalWorkflowRunAttempt": 1,
        "githubArtifactArchiveDigest": "sha256:" + "e" * 64,
        "originalCheckRunId": 112,
        "githubArtifactId": 554,
        "githubArtifactName": "ordivon-core-formal-" + PREVIOUS,
        "proofReuseAdmissible": False,
        "executionInputsVsCandidate": {
            "kind": "ordivon.formal-execution-inputs-vs-candidate",
            "executionSourceCut": PREVIOUS,
            "candidateSourceCut": target,
            "comparisonBasis": "TWO_IMMUTABLE_GIT_SNAPSHOTS_NOT_TEMPORAL_PROOF",
            "standing": status,
            "priorDeclaredPaths": 36,
            "candidateDeclaredPaths": 36,
            "declaredSourceReadsetComparisonComplete": True,
            "proofReuseAdmissible": False,
            "changedDeclaredPaths": changed,
        },
    }


def _assess_typed(receipt=None, claim=None, consumer=None):
    return module.assess_formal_evidence_claim(
        claim_kind=claim or module.FORMAL_SOURCE_INPUT_CLAIM,
        consumer_ref=consumer or module.FORMAL_SOURCE_INPUT_CONSUMER,
        target_source_cut=CURRENT,
        historical_receipt=receipt,
    )


def test_typed_claim_preserves_partial_pr_binding_and_independent_source_change():
    receipt = _qualified_typed_formal_receipt(status="CHANGED_DECLARED_SOURCE_INPUTS", changed=["proof.lean"])
    receipt.update({
        "sourceRelationship": "PR_SYNTHETIC_MERGE_HEAD_MATCH_BASE_UNATTESTED",
        "requestedWorkflowHeadSha": "c" * 40,
        "sourceRelationshipWitness": {
            "observedBase": "d" * 40,
            "observedHead": "c" * 40,
            "providerBaseAttested": False,
        },
        "sourceRelationshipObligation": "RECOVER_ORIGINAL_PROVIDER_PR_BASE_ATTESTATION",
    })
    for claim in (module.FORMAL_SOURCE_INPUT_CLAIM, module.FORMAL_PROOF_APPLICABILITY_CLAIM):
        result = _assess_typed(receipt, claim=claim)
        assert result["decision"] == "UNKNOWN_ORIGINAL_PR_BASE_ATTESTATION"
        assert result["nextOperation"] == "recover-original-provider-pr-base-attestation"
        assert result["declaredSourceInputStanding"] == "CHANGED_DECLARED_SOURCE_INPUTS"
        assert result["changedDeclaredPaths"] == ["proof.lean"]
        assert result["evidenceRefs"][0]["kind"] == "GITHUB_ARTIFACT_ARCHIVE_CONTENT_ONLY"
        assert len(result["unresolvedObligations"]) == 2
        assert not result["claimSupported"] and not result["proofReuseAdmissible"]


def test_typed_claim_narrow_source_fact_is_supported_without_proof_or_job():
    result = _assess_typed(_qualified_typed_formal_receipt())
    assert result["decision"] == "SUPPORTED_SCOPED_SOURCE_INPUT_FACT"
    assert result["claimSupported"] is True
    assert result["claim"]["targetSourceCut"] == CURRENT
    assert result["claim"]["consumerRef"] == module.FORMAL_SOURCE_INPUT_CONSUMER
    assert result["unresolvedObligations"] == []
    assert result["evidenceRefs"] == [
        {
            "kind": "GITHUB_ORIGINAL_FORMAL_ARTIFACT",
            "checkRunId": 112,
            "artifactId": 554,
            "executionSourceCut": PREVIOUS,
        }
    ]
    assert result["proofReuseAdmissible"] is False
    assert result["physicalExecutionAuthorized"] is False
    assert result["verificationTaskDispatched"] is False


def test_typed_claim_source_inputs_equal_never_implies_proof_applicability():
    result = _assess_typed(
        _qualified_typed_formal_receipt(),
        claim=module.FORMAL_PROOF_APPLICABILITY_CLAIM,
    )
    assert result["decision"] == "UNKNOWN_UNCLOSED_PROOF_ASSUMPTIONS"
    assert result["claimSupported"] is False
    assert result["proofReuseAdmissible"] is False
    assert [row["kind"] for row in result["unresolvedObligations"]] == [
        "QUALIFY_EXECUTION_TOOLCHAIN_AND_DYNAMIC_DEPENDENCIES",
        "QUALIFY_MODEL_IMPLEMENTATION_CONSUMER_REFINEMENT",
    ]


def test_typed_claim_changed_input_contradicts_only_source_equality():
    report = _qualified_typed_formal_receipt(
        status="CHANGED_DECLARED_SOURCE_INPUTS", changed=["proof.lean", "proof2.lean"]
    )
    result = _assess_typed(report)
    assert result["decision"] == "CONTRADICTED_SCOPED_SOURCE_INPUT_FACT"
    assert result["claimSupported"] is False
    assert result["changedDeclaredPaths"] == ["proof.lean", "proof2.lean"]
    assert [x["kind"] for x in result["unresolvedObligations"]] == [
        "INSPECT_CHANGED_FORMAL_DECLARED_INPUTS"
    ]
    assert result["nextOperation"] == "inspect-only-changed-declared-source-inputs"
    assert result["verificationTaskDispatched"] is False


def test_typed_claim_stronger_with_changed_inputs_has_scoped_obligations():
    result = _assess_typed(
        _qualified_typed_formal_receipt(
            status="CHANGED_DECLARED_SOURCE_INPUTS", changed=["proof.lean"]
        ),
        claim=module.FORMAL_PROOF_APPLICABILITY_CLAIM,
    )
    assert result["decision"] == "AFFECTED_PROOF_SOURCE_INPUTS"
    assert [row["kind"] for row in result["unresolvedObligations"]] == [
        "INSPECT_CHANGED_FORMAL_DECLARED_INPUTS",
        "QUALIFY_EXECUTION_TOOLCHAIN_AND_DYNAMIC_DEPENDENCIES",
        "QUALIFY_MODEL_IMPLEMENTATION_CONSUMER_REFINEMENT",
    ]
    assert result["proofReuseAdmissible"] is False


def test_typed_claim_wrong_consumer_never_upgrades_source_to_installed():
    result = _assess_typed(
        _qualified_typed_formal_receipt(),
        consumer="consumer:gateway.production-runtime",
    )
    assert result["decision"] == "UNKNOWN_CONSUMER_SCOPE"
    assert result["claimSupported"] is False
    assert result["evidenceRefs"] == []
    assert result["proofReuseAdmissible"] is False


def test_typed_claim_absent_original_report_requires_original_not_replay():
    result = _assess_typed(None)
    assert result["decision"] == "UNKNOWN_NO_HISTORICAL_REPORT"
    assert result["unresolvedObligations"][0]["kind"] == (
        "LOCATE_QUALIFIED_PRODUCER_EVIDENCE"
    )
    assert result["verificationTaskDispatched"] is False
    result = _assess_typed({"standing": "CONTENT_MATCHES_DECLARED_GIT_SOURCE"})
    assert result["decision"] == "UNKNOWN_NO_SOURCE_COMPARISON"


@pytest.mark.parametrize(
    "mutation",
    [
        {"sourceCut": CURRENT},
        {"verifiedExecutionSourceCut": CURRENT},
        {"githubArtifactId": None},
        {"githubArtifactId": True},
        {"originalCheckRunId": -1},
        {"githubArtifactName": "ordivon-core-formal-" + CURRENT},
        {"artifactProvenance": "UNVERIFIED_LOCAL_INPUT"},
        {"archiveQualification": None},
        {"githubArtifactArchiveDigest": "unqualified"},
        {"originalWorkflowRunAttempt": 2},
        {"sourceRelationship": "PR_SYNTHETIC_MERGE_HEAD_MATCH_BASE_UNATTESTED"},
        {"sourceRelationship": "ASSUMED_HEAD_EQUALS_MERGE"},
        {"proofReuseAdmissible": True},
        {
            "executionInputsVsCandidate": {
                "executionSourceCut": PREVIOUS,
                "candidateSourceCut": PREVIOUS,
                "standing": "UNCHANGED_DECLARED_SOURCE_INPUTS",
            }
        },
    ],
)
def test_typed_claim_rejects_inconsistent_original_evidence_binding(mutation):
    import copy

    original = _qualified_typed_formal_receipt()
    report = copy.deepcopy(original)
    report.update(mutation)
    result = _assess_typed(report)
    assert result["decision"] == "UNKNOWN_UNQUALIFIED_EVIDENCE_BINDING"
    assert result["claimSupported"] is False
    assert result["proofReuseAdmissible"] is False


@pytest.mark.parametrize(
    "standing,changed",
    [
        ("UNCHANGED_DECLARED_SOURCE_INPUTS", ["proof.lean"]),
        ("CHANGED_DECLARED_SOURCE_INPUTS", []),
        ("PASS", []),
        ("UNKNOWN", []),
    ],
)
def test_typed_claim_fail_closed_on_contradictory_input_delta(standing, changed):
    report = _qualified_typed_formal_receipt(status=standing, changed=changed)
    result = _assess_typed(report)
    assert result["decision"].startswith("UNKNOWN")
    assert not result["claimSupported"]
    assert not result["physicalExecutionAuthorized"]


def test_typed_claim_rejects_unknown_kind_and_inexact_target():
    with pytest.raises(ValueError, match="unknown scoped Claim"):
        module.assess_formal_evidence_claim(
            claim_kind="GATEWAY_INSTALLED_CORRECT",
            consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
            target_source_cut=CURRENT,
            historical_receipt=_qualified_typed_formal_receipt(),
        )
    with pytest.raises(ValueError, match="exact target"):
        module.assess_formal_evidence_claim(
            claim_kind=module.FORMAL_SOURCE_INPUT_CLAIM,
            consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
            target_source_cut="HEAD",
            historical_receipt=_qualified_typed_formal_receipt(),
        )


def test_typed_claim_exhaustive_finite_state_no_strong_claim_upgrade():
    import itertools

    for scope, kind, original, standing, changed in itertools.product(
        (module.FORMAL_SOURCE_INPUT_CONSUMER, "consumer:gateway.production"),
        (module.FORMAL_SOURCE_INPUT_CLAIM, module.FORMAL_PROOF_APPLICABILITY_CLAIM),
        (True, False),
        ("UNCHANGED_DECLARED_SOURCE_INPUTS", "CHANGED_DECLARED_SOURCE_INPUTS"),
        (False, True),
    ):
        receipt = None
        if original:
            paths = ["proof.lean"] if changed else []
            receipt = _qualified_typed_formal_receipt(status=standing, changed=paths)
        decision = module.assess_formal_evidence_claim(
            claim_kind=kind,
            consumer_ref=scope,
            target_source_cut=CURRENT,
            historical_receipt=receipt,
        )
        assert decision["proofReuseAdmissible"] is False
        assert decision["physicalExecutionAuthorized"] is False
        assert decision["verificationTaskDispatched"] is False
        if decision["claimSupported"]:
            assert kind == module.FORMAL_SOURCE_INPUT_CLAIM
            assert scope == module.FORMAL_SOURCE_INPUT_CONSUMER
            assert standing == "UNCHANGED_DECLARED_SOURCE_INPUTS"
            assert original and not changed


def test_typed_claim_same_inputs_must_have_same_membership_cardinality():
    report = _qualified_typed_formal_receipt()
    report["executionInputsVsCandidate"]["candidateDeclaredPaths"] = 37
    result = _assess_typed(report)
    assert result["decision"] == "UNKNOWN_CONTRADICTORY_SOURCE_CHANGE_WITNESS"
    assert result["claimSupported"] is False
    assert result["physicalExecutionAuthorized"] is False


# Exact changed fields matter: GitHub CI and local Runtime tool *paths*
# differ without necessarily changing the executable SHA, and neither
# identity alone closes arbitrary loader/consumer inputs.
def _tool_snapshot_fixture():
    names = ("lean", "z3", "cvc5", "verus", "dafny", "kani", "quint", "alloy")
    return {
        "toolBinaries": {
            name: {"path": "/ci/tools/" + name, "version": "1", "sha256": "a" * 64}
            for name in names
        },
        "toolResources": {
            "alloyAppJar": {"path": "/ci/alloy/app.jar", "sha256": "b" * 64},
            "alloyJvm": {"path": "/ci/alloy/libjvm.so", "sha256": "c" * 64},
        },
        "z3ObservedElfDependencies": {
            "scope": "linux-elf64-x86_64-glibc-ld.so-list-prepost-not-dlopen-or-TOCTOU",
            "entrypointSha256": "a" * 64,
            "interpreterPath": "/ci/ld-linux.so.2",
            "resolvedLibraries": {"/ci/libc.so.6": "d" * 64},
        },
    }


def _tool_snap_pair():
    import copy

    base = _tool_snapshot_fixture()
    return (
        {
            "artifactProvenance": module.ARCHIVE_PROVENANCE,
        "archiveQualification": "EXACT_ARTIFACT_ID_SHA256_AND_SIZE",
        "originalWorkflowRunAttempt": 1,
        "githubArtifactArchiveDigest": "sha256:" + "e" * 64,
            "sourceCut": PREVIOUS,
            "originalObservedToolInputs": copy.deepcopy(base),
        },
        {
            "kind": "ordivon.native-formal-tool-input-observation",
            "sourceCut": CURRENT,
            "scope": "ONE_LOCAL_ENVIRONMENT_PRE_POST_NO_SOLVER",
            "proofReuseAdmissible": False,
            "tools": copy.deepcopy(base),
        },
    )


def _compare_tool_snapshots(monkeypatch, historical, current):
    monkeypatch.setattr(module, "_exact_commit", lambda sha, **kwargs: sha)
    return module.compare_original_formal_tool_inputs(
        historical_receipt=historical,
        current_observation=current,
        target_source_cut=CURRENT,
    )


def test_tool_input_equal_selected_subset_never_proves_complete_readset(monkeypatch):
    old, current = _tool_snap_pair()
    result = _compare_tool_snapshots(monkeypatch, old, current)
    assert result["standing"] == "MATCHED_SCOPED_TOOL_OBSERVATIONS"
    assert result["changedObservedFields"] == {}
    assert result["proofReuseAdmissible"] is False
    assert result["fullReadsetClosed"] is False
    assert "Lean OLEAN" in result["unresolved"][0]


def test_tool_input_path_change_not_reported_as_binary_byte_change(monkeypatch):
    old, current = _tool_snap_pair()
    current["tools"]["toolBinaries"]["lean"]["path"] = "/local/tools/lean"
    result = _compare_tool_snapshots(monkeypatch, old, current)
    assert result["standing"] == "CHANGED_SCOPED_TOOL_OBSERVATIONS"
    assert result["changedObservedInputs"] == ["toolBinaries.lean"]
    assert result["changedObservedFields"] == {"toolBinaries.lean": ["path"]}
    assert result["proofReuseAdmissible"] is False


def test_tool_input_digest_and_path_changes_are_separately_accounted(monkeypatch):
    old, current = _tool_snap_pair()
    current["tools"]["toolBinaries"]["lean"]["sha256"] = "e" * 64
    current["tools"]["toolBinaries"]["lean"]["path"] = "/local/lean"
    current["tools"]["toolResources"]["alloyAppJar"]["sha256"] = "f" * 64
    current["tools"]["z3ObservedElfDependencies"]["resolvedLibraries"] = {
        "/other/libc.so.6": "d" * 64
    }
    result = _compare_tool_snapshots(monkeypatch, old, current)
    assert result["changedObservedFields"] == {
        "toolBinaries.lean": ["path", "sha256"],
        "toolResources.alloyAppJar": ["sha256"],
        "z3ObservedElfDependencies.resolvedLibraries": ["resolvedLibraries"],
    }
    assert result["proofReuseAdmissible"] is False


@pytest.mark.parametrize(
    "scenario",
    ["missing", "unauthenticated", "wrong-cut", "wrong-scope", "incomplete-inventory"],
)
def test_tool_input_missing_or_inconsistent_evidence_fails_unknown(
    monkeypatch, scenario
):
    old, current = _tool_snap_pair()
    if scenario == "missing":
        old["originalObservedToolInputs"] = None
    elif scenario == "unauthenticated":
        old["artifactProvenance"] = "UNVERIFIED_LOCAL_INPUT"
    elif scenario == "wrong-cut":
        current["sourceCut"] = PREVIOUS
    elif scenario == "wrong-scope":
        current["scope"] = "FULL_HERMETIC_PROOF"
    elif scenario == "incomplete-inventory":
        del current["tools"]["toolBinaries"]["lean"]
    result = _compare_tool_snapshots(monkeypatch, old, current)
    assert result["standing"] == "UNKNOWN_TOOL_INPUT_OBSERVATION"
    assert result["changedObservedInputs"] == []
    assert result["proofReuseAdmissible"] is False
    assert result["fullReadsetClosed"] is False


def test_original_report_without_dynamic_observations_remains_partial(monkeypatch):
    names, report = _synthetic_formal_report()
    monkeypatch.setattr(module, "_formal_declared_files", lambda repo, sha: names)
    monkeypatch.setattr(
        module,
        "current_tree",
        lambda repo, sha, *, paths=None: {
            names[0]: "100644:blob:" + "1" * 40,
            names[1]: "100755:blob:" + "2" * 40,
        },
    )
    result = module.inspect_historical_formal_report(
        repo=Path("/repo"), source_sha=PREVIOUS, report=report
    )
    assert result["standing"] == "CONTENT_MATCHES_DECLARED_GIT_SOURCE"
    assert result["originalObservedToolInputs"] is None
    assert result["proofReuseAdmissible"] is False


def test_changed_selected_tool_inputs_become_scoped_proof_obligation(monkeypatch):
    old, current = _tool_snap_pair()
    current["tools"]["toolBinaries"]["kani"]["sha256"] = "1" * 64
    tool = _compare_tool_snapshots(monkeypatch, old, current)
    report = _qualified_typed_formal_receipt()
    assessed = module.assess_formal_evidence_claim(
        claim_kind=module.FORMAL_PROOF_APPLICABILITY_CLAIM,
        consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
        target_source_cut=CURRENT,
        historical_receipt=report,
        tool_input_comparison=tool,
    )
    assert assessed["decision"] == "AFFECTED_PROOF_TOOL_INPUTS"
    assert assessed["unresolvedObligations"][0] == {
        "kind": "INSPECT_CHANGED_SELECTED_FORMAL_TOOL_INPUTS",
        "changedObservedFields": {"toolBinaries.kani": ["sha256"]},
    }
    assert assessed["claimSupported"] is False
    assert assessed["proofReuseAdmissible"] is False
    assert assessed["physicalExecutionAuthorized"] is False


def test_simultaneous_source_and_tool_input_delta_is_composed_not_dispatched(
    monkeypatch,
):
    old, current = _tool_snap_pair()
    current["tools"]["toolBinaries"]["lean"]["path"] = "/other/lean"
    tool = _compare_tool_snapshots(monkeypatch, old, current)
    report = _qualified_typed_formal_receipt(
        status="CHANGED_DECLARED_SOURCE_INPUTS", changed=["proof.lean"]
    )
    assessed = module.assess_formal_evidence_claim(
        claim_kind=module.FORMAL_PROOF_APPLICABILITY_CLAIM,
        consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
        target_source_cut=CURRENT,
        historical_receipt=report,
        tool_input_comparison=tool,
    )
    assert assessed["decision"] == "AFFECTED_PROOF_SOURCE_AND_TOOL_INPUTS"
    assert [row["kind"] for row in assessed["unresolvedObligations"]] == [
        "INSPECT_CHANGED_SELECTED_FORMAL_TOOL_INPUTS",
        "INSPECT_CHANGED_FORMAL_DECLARED_INPUTS",
        "QUALIFY_EXECUTION_TOOLCHAIN_AND_DYNAMIC_DEPENDENCIES",
        "QUALIFY_MODEL_IMPLEMENTATION_CONSUMER_REFINEMENT",
    ]
    assert assessed["verificationTaskDispatched"] is False


def test_matching_selected_tools_never_promotes_formal_proof(monkeypatch):
    old, current = _tool_snap_pair()
    tool = _compare_tool_snapshots(monkeypatch, old, current)
    assessed = module.assess_formal_evidence_claim(
        claim_kind=module.FORMAL_PROOF_APPLICABILITY_CLAIM,
        consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
        target_source_cut=CURRENT,
        historical_receipt=_qualified_typed_formal_receipt(),
        tool_input_comparison=tool,
    )
    assert assessed["decision"] == "UNKNOWN_UNCLOSED_PROOF_ASSUMPTIONS"
    assert not assessed["proofReuseAdmissible"]


def test_fake_tool_mismatch_with_wrong_cut_does_not_create_spurious_obligation(
    monkeypatch,
):
    old, current = _tool_snap_pair()
    current["sourceCut"] = PREVIOUS
    tool = _compare_tool_snapshots(monkeypatch, old, current)
    assessed = module.assess_formal_evidence_claim(
        claim_kind=module.FORMAL_PROOF_APPLICABILITY_CLAIM,
        consumer_ref=module.FORMAL_SOURCE_INPUT_CONSUMER,
        target_source_cut=CURRENT,
        historical_receipt=_qualified_typed_formal_receipt(),
        tool_input_comparison=tool,
    )
    assert assessed["decision"] == "UNKNOWN_UNCLOSED_PROOF_ASSUMPTIONS"
    assert not assessed["proofReuseAdmissible"]


def test_explicit_repository_wrapper_preserves_native_delta_across_provider_outage(
    tmp_path, monkeypatch,
):
    import subprocess

    monkeypatch.undo()
    repo = Path(__file__).resolve().parents[2]
    sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True,
    ).strip()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(github_checks, "_provider_checks", Mock(side_effect=OSError("offline")))
    result = module.decide_with_optional_formal_source_delta(
        repo=module.DEFAULT_REPOSITORY, current_sha=sha, prior_sha=sha,
        check_name="root-verification", include_formal_source_delta=True,
        github=object(), git_repo=repo,
    )
    assert result["disposition"] == "UNKNOWN_CURRENT_CHECK_PROVIDER"
    assert result["formalDeclaredSourceDelta"]["standing"] == "UNCHANGED_DECLARED_SOURCE_INPUTS"
    assert result["proofReuseAdmissible"] is False


def test_explicit_repository_does_not_run_cwd_bound_selector(
    tmp_path, monkeypatch,
):
    import subprocess

    monkeypatch.undo()
    repo = Path(__file__).resolve().parents[2]
    def rev(ref):
        return subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", ref], text=True,
        ).strip()
    prior, current = rev("HEAD^"), rev("HEAD")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(github_checks, "_provider_checks", Mock(return_value=[]))
    monkeypatch.setattr(
        github_checks, "_select_check",
        lambda rows, *, sha, **kwargs: dict(GOOD, head_sha=prior) if sha == prior else None,
    )
    selector = Mock(side_effect=AssertionError("wrong checkout"))
    monkeypatch.setattr(module.convergence_plan, "build_plan", selector)
    result = module.decide(
        repo=module.DEFAULT_REPOSITORY, current_sha=current, prior_sha=prior,
        github=object(), git_repo=repo,
    )
    assert result["disposition"] == "UNKNOWN_SOURCE_RELATION"
    assert result["proofReuseAdmissible"] is False
    selector.assert_not_called()
    with pytest.raises(subprocess.CalledProcessError):
        module.decide(
            repo=module.DEFAULT_REPOSITORY, current_sha="0" * len(current),
            github=object(), git_repo=repo,
        )


@pytest.mark.parametrize(
    "relative,contents,diagnostic",
    [
        ("tools/repo/dependency_contracts.toml", "seams = 1\n", "seams must be a list"),
        ("tools/repo/dependency_contracts.toml", 'seams = ["invalid"]\n', "seams row 0"),
        ("docs/architecture/structure-r2-transition-r1.json", "[]", "must be an object"),
        ("docs/architecture/structure-r2-transition-r1.json", '{"mappings":1}', "mappings must be a list"),
        ("docs/architecture/structure-r2-transition-r1.json", '{"mappings":["invalid"]}', "mappings row 0"),
    ],
)
def test_exact_invalid_manifest_shape_is_typed_unknown(
    monkeypatch, tmp_path, relative, contents, diagnostic
):
    """Exact bytes can describe invalid data; no untyped source qualification failure."""
    import subprocess

    import evidence_validity as native
    from selector_source_contract import control_inputs, qualify_selector_source

    repo = tmp_path.resolve()
    scopes = ("evidence", "ci", "projection")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    def write(name, value):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    git("init", "-q")
    git("config", "user.name", "Manifest shape test")
    git("config", "user.email", "manifest-shape@example.invalid")
    for name in sorted({p for scope in scopes for p in control_inputs(scope)}):
        write(name, "bounded fixture source\n")
    write("tools/repo/dependency_contracts.toml", "seams = []\n")
    write("docs/architecture/structure-r2-transition-r1.json", '{"mappings":[]}')
    git("add", ".")
    git("commit", "-qm", "exact valid source")
    prior = git("rev-parse", "HEAD")
    for scope in scopes:
        qualify_selector_source(repo, prior, scope=scope)

    write(relative, contents)
    git("add", ".")
    git("commit", "-qm", "exact invalid representation")
    current = git("rev-parse", "HEAD")
    for scope in scopes:
        with pytest.raises(ValueError, match=diagnostic):
            qualify_selector_source(repo, current, scope=scope)

    # Only the provider observations and the unreachable plan are fixtures.
    # Native Git, ancestry, and the real source qualifier execute.
    monkeypatch.chdir(repo)
    monkeypatch.setattr(native, "__file__", str(repo / "tools/repo/evidence_validity.py"))
    plan = Mock(side_effect=AssertionError("invalid shape must not reach domain selector"))
    monkeypatch.setattr(native.convergence_plan, "build_plan", plan)
    observed = native.decide(
        repo=native.DEFAULT_REPOSITORY,
        current_sha=current,
        prior_sha=prior,
        github=FixtureGh({prior: [dict(GOOD, head_sha=prior)]}),
        git_repo=repo,
    )
    assert observed["disposition"] == "UNKNOWN_SOURCE_RELATION"
    assert observed["sourceImpact"] is None
    assert not observed["proofReuseAdmissible"]
    plan.assert_not_called()


def test_selector_seam_inputs_derive_from_native_manifest(monkeypatch, tmp_path):
    import subprocess

    import evidence_validity as policy
    from pg_issuer_consumer import RUNTIME_PG_CORE_ROOT
    from selector_source_contract import control_inputs

    repo = tmp_path.resolve()
    monkeypatch.setattr(policy, "__file__", str(repo / "tools/repo/evidence_validity.py"))

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    def write(relative, content):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    git("init", "-q")
    git("config", "user.name", "Evidence Test")
    git("config", "user.email", "evidence-test@example.invalid")
    for relative in control_inputs("evidence"):
        write(relative, "control input\n")
    write("docs/architecture/structure-r2-transition-r1.json", '{"mappings":[]}')
    source = write("services/gateway/tests/consumer.py", "provider fragment\n")
    contract = write("services/harness/contract.md", "contract\n")
    provider = write("services/harness/provider.py", "provider\n")
    issuer = write("services/harness/tests/original_pg_issuer_native_fixture.py", "# witness\n")
    rust = write(RUNTIME_PG_CORE_ROOT + "issuer.rs", "// scanner input\n")
    unrelated = write("docs/unrelated.md", "unrelated\n")
    write("tools/repo/dependency_contracts.toml", f'''[[seams]]
kind = "TEST_ONLY_SOURCE_CONTRACT"
source_glob = "services/gateway/tests/consumer.py"
contract_ref = "services/harness/contract.md"
allowed_fragment = "services/harness/provider.py"
[[seams]]
kind = "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"
from_owner = "//services/runtime"
to_owner = "//services/harness"
source_glob = "{RUNTIME_PG_CORE_ROOT}"
contract_ref = "{issuer.relative_to(repo).as_posix()}"
''')
    git("add", ".")
    git("commit", "-qm", "exact seam fixture")
    cut = git("rev-parse", "HEAD")
    policy.qualify_current_selector(repo, cut)
    for path in (source, contract, issuer, rust):
        original = path.read_bytes()
        path.write_bytes(original + b"changed")
        with pytest.raises(ValueError, match="differs from exact Git SourceCut"):
            policy.qualify_current_selector(repo, cut)
        path.write_bytes(original)
    provider.unlink()
    with pytest.raises(ValueError):
        policy.qualify_current_selector(repo, cut)
    provider.write_text("provider\n")
    extra = write(RUNTIME_PG_CORE_ROOT + "untracked.rs", "// unexpected scanner input\n")
    with pytest.raises(ValueError, match="membership"):
        policy.qualify_current_selector(repo, cut)
    extra.unlink()
    unrelated.write_text("unrelated edit\n")
    policy.qualify_current_selector(repo, cut)


def test_exact_formal_member_projection_reuses_same_cut_and_preserves_modes(tmp_path, monkeypatch):
    monkeypatch.undo()
    from source_history_legos import current_tree
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
    git("init", "-q")
    git("config", "user.name", "Formal fixture")
    git("config", "user.email", "fixture@example.invalid")
    (repo / "tools/formal").mkdir(parents=True)
    (repo / "tools/formal/verify.py").write_text("SOURCE_FILES = ('tools/formal/verify.py', 'literal*.lean')\n")
    (repo / "literal*.lean").write_text("def value := 1\n")
    (repo / "literalX.lean").write_text("unrelated\n")
    (repo / "alias.lean").symlink_to("literal*.lean")
    (repo / "other").mkdir()
    (repo / "other/child").write_text("unrelated")
    git("add", ".")
    git("commit", "-qm", "literal inputs")
    old = git("rev-parse", "HEAD")
    paths = ("literal*.lean", "alias.lean", "other", "other/child", "absent", "./literal*.lean", "other//child")
    full = current_tree(repo, old)
    for requested in (paths, paths[:5], (), ("literal*.lean", "x" * 33000)):
        assert current_tree(repo, old, paths=requested) == {p: full[p] for p in requested if p in full}
    assert current_tree(repo, old, paths=("literal*.lean",)) == {"literal*.lean": full["literal*.lean"]}
    reader = Mock(wraps=current_tree)
    monkeypatch.setattr(module, "current_tree", reader)
    same = module.compare_formal_execution_inputs_to_candidate(repo=repo, execution_sha=old, candidate_sha=old)
    assert same["standing"] == "UNCHANGED_DECLARED_SOURCE_INPUTS"
    assert same["proofReuseAdmissible"] is False
    assert reader.call_count == 1
    assert reader.call_args.kwargs["paths"] == ("tools/formal/verify.py", "literal*.lean")
    git("update-index", "--chmod=+x", "literal*.lean")
    git("commit", "-qm", "mode change")
    new = git("rev-parse", "HEAD")
    delta = module.declared_formal_source_delta(repo=repo, prior_sha=old, current_sha=new)
    assert delta["changedDeclaredPaths"] == ["literal*.lean"]
    assert delta["proofReuseAdmissible"] is False
    (repo / "tools/formal/verify.py").write_text("SOURCE_FILES = ('tools/formal/verify.py', 'alias.lean')\n")
    git("add", "tools/formal/verify.py")
    git("commit", "-qm", "nonregular declared input")
    with pytest.raises(ValueError, match="non-regular"):
        module.compare_formal_execution_inputs_to_candidate(repo=repo, execution_sha=new, candidate_sha=git("rev-parse", "HEAD"))


def test_formal_scope_is_read_at_each_exact_git_cut(tmp_path):
    import json
    repo = tmp_path
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Scope fixture")
    git("config", "user.email", "scope@example.invalid")
    verifier = "tools/formal/verify.py"
    scope = "tools/formal/source-files.json"
    (repo / verifier).parent.mkdir(parents=True)
    (repo / verifier).write_text("SOURCE_FILES = ('tools/formal/verify.py', 'first.lean')")
    (repo / "first.lean").write_text("first")
    git("add", ".")
    git("commit", "-qm", "original cut")
    old = git("rev-parse", "HEAD")
    (repo / verifier).write_text("# current consumer need not be valid Python to read its declared data")
    def commit_scope(rows):
        (repo / scope).write_text(json.dumps(rows))
        git("add", ".")
        git("commit", "-qm", "change reviewed scope")
        return git("rev-parse", "HEAD")
    current = commit_scope([verifier, scope, "first.lean"])
    (repo / "second.lean").write_text("second")
    later = commit_scope([verifier, scope, "second.lean"])
    (repo / scope).write_text("dirty worktree must not change historical membership")
    assert module._formal_declared_files(repo, old) == (verifier, "first.lean")
    assert set(module._formal_declared_files(repo, current)) == {verifier, scope, "first.lean"}
    assert set(module._formal_declared_files(repo, later)) == {verifier, scope, "second.lean"}
    change = module.declared_formal_source_delta(repo=repo, prior_sha=current, current_sha=later)
    assert set(change["changedDeclaredPaths"]) == {"first.lean", "second.lean", scope}
    assert not change["proofReuseAdmissible"]
    malformed = commit_scope([verifier, scope, scope])
    with pytest.raises(ValueError):
        module._formal_declared_files(repo, malformed)


def test_tool_inventory_comes_from_the_exact_consumer_cut(tmp_path):
    names, receipt = _synthetic_formal_report()
    workflow = tmp_path / ".github/workflows/ci.yml"
    workflow.parent.mkdir(parents=True)
    for x in names:
        path = tmp_path / x
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("SOURCE_FILES = " + repr(tuple(names)) if x.endswith("verify.py") else "proof")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()
    git("init", "-q"); git("config", "user.name", "Tool contract"); git("config", "user.email", "ci@example.invalid")
    def commit_policy(tools):
        # Keep the actual pinned job, shell, guard, producer and consuming
        # expression. Only its independently reviewed literal evolves.
        template = (SOURCE.parents[2] / ".github/workflows/ci.yml").read_text()
        value = "{" + ", ".join(map(repr, sorted(tools))) + "}"
        body, count = re.subn(r"(?m)^( +REQUIRED_TOOLS = )[^\n]+", lambda m: m[1] + value, template)
        assert count == 1
        workflow.write_text(body)
        git("add", "."); git("commit", "-qm", "Scoped tool requirement")
        return git("rev-parse", "HEAD")
    eight = dict(receipt["toolBinaries"])
    nine = dict(eight, leanchecker={**eight["lean"], "path": "/opt/verified/leanchecker"})
    old, new = commit_policy(eight), commit_policy(nine)
    workflow.write_text("not an authority: dirty current workflow")
    for cut, valid, invalid in ((old, eight, nine), (new, nine, eight)):
        payload = dict(receipt, sourceCut=cut, sourceBlobs={n:git("rev-parse", cut + ":" + n) for n in names})
        positive = module.inspect_historical_formal_report(
            repo=tmp_path, source_sha=cut, report=dict(payload, toolBinaries=valid))
        assert positive["reportedToolEntrypoints"] == len(valid)
        assert positive["proofReuseAdmissible"] is False
        with pytest.raises(ValueError, match="tool inventory mismatch"):
            module.inspect_historical_formal_report(repo=tmp_path, source_sha=cut,
                                                   report=dict(payload, toolBinaries=invalid))


def test_bystander_job_cannot_declare_the_archived_preflight_contract(tmp_path):
    template = (SOURCE.parents[2] / ".github/workflows/ci.yml").read_text()
    fake = ("  root-preflight:\n    name: repo-preflight\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - name: Verify changed core Formal source\n"
            "        shell: bash\n        run: echo no-native-check\n  bystander:\n")
    assert template.count("\n  root-preflight:\n") == 1
    scope = tmp_path / ".github/workflows/ci.yml"
    scope.parent.mkdir(parents=True)
    scope.write_text(template.replace("\n  root-preflight:\n", "\n" + fake, 1))
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()
    git("init", "-q"); git("config", "user.name", "Scope test"); git("config", "user.email", "ci@example.invalid")
    git("add", "."); git("commit", "-qm", "Irrelevant receipt script")
    with pytest.raises(ValueError, match="validator"):
        module._cut_tool_inventory(tmp_path, git("rev-parse", "HEAD"))
    assert template.count("set(tools) == REQUIRED_TOOLS") == 1
    scope.write_text(template.replace("set(tools) == REQUIRED_TOOLS", "isinstance(tools, dict)"))
    git("add", "."); git("commit", "-qm", "Unconsumed declaration")
    with pytest.raises(ValueError, match="validator"):
        module._cut_tool_inventory(tmp_path, git("rev-parse", "HEAD"))



def test_comparison_admits_each_inventory_only_at_its_own_cut(monkeypatch):
    previous, current = _tool_snap_pair()
    old = previous["originalObservedToolInputs"]["toolBinaries"]
    now = current["tools"]["toolBinaries"]
    now["leanchecker"] = {**now["lean"], "path": "/ci/tools/leanchecker"}
    eight, nine = frozenset(old), frozenset(now)
    monkeypatch.setattr(module, "_cut_tool_inventory", lambda repo, sha: nine if sha == CURRENT else eight)
    added = _compare_tool_snapshots(monkeypatch, previous, current)
    assert added["standing"] == "CHANGED_DECLARED_TOOL_INVENTORY"
    assert added["addedToolEntrypoints"] == ["leanchecker"] and not added["removedToolEntrypoints"]
    assert not added["proofReuseAdmissible"]
    old["leanchecker"] = dict(now["leanchecker"])
    rejected = _compare_tool_snapshots(monkeypatch, previous, current)
    assert rejected["reason"] == "OBSERVED_INVENTORY_DIFFERS_FROM_ITS_DECLARATION"
    monkeypatch.setattr(module, "_cut_tool_inventory", lambda repo, sha: nine)
    assert _compare_tool_snapshots(monkeypatch, previous, current)["standing"] == "MATCHED_SCOPED_TOOL_OBSERVATIONS"
    del now["leanchecker"]
    assert _compare_tool_snapshots(monkeypatch, previous, current)["standing"] == "UNKNOWN_TOOL_INPUT_OBSERVATION"

@pytest.mark.parametrize("manifest", [False, True], ids=["legacy-literal", "current-data"])
def test_cli_names_only_missing_native_formal_bytes(tmp_path, monkeypatch, manifest):
    import json
    import os
    server, client = tmp_path / "server", tmp_path / "client"
    server.mkdir()

    def git(repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git(server, "init", "-q")
    git(server, "config", "uploadpack.allowFilter", "true")
    git(server, "config", "uploadpack.allowAnySHA1InWant", "true")
    verify, scope, workflow = "tools/formal/verify.py", module.FORMAL_SCOPE, module.WORKFLOW
    files = [verify, "proof.lean"] + ([scope] if manifest else [])
    (server / verify).parent.mkdir(parents=True)
    (server / verify).write_text("SOURCE_FILES = " + repr(tuple(files)))
    (server / "proof.lean").write_text("do not download this member")
    (server / workflow).parent.mkdir(parents=True)
    (server / workflow).write_bytes((SOURCE.parents[2] / workflow).read_bytes())
    if manifest:
        (server / scope).write_text(json.dumps(files))
    git(server, "add", ".")
    git(server, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "subject")
    cut = git(server, "rev-parse", "HEAD")
    git(server, "clone", "-q", "--no-checkout", "--filter=blob:none", server.as_uri(), str(client))
    # The caller has not authorized any Git transport during observation.
    git(client, "remote", "set-url", "origin", (tmp_path / "no-such-origin").as_uri())
    fake_gh = tmp_path / "gh"
    fake_gh.write_text("#!/bin/sh\nexit 1\n")
    fake_gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + ":" + os.environ["PATH"])
    report = tmp_path / "report.json"
    _, payload = _synthetic_formal_report()
    oids = {p:git(server, "rev-parse", cut + ":" + p) for p in files}
    entry = next(iter(payload["toolBinaries"].values()))
    payload.update(sourceCut=cut, sourceBlobs=oids,
                   toolBinaries={n:entry for n in module._cut_tool_inventory(server, cut)})
    report.write_text(json.dumps(payload))
    def inspect():
        raw = subprocess.check_output(
            [sys.executable, str(SOURCE), "--current-sha", cut, "--prior-sha", cut,
             "--formal-source-delta", "--historical-formal-report", str(report)], cwd=client)
        return json.loads(raw)
    before = git(client, "for-each-ref", "--format=%(refname) %(objectname)")
    for path in [scope if manifest else verify, workflow]:
        result = inspect()
        row = result["historicalFormalReceipt"]
        oid = git(server, "rev-parse", cut + ":" + path)
        assert row["standing"] == "UNKNOWN_FORMAL_RECEIPT_CONTENT" and not row["proofReuseAdmissible"]
        assert row.get("missingGitInput") is not None, row
        detail = row["missingGitInput"]
        assert (detail["sourceCut"], detail["path"], detail["blobOid"]) == (cut, path, oid)
        # The caller's Git fixture is not the hosted repository; do not expose
        # its potentially private OID in an outbound command or choose a remote.
        assert "prepareArgv" not in detail
        assert detail["nextOperation"] == "materialize-exact-blob-from-separately-verified-source"
        if path != workflow:
            assert result["formalDeclaredSourceDelta"]["missingGitInput"] == detail
        else:
            assert result["formalDeclaredSourceDelta"]["standing"] == "UNCHANGED_DECLARED_SOURCE_INPUTS"
        git(client, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
            "--refmap=", server.as_uri(), oid)
    row = inspect()["historicalFormalReceipt"]
    assert row["standing"] == "CONTENT_MATCHES_DECLARED_GIT_SOURCE" and "missingGitInput" not in row
    assert not row["proofReuseAdmissible"] and not (client / ".git/FETCH_HEAD").exists()
    assert git(client, "for-each-ref", "--format=%(refname) %(objectname)") == before
    # A wrong receipt or wrong source member is not fixed by a download.
    payload["sourceBlobs"]["proof.lean"] = "a" * 40
    report.write_text(json.dumps(payload))
    row = inspect()["historicalFormalReceipt"]
    assert row["standing"] == "UNKNOWN_FORMAL_RECEIPT_CONTENT" and "missingGitInput" not in row


    # No byte preparation can produce a regular member absent from this cut.
    if manifest:
        (server / scope).unlink()
        (server / scope).symlink_to("verify.py")
    else:
        (server / verify).unlink()
    git(server, "add", "-A")
    git(server, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "bad source")
    cut = git(server, "rev-parse", "HEAD")
    git(client, "fetch", "--filter=blob:none", "--no-write-fetch-head", server.as_uri(), cut)
    payload["sourceCut"] = cut
    report.write_text(json.dumps(payload))
    for name in ("formalDeclaredSourceDelta", "historicalFormalReceipt"):
        row = inspect()[name]
        assert row["standing"].startswith("UNKNOWN") and "missingGitInput" not in row
