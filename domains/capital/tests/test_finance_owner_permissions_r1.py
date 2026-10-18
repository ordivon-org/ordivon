from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_owner_trade_permissions_keep_only_withdrawal_and_transfer_denied():
    doc = json.loads((ROOT / "config/private_reality_policy.json").read_text())
    owner = doc["ownerOperations"]
    assert owner["standing"] == "OWNER_AUTHORIZED_20261018"
    assert set(owner["allowed"]) >= {
        "PUBLIC_READ", "PRIVATE_ACCOUNT_READ", "ORDER_CREATE",
        "ORDER_AMEND", "ORDER_CANCEL", "POSITION_CLOSE",
        "NON_MATCHING_ORDER_TEST", "STRATEGY_RESEARCH",
    }
    assert {"WITHDRAW", "TRANSFER", "INTERNAL_TRANSFER", "UNIVERSAL_TRANSFER"} <= set(
        owner["denied"]
    )
    assert not set(owner["allowed"]) & set(owner["denied"])
    assert doc["withdrawalCredentialsAllowed"] is False
    assert doc["transferCredentialsAllowed"] is False
    assert owner["requiresCurrentProviderPermission"] is True
    assert owner["automaticallyExecutesOrders"] is False


def test_venue_scoped_read_does_not_grant_unverified_spot_or_order_dispatch():
    policy = json.loads((ROOT / "config/private_reality_policy.json").read_text())
    assert policy["privateAccountDataAdmission"] == "VENUE_SCOPED_ADMITTED"
    assert policy["privateAccountDataAllowed"] is True
    assert policy["venues"]["BINANCE_USDM"]["currentDataAdmission"] == "GET_ONLY_ADMITTED"
    assert policy["venues"]["OKX"]["currentDataAdmission"] == "READ_ONLY_ADMITTED"
    assert policy["venues"]["BINANCE"]["currentDataAdmission"] == "PENDING_PROVIDER_VERIFICATION"
    # Owner's permission and verified execution implementation are distinct things.
    actual = json.loads((ROOT / "contracts/production-authorization.json").read_text())
    assert actual["externalFinancialWriteAllowed"] is False
    assert actual["state"] == "BLOCK_NOT_GRANTED"


def test_observer_never_inherits_trade_or_disbursement_key():
    policy = json.loads((ROOT / "config/private_reality_policy.json").read_text())
    for key in ("BINANCE", "BINANCE_USDM"):
        binding = policy["credentialBindings"][key]
        assert binding["role"] == "observer"
        assert binding["executorBindingExplicitlyExcluded"]
        assert binding["copyIntoRepository"] is False
    assert policy["secretDiscoveryAllowed"] is False

def test_usdm_capture_wrapper_honors_scoped_read_without_declassifying_executor():
    wrapper = (ROOT / "scripts/capture-binance-usdm-private-r1").read_text()
    assert "GET_ONLY_ADMITTED" in wrapper
    assert "privateAccountDataAdmission" in wrapper
    assert "credential-dir" not in wrapper
    assert "binance-usdm" in wrapper
