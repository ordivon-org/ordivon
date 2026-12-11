from decimal import Decimal
from types import SimpleNamespace

import pytest

from ordivon_capital.trading.binance_usdm_execution import (
    ExecutionError,
    OrderRejected,
    build_intent,
    client_order_id,
    fetch_rules,
    smoke,
    submit,
    verify_receipt,
)

FILTERS = [
    {"filter_type": "PRICE_FILTER", "tick_size": "0.000010"},
    {"filter_type": "LOT_SIZE", "step_size": "1", "min_qty": "1", "max_qty": "1000000"},
    {"filter_type": "MIN_NOTIONAL", "notional": "5"},
    {"filter_type": "PERCENT_PRICE", "multiplier_down": "0.9000", "multiplier_up": "1.1000"},
]


class VenueError(Exception):
    pass


class BadRequestError(Exception):
    pass


class Fake:
    """Minimal venue double; records every write so retries are observable."""

    def __init__(self, *, submit_error=None, mark="0.05000000"):
        self.mark = mark
        self.submit_error = submit_error
        self.orders: dict[str, dict] = {}
        self.new_order_calls = 0
        self.cancel_calls = 0
        self.next_order_id = 100

    def exchange_information(self):
        return SimpleNamespace(
            status=200,
            data=lambda: {
                "symbols": [{"symbol": "DOGEUSDT", "filters": FILTERS}]
            },
        )

    def mark_price(self, **kwargs):
        return SimpleNamespace(status=200, data=lambda: {"mark_price": self.mark})

    def new_order(self, **kwargs):
        self.new_order_calls += 1
        if self.submit_error is not None:
            raise self.submit_error
        self.next_order_id += 1
        row = {
            "order_id": self.next_order_id,
            "client_order_id": kwargs["new_client_order_id"],
            "status": "NEW",
            "orig_qty": str(kwargs["quantity"]),
            "executed_qty": "0",
            "price": str(kwargs["price"]),
            "symbol": kwargs["symbol"],
        }
        self.orders[kwargs["new_client_order_id"]] = row
        return SimpleNamespace(status=200, data=lambda: row)

    def query_order(self, **kwargs):
        row = self.orders.get(kwargs["orig_client_order_id"])
        if row is None:
            raise VenueError(-2013, "Order does not exist.")
        return SimpleNamespace(status=200, data=lambda: row)

    def cancel_order(self, **kwargs):
        self.cancel_calls += 1
        row = self.orders.get(kwargs["orig_client_order_id"])
        if row is None:
            raise VenueError(-2011, "Unknown order sent.")
        if row["status"] == "FILLED":
            raise VenueError(-2011, "Unknown order sent.")
        row["status"] = "CANCELED"
        return SimpleNamespace(status=200, data=lambda: row)


def rules():
    return fetch_rules(Fake(), "DOGEUSDT")


def test_rules_come_from_the_venue_filters():
    r = rules()
    assert r.min_notional == Decimal("5")
    assert r.step_size == Decimal("1")
    assert r.tick_size == Decimal("0.00001")
    assert r.percent_down == Decimal("0.9000")


def test_intent_rounds_to_tick_and_step_and_clears_minimum():
    intent = build_intent(rules=rules(), mark_price="0.05000000", max_notional="6")
    assert intent.price == Decimal("0.04900000")
    assert intent.quantity == Decimal("105")
    assert Decimal("5") <= intent.notional <= Decimal("6")
    assert intent.position_side == "LONG"


def test_cap_below_venue_minimum_is_refused():
    with pytest.raises(ExecutionError, match="notional cap"):
        build_intent(rules=rules(), mark_price="0.05", max_notional="4")


def test_price_outside_percent_band_is_refused():
    with pytest.raises(ExecutionError, match="percent-price"):
        build_intent(
            rules=rules(), mark_price="0.05", max_notional="6", price_distance_fraction="0.2"
        )


def test_client_order_id_fits_the_venue_limit():
    value = client_order_id()
    assert value.startswith("ordivon-smoke-")
    assert len(value) <= 36


def test_submit_never_retries_a_rejection():
    fake = Fake(submit_error=BadRequestError(-2019, "Margin is insufficient."))
    intent = build_intent(rules=rules(), mark_price="0.05", max_notional="6")
    with pytest.raises(OrderRejected):
        submit(fake, intent)
    assert fake.new_order_calls == 1


def test_smoke_submits_then_cancels():
    fake = Fake()
    receipt = smoke(fake, symbol="DOGEUSDT", max_notional="6", settle_seconds=0)
    assert receipt["standing"] == "SUBMITTED_AND_CANCELED"
    assert fake.new_order_calls == 1
    assert receipt["intent"]["timeInForce"] == "GTX"
    assert receipt["settle"]["venueStatus"] == "CANCELED"


