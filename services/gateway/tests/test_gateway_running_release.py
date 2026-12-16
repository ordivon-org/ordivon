"""R44 physical release readiness: a systemd Type=simple start is not app ready.

This pure/monkeypatched subset catches the real production false-rollback
counterexample without actually restarting a service in CI.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
SHA_OLD = "a" * 40
SHA_NEW = "b" * 40


@pytest.fixture
def qualified(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(PACKAGING))
    spec = importlib.util.spec_from_file_location(
        "gateway_running_release", PACKAGING / "check_running_release.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _native_fixtures(
    module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, str]]:
    prefix = tmp_path / "gateway"
    old = prefix / "releases" / SHA_OLD
    new = prefix / "releases" / SHA_NEW
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    (prefix / "current").symlink_to(new)
    proc = tmp_path / "proc"
    (proc / "123").mkdir(parents=True)
    (proc / "123" / "cwd").symlink_to(new)
    monkeypatch.setattr(module, "PREFIX", prefix)
    monkeypatch.setattr(module, "PROC_ROOT", proc)
    props = {
        "ActiveState": "active",
        "SubState": "running",
        "User": "ordivon-gateway",
        "MainPID": "123",
    }
    monkeypatch.setattr(module, "_systemctl_value", lambda prop: props[prop])
    return new, props


def test_type_simple_active_before_pid_is_not_readiness(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new, props = _native_fixtures(qualified, tmp_path, monkeypatch)
    props["MainPID"] = "0"
    assert qualified._source_and_process(new, 122) == (False, None, "SYSTEMD_PID_NOT_OBSERVED")
    monkeypatch.setattr(
        qualified, "_local_health", lambda: pytest.fail("must not probe before PID")
    )
    assert qualified.observe(SHA_NEW, 122, timeout_seconds=0)["status"] == "NO_GO"


def test_live_symlink_without_restarted_process_is_not_readiness(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new, _ = _native_fixtures(qualified, tmp_path, monkeypatch)
    (qualified.PROC_ROOT / "123" / "cwd").unlink()
    (qualified.PROC_ROOT / "123" / "cwd").symlink_to(qualified.PREFIX / "releases" / SHA_OLD)
    assert qualified._source_and_process(new, 122)[2] == ("PROCESS_STILL_RUNNING_OTHER_SOURCECUT")


def test_reusing_old_pid_after_restart_is_not_new_process(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new, _ = _native_fixtures(qualified, tmp_path, monkeypatch)
    assert qualified._source_and_process(new, 123) == (
        False,
        123,
        "PREVIOUS_PROCESS_STILL_OWNING_SERVICE",
    )


def test_exact_expected_current_release_required(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new, _ = _native_fixtures(qualified, tmp_path, monkeypatch)
    assert qualified._source_and_process(new, 122)[0]
    (qualified.PREFIX / "current").unlink()
    (qualified.PREFIX / "current").symlink_to(qualified.PREFIX / "releases" / SHA_OLD)
    assert qualified._source_and_process(new, 122)[2] == "EXPECTED_SOURCECUT_NOT_CURRENT"


def test_systemd_service_user_changed_blocks_readiness(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new, props = _native_fixtures(qualified, tmp_path, monkeypatch)
    props["User"] = "root"
    assert qualified._source_and_process(new, 122)[2] == "GATEWAY_SERVICE_IDENTITY_DRIFT"


def test_real_readiness_waits_for_pid_then_http_health_then_deny(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _native_fixtures(qualified, tmp_path, monkeypatch)
    states = iter(
        [
            (False, None, "SYSTEMD_PID_NOT_OBSERVED"),
            (True, 123, "CURRENT_PROCESS_MATCHES_EXPECTED_RELEASE"),
            (True, 123, "CURRENT_PROCESS_MATCHES_EXPECTED_RELEASE"),
        ]
    )
    monkeypatch.setattr(qualified, "_source_and_process", lambda *_: next(states))
    monkeypatch.setattr(qualified, "_local_health", lambda: True)
    monkeypatch.setattr(qualified, "_local_anonymous_denied", lambda: True)
    monkeypatch.setattr(qualified.time, "sleep", lambda _: None)
    timings = iter([0, 0, 0, 0, 0])
    monkeypatch.setattr(qualified.time, "monotonic", lambda: next(timings, 0))
    result = qualified.observe(SHA_NEW, 122, timeout_seconds=10)
    assert result["status"] == "READY"
    assert result["observedMainPid"] == 123
    assert result["attempts"] == 2
    assert result["localAnonymousMcpDenied"]
    assert result["authenticatedExternalAgentConsumer"] == "UNVERIFIED"


def test_no_false_ready_when_anonymous_mcp_denial_missing(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _native_fixtures(qualified, tmp_path, monkeypatch)
    monkeypatch.setattr(qualified, "_local_health", lambda: True)
    monkeypatch.setattr(qualified, "_local_anonymous_denied", lambda: False)
    result = qualified.observe(SHA_NEW, 122, timeout_seconds=0)
    assert result["status"] == "NO_GO"
    assert result["reason"] == "LOCAL_ANONYMOUS_DENIAL_NOT_PROVEN"


def test_no_false_ready_if_process_changes_between_canaries(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _native_fixtures(qualified, tmp_path, monkeypatch)
    observations = iter(
        [
            (True, 123, "CURRENT_PROCESS_MATCHES_EXPECTED_RELEASE"),
            (True, 124, "CURRENT_PROCESS_MATCHES_EXPECTED_RELEASE"),
        ]
    )
    monkeypatch.setattr(qualified, "_source_and_process", lambda *_: next(observations))
    monkeypatch.setattr(qualified, "_local_health", lambda: True)
    monkeypatch.setattr(qualified, "_local_anonymous_denied", lambda: True)
    result = qualified.observe(SHA_NEW, 122, timeout_seconds=0)
    assert result["status"] == "NO_GO"
    assert result["reason"] == "PID_CHANGED_DURING_CANARY"


@pytest.mark.parametrize(
    ("sha", "timeout"), [("abc", 1), ("g" * 40, 1), (SHA_NEW, -1), (SHA_NEW, 61)]
)
def test_invalid_release_or_unbounded_poll_rejected(
    qualified: ModuleType, sha: str, timeout: float
) -> None:
    with pytest.raises(ValueError):
        qualified.observe(sha, None, timeout_seconds=timeout)


def test_readiness_observer_runs_without_publisher(tmp_path: Path) -> None:
    import shutil
    import subprocess
    import sys

    observer = tmp_path / "check_running_release.py"
    shutil.copyfile(PACKAGING / observer.name, observer)
    result = subprocess.run(
        [sys.executable, "-I", str(observer), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--expected-sourcecut" in result.stdout


def test_policy_pair_offline_cli_correlates_only_supplied_observations() -> None:
    import base64
    import copy
    import hashlib
    import json
    import subprocess
    import sys
    import time
    import uuid

    def digest(b: bytes) -> str:
        return "sha256:" + hashlib.sha256(b).hexdigest()

    instance, policy = str(uuid.uuid4()), digest(b"fixture policy")
    data = "hmac-sha256:" + "e" * 64
    inputs = [b'{"fixture":"allow"}', b'{ "fixture" : "deny" }']
    pairs = []
    for pos, raw in enumerate(inputs):
        rid = str(uuid.uuid4())
        standing = {
            "schemaVersion": 1,
            "standing": "OBSERVED_FOR_DECISION",
            "requestId": rid,
            "instanceId": instance,
            "policySha256": policy,
            "policyDataCommitment": data,
            "inputSha256": digest(raw),
            "evaluatedAtEpochMs": time.time_ns() // 1_000_000,
        }
        pairs.append(
            {
                "requestId": rid,
                "requestBodyB64": base64.b64encode(raw).decode(),
                "responseStatus": 200,
                "responseRequestId": rid,
                "responseBody": {
                    "decision": pos == 0,
                    "context": {"ordivonPolicyStanding": standing},
                },
            }
        )

    def check(observations, expected_policy=policy, expected_inputs=inputs, extra=()):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                str(PACKAGING / "check_running_release.py"),
                "--check-policy-pair",
                expected_policy,
                *(digest(b) for b in expected_inputs),
                "60",
                *extra,
            ],
            input=json.dumps(observations),
            capture_output=True,
            text=True,
            check=False,
        )

    good = check(pairs)
    assert good.returncode == 0, good.stderr
    assert json.loads(good.stdout)["status"] == "SUPPLIED_OBSERVATIONS_CONSISTENT"
    assert "fixture" not in good.stdout and "READY" not in good.stdout
    for extra in (("--previous-pid", "42"), ("--timeout-seconds=16",), ("--previous-p=42",)):
        mixed = check(pairs, extra=extra)
        assert mixed.returncode == 2 and mixed.stdout == "", extra
    for key, value in (
        ("instanceId", str(uuid.uuid4())),
        ("policyDataCommitment", "hmac-sha256:" + "a" * 64),
        ("requestId", pairs[0]["requestId"]),
        ("policySha256", digest(b"other")),
        ("inputSha256", digest(inputs[1].replace(b" ", b""))),
        ("evaluatedAtEpochMs", 0),
        ("schemaVersion", True),
    ):
        other = copy.deepcopy(pairs)
        other[1]["responseBody"]["context"]["ordivonPolicyStanding"][key] = value
        assert check(other).returncode == 3, key
    for key, value in (("responseStatus", 503), ("responseRequestId", pairs[0]["requestId"])):
        other = copy.deepcopy(pairs)
        other[1][key] = value
        assert check(other).returncode == 3, key
    assert check(pairs, expected_policy=digest(b"not captured")).returncode == 3
    assert check(pairs, expected_inputs=inputs[::-1]).returncode == 3


RESIDENT_INVOCATION = "1" * 32
RESIDENT_GENERATION = "2" * 64
SCOPE_RECEIPT = "3" * 64


def _resident_fixture(
    module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    _, props = _native_fixtures(module, tmp_path, monkeypatch)
    props["InvocationID"] = RESIDENT_INVOCATION
    (module.PROC_ROOT / "123" / "status").write_text(
        "Name:\tfixture\nUid:\t60123\t60123\t60123\t60123\n"
    )
    monkeypatch.setattr(module, "_expected_resident_uid", lambda: 60123, raising=False)
    (module.PROC_ROOT / "123" / "environ").write_bytes(
        b"ORDIVON_GATEWAY_EVENTS_ON_INGRESS=1\0UNRELATED=never-report-this\0"
        b"PGPASSWORD=fixture-not-read-as-authority\0"
        b"ORDIVON_GATEWAY_AUTHZEN_BEARER_TOKEN=fixture-policy-never-reported\0"
    )
    monkeypatch.setattr(
        module, "_callback_mount_digest", lambda pid: RESIDENT_GENERATION, raising=False
    )
    monkeypatch.setattr(module, "_native_callback_authorized", lambda: True, raising=False)
    monkeypatch.setattr(module, "_local_health", lambda: True)
    monkeypatch.setattr(
        module, "_local_anonymous_denied", lambda: pytest.fail("not a resident probe")
    )
    return props


def _retained(module: ModuleType) -> dict:
    return module.check_retained_resident(
        SHA_NEW, "123", RESIDENT_INVOCATION, RESIDENT_GENERATION, SCOPE_RECEIPT
    )


def test_resident_same_invocation_and_epoch_is_a_read_only_claim(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resident_fixture(qualified, tmp_path, monkeypatch)
    result = _retained(qualified)
    assert result["status"] == "RESIDENT_RETAINED"
    assert result["observedMainPid"] == 123
    assert result["observedEffectiveUid"] == 60123
    assert result["observedInvocationId"] == RESIDENT_INVOCATION
    assert result["generationDescriptorSha256"] == RESIDENT_GENERATION
    assert result["callerScopeReceiptSha256"] == SCOPE_RECEIPT
    assert result["scopeClosure"] == result["eventsWorkerHealth"] == "UNVERIFIED"
    assert result["pgScopeState"] == "UNVERIFIED"
    for sentinel in (
        "never-report-this",
        "fixture-not-read-as-authority",
        "fixture-policy-never-reported",
    ):
        assert sentinel not in str(result)


@pytest.mark.parametrize(
    ("property_name", "changed", "reason"),
    [
        ("MainPID", "124", "RESIDENT_PROCESS_CHANGED"),
        ("InvocationID", "4" * 32, "RESIDENT_INVOCATION_CHANGED"),
    ],
)
def test_same_route_but_new_process_during_health_is_not_cleanup(
    qualified: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    property_name: str,
    changed: str,
    reason: str,
) -> None:
    props = _resident_fixture(qualified, tmp_path, monkeypatch)
    newer = qualified.PROC_ROOT / "124"
    newer.mkdir()
    (newer / "cwd").symlink_to(qualified.PREFIX / "releases" / SHA_NEW)

    def health() -> bool:
        props[property_name] = changed
        return True

    monkeypatch.setattr(qualified, "_local_health", health)
    result = _retained(qualified)
    assert result["status"] == "NO_GO" and result["reason"] == reason
    assert result["scopeClosure"] == "UNVERIFIED"


def test_resident_rejects_owner_refusal_even_if_health_and_env_on(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resident_fixture(qualified, tmp_path, monkeypatch)
    monkeypatch.setattr(qualified, "_native_callback_authorized", lambda: False)
    result = _retained(qualified)
    assert result["status"] == "NO_GO" and result["reason"] == "NATIVE_CALLBACK_OWNER_UNAVAILABLE"


def test_resident_rejects_changed_epoch_after_health(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resident_fixture(qualified, tmp_path, monkeypatch)
    values = iter((RESIDENT_GENERATION, "4" * 64))
    monkeypatch.setattr(qualified, "_callback_mount_digest", lambda _: next(values))
    result = _retained(qualified)
    assert result["status"] == "NO_GO" and result["reason"] == "CALLBACK_GENERATION_CHANGED"


@pytest.mark.parametrize(
    "env",
    [
        b"ORDIVON_GATEWAY_EVENTS_ON_INGRESS=0\0",
        b"ORDIVON_GATEWAY_EVENTS_ON_INGRESS=on\0",
        b"ORDIVON_GATEWAY_EVENTS_ON_INGRESS=1\0ORDIVON_GATEWAY_EVENTS_PILOT=off\0",
        b"ORDIVON_GATEWAY_EVENTS_ON_INGRESS=1\0ORDIVON_GATEWAY_EVENTS_PILOT=\0",
        b"ORDIVON_GATEWAY_EVENTS_ON_INGRESS=1\0ORDIVON_GATEWAY_EVENTS_PILOT=1\0",
        b"ORDIVON_GATEWAY_EVENTS_ON_INGRESS=1\0ORDIVON_GATEWAY_EVENTS_ON_INGRESS=1\0",
    ],
)
def test_resident_rejects_off_pilot_or_ambiguous_config(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: bytes
) -> None:
    _resident_fixture(qualified, tmp_path, monkeypatch)
    (qualified.PROC_ROOT / "123" / "environ").write_bytes(env)
    monkeypatch.setattr(qualified, "_local_health", lambda: pytest.fail("wrong process mode"))
    result = _retained(qualified)
    assert result["status"] == "NO_GO" and result["reason"] == "SHARED_EVENTS_NOT_CONFIGURED"


def test_resident_cli_mode_is_opt_in_and_cannot_be_used_as_cutover(
    qualified: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json
    import sys

    switch = [
        "--check-retained-resident",
        SHA_NEW,
        "123",
        RESIDENT_INVOCATION,
        RESIDENT_GENERATION,
        SCOPE_RECEIPT,
    ]
    for extra in (["--previous-pid", "122"], ["--timeout-seconds", "1"]):
        monkeypatch.setattr(sys, "argv", ["check_running_release.py", *switch, *extra])
        with pytest.raises(SystemExit) as failure:
            qualified.main()
        assert failure.value.code == 2
        assert capsys.readouterr().out == ""
    monkeypatch.setattr(sys, "argv", ["check_running_release.py", *switch])
    monkeypatch.setattr(
        qualified,
        "check_retained_resident",
        lambda *args: {"status": "RESIDENT_RETAINED", "callerScopeReceiptSha256": args[4]},
        raising=False,
    )
    assert qualified.main() == 0
    assert json.loads(capsys.readouterr().out)["callerScopeReceiptSha256"] == SCOPE_RECEIPT


def test_resident_does_not_infer_live_uid_from_unit_user(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resident_fixture(qualified, tmp_path, monkeypatch)
    (qualified.PROC_ROOT / "123" / "status").write_text("Uid:\t60123\t0\t0\t0\n")
    monkeypatch.setattr(qualified, "_local_health", lambda: pytest.fail("wrong effective UID"))
    result = _retained(qualified)
    assert result["status"] == "NO_GO" and result["reason"] == "RESIDENT_UID_CHANGED"


@pytest.mark.parametrize(
    "fields",
    [
        ("a", "123", RESIDENT_INVOCATION, RESIDENT_GENERATION, SCOPE_RECEIPT),
        (SHA_NEW, "001", RESIDENT_INVOCATION, RESIDENT_GENERATION, SCOPE_RECEIPT),
        (SHA_NEW, "123", "invalid", RESIDENT_GENERATION, SCOPE_RECEIPT),
        (SHA_NEW, "123", RESIDENT_INVOCATION, "broken", SCOPE_RECEIPT),
        (SHA_NEW, "123", RESIDENT_INVOCATION, RESIDENT_GENERATION, "not-a-digest"),
    ],
)
def test_resident_cli_rejects_bad_evidence_shape_before_observation(
    qualified: ModuleType, monkeypatch: pytest.MonkeyPatch, fields: tuple[str, ...]
) -> None:
    monkeypatch.setattr(qualified, "_source_and_process", lambda *_: pytest.fail("not admissible"))
    result = qualified.check_retained_resident(*fields)
    assert result["status"] == "NO_GO" and result["reason"] == "INVALID_RETAINED_QUALIFICATION"
    assert "callerScopeReceiptSha256" not in result and "scopeClosed" not in result


def test_resident_nss_loss_is_typed_no_go(
    qualified: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    import sys

    _resident_fixture(qualified, tmp_path, monkeypatch)

    def unavailable() -> int:
        raise KeyError("NSS raw detail must stay private")

    monkeypatch.setattr(qualified, "_expected_resident_uid", unavailable)
    monkeypatch.setattr(qualified, "_local_health", lambda: pytest.fail("unknown service identity"))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check_running_release.py",
            "--check-retained-resident",
            SHA_NEW,
            "123",
            RESIDENT_INVOCATION,
            RESIDENT_GENERATION,
            SCOPE_RECEIPT,
        ],
    )
    assert qualified.main() == 3
    stdout, stderr = capsys.readouterr()
    assert json.loads(stdout)["reason"] == "RESIDENT_OBSERVATION_UNAVAILABLE"
    assert "NSS raw detail" not in stdout and stderr == ""


def test_resident_identity_is_rechecked_after_final_descriptor_read(
    qualified: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    props = _resident_fixture(qualified, tmp_path, monkeypatch)
    calls = 0

    def last_read(_: int) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            props["InvocationID"] = "4" * 32
        return RESIDENT_GENERATION

    monkeypatch.setattr(qualified, "_callback_mount_digest", last_read)
    result = _retained(qualified)
    assert calls == 2
    assert result["status"] == "NO_GO" and result["reason"] == "RESIDENT_INVOCATION_CHANGED"


def test_callback_view_members_are_exact(qualified, tmp_path):
    import pytest

    for name in ("connect.sock", "resolve.sock", "generation.json"):
        with pytest.raises(ValueError, match="Callback mount unavailable"):
            qualified._require_callback_view_members(tmp_path)
        (tmp_path / name).touch()
    qualified._require_callback_view_members(tmp_path)
    (tmp_path / "fourth").touch()
    with pytest.raises(ValueError, match="Callback mount unavailable"):
        qualified._require_callback_view_members(tmp_path)
