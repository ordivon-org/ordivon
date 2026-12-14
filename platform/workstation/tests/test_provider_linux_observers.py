import importlib.util
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, relative):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


S = load_module(
    "linux_service_observer",
    "workstation/providers/linux_service_observer.py",
)


def test_service_observer_has_fixed_allowlist_and_no_mutation(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout="active\n", stderr="", returncode=0)

    monkeypatch.setattr(S.subprocess, "run", fake_run)
    result = S.probe_control_plane()
    assert result["healthy"] is True
    assert result["mutationAttempted"] is False
    assert set(result["units"]) == set(S.CONTROL_PLANE_UNITS)
    assert all(call[:2] == ["/usr/bin/systemctl", "is-active"] for call in calls)


def test_service_observer_exposes_failed_observation_and_recovers(monkeypatch):
    # A failed observation is not a native inactive service.
    def unavailable(argv, **kwargs):
        return SimpleNamespace(stdout="", stderr="bus unavailable", returncode=1)
    monkeypatch.setattr(S.subprocess, "run", unavailable)
    result = S.probe_control_plane()
    assert result["healthy"] is False
    assert result["standing"] == "UNOBSERVED"
    assert all(o["reason"] == "QUERY_FAILED" and o["exitCode"] == 1
               for o in result["observations"].values())
    assert all(o["nextAction"] == "REOBSERVE_UNIT" for o in result["observations"].values())
    monkeypatch.setattr(S.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(stdout="active\n", stderr="", returncode=0))
    recovered = S.probe_control_plane()
    assert recovered["standing"] == "HEALTHY"
    assert recovered["healthy"] is True


def test_service_observer_distinguishes_inactive_timeout_and_malformed(monkeypatch):
    import subprocess
    scenarios = [
        (SimpleNamespace(stdout="inactive\n", stderr="", returncode=3), "UNHEALTHY", "OBSERVED_NONACTIVE"),
        (SimpleNamespace(stdout="active\n", stderr="", returncode=1), "UNOBSERVED", "QUERY_FAILED"),
        (SimpleNamespace(stdout="unrecognized\n", stderr="", returncode=0), "UNOBSERVED", "UNRECOGNIZED_STATE"),
        (SimpleNamespace(stdout="unknown\n", stderr="", returncode=4), "UNOBSERVED", "UNIT_STATE_UNAVAILABLE"),
        (subprocess.TimeoutExpired(["systemctl"], 10), "UNOBSERVED", "QUERY_TIMEOUT"),
        (FileNotFoundError(), "UNOBSERVED", "QUERY_OS_ERROR"),
    ]
    for outcome, standing, reason in scenarios:
        def fake_run(*args, **kwargs):
            assert kwargs["timeout"] == 10
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        monkeypatch.setattr(S.subprocess, "run", fake_run)
        result = S.probe_control_plane()
        assert result["standing"] == standing
        assert result["healthy"] is False
        assert all(o["reason"] == reason for o in result["observations"].values())
