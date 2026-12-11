from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROVIDER = ROOT / "workstation/providers/d_drive_compact"
GATE = PROVIDER / "d_drive_compact_gate_r3.py"
CONTROLLER = PROVIDER / "DDriveOfflineCompactR3.ps1"
AUTHORIZER = PROVIDER / "DDriveCompactAuthorizeR4.ps1"
RUNNER = PROVIDER / "DDriveCompactRunR3.ps1"


def load_gate():
    spec = importlib.util.spec_from_file_location("d_drive_compact_gate_r3", GATE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gate_uses_lightweight_status_for_drain_and_full_doctor_once_after_quiescence():
    text = GATE.read_text(encoding="utf-8")
    assert '"registry-status"' in text
    assert "time.monotonic()" in text
    assert "seq 1 900" not in text
    assert text.count("full_doctor(") == 2  # definition + exactly one call site
    assert text.index("doctor = full_doctor") > text.index("drain_deadline =")


def test_quiescent_requires_all_owner_native_counts_zero():
    gate = load_gate()
    zero = {
        "activeReservations": 0,
        "heldReservations": 0,
        "jobsActive": 0,
        "nonterminalAttempts": 0,
        "recoveryRequired": 0,
    }
    assert gate.is_quiescent(zero)
    for key in zero:
        sample = dict(zero)
        sample[key] = 1
        assert not gate.is_quiescent(sample)


def test_pause_pressure_restores_only_previously_active_timer_and_never_replays_service(monkeypatch):
    gate = load_gate()
    calls = []
    snapshots = iter((
        {"timerState": "active", "timerEnablement": "enabled", "serviceState": "active"},
        {"timerState": "active", "timerEnablement": "enabled", "serviceState": "inactive"},
    ))

    def fake_run(argv, *, timeout, check=False):
        calls.append((tuple(argv), timeout, check))
        return gate.subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monotonic_values = iter((0.0, 0.0, 2.0))
    monkeypatch.setattr(gate, "run", fake_run)
    monkeypatch.setattr(gate, "pressure_snapshot", lambda: next(snapshots))
    monkeypatch.setattr(gate, "service_state", lambda unit: "activating" if unit == gate.PRESSURE_SERVICE else "inactive")
    monkeypatch.setattr(gate.time, "monotonic", lambda: next(monotonic_values))
    monkeypatch.setattr(gate.time, "sleep", lambda _seconds: None)

    try:
        gate.pause_pressure(1.0)
    except gate.GateFailure as exc:
        assert exc.reason_code == "PRESSURE_RECLAIM_DID_NOT_QUIESCE"
    else:
        raise AssertionError("pause_pressure should fail when pressure service never quiesces")

    assert calls[0][0] == ("/usr/bin/systemctl", "stop", gate.PRESSURE_TIMER)
    assert calls[-1][0] == ("/usr/bin/systemctl", "start", gate.PRESSURE_TIMER)
    assert all(call[0] != ("/usr/bin/systemctl", "start", "--no-block", gate.PRESSURE_SERVICE) for call in calls)


def test_restore_pressure_leaves_disabled_inactive_policy_untouched(monkeypatch):
    gate = load_gate()
    calls = []
    monkeypatch.setattr(gate, "run", lambda argv, *, timeout, check=False: calls.append(tuple(argv)))
    monkeypatch.setattr(gate, "pressure_snapshot", lambda: {"timerState": "inactive", "timerEnablement": "disabled", "serviceState": "inactive"})
    observed = gate.restore_pressure({"timerState": "inactive", "timerEnablement": "disabled", "serviceState": "inactive"})
    assert observed["timerState"] == "inactive"
    assert observed["timerEnablement"] == "disabled"
    assert calls == []


def test_gate_has_explicit_terminal_reason_codes_and_atomic_receipts():
    text = GATE.read_text(encoding="utf-8")
    for code in (
        "DRAIN_DEADLINE_EXCEEDED",
        "STATUS_PROBE_FAILED",
        "INTEGRITY_REJECTED",
        "FSTRIM_FAILED",
        "HANDOFF_BINDING_MISMATCH",
        "READY_HOLD_EXPIRED",
        "UNEXPECTED_GATE_FAILURE",
    ):
        assert code in text



def test_atomic_receipt_replaces_bytes_and_preserves_old_on_failed_commit(tmp_path, monkeypatch):
    import pytest

    gate = load_gate()
    receipt = tmp_path / "receipt.json"
    receipt.write_bytes(b"old")
    gate.atomic_write_bytes(receipt, b"new")
    assert receipt.read_bytes() == b"new"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["receipt.json"]

    def fail_replace(*args):
        raise OSError("injected replace failure")

    monkeypatch.setattr(gate.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected replace failure"):
        gate.atomic_write_bytes(receipt, b"uncommitted")
    assert receipt.read_bytes() == b"new"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["receipt.json"]


def test_windows_controller_submits_systemd_owner_instead_of_holding_wsl_transport():
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "/usr/bin/systemd-run" in text
    assert "Start-Process" not in text
    assert "--shutdown" in text
    assert "--terminate" not in text
    assert "Get-VHD -Path $vhdPath" in text
    assert "if($vhd.Attached)" in text
    assert "Test-VhdExclusiveOpen" in text
    assert "Optimize-VHD -Path $vhdPath -Mode Full" in text



def test_windows_r3_receipt_distinguishes_sparse_allocated_bytes_from_file_size() -> None:
    """Do not conflate a sparse VHDX logical size with NTFS allocated bytes."""
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "GetCompressedFileSizeW" in text
    assert "vhdAllocatedBytes" in text
    assert "reclaimedAllocatedVhdBytes" in text
    assert "$before.vhdAllocatedBytes-$afterCompact.vhdAllocatedBytes" in text
    assert "reclaimedVolumeBytes" in text


def test_windows_recovery_preserves_pressure_policy_instead_of_enabling_it():
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "enable --now $pressureTimer" not in text
    assert "start --no-block $pressureService" not in text
    assert "pressureTimerEnablementExpected" in text
    assert "Start-ControlPlane $r.pressureBefore" in text


def test_windows_controller_builds_systemd_unit_as_one_argument_and_separates_executable():
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "$unitArg = ('--unit={0}' -f $unitName)" in text
    assert "'/usr/bin/systemd-run',$unitArg,'--collect','--property=Type=exec','--','/usr/bin/python3'" in text
    assert "'--unit='+$unitName" not in text
    assert "$ErrorActionPreference='Continue'" in text
    assert "gate-submit.json" in text
    assert 'Gate unit left active state before READY' not in text
    assert 'Gate unit is not active while READY is consumed' not in text
    assert 'Gate unit lost before offline handoff' not in text


def test_authorization_binds_exact_maintenance_ready_and_code_digests():
    text = AUTHORIZER.read_text(encoding="utf-8")
    for token in (
        "maintenanceId",
        "readySha256",
        "gateSha256",
        "controllerSha256",
        "expiresAtUtc",
        "compactAuthorized",
    ):
        assert token in text
    assert "systemctl is-active" not in text
    assert "READY_HELD" in text
    assert "gateStateSha256" in text
    assert "readyHoldSeconds" in text


def test_runner_uses_unique_transaction_and_separate_authorizer_task():
    text = RUNNER.read_text(encoding="utf-8")
    assert "NewGuid" in text
    assert "active-request.json" in text
    assert "expiresAtUnixMs" in text
    assert "Ordivon-DDrive-Compact-Authorize" in text
    assert "Start-ScheduledTask" in text



def test_runner_rejects_stale_request_and_rebinds_authorizer_instance():
    text = RUNNER.read_text(encoding="utf-8")
    assert "active-request already exists before new R3 transaction" in text
    assert "Get-ScheduledTask -TaskName $authorizerTask" in text
    assert "Stop-ScheduledTask -TaskName $authorizerTask" in text
    assert "stale authorizer instance did not stop" in text
    assert "$authBefore=(Get-ScheduledTaskInfo -TaskName $authorizerTask).LastRunTime" in text
    assert "fresh authorizer instance did not start" in text

def test_windows_json_receipts_are_bomless_durable_atomic_commits(tmp_path):
    # Extract the single file writer using PowerShell's own AST, never execute
    # the maintenance controllers. Durability calls remain a structural check;
    # the filesystem observations below do not simulate a power loss.
    command = r'''
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:ORDIVON_PS_SOURCE, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'PowerShell parser errors' }
$fn = $ast.Find({param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -eq 'Atomic-Json'
}, $true)
if (-not $fn) { throw 'missing receipt writer' }
$flush = @($fn.FindAll({param($node)
    $node -is [System.Management.Automation.Language.InvokeMemberExpressionAst] -and
    $node.Member.Value -eq 'Flush' -and $node.Arguments.Count -eq 1 -and
    $node.Arguments[0] -is [System.Management.Automation.Language.VariableExpressionAst] -and
    $node.Arguments[0].VariablePath.UserPath -eq 'true'
}, $true))
if ($flush.Count -ne 1) { throw 'durable flush call missing' }
$open = @($fn.FindAll({param($node)
    $node -is [System.Management.Automation.Language.InvokeMemberExpressionAst] -and
    $node.Static -and $node.Member.Value -eq 'Open' -and
    $node.Expression.TypeName.FullName -eq 'System.IO.File'
}, $true))
if ($open.Count -ne 1) { throw 'file stream open missing' }
if ($env:ORDIVON_PS_CREATE_NEW -eq '1' -and
    $open[0].Arguments[1].Member.Value -ne 'CreateNew') {
    throw 'exclusive temporary file creation missing'
}
$move = @($fn.FindAll({param($node)
    ($node -is [System.Management.Automation.Language.InvokeMemberExpressionAst] -and
     $node.Static -and $node.Member.Value -eq 'Move' -and
     $node.Expression.TypeName.FullName -eq 'System.IO.File') -or
    ($node -is [System.Management.Automation.Language.CommandAst] -and
     $node.GetCommandName() -eq 'Move-Item')
}, $true))
if (-not $move.Count) { throw 'file commit move missing' }
. ([scriptblock]::Create($fn.Extent.Text))
$path = $env:ORDIVON_PS_TARGET
$payload = $env:ORDIVON_PS_PAYLOAD | ConvertFrom-Json -AsHashtable
if ($env:ORDIVON_PS_NO_CLOBBER -eq '1') {
    Atomic-Json $path $payload -NoClobber
} else { Atomic-Json $path $payload }
'''
    payloads = [
        {"sequence": 1, "text": "中文 café", "nested": {"values": [0, True, None]}},
        {"sequence": 2, "text": "emoji 😀", "nested": {"values": [-1, False, ""]}},
    ]
    for source, no_clobber, replace in (
        (CONTROLLER, False, True),
        (AUTHORIZER, False, False),
        (RUNNER, False, True),
        (RUNNER, True, False),
    ):
        root = tmp_path / f"{source.stem}-{no_clobber}"
        root.mkdir()
        target = root / "receipt.json"

        def write(payload):
            return subprocess.run(
                ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
                env={**os.environ, "ORDIVON_PS_SOURCE": str(source),
                     "ORDIVON_PS_TARGET": str(target),
                     "ORDIVON_PS_PAYLOAD": json.dumps(payload, ensure_ascii=False),
                     "ORDIVON_PS_NO_CLOBBER": str(int(no_clobber)),
                     "ORDIVON_PS_CREATE_NEW": str(int(source != CONTROLLER))},
                capture_output=True, text=True, timeout=20,
            )

        first = write(payloads[0])
        assert first.returncode == 0, first.stderr
        before = target.read_bytes()
        assert not before.startswith(b"\xef\xbb\xbf")
        assert json.loads(before.decode("utf-8")) == payloads[0]
        assert list(root.iterdir()) == [target]
        second = write(payloads[1])
        if replace:
            assert second.returncode == 0, second.stderr
            raw = target.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf")
            assert json.loads(raw.decode("utf-8")) == payloads[1]
        else:
            assert second.returncode != 0
            assert target.read_bytes() == before
        assert list(root.iterdir()) == [target]


def test_windows_controller_only_recovers_after_offline_effect_ownership_begins():
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "$offlineEffectStarted=$false" in text
    assert "$offlineEffectStarted=$true" in text
    assert "if($offlineEffectStarted)" in text
    assert "recoveryAttempted=$recoveryAttempted" in text
    assert text.index("$offlineEffectStarted=$true") < text.index("--shutdown")


def test_windows_recovery_does_not_shadow_powershell_host_variable():
    text = CONTROLLER.read_text(encoding="utf-8")
    assert "$host=" not in text
    assert "$hostState=" in text
    assert "host=$hostState" in text


def test_run_r3_suppresses_cross_agent_recovery_during_active_request():
    text = RUNNER.read_text(encoding="utf-8")
    assert "Ordivon WSL Control Plane Recovery" in text
    assert "Disable-ScheduledTask" in text
    assert "Stop-ScheduledTask" in text
    assert "Enable-ScheduledTask" in text
    assert "recoveryTaskSuppressed" in text
    assert text.index("Atomic-Json $request $req") < text.index("Disable-ScheduledTask")
    assert text.index("Enable-ScheduledTask") < text.index("Remove-Item -LiteralPath $request")


def test_legacy_gate_refuses_pg_runtime_before_pressure_or_trim(tmp_path, monkeypatch):
    """An old registry/lock cannot authorize the current PG runtime's shutdown."""
    import argparse
    import json

    gate = load_gate()
    monkeypatch.setattr(gate, "parse_args", lambda: argparse.Namespace(
        maintenance_id="synthetic-maintenance", unit_name="synthetic-gate",
        transaction_root=tmp_path, pressure_wait_seconds=1,
    ))
    monkeypatch.setattr(gate.signal, "signal", lambda *args: None)
    calls = []

    def run(argv, *, timeout, check=False):
        calls.append(tuple(argv))
        return gate.subprocess.CompletedProcess(argv, 0, stdout="123\n", stderr="")

    def forbidden_pressure(*args):
        calls.append(("PRESSURE_EFFECT",))
        raise AssertionError("legacy gate reached a physical effect")

    monkeypatch.setattr(gate, "run", run)
    monkeypatch.setattr(gate.os, "readlink", lambda path: "/usr/local/libexec/ordivon/ordivon-runtime-pg")
    monkeypatch.setattr(gate, "pause_pressure", forbidden_pressure)
    assert gate.main() == 42
    terminal = json.loads((tmp_path / "gate-terminal.json").read_text())
    assert terminal["reasonCode"] == "RUNTIME_AUTHORITY_UNSUPPORTED"
    assert terminal["phase"] == "AUTHORITY_PREFLIGHT"
    assert not (tmp_path / "ready.json").exists()
    assert all(call[0] == "/usr/bin/systemctl" and "show" in call for call in calls)


def test_legacy_authority_preflight_requires_stable_pid_and_real_carriers(tmp_path, monkeypatch):
    import pytest

    gate = load_gate()
    registry = tmp_path / "registry.sqlite3"
    lock = tmp_path / "admission.lock"
    registry.write_bytes(b"synthetic legacy identity")
    lock.write_bytes(b"")
    monkeypatch.setattr(gate, "REGISTRY_DB", registry)
    monkeypatch.setattr(gate, "ADMISSION_LOCK", lock)
    monkeypatch.setattr(gate.os, "readlink", lambda _: str(gate.LEGACY_RUNTIME_EXECUTABLE))

    def set_pids(*values):
        pids = iter(values)
        monkeypatch.setattr(gate, "run", lambda argv, **kwargs:
            gate.subprocess.CompletedProcess(argv, 0, stdout=next(pids), stderr=""))

    set_pids("123", "123")
    identity = gate.require_legacy_runtime_authority()
    assert identity == (123, (registry.stat().st_dev, registry.stat().st_ino),
                        (lock.stat().st_dev, lock.stat().st_ino))
    set_pids("123", "124")
    with pytest.raises(gate.GateFailure, match="changed during observation"):
        gate.require_legacy_runtime_authority()
    for invalid in ("0", "", "unknown"):
        set_pids(invalid)
        with pytest.raises(gate.GateFailure, match="MainPID"):
            gate.require_legacy_runtime_authority()
    lock.unlink()
    set_pids("123")
    with pytest.raises(gate.GateFailure) as caught:
        gate.require_legacy_runtime_authority()
    assert caught.value.reason_code == "RUNTIME_AUTHORITY_UNSUPPORTED"
    assert not lock.exists()


def test_quiescence_requires_complete_exact_nonnegative_integer_census():
    import pytest
    gate = load_gate()
    zero = {
        "activeReservations": 0,
        "heldReservations": 0,
        "jobsActive": 0,
        "nonterminalAttempts": 0,
        "recoveryRequired": 0,
    }
    assert gate.status_counts(zero) == zero
    assert gate.is_quiescent(zero)
    assert not gate.is_quiescent({})
    for key in zero:
        missing = dict(zero)
        del missing[key]
        assert not gate.is_quiescent(missing)
        with pytest.raises(ValueError):
            gate.status_counts(missing)
        for value in (False, "0", 0.0, None, -1):
            malformed = {**zero, key: value}
            assert not gate.is_quiescent(malformed)
            with pytest.raises(ValueError):
                gate.status_counts(malformed)


def test_doctor_requires_explicit_untruncated_empty_capacity_and_exact_counts(tmp_path, monkeypatch):
    import json

    import pytest

    gate = load_gate()
    valid = {
        "integrityCheck": "ok", "violationCount": 0,
        "summary": {
            "capacityHolders": [], "capacityHoldersTruncated": False,
            "recoveryRequiredAttempts": 0,
        },
    }

    def observe(payload):
        monkeypatch.setattr(gate, "run", lambda argv, **kwargs:
            gate.subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload), stderr=""))
        return gate.full_doctor(tmp_path / "doctor.json", 1)

    assert observe(valid) == valid
    for patch in ({"violationCount": False}, {"violationCount": "0"}):
        with pytest.raises(gate.GateFailure):
            observe({**valid, **patch})
    for key, value in (
        ("recoveryRequiredAttempts", False),
        ("recoveryRequiredAttempts", "0"),
        ("capacityHoldersTruncated", None),
        ("capacityHoldersTruncated", 0),
        ("capacityHoldersTruncated", True),
        ("capacityHolders", [{"id": "held"}]),
    ):
        with pytest.raises(gate.GateFailure):
            observe({**valid, "summary": {**valid["summary"], key: value}})
    summary = dict(valid["summary"])
    del summary["capacityHoldersTruncated"]
    with pytest.raises(gate.GateFailure):
        observe({**valid, "summary": summary})


