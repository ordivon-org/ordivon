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
