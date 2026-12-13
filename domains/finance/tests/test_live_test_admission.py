from pathlib import Path

import pytest

from ordivon_capital.governance.live_test_account import evaluate_live_test_account
from ordivon_capital.trading.binance_key_permission import attest

ROOT = Path(__file__).resolve().parents[1]
POLICY_CONFIG = ROOT / "config/execution_policy.json"

READ_ONLY_GRANTS = {
    "enableReading": True,
    "enableSpotAndMarginTrading": False,
    "enableFutures": False,
    "enableWithdrawals": False,
    "permitsUniversalTransfer": False,
    "enableInternalTransfer": False,
    "enableFixApiTrade": False,
}


def base(**overrides):
    value = {
        "venue": "BINANCE",
        "readAuthorityStanding": "READ_ATTESTED",
        "permissionStanding": "READ_ATTESTED",
        "product": "USDⓈ-M_FUTURES",
        "credentialObservedGrants": dict(READ_ONLY_GRANTS, enableFutures=True),
        "externalFinancialWriteAttempted": False,
        "balances": [{"asset": "USDT", "total": "0.2", "available": "0.2", "locked": "0"}],
        "positions": [],
        "openOrders": [],
        "fills": [],
        "orderHistory": [],
    }
    value.update(overrides)
    return value


def evaluate(**overrides):
    kwargs = {
        "repo": ROOT,
        "config_path": POLICY_CONFIG,
        "reality": base(),
        "quote_asset": "USDT",
        "clock_passed": True,
        "reconciliation_healthy": True,
        "max_test_notional": "1",
        "venue_min_notional": "1",
    }
    kwargs.update(overrides)
    return evaluate_live_test_account(**kwargs)


def test_empty_live_account_can_qualify_without_order_authority():
    x = evaluate()
    assert x["standing"] == "ADMITTED_EMPTY_LIVE_TEST_ACCOUNT"
    assert x["testOrderFeasibility"]["feasible"] is True
    assert x["orderSendable"] is False
    assert x["orderSubmissionAllowed"] is False
    assert x["productionTradingAuthorized"] is False
    assert x["requiredTradingGrant"] == "enableFutures"


def test_venue_minimum_above_capital_envelope_is_reported_not_hidden():
    x = evaluate(max_test_notional="1", venue_min_notional="5")
    assert x["standing"] == "ADMITTED_NO_FEASIBLE_ORDER"
    assert x["orderSendable"] is False
    assert x["blockingReasons"] == []
    assert x["testOrderFeasibility"] == {
        "feasible": False,
        "reason": "capital-envelope-below-venue-minimum",
        "maxTestNotional": "1",
        "venueMinNotional": "5",
    }


def test_missing_venue_minimum_fails_closed():
    x = evaluate(max_test_notional="1", venue_min_notional=None)
    assert x["standing"] == "ADMITTED_NO_FEASIBLE_ORDER"
    assert x["testOrderFeasibility"]["reason"] == "venue-minimum-not-supplied"


def test_nonquote_dust_blocks_admission():
    r = base(balances=[{"asset": "USDT", "total": "0.2"}, {"asset": "BTC", "total": "0.000001"}])
    x = evaluate(reality=r)
    assert x["standing"] == "BLOCKED"
    assert any(s.startswith("nonquote-balance-present") for s in x["blockingReasons"])


def test_quote_balance_over_one_blocks():
    r = base(balances=[{"asset": "USDT", "total": "1.01"}])
    x = evaluate(reality=r)
    assert "quote-balance-exceeds-test-threshold" in x["blockingReasons"]


def test_position_or_open_order_blocks():
    r = base(
        positions=[{"instrumentId": "BTC-USDT", "quantity": "0.1"}],
        openOrders=[{"clientOrderId": "x"}],
    )
    x = evaluate(reality=r)
    assert "nonzero-position-present" in x["blockingReasons"]
    assert "open-order-present" in x["blockingReasons"]


def test_read_authority_must_be_provider_attested():
    x = evaluate(
        reality=base(readAuthorityStanding="UNATTESTED", permissionStanding="NOT_VERIFIED")
    )
    assert x["standing"] == "BLOCKED"
    assert "read-authority-not-attested" in x["blockingReasons"]


@pytest.mark.parametrize(
    "product,grant", [("SPOT", "enableSpotAndMarginTrading"), ("USDⓈ-M_FUTURES", "enableFutures")]
)
def test_trade_capability_depends_only_on_requested_product_and_read(product, grant):
    from itertools import product as combinations

    for read, spot, futures, transfer, internal, withdraw in combinations([False, True], repeat=6):
        grants = dict(
            enableReading=read,
            enableSpotAndMarginTrading=spot,
            enableFutures=futures,
            permitsUniversalTransfer=transfer,
            enableInternalTransfer=internal,
            enableWithdrawals=withdraw,
        )
        x = evaluate(reality=base(product=product, credentialObservedGrants=grants))
        assert x["accountAdmitted"] is (read and grants[grant])
        assert x["requiredTradingGrant"] == grant
        assert not any(
            x[k]
            for k in (
                "orderSendable",
                "orderSubmissionAllowed",
                "transferAuthorized",
                "withdrawalAuthorized",
            )
        )


def test_shared_account_missing_or_unrelated_product_grant_never_qualifies():
    for grants in ({}, None, {"enableReading": True, "enableVanillaOptions": True}):
        x = evaluate(reality=base(credentialObservedGrants=grants))
        assert not x["accountAdmitted"] and "trade-permission-unverified" in x["blockingReasons"]
    assert "unsupported-product" in evaluate(reality=base(product="UNKNOWN"))["blockingReasons"]


def test_account_level_withdraw_flag_is_not_key_authority():
    # futures_account_configuration.can_withdraw is account state, not an API-key
    # grant; it must not decide credential admissibility.
    r = base(accountConfiguration={"can_withdraw": True, "can_trade": True})
    x = evaluate(reality=r)
    assert x["standing"] == "ADMITTED_EMPTY_LIVE_TEST_ACCOUNT"
    assert x["withdrawalAuthorized"] is False


def test_health_gates_block():
    x = evaluate(clock_passed=False, reconciliation_healthy=False)
    assert x["standing"] == "BLOCKED"
    assert "clock-gate-not-passed" in x["blockingReasons"]
    assert "reconciliation-not-healthy" in x["blockingReasons"]


def test_live_test_effect_permission_is_not_granted_by_a_readonly_snapshot():
    x = evaluate()
    assert x["decisionImplementation"] == "LOCAL_DETERMINISTIC_PYTHON"
    assert x["withdrawalAuthorized"] is False
    assert x["transferAuthorized"] is False
    assert x["orderSubmissionAllowed"] is False


def test_attestation_requires_the_read_grant():
    grants = {k: v for k, v in READ_ONLY_GRANTS.items() if k != "enableReading"}
    with pytest.raises(Exception):
        attest(grants)
