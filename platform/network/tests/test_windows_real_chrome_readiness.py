from __future__ import annotations

import json
import os
import re
from pathlib import Path
import subprocess

import pytest


READY = Path(__file__).resolve().parents[1] / "consumers/windows-real-chrome/ready.sh"
PROXY = "http://192.0.2.71:40144"
EXAMPLE = "https://example.test/"
CHATGPT = "https://chat.test/"


def run_ready(tmp_path, args=(), *, carrier=0, inactive=False,
              example="200 200", chatgpt="403 200", transfer=0):
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, body in {
        "shared-carrier": '#!/bin/sh\necho carrier >> "$MOCK_LOG"\nexit "$MOCK_CARRIER"\n',
        "systemctl": '#!/bin/sh\n[ "$MOCK_INACTIVE" = 0 ]\n',
        "ss": '#!/bin/sh\necho "LISTEN $MOCK_PROXY_ADDRESS"\n',
        "curl": """#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
assert args[:-1] == [
    '-q', '-4', '--noproxy', '', '-x', os.environ['MOCK_PROXY'],
    '-I', '-sS', '--connect-timeout', '5', '--max-time', '15',
    '-o', '/dev/null', '-w', '%{http_code} %{http_connect}',
], args
origin = {os.environ['MOCK_EXAMPLE_ORIGIN']: 'EXAMPLE',
          os.environ['MOCK_CHATGPT_ORIGIN']: 'CHATGPT'}[args[-1]]
with open(os.environ['MOCK_LOG'], 'a') as log:
    print(origin, file=log)
print(os.environ['MOCK_' + origin], end='')
sys.exit(int(os.environ['MOCK_TRANSFER']))
""",
    }.items():
        p = tools / name
        p.write_text(body)
        p.chmod(0o755)

    candidate = tmp_path / "ready.sh"
    script = READY.read_text()
    for key, value in {
        "provider": tools / "shared-carrier",
        "RELAY_PROXY": PROXY,
        "EXAMPLE_ORIGIN": EXAMPLE,
        "CHATGPT_ORIGIN": CHATGPT,
    }.items():
        script, replaced = re.subn(rf"^{key}=\S+$", f"{key}={value}", script, flags=re.M)
        assert replaced == 1
    candidate.write_text(script)
    log = tmp_path / "calls"
    result = subprocess.run(
        ["/bin/bash", str(candidate), *args],
        capture_output=True, text=True, timeout=7,
        env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}",
             "MOCK_LOG": str(log), "MOCK_CARRIER": str(carrier),
             "MOCK_INACTIVE": str(int(inactive)), "MOCK_EXAMPLE": example,
             "MOCK_CHATGPT": chatgpt, "MOCK_TRANSFER": str(transfer),
             "MOCK_PROXY": PROXY, "MOCK_PROXY_ADDRESS": PROXY.removeprefix("http://"),
             "MOCK_EXAMPLE_ORIGIN": EXAMPLE, "MOCK_CHATGPT_ORIGIN": CHATGPT},
    )
    return result, log.read_text().splitlines() if log.exists() else []


def test_default_preserves_strict_gate_and_legacy_result(tmp_path):
    result, calls = run_ready(tmp_path)
    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "schemaVersion": 1, "kind": "ordivon.network-v2.windows-real-chrome-readiness",
        "standing": "READY", "exampleHttp": 200, "chatgptHttp": 403,
        "proxy": PROXY, "directFallback": False,
        "providerEffectAttempted": False,
    }
    assert calls == ["carrier", "EXAMPLE", "CHATGPT"]


def test_default_stops_before_relay_when_strict_carrier_gate_fails(tmp_path):
    result, calls = run_ready(tmp_path, carrier=44)
    assert result.returncode == 44 and not result.stdout
    assert calls == ["carrier"]


def observe(result):
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["kind"] == "ordivon.network-v2.windows-real-chrome-path-observation"
    assert "standing" not in report
    assert report["selectedCarrier"] == "UNKNOWN"
    assert report["windowsChromeProcessEgress"] == "UNKNOWN"
    assert report["windowsCodexProcessEgress"] == "UNKNOWN"
    assert report["sharedCarrierTransport"] == "UNKNOWN"
    return report


def test_failed_shared_gate_does_not_hide_a_genuine_scoped_relay_receipt(tmp_path):
    result, calls = run_ready(tmp_path, ("--observe",), carrier=44)
    report = observe(result)
    assert report["sharedCarrierQualification"] == "UNKNOWN"
    assert report["sharedCarrierQualificationExitCode"] == 44
    assert report["linuxRelayHttps"] == "READY"
    assert (report["exampleHttp"], report["chatgptHttp"]) == (200, 403)
    assert calls == ["carrier", "EXAMPLE", "CHATGPT"]


@pytest.mark.parametrize(("receipt", "transfer"), [
    ("200 407", 0), ("403 000", 0), ("429 200", 0), ("200 200 extra", 0),
    ("200 200", 28),
])
def test_green_shared_gate_does_not_upgrade_an_unverified_relay(
    tmp_path, receipt, transfer,
):
    result, calls = run_ready(tmp_path, ("--observe",), example=receipt, transfer=transfer)
    report = observe(result)
    assert report["sharedCarrierQualification"] == "READY"
    assert report["linuxRelayHttps"] == "UNKNOWN"
    assert report["exampleHttp"] is None
    assert report["chatgptHttp"] == (None if transfer else 403)
    assert calls == ["carrier", "EXAMPLE", "CHATGPT"]


def test_inactive_local_unit_does_not_trigger_an_https_witness(tmp_path):
    result, calls = run_ready(tmp_path, ("--observe",), carrier=44, inactive=True)
    report = observe(result)
    assert report["linuxRelayHttps"] == "UNKNOWN"
    assert report["linuxRelayReason"] == "LOCAL_PRECONDITION_UNVERIFIED"
    assert calls == ["carrier"]


def test_an_unknown_mode_cannot_send_any_requests(tmp_path):
    result, calls = run_ready(tmp_path, ("--typo",))
    assert result.returncode == 2
    assert not calls


def test_an_example_receipt_cannot_substitute_for_chatgpt(tmp_path):
    result, calls = run_ready(tmp_path, ("--observe",), chatgpt="403 000")
    report = observe(result)
    assert report["sharedCarrierQualification"] == "READY"
    assert report["linuxRelayHttps"] == "UNKNOWN"
    assert (report["exampleHttp"], report["chatgptHttp"]) == (200, None)
    assert calls == ["carrier", "EXAMPLE", "CHATGPT"]
