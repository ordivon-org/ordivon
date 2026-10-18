from __future__ import annotations

import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "consumers" / "acceptance" / "candidate-neutral-route-fixture.py"
FINANCE_SMOKE = ROOT / "consumers" / "finance" / "acceptance" / "production-smoke.sh"


def run_loss(consumer: str, domain: str) -> dict:
    result = subprocess.run(
        ["/usr/bin/python3", str(FIXTURE), consumer, domain, "--provider-loss"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=35,
        check=False,
    )
    assert result.returncode == 0, (result.stdout[-600:], result.stderr[-600:])
    return json.loads(result.stdout.strip())


def test_x_provider_loss_fixture_fails_closed_without_production_mutation():
    data = run_loss("x-reality", "api.x.com")
    assert data["standing"] == "CONSUMER_PROVIDER_LOSS_FIXTURE_PASS"
    assert data["providerConnectionFailedClosed"] is True
    assert data["productionNetworkMutation"] is False
    assert data["usesLegacyWireguard"] is False


def test_finance_provider_loss_fixture_fails_closed_without_production_mutation():
    data = run_loss("finance", "openapi.okx.com")
    assert data["standing"] == "CONSUMER_PROVIDER_LOSS_FIXTURE_PASS"
    assert data["providerConnectionFailedClosed"] is True
    assert data["productionNetworkMutation"] is False
    assert data["usesLegacyWireguard"] is False


def test_finance_production_smoke_uses_fixture_not_legacy_carrier_effects():
    smoke = FINANCE_SMOKE.read_text()
    assert "network-v2-browserless-provider-carrier.service" not in smoke
    assert 'systemctl stop "$CARRIER"' not in smoke
    assert 'systemctl start "$CARRIER"' not in smoke
    assert "--provider-loss" in smoke
