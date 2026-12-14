from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from scripts import agent_automation_release as release
from scripts import temporal_agent_automation_deploy as deploy


def test_worker_release_checks_every_declared_dependency_and_environment(tmp_path):
    root = tmp_path
    config = root / "config"
    config.mkdir()
    freeze = config / deploy.REQUIREMENTS.name
    freeze.write_bytes(deploy.REQUIREMENTS.read_bytes())
    exact = deploy.expected_runtime_versions(freeze)

    def observed(values):
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(values), stderr="")

    accepted = rejected = 0
    with patch.object(release, "run") as invoke:
        for states in itertools.product(("exact", "missing", "wrong"), repeat=len(exact)):
            values = {
                key: value if state == "exact" else "invalid"
                for (key, value), state in zip(exact.items(), states)
                if state != "missing"
            }
            invoke.return_value = observed(values)
            if all(state == "exact" for state in states):
                release.require_worker_runtime_importable(root)
                accepted += 1
            else:
                with pytest.raises(release.ReleaseError, match="versions differ"):
                    release.require_worker_runtime_importable(root)
                rejected += 1
        invoke.return_value = observed({**exact, "undeclared": "1"})
        with pytest.raises(release.ReleaseError, match="versions differ"):
            release.require_worker_runtime_importable(root)
    assert (accepted, rejected) == (1, 3 ** len(exact) - 1)


def test_worker_uses_mcp_native_transport_not_legacy_httpx():
    exact = deploy.expected_runtime_versions()
    assert "mcp" in exact
    assert "httpx2" in exact
    assert "httpx" not in exact


def test_real_process_binding_distinguishes_venv_from_same_executable():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
    try:
        import time
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                first = (Path("/proc") / str(child.pid) / "cmdline").read_bytes().split(b"\0")[0]
            except OSError:
                first = b""
            if first.decode(errors="replace") == sys.executable:
                break
            time.sleep(.01)
        else:
            raise AssertionError("fixture process did not start")
        native = (child.pid, "fixture-invocation")
        with patch.object(deploy, "worker_invocation", return_value=native):
            with patch.object(deploy, "VENV_PY", Path(sys.executable)):
                bound = deploy.worker_runtime_binding()
                assert bound["kind"] == "bound" and bound["pid"] == child.pid
            # Same executable bytes but different argv0/venv is NOT exact binding.
            with patch.object(deploy, "VENV_PY", Path(sys.executable).resolve()):
                if Path(sys.executable).resolve() != Path(sys.executable):
                    wrong = deploy.worker_runtime_binding()
                    assert wrong["kind"] == "mismatch" and wrong["executableMatches"]
        with patch.object(deploy, "worker_invocation", side_effect=[native, (child.pid, "changed")]), \
             patch.object(deploy, "VENV_PY", Path(sys.executable)):
            assert deploy.worker_runtime_binding() == {"kind": "unobserved", "reason": "invocation_changed"}
    finally:
        child.terminate()
        child.wait(timeout=5)
