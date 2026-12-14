from datetime import datetime, timedelta, timezone
from pathlib import Path
from subprocess import CompletedProcess
import json
import sys

import pytest
from hypothesis import given, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "providers/gluetun"))
from historical_observation import JOBS, PairedSample, PairedSeries, path_compliance
from quality_history import decision

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = START + timedelta(minutes=10)


def lane(durations):
    return PairedSeries((), tuple(PairedSample(START.timestamp() + i * 30, 1, d)
                                  for i, d in enumerate(durations)))


@given(st.lists(st.floats(min_value=0, max_value=1.5), min_size=20, max_size=20))
def test_healthy_trace_and_single_late_spike(durations):
    same = dict.fromkeys(JOBS, lane(durations[:-1] + [4]))
    assert path_compliance(same, START, END, 1500) is True


def test_gray_failure_and_missing_lane():
    observations = {JOBS[0]: lane([4] * 20)}
    assert path_compliance(observations, START, END, 1500) is False
    result = decision(active_healthy=True, underlay_reachable=True, evidence=[],
                      performance_ok=False, now=END)
    assert result["decision"] == "HOLD_DEGRADED" and result["trialCountry"] is None
    observations[JOBS[0]] = lane([1] * 20)
    assert path_compliance(observations, START, END, 1500) is None


def test_gap_and_recovery():
    broken = lane([4] * 20)
    broken = PairedSeries((), broken.samples[:5] + broken.samples[8:])
    assert path_compliance(dict.fromkeys(JOBS, broken), START, END, 1500) is None
    recovered = lane([4] * 7 + [1] * 13)
    assert path_compliance(dict.fromkeys(JOBS, recovered), START, END, 1500) is True


@given(st.integers(min_value=0, max_value=19))
def test_one_spike_anywhere_never_confirms_degradation(index):
    durations = [1] * 20
    durations[index] = 5
    assert path_compliance(dict.fromkeys(JOBS, lane(durations)), START, END, 1500) is not False


def test_failed_scrapes_are_bad_without_a_duration():
    failed = lane([1] * 20)
    failed = PairedSeries((), tuple(
        PairedSample(sample.timestamp, 0, float("nan")) for sample in failed.samples
    ))
    assert path_compliance({JOBS[0]: failed}, START, END, 1500) is False
    invalid = lane([1] * 19 + [float("nan")])
    assert path_compliance(dict.fromkeys(JOBS, invalid), START, END, 1500) is None


@given(st.integers(min_value=1, max_value=18))
def test_replayed_scrape_never_confirms_coverage(index):
    valid = lane([1] * 20)
    replay = PairedSeries(valid.labels, valid.samples[:index] + valid.samples[index - 1:])
    assert path_compliance(dict.fromkeys(JOBS, replay), START, END, 1500) is None


@pytest.mark.parametrize(("outcomes", "durations", "expected", "replay"), [
    pytest.param([0] * 20, [None] * 20, False, False, id="independent-failures-without-duration"),
    pytest.param([1] * 4 + [0] * 16, [.1] * 4 + [None] * 16, False, False, id="loss-after-good"),
    pytest.param([0] * 4 + [1] * 16, [None] * 4 + [.1] * 16, True, False, id="recovery-after-loss"),
    pytest.param([1] * 20, [.1] * 19 + [None], None, False, id="untimed-success"),
    pytest.param([1] * 20, [.1] * 19 + [4], True, False, id="single-spike"),
    pytest.param([1] * 20, [4] * 20, False, False, id="sustained-slow-success"),
    pytest.param([0] * 20, [None] * 20, None, True, id="one-failure-replayed"),
])
def test_working_session_report_from_native_rows(monkeypatch, outcomes, durations, expected, replay):
    import observe_active
    import quality_history as history

    def native_read(argv, **kwargs):
        if argv[:2] == ["/usr/bin/podman", "exec"]:
            server = {"vpn": "wireguard", "country": "Japan", "ips": ["192.0.2.1"]}
            return CompletedProcess(argv, 0, json.dumps({"surfshark": {"servers": [server]}}))
        if argv[0] == "/usr/bin/journalctl":
            since = datetime.now(timezone.utc) - timedelta(hours=1)
            line = since.strftime("%Y-%m-%dT%H:%M:%SZ") + " [wireguard] Connecting to 192.0.2.1:443"
            return CompletedProcess(argv, 0, line)
        raise AssertionError(f"Unexpected external operation: {argv[0]}")

    def query(metric, start, end):
        rows = []
        for job in JOBS:
            success = metric == "probe_success"
            values = outcomes if success else durations
            if job != JOBS[0]:
                values = [1 if success else .1] * 20
            samples = [[start.timestamp() + 30 * i, str(value)]
                       for i, value in enumerate(values) if value is not None]
            if job == JOBS[0] and replay:
                samples = samples[:1] * len(samples)
            if samples:
                rows.append({"metric": {"__name__": metric, "job": job, "instance": job},
                             "values": samples})
        return rows

    monkeypatch.setattr(history.subprocess, "run", native_read)
    monkeypatch.setattr(history, "http_query", query)
    monkeypatch.setattr(history, "recent_failure_witness", lambda now: False)
    monkeypatch.setattr(observe_active, "observe", lambda: {
        "standing": "QUALIFIED_ACTIVE_SAMPLE", "currentCatalogCountry": "Japan",
    })
    report = history.observe(hours=1)
    plan = report["recommended"]
    assert plan["performanceCompliant"] is expected
    assert plan["decision"] == ("HOLD_DEGRADED" if expected is False else "HOLD_WORKING_ACTIVE")
    assert plan["trialCountry"] is None
