from pathlib import Path

import pytest

from ordivon_capital.trading import binance_key_permission as module
from ordivon_capital.trading.binance_key_permission import (
    ATTESTATION_UNAVAILABLE,
    EXECUTOR_ORDER_CAPABLE,
    INSUFFICIENT_READ,
    MIXED_NON_COMPLIANT,
    OBSERVER_READ_ONLY,
    attest,
    classify,
    key_fingerprint,
    observed_grants,
    permission_facts,
    probe_or_unavailable,
)

READ_ONLY = {
    "enable_reading": True,
    "enable_spot_and_margin_trading": False,
    "enable_futures": False,
    "enable_withdrawals": False,
    "permits_universal_transfer": False,
    "enable_internal_transfer": False,
    "enable_fix_api_trade": False,
}


def test_camel_and_snake_provider_fields_project_to_one_vocabulary():
    assert observed_grants(READ_ONLY) == observed_grants(
        {"enableReading": True, "enableWithdrawals": False, "permitsUniversalTransfer": False,
         "enableSpotAndMarginTrading": False, "enableFutures": False,
         "enableInternalTransfer": False, "enableFixApiTrade": False}
    )
    assert observed_grants(READ_ONLY)["enableReading"] is True


def test_classification_is_derived_from_grants():
    assert classify(observed_grants(READ_ONLY)) == OBSERVER_READ_ONLY
    executor = dict(READ_ONLY, enable_spot_and_margin_trading=True)
    assert classify(observed_grants(executor)) == EXECUTOR_ORDER_CAPABLE
    futures = dict(READ_ONLY, enable_futures=True)
    assert classify(observed_grants(futures)) == EXECUTOR_ORDER_CAPABLE
    mixed = dict(READ_ONLY, enable_spot_and_margin_trading=True, permits_universal_transfer=True)
    assert classify(observed_grants(mixed)) == MIXED_NON_COMPLIANT
    blind = dict(READ_ONLY, enable_reading=False)
    assert classify(observed_grants(blind)) == INSUFFICIENT_READ


def test_attestation_rejects_payloads_without_reading_grant():
    with pytest.raises(module.BinanceKeyPermissionError):
        observed_grants({"enable_withdrawals": False})
    with pytest.raises(module.BinanceKeyPermissionError):
        observed_grants(["not", "an", "object"])


def test_attestation_records_the_grant_set_and_fingerprint():
    record = attest(READ_ONLY, fingerprint="sha256:abc")
    assert record["standing"] == "ATTESTED"
    assert record["readAttested"] is True
    assert record["fundSafe"] is True
    assert record["tradingCapable"] is False
    assert record["fingerprint"] == "sha256:abc"
    assert record["unresolvedGrants"] == []


def test_futures_grant_is_recorded_as_an_unresolved_blind_spot():
    record = attest(dict(READ_ONLY, enable_futures=True))
    assert record["unresolvedGrants"] == ["enableFutures"]
    assert record["tradingCapable"] is True


def test_fingerprint_never_contains_the_key():
    fingerprint = key_fingerprint("a" * 64)
    assert fingerprint.startswith("pbkdf2-sha256:")
    assert "a" * 64 not in fingerprint


def test_attestation_failure_is_fail_closed(monkeypatch):
    def failed(*args, **kwargs):
        raise ImportError("official wallet sdk unavailable")

    monkeypatch.setattr(module, "probe_key_permission", failed)
    record = probe_or_unavailable(
        Path("/nonexistent"), proxy_host="127.0.0.1", proxy_port=1
    )
    assert record["standing"] == ATTESTATION_UNAVAILABLE
    assert record["class"] == "UNATTESTED"
    assert record["readAttested"] is False
    assert record["fundSafe"] is False
    assert record["reason"] == "OFFICIAL_WALLET_SDK_UNAVAILABLE"


def test_caller_supplied_class_is_not_trusted():
    forged = {**attest(READ_ONLY), "class": "OBSERVER_READ_ONLY",
              "observed": {**observed_grants(READ_ONLY), "enableWithdrawals": True}}
    facts = permission_facts(forged)
    assert facts["class"] == MIXED_NON_COMPLIANT
    assert facts["fundSafe"] is False


def test_absent_observed_grants_yield_unattested_facts():
    facts = permission_facts({"standing": "ATTESTED"})
    assert facts["attested"] is False
    assert facts["class"] == "UNATTESTED"
    assert facts["fundSafe"] is False
