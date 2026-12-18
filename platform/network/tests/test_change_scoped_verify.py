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


def stub_live_runtime(checker, monkeypatch, *, change_haproxy_epoch=False, quadlet_drift=False):
    """Substitute native I/O only; run the real lane admission and result rules."""
    observations = 0
    verify_calls = []

    def generation(units, **_kw):
        nonlocal observations
        observations += 1
        return tuple((unit, observations if change_haproxy_epoch and unit == HAPROXY else 0)
                     for unit in units)

    def command(*args, **_kw):
        if args[0] == "task":
            verify_calls.append(args[-1])
            name = args[-1].split(":")[1]
            event = {"schemaVersion": 1, "kind": f"ordivon.network-v2.{name}-readiness",
                     "standing": "READY", "directFallback": False, "providerEffectAttempted": False}
            return subprocess.CompletedProcess(args, 0, json.dumps(event), "")
        if "scripts/native-sourcecut.py" in args:
            installed_quadlet_bound = any(s.endswith("network-v2-gluetun-owned.container") for s in args)
            return subprocess.CompletedProcess(
                args, 0, "DRIFT" if installed_quadlet_bound and quadlet_drift else "MATCH", "",
            )
        pytest.fail(f"unexpected native observation: {args[0]}")

    def required(*args, **kw):
        r = command(*args, **kw)
        assert r.returncode == 0
        return r.stdout

    monkeypatch.setattr(checker, "generation", generation)
    monkeypatch.setattr(checker, "command", command)
    monkeypatch.setattr(checker, "required", required)
    monkeypatch.setattr(checker, "provider_epoch", lambda _generation: "same-container", raising=False)
    monkeypatch.setattr(checker, "loaded_lane_files", lambda *_a: (), raising=False)
    monkeypatch.setattr(checker, "record_codex", lambda *_args: "PASS")
    return verify_calls


@pytest.mark.parametrize("changed", [False, True])
def test_p1_always_checks_haproxy_epoch_even_without_operator_override(checker, monkeypatch, changed):
    calls = stub_live_runtime(checker, monkeypatch, change_haproxy_epoch=changed)
    result = checker.live("P1")
    assert calls == ["consumer:windows-real-chrome:verify"]
    assert result["consumer"] == ("UNKNOWN" if changed else "PASS")


@pytest.mark.parametrize("lane", ["P1", "P2"])
def test_g1_quadlet_source_drift_never_borrows_healthy_consumer(checker, monkeypatch, lane):
    calls = stub_live_runtime(checker, monkeypatch, quadlet_drift=True)
    result = checker.live(lane)
    assert result["consumer"] == "UNKNOWN"
    assert calls == []


@pytest.mark.parametrize("dirty", [True, False])
def test_live_no_effect_needs_exact_clean_candidate(checker, monkeypatch, repo, capsys, dirty):
    directory, old = repo
    monkeypatch.chdir(directory)
    monkeypatch.setattr(checker, "NETWORK", directory / "platform/network")
    (directory / P1).write_text("ordinary changed input")
    if not dirty:
        git(directory, "add", "--", P1)
        git(directory, "commit", "-qm", "advance actual checkout")
    monkeypatch.setattr(sys, "argv", [str(ENTRY), "--live", "--base", old, "--head", old])
    assert checker.main() == 2
    assert json.loads(capsys.readouterr().out)["standing"] == "UNKNOWN"


def test_validator_reading_uncommitted_replacement_cannot_certify_commit(checker, monkeypatch, repo, capsys):
    directory, old = repo
    monkeypatch.chdir(directory)
    monkeypatch.setattr(checker, "NETWORK", directory / "platform/network")
    target = directory / P1
    target.write_text("candidate A")
    git(directory, "add", "--", P1)
    git(directory, "commit", "-qm", "candidate under verification")
    committed = git(directory, "rev-parse", "HEAD")
    monkeypatch.setattr(sys, "argv", [str(ENTRY), "--base", old, "--head", committed])
    native = checker.command

    def validator(*args, **kwargs):
        if args[0] == "task":
            target.write_text("ordinary concurrent edit B")
            assert target.read_text() == "ordinary concurrent edit B"
            return subprocess.CompletedProcess(args, 0, "", "")
        return native(*args, **kwargs)

    monkeypatch.setattr(checker, "command", validator)
    assert checker.main() == 2
    assert json.loads(capsys.readouterr().out)["standing"] == "UNKNOWN"


