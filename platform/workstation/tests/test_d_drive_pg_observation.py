"""Read only the existing pressure observation and scoped PgSettlement page."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parents[1] / "workstation/providers/d_drive_compact/materialize.py"


@pytest.fixture(scope="module")
def inspect_pg():
    spec = importlib.util.spec_from_file_location("compact_materialize", CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.pg_blockers


def observations(**counts):
    signal = {
        "backend": "postgresql", "writerEpoch": "a" * 64,
        "storageCarrier": {"path": "/store", "device": 12, "inode": 30},
        "jobsTotal": 0, "activeReservations": 0, "heldReservations": 0,
        "unfinishedTransitionAttempts": 0, **counts,
    }
    return {
        "pressure": {
            "schemaVersion": 1, "kind": "ordivon.runtime-storage-pressure-observation",
            "observedAtMs": 19, "decision": {"registrySignal": signal},
            "state": {"schemaVersion": 1, "registrySignal": signal, "lastObservedAtMs": 19},
        },
        "jobList": {"jobs": [], "nextCursor": None},
    }


def test_readonly_cli_never_grants_maintenance_for_zero_or_unknown(tmp_path):
    bad_state = observations()
    bad_state["pressure"]["state"]["schemaVersion"] = 2
    for raw, expected_rc in [(json.dumps(observations()), 0), (json.dumps(bad_state), 2),
                             ('{}', 2), ('{"pressure":null,"pressure":{}}', 2), ('{', 2)]:
        run = subprocess.run([sys.executable, "-IB", str(CLI), "pg-blockers"],
                             input=raw, capture_output=True, text=True, cwd=tmp_path, timeout=10)
        assert run.returncode == expected_rc, run.stderr
        report = json.loads(run.stdout)
        assert report["compactAuthorized"] is False
        assert report["standing"] == "INCOMPLETE" and report["gaps"]
        assert "ready" not in run.stdout.lower()
        assert list(tmp_path.iterdir()) == []
        if expected_rc == 0:
            assert report["pressure"]["writerEpoch"] == "a" * 64
            assert report["scope"] == "principal_page_only"
            assert report["sharedCut"] == dict.fromkeys(["runtimeId", "pgSchema", "writerEpoch", "principal"])
    assert "invalidJson" in report["invalidEvidence"]


@pytest.mark.parametrize("field", ["activeReservations", "heldReservations",
                                   "unfinishedTransitionAttempts", "jobsTotal"])
def test_missing_or_invalid_is_not_zero(inspect_pg, field):
    for bad in [False, None, -1, "0", 0.0, 2**64, ...]:
        value = observations(**{field: bad})
        if bad is ...:
            del value["pressure"]["decision"]["registrySignal"][field]
        report = inspect_pg(value)
        assert f"pressure.{field}" in report["invalidEvidence"]
        assert report["compactAuthorized"] is False
    report = inspect_pg(observations(**{field: 1}))
    assert (field in report["blockers"]) == (field != "jobsTotal")


@pytest.mark.parametrize("terminal,recovery,delivery,expected", [
    (False, False, "in_progress", ["nonterminal"]),
    (False, True, "in_progress", ["nonterminal", "recoveryRequired"]),
    (True, True, "reconciliation_required", ["recoveryRequired", "reconciliation_required"]),
    (True, False, "unknown", ["unknown"]),
    (True, False, "reconciliation_required", ["reconciliation_required"]),
    (True, False, "committed", []),
])
def test_consume_pg_settlement_without_rederiving_from_summary(
        inspect_pg, terminal, recovery, delivery, expected):
    value = observations(jobsTotal=1)
    cursor = {"jobId": "job-one", "createdAtMs": 17}
    value["jobList"] = {"jobs": [{
        **cursor, "status": "succeeded", "executionTerminal": terminal,
        "recoveryRequired": recovery, "deliveryDisposition": delivery,
    }], "nextCursor": cursor}
    report = inspect_pg(value)
    assert report["jobBlockers"].get("jobList.jobs[0]", []) == expected
    assert report["compactAuthorized"] is False
    assert "job.list.morePages" in report["gaps"]
    assert report["nextCursorRef"] == "jobList.nextCursor"
    assert report["standing"] == ("BLOCKED" if expected else "INCOMPLETE")


def test_incompatible_observations_have_no_shared_cut(inspect_pg):
    value = observations()
    value["jobList"]["schemaVersion"] = 2
    value["pressure"]["state"]["registrySignal"] = {
        **value["pressure"]["decision"]["registrySignal"], "writerEpoch": "b" * 64,
    }
    gaps = inspect_pg(value)["invalidEvidence"]
    assert "pressure.signalMismatch" in gaps and "job.list.schema" in gaps
    value = observations()
    value["jobList"] = {"jobs": [{"jobId": "job-one", "executionTerminal": 1}],
                        "nextCursor": {"jobId": "other", "createdAtMs": 18}}
    report = inspect_pg(value)
    gaps = report["invalidEvidence"]
    assert "job.list.rows[0]" in gaps and "job.list.nextCursor" in gaps
    assert "sameRuntimeSchemaEpochPrincipal" in report["gaps"]


def test_report_indexes_evidence_without_echoing_jobs_paths_or_credentials(inspect_pg):
    value = observations(heldReservations=1)
    cursor = {"jobId": "private-id", "createdAtMs": 5}
    value["jobList"] = {"jobs": [{
        **cursor, "executionTerminal": True, "recoveryRequired": False,
        "deliveryDisposition": "unknown", "clientRequestId": "private-request",
        "authorization": "private-auth",
    }], "nextCursor": cursor}
    value["pressure"]["decision"]["registrySignal"]["storageCarrier"]["path"] = "/private-location"
    report = inspect_pg(value)
    assert "private-" not in json.dumps(report)
    assert report["jobBlockers"] == {"jobList.jobs[0]": ["unknown"]}
    assert report["nextCursorRef"] == "jobList.nextCursor"
    assert report["compactAuthorized"] is False


@pytest.mark.parametrize("bad", ["schema", "epoch", "count"])
def test_discard_only_the_invalid_observation(inspect_pg, bad):
    value = observations(activeReservations=1, jobsTotal=1)
    assert inspect_pg(value)["blockers"] == {"activeReservations": 1}
    state = value["pressure"]["state"]
    if bad == "schema":
        state["schemaVersion"] = 2
    elif bad == "epoch":
        state["registrySignal"] = {**state["registrySignal"], "writerEpoch": "b" * 64}
    else:
        del state["registrySignal"]["heldReservations"]
    report = inspect_pg(value)
    assert report["invalidEvidence"] and not report["pressure"] and not report["blockers"]
    assert report["standing"] == "INCOMPLETE"
    value["jobList"]["jobs"] = [{"jobId": "job", "executionTerminal": True,
                                "deliveryDisposition": "unknown", "recoveryRequired": False}]
    report = inspect_pg(value)
    assert report["standing"] == "BLOCKED" and not report["blockers"]
    assert report["jobBlockers"] == {"jobList.jobs[0]": ["unknown"]}


def test_nonfinite_numbers_are_invalid_even_outside_the_projection():
    raw = json.dumps(observations(activeReservations=1))[:-1]
    for number in ("NaN", "Infinity", "-Infinity", "1e9999"):
        run = subprocess.run([sys.executable, "-IB", str(CLI), "pg-blockers"],
                             input=raw + ', "extra": ' + number + '}',
                             capture_output=True, text=True, timeout=10)
        assert run.returncode == 2
        report = json.loads(run.stdout)
        assert "invalidJson" in report["invalidEvidence"] and number not in run.stdout
        assert report["standing"] == "INCOMPLETE" and not report["blockers"]


def test_invalid_page_cannot_mask_or_add_a_registry_blocker(inspect_pg):
    value = observations(heldReservations=1)
    value["jobList"]["jobs"] = [{"jobId": "job", "executionTerminal": False,
                                "deliveryDisposition": "in_progress", "recoveryRequired": False}]
    value["jobList"]["nextCursor"] = {"jobId": "other", "createdAtMs": 35}
    report = inspect_pg(value)
    assert report["invalidEvidence"] == ["job.list.nextCursor"]
    assert report["blockers"] == {"heldReservations": 1} and not report["jobBlockers"]

@pytest.mark.parametrize("field", ["unresolvedJobs", "heldWorkspaceClaims"])
def test_global_pg_roots_block_even_without_principal_jobs(inspect_pg, field):
    # A claim can exist with no Job, and a queued Job can have no reservation.
    report = inspect_pg(observations(jobsTotal=1, **({"unresolvedJobs": 0, "heldWorkspaceClaims": 0} | {field: 1})))
    assert report["standing"] == "BLOCKED"
    assert report["blockers"][field] == 1
    assert report["compactAuthorized"] is False
    assert "admissionClosure" in report["gaps"]


def test_global_root_observation_never_promotes_zero_to_maintenance_permission(inspect_pg):
    report = inspect_pg(observations(unresolvedJobs=0, heldWorkspaceClaims=0))
    assert report["standing"] == "INCOMPLETE"
    assert report["compactAuthorized"] is False
    assert "globalSettlementCensus" in report["gaps"]
    assert "admissionClosure" in report["gaps"]
    assert "globalPendingJobsAndClaims" not in report["gaps"]
    previous = inspect_pg(observations(heldReservations=1))
    assert previous["blockers"] == {"heldReservations": 1}
    assert "globalPendingJobsAndClaims" in previous["gaps"]
    assert previous["compactAuthorized"] is False


@pytest.mark.parametrize("counts", [
    {"unresolvedJobs": 1}, {"heldWorkspaceClaims": 1},
    {"unresolvedJobs": True, "heldWorkspaceClaims": 0},
    {"unresolvedJobs": 0, "heldWorkspaceClaims": -1},
    {"unresolvedJobs": 1, "heldWorkspaceClaims": 0},
])
def test_partial_or_invalid_global_roots_are_not_zero(inspect_pg, counts):
    report = inspect_pg(observations(**counts))
    assert report["invalidEvidence"]
    assert not report["pressure"]
    assert report["compactAuthorized"] is False

def test_native_global_protected_job_blocks_even_when_unresolved_count_is_zero(inspect_pg):
    result = inspect_pg(observations(jobsTotal=1, unresolvedJobs=0,
                                     heldWorkspaceClaims=0, protectedJobs=1))
    assert result["standing"] == "BLOCKED"
    assert result["blockers"] == {"protectedJobs": 1}
    assert result["compactAuthorized"] is False
    assert "globalWorkspaceProtectionRoots" not in result["gaps"]
    assert "globalSettlementCensus" in result["gaps"]
    assert "admissionClosure" in result["gaps"]


@pytest.mark.parametrize("counts", [
    {"protectedJobs": 0},
    {"jobsTotal": 1, "unresolvedJobs": 1, "heldWorkspaceClaims": 0, "protectedJobs": 0},
    {"jobsTotal": 1, "unresolvedJobs": 0, "heldWorkspaceClaims": 0, "protectedJobs": 2},
    {"jobsTotal": 1, "unresolvedJobs": 0, "heldWorkspaceClaims": 0, "protectedJobs": True},
])
def test_invalid_global_protected_job_count_never_grants_maintenance(inspect_pg, counts):
    result = inspect_pg(observations(**counts))
    assert "pressure.protectedJobs" in result["invalidEvidence"]
    assert not result["pressure"]
    assert result["compactAuthorized"] is False
