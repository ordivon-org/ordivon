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


def observer(**overrides):
    grants = dict(READ_ONLY_GRANTS)
    grants.update(overrides)
    return attest(grants, fingerprint="sha256:" + "a" * 16)


def executor(**overrides):
    grants = dict(READ_ONLY_GRANTS)
    grants.update({"enableSpotAndMarginTrading": True})
    grants.update(overrides)
    return attest(grants, fingerprint="sha256:" + "b" * 16)


def base(**overrides):
    value = {
        "venue": "BINANCE",
        "readAuthorityStanding": "READ_ATTESTED",
        "permissionStanding": "ORDER_CAPABLE_READ_ATTESTED",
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
        "observer_permission": observer(),
        "executor_permission": executor(),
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
    assert x["orderSendable"] is True
    assert x["orderSubmissionAllowed"] is False
    assert x["productionTradingAuthorized"] is False
    assert x["credentialRoles"]["observerClass"] == "OBSERVER_READ_ONLY"
    assert x["credentialRoles"]["executorClass"] == "EXECUTOR_ORDER_CAPABLE"
    assert x["credentialRoles"]["distinctCredentials"] is True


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


def test_observer_key_that_can_move_funds_is_rejected():
    # The deployed observer key carries submit/transfer grants; a successful GET
    # never proved otherwise. The venue attestation now says so explicitly.
    observed = observer(enableSpotAndMarginTrading=True, permitsUniversalTransfer=True)
    x = evaluate(observer_permission=observed)
    assert x["standing"] == "BLOCKED"
    assert "observer-transfer-permission-not-proven-absent" in x["blockingReasons"]
    assert x["credentialRoles"]["observerFundSafe"] is False


def test_observer_key_may_be_order_capable_when_it_cannot_move_funds():
    # Binance exposes no futures read-only grant: a USD-M reader necessarily
    # carries enableFutures. Read attestation plus fund safety is the boundary.
    x = evaluate(observer_permission=observer(enableFutures=True))
    assert x["standing"] == "ADMITTED_EMPTY_LIVE_TEST_ACCOUNT"
    assert x["credentialRoles"]["observerClass"] == "EXECUTOR_ORDER_CAPABLE"


def test_executor_must_be_attested_and_order_capable():
    missing = evaluate(executor_permission=None)
    assert "executor-credential-unattested" in missing["blockingReasons"]
    readonly = evaluate(executor_permission=observer())
    assert "executor-credential-not-order-capable" in readonly["blockingReasons"]


def test_executor_with_withdraw_or_transfer_grant_is_rejected():
    withdraw = evaluate(executor_permission=executor(enableWithdrawals=True))
    assert "executor-withdraw-permission-not-proven-absent" in withdraw["blockingReasons"]
    transfer = evaluate(executor_permission=executor(permitsUniversalTransfer=True))
    assert "executor-transfer-permission-not-proven-absent" in transfer["blockingReasons"]


def test_separation_of_duties_requires_distinct_keys():
    shared = attest(
        {**READ_ONLY_GRANTS, "enableSpotAndMarginTrading": True},
        fingerprint="sha256:" + "a" * 16,
    )
    x = evaluate(executor_permission=shared)
    assert "observer-and-executor-share-credential" in x["blockingReasons"]
    assert x["credentialRoles"]["distinctCredentials"] is False


def test_separation_of_duties_requires_proven_identity():
    anonymous = {
        k: v for k, v in executor().items() if k != "fingerprint"
    }
    x = evaluate(executor_permission=anonymous)
    assert "observer-and-executor-identity-unproven" in x["blockingReasons"]
    assert x["credentialRoles"]["distinctCredentials"] is False


def test_account_level_withdraw_flag_is_not_key_authority():
    # futures_account_configuration.can_withdraw is account state, not an API-key
    # grant; it must not decide credential admissibility.
    r = base(accountConfiguration={"can_withdraw": True, "can_trade": True})
    x = evaluate(reality=r)
    assert x["standing"] == "ADMITTED_EMPTY_LIVE_TEST_ACCOUNT"
    assert x["withdrawalAuthorized"] is False


def test_permission_attestation_must_be_present():
    unattested = {**observer(), "standing": "ATTESTATION_UNAVAILABLE"}
    x = evaluate(observer_permission=unattested)
    assert "observer-credential-unattested" in x["blockingReasons"]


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


def test_attestation_is_not_trusted_from_a_caller_supplied_class():
    forged = {
        **observer(),
        "class": "OBSERVER_READ_ONLY",
        "observed": {**READ_ONLY_GRANTS, "enableWithdrawals": True},
    }
    x = evaluate(observer_permission=forged)
    assert "observer-withdraw-permission-not-proven-absent" in x["blockingReasons"]


def test_attestation_requires_the_read_grant():
    grants = {k: v for k, v in READ_ONLY_GRANTS.items() if k != "enableReading"}
    with pytest.raises(Exception):
        attest(grants)
