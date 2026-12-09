from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]

QUEUE_TELEMETRY_PATH = ROOT / "tools" / "repo" / "queue_telemetry.py"
queue_spec = importlib.util.spec_from_file_location("queue_telemetry", QUEUE_TELEMETRY_PATH)
assert queue_spec is not None and queue_spec.loader is not None
queue_module = importlib.util.module_from_spec(queue_spec)
sys.modules[queue_spec.name] = queue_module
queue_spec.loader.exec_module(queue_module)


def test_queue_telemetry_provider_projection_is_deterministic() -> None:
    snapshot = queue_module.ProviderSnapshot(
        repository="o/r",
        pulls=[
            {"number": 7, "merged_at": "2026-09-22T12:00:40Z"},
            {"number": 8, "merged_at": "2026-09-22T12:01:00Z"},
        ],
        timelines={
            "7": [
                {"event": "added_to_merge_queue", "created_at": "2026-09-22T12:00:00Z"},
                {"event": "removed_from_merge_queue", "created_at": "2026-09-22T12:00:40Z"},
            ],
            "8": [
                {"event": "added_to_merge_queue", "created_at": "2026-09-22T12:00:10Z"},
                {"event": "removed_from_merge_queue", "created_at": "2026-09-22T12:01:00Z"},
            ],
        },
        merge_group_runs=[
            {"id": 70, "path": ".github/workflows/ci.yml", "event": "merge_group", "run_attempt": 1, "head_branch": "gh-readonly-queue/main/pr-7-base",
             "head_sha": "a", "created_at": "2026-09-22T12:00:05Z", "conclusion": "success"},
            {"id": 80, "path": ".github/workflows/ci.yml", "event": "merge_group", "run_attempt": 1, "head_branch": "gh-readonly-queue/main/pr-8-base",
             "head_sha": "b", "created_at": "2026-09-22T12:00:20Z", "conclusion": "failure"},
            {"id": 81, "path": ".github/workflows/ci.yml", "event": "merge_group", "run_attempt": 1, "head_branch": "gh-readonly-queue/main/pr-8-base2",
             "head_sha": "c", "created_at": "2026-09-22T12:00:30Z", "conclusion": "success"},
            {"id": 82, "path": ".github/workflows/codeql.yml", "event": "merge_group",
             "run_attempt": 1, "head_branch": "gh-readonly-queue/main/pr-8-base2",
             "head_sha": "c", "created_at": "2026-09-22T12:00:30Z", "conclusion": "failure"},
            {"id": 83, "head_branch": "gh-readonly-queue/main/pr-8-base2",
             "head_sha": "c", "created_at": "2026-09-22T12:00:31Z", "conclusion": "success"},
        ],
        jobs={
            "70": [{"name": "root-verification", "run_id": 70, "run_attempt": 1, "created_at": "2026-09-22T12:00:06Z",
                    "started_at": "2026-09-22T12:00:08Z", "completed_at": "2026-09-22T12:00:30Z"}],
            "80": [{"name": "root-verification", "run_id": 80, "run_attempt": 1, "created_at": "2026-09-22T12:00:21Z",
                    "started_at": "2026-09-22T12:00:22Z", "completed_at": "2026-09-22T12:00:27Z"}],
            "81": [{"name": "root-verification", "run_id": 81, "run_attempt": 2,
                    "started_at": "2026-09-22T12:00:00Z", "completed_at": "2026-09-22T12:05:00Z"},
                   {"name": "root-verification", "run_id": 81, "run_attempt": 1, "created_at": "2026-09-22T12:00:31Z",
                    "started_at": "2026-09-22T12:00:32Z", "completed_at": "2026-09-22T12:00:50Z"}],
        },
    )
    result = queue_module.analyze(snapshot)
    assert result["authority"]["durableLocalQueueState"] is False
    assert result["coverage"]["queueAttributedPullRequests"] == 2
    assert result["metrics"]["observedPeakQueueDepthLowerBound"] == 2
    assert result["metrics"]["unsuccessfulMergeGroupRuns"] == 1
    assert result["metrics"]["unsuccessfulMergeGroupExecutionSeconds"] == 5
    assert result["metrics"]["queueDispatchSeconds"]["median"] == 12.5
    assert "pressureGate" not in result
    normalized = queue_module.normalize(snapshot)
    with patch.object(queue_module, "episode_metrics", wraps=queue_module.episode_metrics) as observe:
        projected = queue_module.project(normalized)
        assert observe.call_count == 1
    assert result == projected
    assert projected["metrics"] == queue_module.extract_metrics(normalized)
    by_pr = {row["pr"]: row for row in result["episodeMetrics"]}
    assert by_pr[7]["verificationSeconds"] == 22
    assert by_pr[8]["mergeGroupRuns"] == 2
    assert by_pr[8]["mergeGroupRunId"] == 81
    assert by_pr[8]["verificationSeconds"] == 18
    assert result["coverage"]["excludedUnqualifiedWorkflowRuns"] == 2
    assert result["coverage"]["requiredWorkflowPath"] == ".github/workflows/ci.yml"


