import pytest

from ordivon_capital.trading.nautilus_binance_plan import standing_from_events


@pytest.mark.parametrize(
    ("events", "standing"),
    [
        (["event=OrderAccepted", "event=OrderCanceled"], "SUBMITTED_AND_CANCELED"),
        (["event=OrderAccepted", "event=OrderFilled"], "FILLED_DURING_SMOKE"),
        (["event=OrderRejected"], "REJECTED_BY_VENUE"),
        (["event=OrderAccepted"], "SUBMITTED_CANCEL_UNCONFIRMED"),
        ([], "NOT_SUBMITTED"),
        (["event=OrderSubmitted"], "UNKNOWN"),
        (["client_order_id=x"], "UNKNOWN"),
        (["event=OrderFilled", "event=OrderCanceled"], "PARTIAL_EXECUTION_CANCELED"),
    ],
)
def test_standing_is_derived_from_engine_events(events, standing):
    assert standing_from_events(events) == standing
