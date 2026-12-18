from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

NETWORK = Path(__file__).resolve().parents[1]
ENTRY = NETWORK / "scripts/verify-changed.py"
P1 = "platform/network/consumers/windows-real-chrome/config/sing-box.json"
P2 = "platform/network/consumers/codex/config/sing-box.json"
ADAPTER = "platform/network/providers/gluetun/config/carrier-adapter.json"
G1 = "platform/network/providers/gluetun/quadlet/network-v2-gluetun-owned.container"
HAPROXY = "network-v2-windows-vpn-failover.service"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Scoped test")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    for item in (P1, P2, ADAPTER, G1):
        data = (NETWORK.parent.parent / item).read_bytes()
        dst = tmp_path / item
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
    git(tmp_path, "add", "--", ".")
    git(tmp_path, "commit", "-qm", "native owner input baseline")
    return tmp_path, git(tmp_path, "rev-parse", "HEAD")


def plan(repo, base, *args):
    r = subprocess.run(
        [sys.executable, str(ENTRY), "--plan", "--base", base, "--head", "HEAD", *args],
        cwd=repo, check=False, text=True, capture_output=True, timeout=12,
    )
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.parametrize(
    ("file", "expected"), ((P1, ["P1"]), (P2, ["P2"]), (ADAPTER, ["P1", "P2"]), (G1, ["P1", "P2"])),
)
def test_reads_real_git_change_to_owner_input(repo, file, expected):
    directory, base = repo
    with (directory / file).open("ab") as target:
        target.write(b"\n")
    git(directory, "add", "--", file)
    git(directory, "commit", "-qm", "one exact owner input changed")
    receipt = plan(directory, base)
    assert receipt["selected"] == expected
    assert all(receipt["lanes"][lane]["static"] == "NOT_RUN" for lane in expected)
    assert all(receipt["lanes"][lane]["consumer"] == "UNKNOWN" for lane in expected)


def test_host_haproxy_change_has_no_p2_dependency(repo):
    directory, base = repo
    assert plan(directory, base, "--native-change", HAPROXY)["selected"] == ["P1"]


def test_old_deleted_p1_side_of_cross_lane_rename_is_not_lost(repo):
    directory, base = repo
    replacement = "platform/network/consumers/codex/config/renamed.json"
    git(directory, "mv", P1, replacement)
    git(directory, "commit", "-qm", "move between consumers")
    assert plan(directory, base)["selected"] == ["P1", "P2"]


@pytest.fixture
def checker():
    spec = importlib.util.spec_from_file_location("verify_changed", ENTRY)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def vector(job, timestamp, value, *, instance=None):
    labels = {"job": job}
    if instance is not None:
        labels["instance"] = instance
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": labels, "value": [timestamp, value]}
    ]}}


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("good", "PASS"),
        ("binary-failure", "FAIL"),
        ("no-sample", "UNKNOWN"),
        ("wrong-target", "UNKNOWN"),
        ("wrong-role", "UNKNOWN"),
        ("prior-boot-sample", "UNKNOWN"),
        ("stale-record", "UNKNOWN"),
        ("changed-generation", "UNKNOWN"),
    ],
)
def test_canonical_record_requires_current_same_identity_evidence(checker, case, expected):
    job = "blackbox-scoped-codex-mcp"
    target = "https://example.com/"
    recorded = vector("other-job" if case == "wrong-role" else job, 200, "0" if case == "binary-failure" else "1")
    original = vector(job, 200, "70" if case == "prior-boot-sample" else "190",
                      instance="https://wrong.example/" if case == "wrong-target" else target)
    if case == "no-sample":
        recorded["data"]["result"] = []
    if case == "stale-record":
        recorded["data"]["result"][0]["value"][0] = 185
    assert checker.record_verdict(
        recorded, original, expected_job=job, expected_target=target, evaluated_at=200,
        generation_started_at=100, generation_unchanged=case != "changed-generation",
    ) == expected


def test_unrelated_diff_is_no_effect_not_a_success_receipt(repo):
    directory, base = repo
    unrelated = directory / "unrelated.txt"
    unrelated.write_text("outside Network")
    git(directory, "add", "--", unrelated.name)
    git(directory, "commit", "-qm", "unrelated change")
    receipt = plan(directory, base)
    assert receipt["selected"] == []
    assert receipt["standing"] == "NO_EFFECT"
    assert receipt["reason"] == "no-network-owner-input-changed"


def test_reload_needed_is_not_current_runtime_evidence(checker, monkeypatch):
    unit = checker.HAPROXY
    monkeypatch.setattr(checker, "required", lambda *args, **kw: "\n".join((
        f"Id={unit}", "LoadState=loaded", "ActiveState=active", "MainPID=17",
        "InvocationID=" + "1" * 32, "ExecMainStartTimestamp=@100",
        "NeedDaemonReload=yes",
    )))
    with pytest.raises(checker.PendingManagerReload):
        checker.generation([unit])
    assert checker.generation([unit], require_loaded=False).started == 100


@pytest.mark.parametrize(
    ("state", "expected"),
    [("PASS", 0), ("FAIL", 1), ("UNKNOWN", 2)],
)
def test_live_failure_or_unknown_is_not_a_zero_exit(checker, state, expected):
    assert checker.verification_exit(
        {"static": "PASS", "consumer": "PASS", "codexMcpTelemetry": state}, live=True,
    ) == expected