def test_queue_telemetry_reads_exact_attempt_pages_only_for_sampled_prs() -> None:
    calls = []

    def fake_api(endpoint):
        calls.append(endpoint)
        if "/pulls?" in endpoint:
            return [{"number": 7, "merged_at": "2026-11-24T10:00:00Z"}]
        if "/workflows/ci.yml/runs?" in endpoint:
            return {"workflow_runs": [
                {"id": 70, "path": ".github/workflows/ci.yml", "event": "merge_group",
                 "run_attempt": 2, "head_branch": "gh-readonly-queue/main/pr-7-base"},
                {"id": 80, "path": ".github/workflows/ci.yml", "event": "merge_group",
                 "run_attempt": 1, "head_branch": "gh-readonly-queue/main/pr-8-base"},
            ]}
        assert "/runs/70/attempts/2/jobs?" in endpoint
        ids = range(101, 102) if "page=2" in endpoint else range(1, 101)
        return {"total_count": 101, "jobs": [
            {"id": i, "run_id": 70, "run_attempt": 2} for i in ids
        ]}

    owner = queue_module.Gh("ordivon-org/ordivon")
    owner.api = fake_api
    owner.paginated_list = lambda endpoint: []
    snapshot = owner.collect(limit=1)
    assert [run["id"] for run in snapshot.merge_group_runs] == [70]
    assert len(snapshot.jobs["70"]) == 101
    assert not any("/runs/80/" in endpoint for endpoint in calls)
    assert any("page=2" in endpoint for endpoint in calls)

    def wrong_attempt(endpoint):
        response = fake_api(endpoint)
        if "/jobs?" in endpoint:
            response["jobs"][0]["run_attempt"] = 1
        return response

    owner.api = wrong_attempt
    with pytest.raises(ValueError, match="unqualified or duplicate"):
        owner.collect(limit=1)

    def incomplete(endpoint):
        response = fake_api(endpoint)
        if "/jobs?" in endpoint:
            response["jobs"] = response["jobs"][:1]
        return response

    owner.api = incomplete
    with pytest.raises(ValueError, match="incomplete"):
        owner.collect(limit=1)


CI_TELEMETRY_PATH = ROOT / "tools" / "repo" / "ci_telemetry.py"
ci_spec = importlib.util.spec_from_file_location("ci_telemetry", CI_TELEMETRY_PATH)
assert ci_spec is not None and ci_spec.loader is not None
ci_module = importlib.util.module_from_spec(ci_spec)
sys.modules[ci_spec.name] = ci_module
ci_spec.loader.exec_module(ci_module)

PRESSURE_PATH = ROOT / "tools" / "repo" / "convergence_pressure.py"
pressure_spec = importlib.util.spec_from_file_location("convergence_pressure", PRESSURE_PATH)
assert pressure_spec is not None and pressure_spec.loader is not None
pressure_module = importlib.util.module_from_spec(pressure_spec)
sys.modules[pressure_spec.name] = pressure_module
pressure_spec.loader.exec_module(pressure_module)


def ci_fixture():
    return ci_module.ProviderSnapshot(
        repository="o/r",
        runs=[
            {
                "id": 101,
                "workflow_id": 1,
                "name": "Monorepo Required",
                "event": "pull_request",
                "head_sha": "a" * 40,
                "head_branch": "agent/a",
                "run_attempt": 1,
                "status": "completed",
                "conclusion": "cancelled",
                "created_at": "2026-09-23T00:00:00Z",
                "run_started_at": "2026-09-23T00:00:02Z",
                "updated_at": "2026-09-23T00:00:55Z",
            },
            {
                "id": 102,
                "workflow_id": 1,
                "name": "Monorepo Required",
                "event": "merge_group",
                "head_sha": "b" * 40,
                "head_branch": "gh-readonly-queue/main/pr-7-a",
                "run_attempt": 1,
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-09-23T00:01:00Z",
                "run_started_at": "2026-09-23T00:01:03Z",
                "updated_at": "2026-09-23T00:01:43Z",
            },
        ],
        jobs={
            "101": [
                {
                    "id": 1001,
                    "run_id": 101,
                    "run_attempt": 1,
                    "name": "root-verification",
                    "status": "completed",
                    "conclusion": "cancelled",
                    "created_at": "2026-09-23T00:00:01Z",
                    "started_at": "2026-09-23T00:00:03Z",
                    "completed_at": "2026-09-23T00:00:53Z",
                    "steps": [
                        {
                            "number": 1,
                            "name": "Repository mechanics",
                            "status": "completed",
                            "conclusion": "success",
                            "started_at": "2026-09-23T00:00:03Z",
                            "completed_at": "2026-09-23T00:00:13Z",
                        },
                        {
                            "number": 2,
                            "name": "Verify affected owners",
                            "status": "completed",
                            "conclusion": "success",
                            "started_at": "2026-09-23T00:00:13Z",
                            "completed_at": "2026-09-23T00:00:43Z",
                        },
                    ],
                }
            ],
            "102": [
                {
                    "id": 1002,
                    "run_id": 102,
                    "run_attempt": 1,
                    "name": "root-verification",
                    "status": "completed",
                    "conclusion": "success",
                    "created_at": "2026-09-23T00:01:01Z",
                    "started_at": "2026-09-23T00:01:04Z",
                    "completed_at": "2026-09-23T00:01:40Z",
                    "steps": [
                        {
                            "number": 1,
                            "name": "Verify affected owners",
                            "status": "completed",
                            "conclusion": "success",
                            "started_at": "2026-09-23T00:01:05Z",
                            "completed_at": "2026-09-23T00:01:35Z",
                        }
                    ],
                }
            ],
        },
    )


