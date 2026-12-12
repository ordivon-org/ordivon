from types import SimpleNamespace

import pytest

from ordivon_capital.trading.binance_usdm_execution import verify_receipt


class VenueError(Exception):
    pass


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
        "symbol": "QQQUSDT",
        "client_order_id": f"x-{order_id}",
        "status": status,
        "executed_qty": "0",
        "orig_qty": "110",
    }


def test_verifier_never_cancels_and_rereads_late_fills():
    receipt = {"symbol": "QQQUSDT", "venueOrderId": "42", "clientOrderId": "x-42"}
    fake = VerifyFake({42: dict(_row("PARTIALLY_FILLED"), executed_qty="2")})
    seen = verify_receipt(fake, receipt)
    assert not seen["canceledByVerifier"] and seen["standing"] == "VERIFIED_STILL_OPEN"
    assert fake.rows[42]["status"] == "PARTIALLY_FILLED"
    fake.rows[42].update(status="CANCELED", executed_qty="4")
    final = verify_receipt(fake, receipt)
    assert final["standing"] == "VERIFIED_PARTIAL_TERMINAL" and final["executedQty"] == "4"


def test_client_only_lookup_and_missing_evidence():
    fake = VerifyFake({42: dict(_row("FILLED"), executed_qty="110")})
    receipt = {"symbol": "QQQUSDT", "clientOrderId": "x-42"}
    assert verify_receipt(fake, receipt)["executedQty"] == "110"
    assert verify_receipt(VerifyFake({}), receipt)["standing"] == "UNKNOWN"
    assert (
        verify_receipt(fake, dict(receipt, clientOrderId="other", venueOrderId="42"))["standing"]
        == "CONTRADICTORY"
    )


def test_verifier_reports_a_fill_instead_of_canceling():
    receipt = {"symbol": "QQQUSDT", "venueOrderId": "42"}
    fake = VerifyFake({42: dict(_row("FILLED"), executed_qty="110")})
    result = verify_receipt(fake, receipt)
    assert result["standing"] == "VERIFIED_FILLED"
    assert result["canceledByVerifier"] is False


def test_verifier_reports_foreign_open_orders_without_canceling_them():
    receipt = {"symbol": "QQQUSDT", "venueOrderId": "42"}
    fake = VerifyFake({42: _row("CANCELED"), 99: _row("NEW", order_id=99)})
    result = verify_receipt(fake, receipt)
    assert result["standing"] == "LEFTOVER_FOREIGN_ORDER"
    assert result["foreignOpenOrders"] == [{"orderId": "99", "clientOrderId": "x-99"}]


@pytest.mark.parametrize(
    "status,qty",
    [
        ("PARTIALLY_FILLED", "0"),
        ("CANCELED", "110"),
        ("REJECTED", "1"),
        ("NEW", "1"),
        ("FILLED", "109"),
    ],
)
def test_impossible_terminal_or_open_evidence(status, qty):
    row = dict(_row(status), executed_qty=qty)
    assert (
        verify_receipt(VerifyFake({42: row}), {"symbol": "QQQUSDT", "venueOrderId": 42})["standing"]
        == "CONTRADICTORY"
    )


def test_nested_client_identity_never_confirms_another_symbol():
    venue = VerifyFake({42: _row("CANCELED")})
    receipt = {"symbol": "SPYUSDT", "intent": {"clientOrderId": "x-42"}}
    assert verify_receipt(venue, receipt)["standing"] == "CONTRADICTORY"
    assert verify_receipt(venue, dict(receipt, symbol="QQQUSDT"))["standing"] == "VERIFIED_CANCELED"
