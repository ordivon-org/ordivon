from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROVIDER = ROOT / "workstation" / "providers" / "real_chrome_user_session" / "RealChromeUserSessionProvider.ps1"
MAT = ROOT / "workstation" / "providers" / "real_chrome_user_session" / "materialize.py"
README = ROOT / "workstation" / "providers" / "real_chrome_user_session" / "README.md"


def test_provider_uses_interactive_task_scheduler_without_credentials():
    text = PROVIDER.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "new-scheduledtaskprincipal" in lowered
    assert "-logontype interactive" in lowered
    assert "-runlevel limited" in lowered
    assert "register-scheduledtask" in lowered
    assert "start-scheduledtask" in lowered
    assert "stop-scheduledtask" in lowered
    assert "unregister-scheduledtask" in lowered
    assert "passwordstored=$false" in lowered
    for forbidden in ("-password", "convertto-securestring", "credential ="):
        assert forbidden not in lowered


def test_provider_requires_loopback_proxy_and_keeps_browser_authority_false():
    text = PROVIDER.read_text(encoding="utf-8")
    assert "Test-LoopbackHttpProxy" in text
    assert "http://127.0.0.1:19781" in text
    assert "--disable-quic" in text
    assert "--proxy-server=" in text
    assert "chrome://inspect/#remote-debugging" in text
    assert "browserControlAuthorityGranted=$false" in text
    assert "providerEffectAuthorized=$false" in text


def test_provider_refuses_ambiguous_start_and_running_task_replacement():
    text = PROVIDER.read_text(encoding="utf-8")
    assert "refusing start while Chrome is already running" in text
    assert "refusing to replace a running real-Chrome carrier task" in text
    assert "refusing to remove a running real-Chrome carrier task" in text


def test_provider_keeps_browser_session_state_separate_from_api_credentials():
    text = README.read_text(encoding="utf-8").lower()
    normalized = " ".join(text.split())
    assert "site-specific authenticated state" in normalized
    assert "does not export cookies" in normalized
    assert "live domain readback" in normalized
    assert "api credentials" in normalized
    assert "does not grant" in normalized


def test_materializer_is_content_addressed_and_does_not_activate():
    text = MAT.read_text(encoding="utf-8").lower()
    assert "sha256" in text
    assert "programdata/ordivon/workstation/providers/realchromeusersessionprovider" in text
    assert '"activationattempted": false' in text
    for forbidden in ("register-scheduledtask", "start-scheduledtask", "stop-scheduledtask", "unregister-scheduledtask"):
        assert forbidden not in text

def test_real_chrome_routes_loopback_and_webrtc_through_bounded_network():
    text = PROVIDER.read_text(encoding="utf-8")
    # Chrome otherwise implicitly bypasses manual proxies for localhost.
    assert "--proxy-bypass-list=<-loopback>" in text
    # QUIC suppression alone does not constrain WebRTC non-proxied UDP.
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in text
    assert "loopbackBypassDisabled" in text
    assert "nonProxiedWebRtcUdpDisabled" in text
    assert "$bound -and $quic -and $loopbackBound -and $webrtcBound" in text

def test_chrome_flag_readback_requires_whole_arguments_not_substrings():
    text = PROVIDER.read_text(encoding="utf-8")
    assert "function Test-ArgPresent" in text
    assert "(?<!\\S)" in text
    assert "(?!\\S)" in text
    assert "Test-ArgPresent $cmdline" in text
    assert "($cmdline -match ('--proxy-server='" not in text
    assert "($cmdline -match [regex]::Escape($LoopbackProxyFlag))" not in text
    assert "($cmdline -match [regex]::Escape($WebRtcPolicyFlag))" not in text


def test_provider_combines_remote_debugging_and_network_fences():
    text = PROVIDER.read_text(encoding="utf-8")
    assert "--remote-allow-origins=http://localhost" in text
    assert '--profile-directory="Default"' in text
    assert "remoteDebugOriginAllowed" in text
    assert "defaultProfileBound" in text
    assert "$bound -and $quic -and $loopbackBound -and $webrtcBound -and $originAllowed -and $defaultProfileBound" in text


def test_default_profile_flag_matches_windows_chrome_command_line_form():
    text = PROVIDER.read_text(encoding="utf-8")
    assert '$DefaultProfileFlag=\'--profile-directory="Default"\'' in text