def test_ci_telemetry_keeps_termination_separate_from_economic_judgment() -> None:
    normalized = ci_module.normalize(ci_fixture())
    result = ci_module.project(normalized)
    assert result["metrics"]["runs"] == 2
    assert result["metrics"]["terminationReasonCounts"] == {
        "CANCELLED": 1,
        "SUCCESS": 1,
    }
    assert result["metrics"]["economicOutcomeCounts"] == {"UNCLASSIFIED": 2}
    assert result["metrics"]["explicitAvoidableWasteRuns"] == 0
    assert result["metrics"]["stepSecondsByName"]["Verify affected owners"]["max"] == 30
    assert all(run["economicOutcome"] == "UNCLASSIFIED" for run in result["runs"])


@pytest.mark.parametrize(
    ("status", "conclusion", "expected"),
    [
        ("queued", None, "QUEUED"),
        ("pending", None, "PENDING"),
        ("requested", None, "REQUESTED"),
        ("waiting", None, "WAITING"),
        ("in_progress", None, "IN_PROGRESS"),
        ("completed", "success", "SUCCESS"),
        ("completed", "cancelled", "CANCELLED"),
        ("completed", "failure", "FAILURE"),
        ("completed", None, "UNKNOWN"),
        (None, None, "UNKNOWN"),
        ("future_status", None, "UNKNOWN"),
    ],
)
def test_ci_telemetry_preserves_provider_lifecycle(status, conclusion, expected) -> None:
    snapshot = ci_fixture()
    run = {**snapshot.runs[0], "status": status, "conclusion": conclusion}
    snapshot = ci_module.ProviderSnapshot("o/r", [run], {"101": []})
    result = ci_module.project(ci_module.normalize(snapshot))
    assert result["runs"][0]["terminationReason"] == expected
    assert result["metrics"]["terminationReasonCounts"] == {expected: 1}
    if status != "completed":
        assert result["runs"][0]["economicOutcome"] == "PENDING"


def test_ci_telemetry_counts_queued_and_running_separately() -> None:
    snapshot = ci_fixture()
    runs = [
        {**run, "status": status, "conclusion": None}
        for run, status in zip(snapshot.runs, ("queued", "in_progress"))
    ]
    snapshot = ci_module.ProviderSnapshot("o/r", runs, {"101": [], "102": []})
    result = ci_module.project(ci_module.normalize(snapshot))
    assert result["metrics"]["terminationReasonCounts"] == {
        "IN_PROGRESS": 1,
        "QUEUED": 1,
    }


@pytest.mark.parametrize(
    ("status", "conclusion", "step_started", "wait"),
    [
        ("queued", None, None, None),
        ("pending", None, None, None),
        ("requested", None, None, None),
        ("waiting", None, None, None),
        ("completed", "skipped", None, None),
        ("completed", "cancelled", None, None),
        ("completed", "success", None, None),
        ("in_progress", None, "2026-09-23T00:00:01Z", 0.0),
        ("completed", "success", "2026-09-23T00:00:01Z", 0.0),
        ("completed", "failure", "2026-09-23T00:00:01Z", 0.0),
    ],
)
def test_ci_telemetry_wait_requires_observed_runner_start(
    status, conclusion, step_started, wait
) -> None:
    snapshot = ci_fixture()
    run = snapshot.runs[0]
    job = {
        **snapshot.jobs["101"][0],
        "status": status,
        "conclusion": conclusion,
        "created_at": "2026-09-23T00:00:01Z",
        "started_at": "2026-09-23T00:00:01Z",
        "steps": [{"name": "Set up job", "started_at": step_started}] if step_started else [],
    }
    result = ci_module.project(ci_module.normalize(
        ci_module.ProviderSnapshot("o/r", [run], {"101": [job]})
    ))
    assert result["runs"][0]["jobs"][0]["runnerWaitSeconds"] == wait
    assert result["metrics"]["rootVerificationRunnerWaitSeconds"]["count"] == int(wait is not None)
    assert result["runs"][0]["jobs"][0]["startedAt"] == job["started_at"]


