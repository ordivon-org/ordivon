from decimal import Decimal
from types import SimpleNamespace

import pytest

from ordivon_capital.trading.nautilus_binance_plan import (
    QualificationError,
    client_plan,
    instrument_min_notional,
    load_canary_policy,
    order_terms,
    standing_from_events,
)


def test_client_plan_is_live_usd_m_without_secrets_or_retries():
    plan = client_plan(symbol="DOGEUSDT", proxy_url="http://127.0.0.1:19287")
    assert plan["instrumentId"] == "DOGEUSDT-PERP.BINANCE"
    assert plan["exec"]["productType"] == "USD_M"
    assert plan["exec"]["environment"] == "LIVE"
    assert plan["exec"]["maxRetries"] == 0
    assert plan["exec"]["useWsTrading"] is False
    assert plan["exec"]["omsType"] == "HEDGING"
    assert plan["data"]["instrumentProvider"]["load_ids"] == ["DOGEUSDT-PERP.BINANCE"]
    assert "api_key" not in repr(plan).lower()
    assert "private" not in repr(plan).lower()


def test_order_terms_round_to_venue_increments():
    terms = order_terms(
        mark_price="0.04743000",
        max_notional="5.03",
        price_distance_fraction="0.02",
        tick_size="0.000010",
        step_size="1",
        min_notional="5",
    )
    assert terms["price"] == "0.046480"
    assert Decimal(terms["quantity"]) == Decimal("108")
    assert Decimal(terms["notional"]) == Decimal("5.01984")


def test_minimum_requires_current_instrument_metadata():
    instrument = SimpleNamespace(min_notional=SimpleNamespace(as_decimal=lambda: Decimal("1.1")))
    assert instrument_min_notional(instrument) == Decimal("1.1")
    instrument.min_notional = None
    with pytest.raises(QualificationError, match="current Binance instrument"):
        instrument_min_notional(instrument)


def test_order_terms_refuse_a_cap_below_the_minimum():
    with pytest.raises(QualificationError, match="notional cap"):
        order_terms(
            mark_price="0.05",
            max_notional="4",
            price_distance_fraction="0.02",
            tick_size="0.00001",
            step_size="1",
            min_notional="5",
        )


def test_order_terms_refuse_an_invalid_distance():
    with pytest.raises(QualificationError, match="distance"):
        order_terms(
            mark_price="0.05",
            max_notional="6",
            price_distance_fraction="1.5",
            tick_size="0.00001",
            step_size="1",
            min_notional="5",
        )


@pytest.mark.parametrize(
    ("events", "standing"),
    [
        (["event=OrderAccepted", "event=OrderCanceled"], "SUBMITTED_AND_CANCELED"),
        (["event=OrderAccepted", "event=OrderFilled"], "FILLED_DURING_SMOKE"),
        (["event=OrderRejected"], "REJECTED_BY_VENUE"),
        (["event=OrderAccepted"], "SUBMITTED_CANCEL_UNCONFIRMED"),
        ([], "NOT_SUBMITTED"),
    ],
)
def test_standing_is_derived_from_engine_events(events, standing):
    assert standing_from_events(events) == standing


def test_canary_policy_requires_an_authorized_block(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text('{"canaryModes": {"liveSmokeTest": {"authorized": false}}}')
    with pytest.raises(QualificationError, match="not authorized"):
        load_canary_policy(path)
