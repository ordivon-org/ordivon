from pathlib import Path

import pytest

from ordivon_capital.trading import binance_key_permission as module
from ordivon_capital.trading.binance_key_permission import (
    ATTESTATION_UNAVAILABLE,
    attest,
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
        {
            "enableReading": True,
            "enableWithdrawals": False,
            "permitsUniversalTransfer": False,
            "enableSpotAndMarginTrading": False,
            "enableFutures": False,
            "enableInternalTransfer": False,
            "enableFixApiTrade": False,
        }
    )
    assert observed_grants(READ_ONLY)["enableReading"] is True


def test_attestation_rejects_payloads_without_reading_grant():
    with pytest.raises(module.BinanceKeyPermissionError):
        observed_grants({"enable_withdrawals": False})
    with pytest.raises(module.BinanceKeyPermissionError):
        observed_grants(["not", "an", "object"])


def test_observation_preserves_independent_grants_and_missing_fields():
    for transfer in (True, False):
        payload = dict(READ_ONLY, enable_futures=True, permits_universal_transfer=transfer)
        assert permission_facts(attest(payload)) == observed_grants(payload)
    assert permission_facts(attest({"enableReading": True})) == {"enableReading": True}


def test_attestation_failure_is_fail_closed(monkeypatch):
    def failed(*args, **kwargs):
        raise ImportError("official wallet sdk unavailable")

    monkeypatch.setattr(module, "probe_key_permission", failed)
    record = probe_or_unavailable(Path("/nonexistent"), proxy_host="127.0.0.1", proxy_port=1)
    assert record["standing"] == ATTESTATION_UNAVAILABLE
    assert permission_facts(record) == {}
    assert record["reason"] == "OFFICIAL_WALLET_SDK_UNAVAILABLE"


def test_unverified_permissions_and_unrelated_fields_cannot_grant_an_operation():
    record = attest(READ_ONLY)
    assert permission_facts({**record, "standing": "ATTESTATION_UNAVAILABLE"}) == {}
    assert permission_facts({**record, "provider": "OTHER"}) == {}
    assert permission_facts({"standing": "ATTESTED"}) == {}
    assert not permission_facts({**record, "tradingCapable": True})["enableFutures"]