def ci_waste_annotation():
    return {
        "schemaVersion": 1,
        "kind": "ordivon.ci-economic-annotation",
        "runId": 101, "headSha": "a" * 40,
        "event": "pull_request", "attempt": 1,
        "providerConclusion": "cancelled",
        "economicOutcome": "AVOIDABLE_WASTE",
        "reason": "fixture establishes superseded work",
        "evidenceRefs": ["fixture:attempt-1"],
        "annotationAuthority": "test-fixture",
        "timestamp": "2026-09-23T00:01:00Z",
    }


def test_ci_telemetry_requires_explicit_evidence_to_call_work_waste() -> None:
    normalized = ci_module.normalize(
        ci_fixture(),
        economic_annotations={
            "101": ci_waste_annotation()
        },
    )
    result = ci_module.project(normalized)
    assert result["metrics"]["explicitAvoidableWasteRuns"] == 1
    assert result["metrics"]["explicitAvoidableWasteExecutionSeconds"] == 50


def test_pressure_gate_has_no_provider_or_control_side_effects() -> None:
    queue_snapshot = queue_module.ProviderSnapshot(
        repository="o/r",
        pulls=[{"number": 7, "merged_at": "2026-09-23T00:00:40Z"}],
        timelines={
            "7": [
                {"event": "added_to_merge_queue", "created_at": "2026-09-23T00:00:00Z"},
                {"event": "removed_from_merge_queue", "created_at": "2026-09-23T00:00:40Z"},
            ]
        },
        merge_group_runs=[
            {
                "id": 70,
                "path": ".github/workflows/ci.yml",
                "event": "merge_group",
                "run_attempt": 1,
                "head_branch": "gh-readonly-queue/main/pr-7-base",
                "head_sha": "a",
                "created_at": "2026-09-23T00:00:05Z",
                "conclusion": "success",
            }
        ],
        jobs={
            "70": [
                {
                    "name": "root-verification",
                    "run_id": 70,
                    "run_attempt": 1,
                    "created_at": "2026-09-23T00:00:06Z",
                    "started_at": "2026-09-23T00:00:08Z",
                    "completed_at": "2026-09-23T00:00:30Z",
                }
            ]
        },
    )
    queue_projection = queue_module.analyze(queue_snapshot)
    ci_projection = ci_module.project(ci_module.normalize(ci_fixture()))
    assessment = pressure_module.assess(queue_projection, ci_projection)
    gates = {row["gate"]: row for row in assessment["gates"]}
    assert gates["QUEUE_CONTENTION"]["status"] == "NOT_PROVEN"
    assert gates["CI_WASTE"]["status"] == "INSUFFICIENT_EVIDENCE"
    assert assessment["controlsAdmitted"] == []

    # A legacy, workflow-unqualified observation must not be interpreted as
    # evidence of low contention, and it must not authorize controls.
    unqualified = queue_module.ProviderSnapshot(
        repository=queue_snapshot.repository,
        pulls=queue_snapshot.pulls,
        timelines=queue_snapshot.timelines,
        merge_group_runs=[
            {key: value for key, value in run.items() if key != "path"}
            for run in queue_snapshot.merge_group_runs
        ],
        jobs=queue_snapshot.jobs,
    )
    unqualified_assessment = pressure_module.assess(
        queue_module.analyze(unqualified), ci_projection
    )
    unqualified_gates = {row["gate"]: row for row in unqualified_assessment["gates"]}
    assert unqualified_gates["QUEUE_CONTENTION"]["status"] == "INSUFFICIENT_EVIDENCE"
    assert unqualified_assessment["controlsAdmitted"] == []


    annotated_ci = ci_module.project(
        ci_module.normalize(
            ci_fixture(),
            economic_annotations={
                "101": ci_waste_annotation()
            },
        )
    )
    admitted = pressure_module.assess(queue_projection, annotated_ci)
    admitted_gates = {row["gate"]: row for row in admitted["gates"]}
    # A source-bound annotation is a useful hypothesis, not independent causal proof.
    assert admitted_gates["CI_WASTE"]["status"] == "INSUFFICIENT_EVIDENCE"
    assert admitted_gates["CI_WASTE"]["evidence"]["declaredWasteAttempts"] == [
        {"runId": 101, "runAttempt": 1, "headSha": "a" * 40,
         "evidenceRefs": ["fixture:attempt-1"]}
    ]
    assert admitted["controlsAdmitted"] == []


