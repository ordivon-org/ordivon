from __future__ import annotations

import importlib.util
import json
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools/update_candidate_report.py"
spec = importlib.util.spec_from_file_location("update_candidate_report", MODULE_PATH)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_native_read_only_command_set_and_explicit_unknowns():
    calls = []

    def probe(command, *, cwd, timeout):
        calls.append(command)
        if command[0] == "checkupdates":
            return {"returncode": 0, "stdout": "curl 8.1 -> 8.2\n"}
        if command[0] == "mise":
            return {
                "returncode": 0,
                "stdout": '{"node": {"requested":"26", "current":"26.1", "latest":"26.2"}}',
            }
        return {"returncode": 0, "stdout": ""}

    result = module.collect("/tmp", probe=probe)
    assert calls == [
        ["checkupdates", "--nocolor"],
        ["mise", "outdated", "--json"],
        ["podman", "auto-update", "--dry-run", "--format", "json"],
    ]
    assert result["checks"]["arch"]["items"][0]["package"] == "curl"
    assert result["checks"]["mise"]["items"][0]["latest"] == "26.2"
    assert result["checks"]["podman"]["state"] == "no_eligible_containers"
    assert result["effects"]["containersRestarted"] == 0


def test_checkupdates_empty_and_failure_have_different_meanings():
    assert module.normalize_arch({"returncode": 2, "stdout": ""})["state"] == "current"
    assert module.normalize_arch({"returncode": 1, "stdout": ""})["state"] == "unknown"
    assert module.normalize_mise({"returncode": 1, "stdout": ""})["state"] == "unknown"
    assert module.normalize_podman({"returncode": 1, "stdout": ""})["state"] == "unknown"
    assert module.normalize_mise({"returncode": 0, "stdout": "INVALID"})["state"] == "unknown"
    assert module.normalize_podman({"returncode": 0, "stdout": "{}"})["state"] == "unknown"


def test_run_probe_does_not_try_to_fix_missing_tools(monkeypatch):
    monkeypatch.setattr(module.shutil, "which", lambda _: None)
    monkeypatch.setattr(
        module.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should never execute")),
    )
    assert module.run_probe(["unknown"], cwd="/tmp", timeout=1)["state"] == "missing"


def test_atomic_output_is_private_and_contains_no_automatic_effects(tmp_path):
    report = {
        "schemaVersion": 1,
        "checks": {"arch": {"state": "current", "items": []}},
        "effects": {"packagesUpgraded": 0, "containersRestarted": 0},
    }
    path = tmp_path / "evidence/current.json"
    module.store(report, path)
    assert json.loads(path.read_text()) == report
    assert path.stat().st_mode & 0o777 == 0o600
    assert not list(path.parent.glob(".update-candidates-*"))
