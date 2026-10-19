from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "workstation" / "providers" / "real_chrome_browser_harness"
PROVIDER = DIR / "RealChromeBrowserHarnessProvider.ps1"
MAT = DIR / "materialize.py"
README = DIR / "README.md"


def test_provider_is_interactive_task_scheduler_carrier_not_runtime_daemon():
    text = PROVIDER.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "new-scheduledtaskprincipal" in lowered
    assert "-logontype interactive" in lowered
    assert "-runlevel limited" in lowered
    assert "register-scheduledtask" in lowered
    assert "start-scheduledtask" in lowered
    assert "stop-scheduledtask" in lowered
    assert "unregister-scheduledtask" in lowered
    assert "browsercontrolauthoritygranted=$false" in lowered
    assert "providereffectauthorized=$false" in lowered
    assert "passwordstored=$false" in lowered


def test_provider_runs_browser_harness_daemon_in_local_chrome_mode():
    text = PROVIDER.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "browser_harness.daemon" in text
    assert "BU_NAME" in text
    assert "[string]$DaemonName = 'default'" in text
    assert "BH_OPEN_LIVE_URL" in text
    assert "BH_TAB_MARKER" in text
    assert "BU_CDP_WS" in text
    assert "BU_CDP_URL" in text
    assert "remove-item env:bu_cdp_ws" in lowered
    assert "remove-item env:bu_cdp_url" in lowered
    assert "-m browser_harness.daemon" in lowered
    assert "bu_cdp_ws=" not in lowered
    assert "bu_cdp_url=" not in lowered


def test_provider_binds_exact_workstation_managed_python_and_refuses_ambiguous_install():
    text = PROVIDER.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "browserharnesspython" in lowered
    assert "test-path -literalpath $browserharnesspython -pathtype leaf" in lowered
    assert "browser_harness" in lowered
    assert "refusing to replace a running browser-harness carrier task" in lowered
    assert "refusing to remove a running browser-harness carrier task" in lowered


def test_provider_status_distinguishes_ready_approval_wait_and_absence_without_starting():
    text = PROVIDER.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "daemonready" in lowered
    assert "approvalwaiting" in lowered
    assert "daemonalive" in lowered
    assert "handshake-wait" in lowered
    assert "status" in lowered
    status_block = lowered.split("'status'", 1)[1].split("'install'", 1)[0]
    assert "start-scheduledtask" not in status_block
    assert "register-scheduledtask" not in status_block


def test_provider_start_requires_existing_real_chrome_and_preserves_human_approval_gate():
    text = PROVIDER.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "chrome.exe" in lowered
    assert "chrome is not running" in lowered
    assert "human_approval_required" in lowered
    assert "approve that exact chrome popup" in lowered
    assert "no replacement connection" in lowered


def test_materializer_is_content_addressed_and_never_activates_provider():
    text = MAT.read_text(encoding="utf-8").lower()
    assert "sha256" in text
    assert "realchromebrowserharnessprovider" in text
    assert '"activationattempted": false' in text
    for forbidden in (
        "register-scheduledtask",
        "start-scheduledtask",
        "stop-scheduledtask",
        "unregister-scheduledtask",
    ):
        assert forbidden not in text


def test_readme_preserves_owner_and_authority_boundaries():
    text = " ".join(README.read_text(encoding="utf-8").lower().split())
    assert "workstation" in text
    assert "task scheduler" in text
    assert "runtime job" in text
    assert "local chrome" in text
    assert "per-connection" in text
    assert "browsercontrolauthority" in text
    assert "providereffectauthority" in text
    assert "does not export cookies" in text


def test_provider_stop_uses_browser_harness_clean_shutdown_before_task_stop():
    text = PROVIDER.read_text(encoding="utf-8")
    lowered = text.lower()
    stop_block = lowered.split("  'stop' {", 1)[1].split("  'remove' {", 1)[0]
    assert "--reload" in lowered
    assert "browser-harness.exe" in lowered
    assert "stop-daemonclean" in stop_block
    assert stop_block.index("stop-daemonclean") < stop_block.index("stop-scheduledtask")
    assert "refusing to remove while browser-harness daemon is alive" in lowered


def test_approval_wait_requires_live_pending_daemon_not_stale_log_only():
    text = PROVIDER.read_text(encoding="utf-8")
    assert 'parked = a._parked_daemon_pid() is not None' in text
    assert 'starting = a._starting_daemon_pid() is not None' in text
    assert '"approvalWaiting": tail.startswith("handshake-wait") and (parked or starting)' in text
