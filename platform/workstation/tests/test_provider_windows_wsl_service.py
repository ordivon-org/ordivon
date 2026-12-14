from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PS1=ROOT/"workstation/providers/windows_wsl_service/WindowsWslServiceControlProvider.ps1"

def test_service_provider_has_fixed_profiles_and_no_arbitrary_shell():
    text=PS1.read_text()
    lowered=text.lower()
    assert "ordivon-runtime.service" in text
    assert "ordivon-host-v2.service" in text
    assert "ordivon-ef6e-ensure-test.service" in text
    assert "capability/service/probe" in text
    assert "capability/service/ensure" in text
    assert "targetNodeId = 'linux-local'" in text
    for forbidden in ("invoke-expression","cmd.exe","powershell.exe","--terminate","--shutdown"):
        assert forbidden not in lowered

def test_service_provider_converges_not_blind_restart():
    text=PS1.read_text()
    assert "'is-active'" in text
    assert "$inactive.Count -gt 0" in text
    assert "'start'" in text
    assert "restart" not in text.lower()


def test_service_observer_batch_and_diagnostic_fixtures():
    import json
    import subprocess

    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File",
         str(ROOT / "tests/check_wsl_service_observations.ps1")],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    rows = {item["case"]: item for item in map(json.loads, result.stdout.splitlines())}
    assert rows["unordered"]["calls"] == 1
    assert rows["transport"]["states"] == ["active", "unknown"]
    assert rows["ensure"]["calls"] == 2