SCHEMA_DIR = ROOT / "docs" / "architecture" / "schemas"


@pytest.mark.parametrize(
    ("name", "kind", "schema_version"),
    [
        (
            "convergence-queue-observation-v1.schema.json",
            "ordivon.queue-observation-projection",
            2,
        ),
        (
            "convergence-ci-observation-v1.schema.json",
            "ordivon.ci-observation-projection",
            1,
        ),
        (
            "convergence-pressure-assessment-v1.schema.json",
            "ordivon.convergence-pressure-assessment",
            1,
        ),
    ],
)
def test_convergence_observation_schema_contracts(
    name: str, kind: str, schema_version: int
) -> None:
    value = json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))
    assert value["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert value["$id"].startswith("urn:ordivon:schema:")
    assert value["type"] == "object"
    assert value["properties"]["schemaVersion"]["const"] == schema_version
    assert value["properties"]["kind"]["const"] == kind
    assert {"schemaVersion", "kind"} <= set(value["required"])


def test_convergence_observation_r2_keeps_control_out_of_observation() -> None:
    value = json.loads(
        (ROOT / "docs" / "architecture" / "convergence-queue-lego-r1.json").read_text(
            encoding="utf-8"
        )
    )
    r2 = value["convergenceObservationR2"]
    assert r2["standing"] == "OBSERVATION_IMPLEMENTED_CONTROL_BLOCKED"
    assert r2["authorityBoundary"]["observation"] == "rebuildable non-authoritative projection"
    assert "adaptive speculation" in r2["blockedControls"]
    assert "batching/bisection" in r2["blockedControls"]
    assert "predictive cost scheduling" in r2["blockedControls"]

def test_ci_telemetry_reads_all_requested_pages_not_only_first_hundred() -> None:
    calls = []

    def fake_api(endpoint):
        calls.append(endpoint)
        if "/jobs?" in endpoint:
            return {"total_count": 0, "jobs": []}
        page = 2 if "page=2" in endpoint else 1
        start, end = (101, 102) if page == 2 else (1, 101)
        return {"workflow_runs": [
            {"id": i, "run_attempt": 2, "name": "Monorepo Required", "created_at": "2026-10-24T00:00:00Z"}
            for i in range(start, end)
        ]}

    owner = ci_module.Gh("ordivon-org/ordivon")
    owner.api = fake_api
    observed = owner.collect(limit=101, events=("pull_request",), workflow_name=None)
    assert [run["id"] for run in observed.runs] == list(range(1, 102))
    assert any("page=2" in endpoint and "/actions/runs?" in endpoint for endpoint in calls)

def test_ci_telemetry_filter_continues_after_unmatched_first_page() -> None:
    calls = []

    def fake_api(endpoint):
        calls.append(endpoint)
        if "/jobs?" in endpoint:
            return {"total_count": 0, "jobs": []}
        if "page=2" in endpoint:
            return {"workflow_runs": [
                {"id": 101, "run_attempt": 2, "name": "Monorepo Required", "created_at": "2026-10-24T00:00:00Z"}
            ]}
        return {"workflow_runs": [
            {"id": i, "run_attempt": 2, "name": "Unrelated Workflow", "created_at": "2026-10-24T00:00:00Z"}
            for i in range(1, 101)
        ]}

    owner = ci_module.Gh("ordivon-org/ordivon")
    owner.api = fake_api
    observed = owner.collect(limit=101, events=("pull_request",), workflow_name="Monorepo Required")
    assert [run["id"] for run in observed.runs] == [101]
    assert any("page=2" in endpoint and "/actions/runs?" in endpoint for endpoint in calls)

def test_ci_telemetry_collects_all_jobs_of_one_run() -> None:
    calls = []

    def fake_api(endpoint):
        calls.append(endpoint)
        if "/jobs?" not in endpoint:
            return {"workflow_runs": [
                {"id": 7, "run_attempt": 2, "name": "Monorepo Required", "created_at": "2026-10-24T00:00:00Z"}
            ]}
        page = 2 if "page=2" in endpoint else 1
        assert "/runs/7/attempts/2/jobs?" in endpoint
        ids = range(101, 102) if page == 2 else range(1, 101)
        return {"total_count": 101, "jobs": [
            {"id": i, "run_id": 7, "run_attempt": 2} for i in ids
        ]}

    owner = ci_module.Gh("ordivon-org/ordivon")
    owner.api = fake_api
    observed = owner.collect(limit=1, events=("pull_request",), workflow_name=None)
    assert [job["id"] for job in observed.jobs["7"]] == list(range(1, 102))
    assert any("page=2" in endpoint and "/jobs?" in endpoint for endpoint in calls)

@pytest.mark.parametrize("fault", ["wrong-run", "wrong-attempt", "missing-id",
                                  "duplicate", "short-page", "long-page",
                                  "changed-total", "missing-total", "bool-total"])
def test_ci_attempt_job_pages_reject_false_completeness(fault):
    owner = ci_module.Gh("o/r")

    def api(endpoint):
        if "/jobs?" not in endpoint:
            return {"workflow_runs": [{"id": 7, "run_attempt": 2}]}
        page = 2 if "page=2" in endpoint else 1
        rows = [{"id": i, "run_id": 7, "run_attempt": 2}
                for i in (range(101, 102) if page == 2 else range(1, 101))]
        payload = {"total_count": 101, "jobs": rows}
        if fault == "wrong-run":
            rows[0]["run_id"] = 8
        elif fault == "wrong-attempt":
            rows[0]["run_attempt"] = 1
        elif fault == "missing-id":
            rows[0].pop("id")
        elif fault == "duplicate" and page == 2:
            rows[0]["id"] = 1
        elif fault == "short-page" and page == 1:
            rows.pop()
        elif fault == "long-page" and page == 1:
            rows.append({"id": 102, "run_id": 7, "run_attempt": 2})
        elif fault == "changed-total" and page == 2:
            payload["total_count"] = 102
        elif fault == "missing-total":
            payload.pop("total_count")
        elif fault == "bool-total":
            payload["total_count"] = True
        return payload

    owner.api = api
    with pytest.raises(ValueError):
        owner.collect(limit=1, events=("push",), workflow_name=None)

@pytest.mark.parametrize("start,end,wanted", [
    ("2026-11-26T00:00:05Z", "2026-11-26T00:00:01Z", None),
    ("2026-11-26T00:00:00", "2026-11-26T00:00:01Z", None),
    ("invalid", "2026-11-26T00:00:01Z", None),
    ("2026-11-26T08:00:00+08:00", "2026-11-26T00:00:00Z", 0.0),
    ("2026-11-26T08:00:00+08:00", "2026-11-26T00:00:03Z", 3.0),
])
def test_ci_duration_preserves_unknown_and_real_zero(start, end, wanted):
    assert ci_module.seconds(start, end) == wanted

@pytest.mark.parametrize("fault", ["foreign", "wrong-attempt", "duplicate",
                                  "missing-run-jobs", "extra-run-jobs"])
def test_ci_saved_snapshot_rejects_unqualified_job_identity(fault):
    snapshot = ci_fixture()
    if fault == "foreign":
        snapshot.jobs["101"][0]["run_id"] = 102
    elif fault == "wrong-attempt":
        snapshot.jobs["101"][0]["run_attempt"] = 2
    elif fault == "duplicate":
        snapshot.jobs["101"].append(dict(snapshot.jobs["101"][0]))
    elif fault == "missing-run-jobs":
        snapshot.jobs.pop("101")
    else:
        snapshot.jobs["999"] = []
    with pytest.raises(ValueError):
        ci_module.normalize(snapshot)

def test_ci_total_execution_is_not_aggregate_job_duration():
    snapshot = ci_fixture()
    snapshot.jobs["101"].append({
        "id": 1003, "run_id": 101, "run_attempt": 1,
        "name": "owner-shard-0", "status": "completed", "conclusion": "success",
        "started_at": "2026-09-23T00:00:10Z",
        "completed_at": "2026-09-23T00:00:40Z",
    })
    result = ci_module.project(ci_module.normalize(snapshot))
    metrics = result["metrics"]
    assert metrics["rootVerificationExecutionSeconds"]["max"] == 50
    assert metrics["observedAttemptJobExecutionSeconds"]["max"] == 80
    assert metrics["observedAttemptJobExecutionSeconds"]["count"] == 2
    assert metrics["jobsWithoutMeasuredExecutionSeconds"] == 0
    assert result["coverage"]["attemptScope"] == "OBSERVED_ATTEMPT_ONLY"
    snapshot.jobs["101"][-1]["completed_at"] = None
    metrics = ci_module.project(ci_module.normalize(snapshot))["metrics"]
    assert metrics["observedAttemptJobExecutionSeconds"]["count"] == 1
    assert metrics["jobsWithoutMeasuredExecutionSeconds"] == 1

@pytest.mark.parametrize("field,replacement", [
    ("runId", 102), ("attempt", 2), ("attempt", True),
    ("headSha", "b" * 40), ("event", "push"),
    ("providerConclusion", "success"), ("evidenceRefs", []),
])
def test_ci_economic_annotation_must_bind_observed_attempt(field, replacement):
    annotation = ci_waste_annotation()
    annotation[field] = replacement
    with pytest.raises(ValueError):
        ci_module.normalize(ci_fixture(), economic_annotations={"101": annotation})

def test_ci_economic_annotation_cannot_follow_run_id_across_rerun():
    snapshot = ci_fixture()
    snapshot.runs[0]["run_attempt"] = 2
    snapshot.jobs["101"][0]["run_attempt"] = 2
    with pytest.raises(ValueError):
        ci_module.normalize(snapshot, economic_annotations={"101": ci_waste_annotation()})

@pytest.mark.parametrize("identities", [[(51, 1)], [(51, None)], [(51, 1), ("51", 1)],
                                        [(True, 1)], [(0, 1)], [(51, True)]])
def test_pressure_free_text_never_proves_waste(identities):
    rows = [{"runId": run, "runAttempt": attempt, "status": "completed",
             "economicOutcome": "AVOIDABLE_WASTE", "economicReason": "free text"}
            for run, attempt in identities]
    result = pressure_module.assess({}, {
        "metrics": {"runs": len(rows), "explicitAvoidableWasteRuns": len(rows),
                    "unclassifiedTerminalRuns": 0},
        "runs": rows,
    })
    assert next(g for g in result["gates"] if g["gate"] == "CI_WASTE")["status"] == "INSUFFICIENT_EVIDENCE"
    assert result["controlsAdmitted"] == []

def test_ci_annotation_survives_projection_and_matches_existing_schema():
    import jsonschema
    annotation = ci_waste_annotation()
    result = ci_module.project(ci_module.normalize(ci_fixture(),
        economic_annotations={"101": annotation}))
    row = next(r for r in result["runs"] if r["runId"] == 101)
    assert row["economicAnnotation"] == annotation
    assert row["economicAnnotation"] is not annotation
    schema = json.loads((SCHEMA_DIR / "convergence-ci-observation-v1.schema.json").read_text())
    jsonschema.validate(result, schema)
    annotation_schema = json.loads((SCHEMA_DIR / "convergence-ci-economic-annotation-v1.schema.json").read_text())
    jsonschema.validate({"101": row["economicAnnotation"]}, annotation_schema,
                        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)

@pytest.mark.parametrize("field,value", [("runId", 102), ("runAttempt", 2),
    ("headSha", "b" * 40), ("conclusion", "success"), ("economicReason", "altered"),
    ("economicOutcome", "DUPLICATED")])
def test_pressure_revalidates_annotation_at_consumer_boundary(field, value):
    result = ci_module.project(ci_module.normalize(ci_fixture(),
        economic_annotations={"101": ci_waste_annotation()}))
    row = next(r for r in result["runs"] if r["runId"] == 101)
    row[field] = value
    assessment = pressure_module.assess({}, result)
    gate = next(g for g in assessment["gates"] if g["gate"] == "CI_WASTE")
    assert gate["status"] == "INSUFFICIENT_EVIDENCE"
    assert not gate["evidence"].get("declaredWasteAttempts")
    assert not assessment["controlsAdmitted"]

def test_pressure_actual_projection_matches_existing_schema():
    import jsonschema
    schema = json.loads((SCHEMA_DIR / "convergence-pressure-assessment-v1.schema.json").read_text())
    jsonschema.validate(pressure_module.assess({}), schema)

def phase_fixture():
    snapshot = ci_fixture()
    snapshot.runs[0]["path"] = ".github/workflows/ci.yml"
    job = {
        "id": 1003, "run_id": 101, "run_attempt": 1,
        "name": "owner-shard-0", "status": "completed", "conclusion": "success",
        "created_at": "2026-09-23T00:00:00Z",
        "started_at": "2026-09-23T00:00:10Z",
        "completed_at": "2026-09-23T00:01:10Z",
        "steps": [],
    }
    for number, name, start, end in (
        (3, "Setup root verification", "00:00:15", "00:00:30"),
        (5, "Preinstall selected Owner tools with native mise", "00:00:30", "00:00:35"),
        (7, "Verify affected owners", "00:00:40", "00:01:00"),
    ):
        job["steps"].append({"number": number, "name": name, "status": "completed",
            "conclusion": "success", "started_at": "2026-09-23T" + start + "Z",
            "completed_at": "2026-09-23T" + end + "Z"})
    snapshot.jobs["101"].append(job)
    return snapshot, job

def phase_result(snapshot):
    projection = ci_module.project(ci_module.normalize(snapshot))
    return projection["metrics"]["ownerShardPhaseObservation"]

def test_owner_phase_native_interval_partition_and_scope():
    snapshot, job = phase_fixture()
    result = phase_result(snapshot)
    assert result["observedJobs"] == 1
    assert result["qualifiedJobs"] == 1
    row = result["rows"][0]
    assert (row["runId"], row["runAttempt"], row["jobId"]) == (101, 1, 1003)
    assert row["standing"] == "QUALIFIED_NAMED_INTERVALS"
    assert row["runnerWaitSeconds"] == 10
    assert row["jobSeconds"] == 60
    assert row["beforeVerifySeconds"] == 30
    assert row["verifyStepSeconds"] == 20
    assert row["afterVerifySeconds"] == 10
    assert row["rootSetupSeconds"] == 15
    assert row["ownerToolInstallSeconds"] == 5
    assert result["summary"]["verifyStepSeconds"]["mean"] == 20
    assert result["summary"]["verifyStepSeconds"]["count"] == 1
    job["steps"].reverse()
    assert phase_result(snapshot) == result
    # Name lookalikes in a different workflow cannot enter the cohort.
    snapshot.runs[0]["path"] = ".github/workflows/unrelated.yml"
    assert phase_result(snapshot)["observedJobs"] == 0

@pytest.mark.parametrize("fault", ["missing", "duplicate", "overlap", "outside",
    "reverse", "naive", "skipped", "pending", "step-alias", "nonterminal",
    "wrong-order", "missing-number"])
def test_owner_phase_invalid_anchors_preserve_unknown(fault):
    snapshot, job = phase_fixture()
    root, install, verify = job["steps"]
    if fault == "missing":
        job["steps"].pop()
    elif fault == "duplicate":
        job["steps"].append({**verify, "number": 9})
    elif fault == "overlap":
        install["completed_at"] = "2026-09-23T00:00:45Z"
    elif fault == "outside":
        verify["completed_at"] = "2026-09-23T00:01:11Z"
    elif fault == "reverse":
        verify["completed_at"] = "2026-09-23T00:00:39Z"
    elif fault == "naive":
        verify["started_at"] = "2026-09-23T00:00:40"
    elif fault == "skipped":
        verify["conclusion"] = "skipped"
    elif fault == "pending":
        verify["status"] = "in_progress"
    elif fault == "step-alias":
        verify["number"] = True
    elif fault == "nonterminal":
        job["status"] = "in_progress"
    elif fault == "wrong-order":
        root["number"] = 8
    elif fault == "missing-number":
        install.pop("number")
    result = phase_result(snapshot)
    assert result["observedJobs"] == 1
    assert result["qualifiedJobs"] == 0
    row = result["rows"][0]
    assert row["standing"] == "UNKNOWN"
    assert all(row[k] is None for k in ("beforeVerifySeconds", "verifyStepSeconds",
        "afterVerifySeconds", "rootSetupSeconds", "ownerToolInstallSeconds"))
    assert result["summary"]["verifyStepSeconds"]["count"] == 0

def test_owner_phase_zero_and_timezone_equivalent_intervals():
    snapshot, job = phase_fixture()
    verify = job["steps"][-1]
    verify["completed_at"] = "2026-09-23T08:00:40+08:00"
    row = phase_result(snapshot)["rows"][0]
    assert row["standing"] == "QUALIFIED_NAMED_INTERVALS"
    assert row["verifyStepSeconds"] == 0
    assert row["beforeVerifySeconds"] + row["verifyStepSeconds"] + row["afterVerifySeconds"] == row["jobSeconds"]

def test_owner_phase_finite_interval_grid_conserves_all_costs():
    from datetime import datetime, timedelta, timezone
    from itertools import product
    import jsonschema

    # Exhaustive small boundary grid, not a claim of unbounded proof.
    origin = datetime(2026, 9, 23, tzinfo=timezone.utc)
    def stamp(offset, zone=timezone.utc):
        return (origin + timedelta(seconds=offset)).astimezone(zone).isoformat()
    zones = (timezone.utc, timezone(timedelta(hours=8)))
    for setup, install, verify, gap in product((0, 1, 9), repeat=4):
        snapshot, job = phase_fixture()
        root, tools, body = job["steps"]
        endpoints = [(0, setup), (setup+gap, setup+gap+install),
                     (setup+install+2*gap, setup+install+2*gap+verify)]
        for step, (start, end) in zip((root, tools, body), endpoints):
            step["started_at"] = stamp(start, zones[0])
            step["completed_at"] = stamp(end, zones[1])
        job["created_at"] = stamp(-1)
        job["started_at"] = stamp(0)
        job["completed_at"] = stamp(endpoints[-1][1]+gap)
        row = phase_result(snapshot)["rows"][0]
        assert row["standing"] == "QUALIFIED_NAMED_INTERVALS"
        assert (row["rootSetupSeconds"], row["ownerToolInstallSeconds"],
                row["verifyStepSeconds"]) == (setup, install, verify)
        assert row["beforeVerifySeconds"] == setup+install+2*gap
        assert row["afterVerifySeconds"] == gap
        assert row["jobSeconds"] == setup+install+verify+3*gap
        assert row["runnerWaitSeconds"] == 1
    schema = json.loads((SCHEMA_DIR / "convergence-ci-observation-v1.schema.json").read_text())
    jsonschema.validate(ci_module.project(ci_module.normalize(snapshot)), schema)
