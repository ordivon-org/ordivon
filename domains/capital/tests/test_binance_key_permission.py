from pathlib import Path

import pytest

from ordivon_capital.trading import binance_key_permission as module
from ordivon_capital.trading.binance_key_permission import (
    ATTESTATION_UNAVAILABLE,
    attest,
    key_fingerprint,
    observed_grants,
    probe_or_unavailable,
)
from ordivon_capital.trading.credential_authority import (
    EGRESS_ABSENT,
    EGRESS_POSSIBLE,
    EGRESS_UNKNOWN,
    READ_ATTESTED,
    READ_UNATTESTED,
    authority_facts,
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


def test_attestation_rejects_payloads_without_reading_grant():
    with pytest.raises(module.BinanceKeyPermissionError):
        observed_grants({"enable_withdrawals": False})
    with pytest.raises(module.BinanceKeyPermissionError):
        observed_grants(["not", "an", "object"])


def test_attestation_records_the_grant_set_and_fingerprint():
    record = attest(READ_ONLY, fingerprint="sha256:abc")
    assert record["standing"] == "ATTESTED"
    assert record["readAttested"] is True
    assert record["fingerprint"] == "sha256:abc"
    assert record["observed"]["enableWithdrawals"] is False
    # No role, no class, no verdict: the record is the grant set.
    assert "class" not in record
    assert "fundSafe" not in record
    assert "tradingCapable" not in record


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
    assert record["readAttested"] is False
    assert record["reason"] == "OFFICIAL_WALLET_SDK_UNAVAILABLE"
    assert authority_facts(record)["offVenueEgress"] == EGRESS_UNKNOWN


def test_authority_projects_three_facts_and_no_verdict():
    facts = authority_facts(attest(READ_ONLY, fingerprint="sha256:abc"))
    assert facts["standing"] == "ATTESTED"
    assert facts["readAuthority"] == READ_ATTESTED
    assert facts["offVenueEgress"] == EGRESS_ABSENT
    assert facts["keyIdentity"] == "sha256:abc"
    assert set(facts) == {
        "standing", "readAuthority", "offVenueEgress", "keyIdentity", "observedGrants"
    }


def test_transfer_grants_are_recorded_and_do_not_decide_egress():
    grants = dict(READ_ONLY, permits_universal_transfer=True, enable_internal_transfer=True)
    facts = authority_facts(attest(grants))
    assert facts["readAuthority"] == READ_ATTESTED
    assert facts["offVenueEgress"] == EGRESS_ABSENT
    assert facts["observedGrants"]["permitsUniversalTransfer"] is True


def test_withdrawals_open_egress_and_absence_is_unknown_not_safe():
    assert authority_facts(attest(dict(READ_ONLY, enable_withdrawals=True)))["offVenueEgress"] == EGRESS_POSSIBLE
    without_field = dict(READ_ONLY)
    without_field.pop("enable_withdrawals")
    assert authority_facts(attest(without_field))["offVenueEgress"] == EGRESS_UNKNOWN


def test_a_key_that_cannot_read_is_read_unattested():
    facts = authority_facts(attest(dict(READ_ONLY, enable_reading=False)))
    assert facts["readAuthority"] == READ_UNATTESTED
