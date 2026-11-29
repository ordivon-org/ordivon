from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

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
