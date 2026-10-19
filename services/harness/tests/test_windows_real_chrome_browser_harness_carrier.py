from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CARRIER = ROOT / "scripts" / "windows_real_chrome_browser_harness_carrier.ps1"
AUTHORITY = ROOT / "docs" / "BROWSER_REAL_CHROME_AUTHORITY_R1.md"


def test_harness_owns_one_interactive_limited_persistent_real_chrome_connection_carrier():
    text = CARRIER.read_text(encoding="utf-8")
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


def test_carrier_reuses_workstation_realized_browser_harness_without_remote_endpoint_override():
    text = CARRIER.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "browserharnesspython" in lowered
    assert "browser_harness.daemon" in text
    assert "browser-harness.exe" in lowered
    assert "remove-item env:bu_cdp_ws" in lowered
    assert "remove-item env:bu_cdp_url" in lowered
    assert "bh_open_live_url" in lowered
    assert "bh_tab_marker" in lowered
    assert "bu_cdp_ws=" not in lowered
    assert "bu_cdp_url=" not in lowered


def test_carrier_preserves_exact_pending_connection_and_fails_closed_on_stale_log():
    text = CARRIER.read_text(encoding="utf-8")
    assert 'parked = a._parked_daemon_pid() is not None' in text
    assert 'starting = a._starting_daemon_pid() is not None' in text
    assert '"approvalWaiting": tail.startswith("handshake-wait") and (parked or starting)' in text
    assert "HUMAN_APPROVAL_REQUIRED" in text
    assert "no replacement connection was started" in text


def test_carrier_status_does_not_mutate_and_start_requires_existing_chrome():
    text = CARRIER.read_text(encoding="utf-8")
    lowered = text.lower()
    status = lowered.split("  'status' {", 1)[1].split("  'install' {", 1)[0]
    assert "start-scheduledtask" not in status
    assert "register-scheduledtask" not in status
    assert "chrome is not running" in lowered
    assert "refusing to replace a running browser-harness carrier task" in lowered
    assert "refusing to remove while browser-harness daemon is alive" in lowered


def test_carrier_stop_requests_browser_harness_clean_shutdown_before_task_stop():
    text = CARRIER.read_text(encoding="utf-8")
    lowered = text.lower()
    stop = lowered.split("  'stop' {", 1)[1].split("  'remove' {", 1)[0]
    assert "--reload" in lowered
    assert "stop-daemonclean" in stop
    assert stop.index("stop-daemonclean") < stop.index("stop-scheduledtask")


def test_real_chrome_authority_places_connection_carrier_with_agent_automation_not_workstation():
    text = " ".join(AUTHORITY.read_text(encoding="utf-8").lower().split())
    assert "workstation owns the pinned browser harness 0.1.13 realization" in text
    assert "agent automation" in text
    assert "persistent connection carrier" in text
    assert "task scheduler" in text
    assert "chrome owns" in text
    assert "browsercontrolauthority" in text
    assert "providereffectauthority" in text


def test_existing_user_task_is_the_single_authorization_scope_for_routine_browser_steps():
    text = AUTHORITY.read_text(encoding='utf-8')
    assert 'admitted task' in text
    assert 'per-action reapproval' in text
    assert 'ChromeRemoteDebuggingConsent' in text
    assert 'ProviderEffectAuthority' in text
    assert 'ambiguous external effect' in text
