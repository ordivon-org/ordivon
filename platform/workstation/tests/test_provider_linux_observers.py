import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, relative):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = load_module(
    "runtime_control_provider",
    "workstation/providers/runtime_control_provider.py",
)
S = load_module(
    "linux_service_observer",
    "workstation/providers/linux_service_observer.py",
)


def test_runtime_control_provider_uses_exact_read_only_commands(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == R.RUNTIME_STATUS:
            return SimpleNamespace(stdout=json.dumps({"status": "healthy"}), stderr="", returncode=0)
        return SimpleNamespace(
            stdout=json.dumps({"integrityCheck": "ok", "violationCount": 0}),
            stderr="",
            returncode=0,
        )

    monkeypatch.setattr(R.subprocess, "run", fake_run)
    status = R.status()
    assert status["healthy"] is True
    assert status["mutationAttempted"] is False
    assert calls == [
        [R.RUNTIME_STATUS, "--health", "--json"],
        [
            R.RUNTIME_DOCTOR,
            "inspect",
            "--database",
            R.REGISTRY_DB,
            "--store-root",
            R.STORE_ROOT,
            "--pretty",
        ],
    ]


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