@pytest.mark.parametrize("case", [
    "same-native-record", "previous-cycle", "group-advanced",
    "wrong-rule", "wrong-rule-file", "wrong-rule-labels", "sample-before-rule-reload", "raw-before-rule-reload",
])
def test_codex_uses_real_record_coordinate_not_rules_wall_clock(checker, monkeypatch, tmp_path, case):
    from types import SimpleNamespace

    monkeypatch.setattr(checker, "NETWORK", tmp_path)
    path = tmp_path / checker.CODEX_SCRAPE
    path.parent.mkdir(parents=True)
    target = "https://example.com/"
    (tmp_path / "config/prometheus/prometheus.yml").write_text("global: {}\n")
    (tmp_path / "config/prometheus/consumer.rules.yml").write_text("groups: []\n")
    path.write_text(f"- job_name: {checker.CODEX_JOB}\n  static_configs:\n    - targets:\n        - {target}\n")
    epoch = SimpleNamespace(started=100)
    monkeypatch.setattr(checker, "generation", lambda _units: epoch)
    monkeypatch.setattr(checker, "command", lambda *a, **kw: subprocess.CompletedProcess(a, 0, "MATCH", ""))
    rule_file = checker.INSTALLED / "prometheus/consumer.rules.yml"
    authority = {
        "prometheus.yml": {"global": {}},
        "consumer.rules.yml": {"groups": [{"name": "owned", "rules": [
            {"record": checker.RECORD, "expr": "vector(0)", "labels": {}},
        ]}]},
        "codex.yml": {"scrape_configs": [{"job_name": checker.CODEX_JOB,
                                         "static_configs": [{"targets": [target]}]}]},
    }

    def required(*cmd, **_kw):
        return json.dumps(authority[Path(cmd[-1]).name]) if cmd[0] == "yq" else ""

    monkeypatch.setattr(checker, "required", required)
    monkeypatch.setattr(checker, "prometheus_release",
                        lambda: ({"sample-before-rule-reload": 200.001, "raw-before-rule-reload": 199.8}.get(case, 110), ()),
                        raising=False)
    monkeypatch.setattr(checker.time, "time", lambda: 200.050)
    evaluation = 0

    def prometheus(route, **query):
        nonlocal evaluation
        if route.endswith("/rules"):
            evaluation += 1
            last = "1970-01-01T00:03:20.003Z" if evaluation == 1 or case != "group-advanced" else "1970-01-01T00:03:20.010Z"
            return {"status": "success", "data": {"groups": [
                {"name": "owned",
                 "file": str(tmp_path / "noncanonical.rules.yml") if case == "wrong-rule-file" else str(rule_file),
                 "lastEvaluation": last, "interval": 10, "rules": [
                     {"name": checker.RECORD, "health": "ok", "type": "recording",
                      "query": "vector(1)" if case == "wrong-rule" else "vector(0)",
                      "labels": {"job": "unbound"} if case == "wrong-rule-labels" else {}},
                 ]},
            ]}}
        if route.endswith("/format_query"):
            return {"status": "success", "data": query["query"]}
        expression = query["query"]
        at = float(query.get("time", "200.050"))
        # Prometheus selects the native rule sample at 200.000. The API's
        # evaluation start is observational wall time (200.003), not that point.
        native = 190 if case == "previous-cycle" else 200
        if expression.startswith("timestamp(" + checker.RECORD):
            return vector(checker.CODEX_JOB, at, str(native))
        if expression.startswith("timestamp(probe_success"):
            return vector(checker.CODEX_JOB, at, "189.5" if native == 190 else "199.5",
                          instance=target)
        if at == native:
            return vector(checker.CODEX_JOB, at, "1")
        empty = vector(checker.CODEX_JOB, at, "1")
        empty["data"]["result"] = []
        return empty

    monkeypatch.setattr(checker, "prometheus", prometheus)
    assert checker.record_codex(["existing-scope"]) == ("PASS" if case == "same-native-record" else "UNKNOWN")


def test_p2_cannot_combine_https_and_telemetry_from_different_runtime_epochs(checker, monkeypatch):
    stub_live_runtime(checker, monkeypatch)
    original_generation = checker.generation
    promoted = False

    def generation(units, **kw):
        return original_generation(units, **kw), promoted

    def telemetry(*_args):
        nonlocal promoted
        promoted = True
        return "PASS"

    monkeypatch.setattr(checker, "generation", generation)
    monkeypatch.setattr(checker, "record_codex", telemetry)
    result = checker.live("P2")
    assert result["consumer"] == "UNKNOWN"
    assert result["codexMcpTelemetry"] == "UNKNOWN"


def test_changed_quadlet_network_does_not_inherit_an_old_materialized_network(checker, monkeypatch):
    calls = stub_live_runtime(checker, monkeypatch)
    result = checker.live("P2", changed_network=True)
    assert result["withheldReason"] == "changed-quadlet-network-materialization-unbound"
    assert result["consumer"] == "UNKNOWN"
    assert calls == []


def test_prometheus_release_preserves_native_fractional_load_time(checker, monkeypatch):
    # runtimeinfo truncates a native fractional load timestamp; the rule file
    # and the load can both legitimately occur in the same UTC second.
    monkeypatch.setattr(checker.time, "time", lambda: 201)
    monkeypatch.setattr(checker, "file_epoch", lambda _path: (1, 2, 3, 200_125_000_000, 200_125_000_000))

    def prometheus(route, **_query):
        if route.endswith("/runtimeinfo"):
            return {"status": "success", "data": {"reloadConfigSuccess": True,
                                                 "lastConfigTime": "1970-01-01T00:03:20Z"}}
        assert route == "/api/v1/status/self_metrics"
        return {"status": "success", "data": [
            {"name": f"prometheus_config_last_reload_{name}", "type": "GAUGE",
             "metric": [{"gauge": {"value": value}}]}
            for name, value in (("successful", 1), ("success_timestamp_seconds", 200.25))
        ]}

    monkeypatch.setattr(checker, "prometheus", prometheus)
    loaded, paths = checker.prometheus_release()
    assert loaded == 200.25
    assert len(paths) == 3
