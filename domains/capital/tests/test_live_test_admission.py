"""The trading envelope consumes authority facts; it never re-derives them.

Deliberately free of role names, fund-safety predicates, clock and reconciliation
inputs: those were permission or operational questions and no longer live in this
decision. Every number is explicit, because a default is a policy decision in
disguise.
"""

import pytest

from ordivon_capital.governance.decision_inputs import PolicyDecisionError
from ordivon_capital.governance.live_test_account import evaluate_account_envelope

AUTHORITY = {
    "readAuthority": "READ_ATTESTED",
    "offVenueEgress": "OFF_VENUE_EGRESS_ABSENT",
    "keyIdentity": "pbkdf2-sha256:" + "a" * 16,
}


def base(**overrides):
    value = {
        "venue": "BINANCE",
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
        "reality": base(),
        "authority": AUTHORITY,
        "quote_asset": "USDT",
        "max_quote_balance": "1",
        "max_test_notional": "6",
        "venue_min_notional": "5",
    }
    kwargs.update(overrides)
    return evaluate_account_envelope(**kwargs)


def test_envelope_is_satisfied_without_granting_order_authority():
    x = evaluate()
    assert x["standing"] == "ENVELOPE_SATISFIED"
    assert x["orderSendable"] is True
    assert x["orderSubmissionAllowed"] is False
    assert x["productionTradingAuthorized"] is False
    assert x["authority"]["readAuthority"] == "READ_ATTESTED"


def test_every_number_must_be_supplied():
    for field in ("max_quote_balance", "max_test_notional", "venue_min_notional"):
        with pytest.raises(PolicyDecisionError, match=field):
            evaluate(**{field: None})


def test_venue_minimum_above_the_envelope_is_reported_not_hidden():
    x = evaluate(max_test_notional="1", venue_min_notional="5")
    assert x["standing"] == "ENVELOPE_SATISFIED_NO_FEASIBLE_ORDER"
    assert x["orderSendable"] is False
    assert x["blockingReasons"] == []
    assert x["testOrderFeasibility"] == {
        "feasible": False,
        "reason": "capital-envelope-below-venue-minimum",
        "maxTestNotional": "1",
        "venueMinNotional": "5",
    }


def test_read_authority_is_consumed_as_supplied_not_re_derived():
    # A self-contradictory record is taken at face value: this module owns no
    # authority logic and must not second-guess the fact it was given.
    contradictory = {**AUTHORITY, "observedGrants": {"enableReading": False}}
    assert evaluate(authority=contradictory)["standing"] == "ENVELOPE_SATISFIED"
    unattested = {**AUTHORITY, "readAuthority": "READ_UNATTESTED"}
    x = evaluate(authority=unattested)
    assert x["standing"] == "ENVELOPE_BLOCKED"
    assert "read-authority-not-attested" in x["blockingReasons"]


def test_a_reality_that_attempted_a_write_is_not_an_envelope_input():
    x = evaluate(reality=base(externalFinancialWriteAttempted=True))
    assert x["standing"] == "ENVELOPE_BLOCKED"
    assert "reality-not-readonly" in x["blockingReasons"]


def test_nonquote_dust_blocks_the_envelope():
    r = base(balances=[{"asset": "USDT", "total": "0.2"}, {"asset": "BTC", "total": "0.000001"}])
    x = evaluate(reality=r)
    assert x["standing"] == "ENVELOPE_BLOCKED"
    assert any(s.startswith("nonquote-balance-present") for s in x["blockingReasons"])


def test_quote_balance_over_the_supplied_envelope_blocks():
    r = base(balances=[{"asset": "USDT", "total": "1.01"}])
    assert "quote-balance-exceeds-envelope" in evaluate(reality=r)["blockingReasons"]


def test_position_or_open_order_blocks():
    r = base(
        positions=[{"instrumentId": "BTC-USDT", "quantity": "0.1"}],
        openOrders=[{"clientOrderId": "x"}],
    )
    x = evaluate(reality=r)
    assert "nonzero-position-present" in x["blockingReasons"]
    assert "open-order-present" in x["blockingReasons"]


def test_account_level_configuration_is_not_key_authority():
    # futures_account_configuration.can_withdraw is account state; it never becomes
    # a credential verdict here.
    r = base(accountConfiguration={"can_withdraw": True, "can_trade": True})
    x = evaluate(reality=r)
    assert x["standing"] == "ENVELOPE_SATISFIED"
    assert x["withdrawalAuthorized"] is False


def test_operational_gates_are_no_longer_part_of_the_decision():
    with pytest.raises(TypeError):
        evaluate(clock_passed=True)
    with pytest.raises(TypeError):
        evaluate(reconciliation_healthy=True)