def test_final_health_uses_same_complete_census_as_drain():
    gate = load_gate()
    valid = {key: 0 for key in (
        "activeReservations", "heldReservations", "jobsActive",
        "nonterminalAttempts", "recoveryRequired",
    )}
    assert gate.healthy_quiescent_runtime({"status": "healthy", "registry": valid})
    for key in valid:
        missing = dict(valid)
        del missing[key]
        for invalid in (missing, {**valid, key: 1}, {**valid, key: False}):
            assert not gate.healthy_quiescent_runtime({"status": "healthy", "registry": invalid})
    assert not gate.healthy_quiescent_runtime({"status": "unhealthy", "registry": valid})


def test_materialization_status_exposes_exact_copy_without_retirement_authority(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("compact_materialize", PROVIDER / "materialize.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    src = tmp_path / "source.ps1"
    src.write_bytes(b"canonical")
    exact = tmp_path / "exact.ps1"
    exact.write_bytes(src.read_bytes())
    divergent = tmp_path / "different.ps1"
    divergent.write_bytes(b"unique historical payload")
    alias = tmp_path / "alias.ps1"
    alias.symlink_to(exact)
    missing = tmp_path / "missing.ps1"
    # Keep the real mapping shape: each distinct source is a separate key.
    files = {}
    for i, dst in enumerate((exact, divergent, alias, missing)):
        source = tmp_path / f"source-{i}.ps1"
        source.write_bytes(src.read_bytes())
        files[source] = dst
    monkeypatch.setattr(module, "FILES", files)
    report = module.status()
    rows = {Path(row["target"]).name: row for row in report["files"]}
    assert rows["exact.ps1"]["retentionStanding"] == "EXACT_COPY_REVIEW"
    assert rows["exact.ps1"]["matches"] is True
    assert rows["exact.ps1"]["logicalBytes"] == len(src.read_bytes())
    assert rows["different.ps1"]["retentionStanding"] == "DIVERGENT_RETAIN"
    assert rows["alias.ps1"]["retentionStanding"] == "UNKNOWN_RETAIN"
    assert rows["alias.ps1"]["matches"] is False
    assert rows["missing.ps1"]["retentionStanding"] == "ABSENT"
    assert report["deleteAuthority"] is False
    assert report["consumerCoverage"] == "UNKNOWN"
    assert exact.exists() and divergent.exists() and alias.is_symlink()


def test_materialization_status_missing_source_preserves_existing_target(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("compact_materialize", PROVIDER / "materialize.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = tmp_path / "missing-source.ps1"
    target = tmp_path / "historical.ps1"
    target.write_bytes(b"unique historical bytes")
    monkeypatch.setattr(module, "FILES", {source: target})
    row = module.status()["files"][0]
    assert row["retentionStanding"] == "UNKNOWN_RETAIN"
    assert row["matches"] is False
    assert row["present"] is True
    assert target.read_bytes() == b"unique historical bytes"


def test_materialization_observation_rejects_replacement_and_unreadable_path(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("compact_materialize", PROVIDER / "materialize.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    subject = tmp_path / "subject"
    subject.write_bytes(b"old")
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"new")
    original = module.os.open

    def replace_then_open(path, *args, **kwargs):
        replacement.replace(subject)
        return original(path, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(module.os, "open", replace_then_open)
        assert module._observe_regular(subject)["standing"] == "UNKNOWN"
    assert subject.read_bytes() == b"new"

    # An observation failure is not evidence of absence.
    def denied(path):
        raise PermissionError("synthetic metadata denial")

    with monkeypatch.context() as context:
        context.setattr(Path, "lstat", denied)
        assert module._observe_regular(subject) == {"standing": "UNKNOWN", "present": None}


def test_materialization_observation_bounds_nonregular_and_large_files(tmp_path):
    import os

    spec = importlib.util.spec_from_file_location("compact_materialize", PROVIDER / "materialize.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    assert module._observe_regular(pipe)["standing"] == "UNKNOWN"
    large = tmp_path / "large"
    with large.open("wb") as stream:
        stream.truncate(8 * 1024 * 1024 + 1)
    assert module._observe_regular(large)["standing"] == "UNKNOWN"


def test_materialization_projection_distinguishes_shared_inode_and_aliased_parent(tmp_path, monkeypatch):
    import os

    spec = importlib.util.spec_from_file_location("compact_materialize", PROVIDER / "materialize.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = tmp_path / "source"
    source.write_bytes(b"same")
    target = tmp_path / "target"
    os.link(source, target)
    monkeypatch.setattr(module, "FILES", {source: target})
    row = module.status()["files"][0]
    assert row["retentionStanding"] == "EXACT_COPY_REVIEW"
    assert row["physicalRelation"] == "SAME_INODE"
    assert row["linkCount"] == 2
    target.unlink()
    target.write_bytes(source.read_bytes())
    row = module.status()["files"][0]
    assert row["physicalRelation"] == "DISTINCT_INODES"
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    assert module._observe_regular(alias / "target")["standing"] == "UNKNOWN"


def test_reentry_preserves_prior_gate_evidence_without_maintenance_effect(tmp_path, monkeypatch):
    """The unique transaction directory is a recovery root, not disposable scratch."""
    import argparse
    gate = load_gate()
    monkeypatch.setattr(gate, "parse_args", lambda: argparse.Namespace(
        maintenance_id="prior", unit_name="prior-unit",
        transaction_root=tmp_path, pressure_wait_seconds=1,
    ))
    monkeypatch.setattr(gate.signal, "signal", lambda *args: None)
    evidence = {
        "ready.json": b"prior READY",
        "gate-state.json": b"prior state",
        "gate-terminal.json": b"prior terminal",
        "handoff-observed.json": b"prior acknowledgement",
        "drain.ndjson": b"prior drain",
    }
    for name, payload in evidence.items():
        (tmp_path / name).write_bytes(payload)
    def unexpected():
        raise AssertionError("reentry reached current Runtime preflight")
    monkeypatch.setattr(gate, "require_legacy_runtime_authority", unexpected)
    assert gate.main() != 0
    assert {name: (tmp_path / name).read_bytes() for name in evidence} == evidence


def test_gate_handoff_requires_exact_current_request_state_and_authorization(tmp_path):
    import datetime as dt
    import json

    import pytest

    gate = load_gate()
    root = tmp_path / "incarnation"
    root.mkdir()
    req = tmp_path / "active-request.json"
    ready = root / "ready.json"
    state = root / "gate-state.json"
    auth = root / "authorization.json"
    handoff = root / "handoff.json"
    now = dt.datetime.now(dt.UTC)
    code = "sha256:" + "a" * 64
    controller = "sha256:" + "b" * 64
    def put(path, value):
        path.write_text(json.dumps(value), encoding="utf-8")
    put(ready, {"ready": "actual fixture"})
    ready_digest = gate.sha256_file(ready)
    request = {"schemaVersion": 3, "kind": "ordivon.d-drive-compact-request",
               "maintenanceId": "test", "gateSha256": code,
               "controllerSha256": controller,
               "expiresAtUtc": (now + dt.timedelta(minutes=1)).isoformat()}
    put(req, request)
    state_value = {"schemaVersion": 3, "kind": "ordivon.d-drive-compact-gate-state",
                   "maintenanceId": "test", "unitName": "unit", "phase": "READY_HELD",
                   "gateSha256": code, "readySha256": ready_digest}
    put(state, state_value)
    grant = {"schemaVersion": 3, "kind": "ordivon.d-drive-compact-authorization",
             "maintenanceId": "test", "compactAuthorized": True,
             "readySha256": ready_digest, "requestSha256": gate.sha256_file(req),
             "gateStateSha256": gate.sha256_file(state), "gateSha256": code,
             "controllerSha256": controller, "gateUnit": "unit",
             "distro": "archlinux", "vhdPath": r"D:\WSL\archlinux\ext4.vhdx",
             "issuedAtUtc": now.isoformat(),
             "expiresAtUtc": (now + dt.timedelta(seconds=30)).isoformat()}
    for case in ("valid", "wrong-request", "wrong-state", "wrong-code",
                 "wrong-handoff", "expired", "coerced-grant", "wrong-target"):
        put(req, request)
        put(state, state_value)
        value = dict(grant)
        if case == "wrong-request":
            value["requestSha256"] = "wrong"
        if case == "wrong-state":
            value["gateStateSha256"] = "wrong"
        if case == "wrong-code":
            value["gateSha256"] = "wrong"
        if case == "expired":
            value["expiresAtUtc"] = (now - dt.timedelta(seconds=1)).isoformat()
        if case == "coerced-grant":
            value["compactAuthorized"] = 1
        if case == "wrong-target":
            value["distro"] = "other"
        put(auth, value)
        put(handoff, {"schemaVersion": 3, "kind": "ordivon.d-drive-compact-handoff",
                      "maintenanceId": "test", "status": "offline_authorized",
                      "readySha256": ready_digest,
                      "authorizationSha256": "wrong" if case == "wrong-handoff" else gate.sha256_file(auth)})
        if case == "valid":
            assert gate.qualify_handoff(root, "test", "unit", code, ready_digest) == gate.sha256_file(handoff)
        else:
            with pytest.raises(gate.GateFailure):
                gate.qualify_handoff(root, "test", "unit", code, ready_digest)
