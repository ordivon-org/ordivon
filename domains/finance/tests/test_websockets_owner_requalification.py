from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_websocket_exact_contract_keeps_protocol_and_ordivon_authority_separate():
    contract = json.loads(
        (ROOT / "contracts/websocket-client-mechanics-v1.json").read_text()
    )
    assert contract["standing"] == "ACTIVE_EXACT_CONTRACT"
    assert "HTTP Upgrade client handshake" in contract["implementationOwnerScope"]
    assert "venue payload parsing and normalization" in contract["ordivonOwnedScope"]
    assert "Network v2 route selection and failover" in contract["ordivonOwnedScope"]
    assert contract["externalFinancialWritesAllowed"] is False


def test_current_owner_raw_wire_falsification_passes():
    command = (
        [sys.executable, str(ROOT / "tools/qualification/websockets_owner_r17.py"), "--current-owner"]
        if os.name == "nt"
        else [str(ROOT / "scripts/run-websockets-owner-requalification-r17"), "--current-owner"]
    )
    out = subprocess.check_output(
        command,
        cwd=ROOT,
        text=True,
    )
    result = json.loads(out)
    assert result["standing"] == "PASS_RETAIN_WEBSOCKETS_NARROW_PROTOCOL_OWNER"
    assert result["version"] == "17.4"
    assert result["kind"] == "ordivon.capital.markets.websockets-owner-current-qualification"
    assert result["pythonVersion"] == ".".join(map(str, sys.version_info[:3]))
    assert result["pythonExecutableQualification"] == "PASS"
    assert "python3151ExecutableQualification" not in result
    assert result["thirdPartyDependencies"] == 0
    assert all(result["rawWireFalsification"].values())
    assert result["localBaseline"]["stdlibWebSocketClientAvailable"] is False
    assert result["localBaseline"]["contractEquivalentLocalBaselineCredible"] is False
    assert result["externalOwnerAdmitted"] is True
    assert result["externalFinancialWriteAttempted"] is False


def test_historical_r17_does_not_accept_the_current_owner_as_3151():
    receipt = subprocess.run(
        [sys.executable, str(ROOT / "tools/qualification/websockets_owner_r17.py")],
        cwd=ROOT, capture_output=True, text=True, timeout=10,
    )
    assert receipt.returncode != 0
    assert "unexpected Python runtime: required=3.15.1" in receipt.stderr
    assert not receipt.stdout