def test_unknown_submit_is_resolved_by_query_not_resubmission():
    fake = Fake(submit_error=TimeoutError("read timeout"))
    receipt = smoke(fake, symbol="DOGEUSDT", max_notional="6", settle_seconds=0)
    # The fake never created the order, so the authoritative lookup proves absence.
    assert receipt["standing"] == "NOT_CREATED"
    assert fake.new_order_calls == 1


def test_unknown_with_existing_order_is_adopted_and_canceled():
    class AdoptingFake(Fake):
        def new_order(self, **kwargs):
            self.new_order_calls += 1
            self.orders[kwargs["new_client_order_id"]] = {
                "order_id": 7,
                "client_order_id": kwargs["new_client_order_id"],
                "status": "NEW",
                "orig_qty": "105",
                "executed_qty": "0",
                "price": "0.049",
                "symbol": kwargs["symbol"],
            }
            raise TimeoutError("reply lost")

    fake = AdoptingFake()
    receipt = smoke(fake, symbol="DOGEUSDT", max_notional="6", settle_seconds=0)
    assert receipt["standing"] == "SUBMITTED_AND_CANCELED"
    assert receipt["unknownEffectResolvedByQuery"] is True
    assert fake.new_order_calls == 1


def test_fill_before_cancel_is_reported_not_retried():
    class FillingFake(Fake):
        def cancel_order(self, **kwargs):
            self.cancel_calls += 1
            self.orders[kwargs["orig_client_order_id"]]["status"] = "FILLED"
            raise VenueError(-2011, "Unknown order sent.")

    fake = FillingFake()
    receipt = smoke(fake, symbol="DOGEUSDT", max_notional="6", settle_seconds=0)
    assert receipt["standing"] == "FILLED_DURING_SMOKE"
    assert fake.new_order_calls == 1


def test_smoke_uses_a_fresh_client_order_id_each_time():
    first = smoke(Fake(), symbol="DOGEUSDT", max_notional="6", settle_seconds=0)
    second = smoke(Fake(), symbol="DOGEUSDT", max_notional="6", settle_seconds=0)
    assert first["intent"]["clientOrderId"] != second["intent"]["clientOrderId"]


class VerifyFake:
    def __init__(self, rows):
        self.rows = rows

    def query_order(self, **kwargs):
        for row in self.rows.values():
            if kwargs.get("order_id") is not None and row["order_id"] == kwargs["order_id"]:
                return SimpleNamespace(status=200, data=lambda row=row: row)
            if (
                kwargs.get("orig_client_order_id") is not None
                and row["client_order_id"] == kwargs["orig_client_order_id"]
            ):
                return SimpleNamespace(status=200, data=lambda row=row: row)
        raise VenueError(-2013, "Order does not exist.")

    def cancel_order(self, **kwargs):
        for row in self.rows.values():
            if kwargs.get("order_id") == row["order_id"] or (
                kwargs.get("orig_client_order_id") == row["client_order_id"]
            ):
                row["status"] = "CANCELED"
                return SimpleNamespace(status=200, data=lambda: row)
        raise VenueError(-2011, "Unknown order sent.")

    def current_all_open_orders(self, **kwargs):
        open_rows = [r for r in self.rows.values() if r["status"] in {"NEW", "PARTIALLY_FILLED"}]
        return SimpleNamespace(status=200, data=lambda: open_rows)


def _row(status="NEW", order_id=42):
    return {
        "order_id": order_id,
        "client_order_id": f"x-{order_id}",
        "status": status,
        "executed_qty": "0",
        "orig_qty": "110",
    }


def test_verifier_cancels_a_live_order():
    receipt = {"symbol": "DOGEUSDT", "venueOrderId": "42"}
    fake = VerifyFake({42: _row("NEW")})
    result = verify_receipt(fake, receipt)
    assert result["standing"] == "VERIFIED_CANCELED"
    assert result["canceledByVerifier"] is True
    assert result["openOrderCountAfter"] == 0


def test_verifier_reports_a_fill_instead_of_canceling():
    receipt = {"symbol": "DOGEUSDT", "venueOrderId": "42"}
    fake = VerifyFake({42: _row("FILLED")})
    result = verify_receipt(fake, receipt)
    assert result["standing"] == "VERIFIED_FILLED"
    assert result["canceledByVerifier"] is False


def test_verifier_reports_foreign_open_orders_without_canceling_them():
    receipt = {"symbol": "DOGEUSDT", "venueOrderId": "42"}
    fake = VerifyFake({42: _row("CANCELED"), 99: _row("NEW", order_id=99)})
    result = verify_receipt(fake, receipt)
    assert result["standing"] == "LEFTOVER_FOREIGN_ORDER"
    assert result["foreignOpenOrders"] == [{"orderId": "99", "clientOrderId": "x-99"}]

