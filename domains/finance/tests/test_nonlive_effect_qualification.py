from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "tools/nautilus_rc4/nonlive_effect_qualification.py"

spec = importlib.util.spec_from_file_location("nautilus_rc4_nonlive_effect_qualification", MODULE_PATH)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

reconcile_nautilus_episode = module.reconcile_nautilus_episode
reconcile_unknown_after_submission = module.reconcile_unknown_after_submission


def episode(status: str, *, filled: str = "0", fills=None):
    return {
        "orders": [{
            "client_order_id": "C1",
            "account_id": "BINANCE-001",
            "venue_order_id": "V1" if status != "DENIED" else "nan",
            "instrument_id": "BTCUSDT.BINANCE",
            "side": "BUY",
            "type": "MARKET",
            "time_in_force": "GTC",
            "status": status,
            "quantity": "1.000000",
            "filled_qty": filled,
            "ts_last": 1000000000,
            "avg_px": "50000.00" if filled != "0" else "nan",
        }],
        "fills": fills or [],
    }


def test_fill_consumes():
    x = reconcile_nautilus_episode(episode("FILLED", filled="1", fills=[{
        "client_order_id":"C1","venue_order_id":"V1","trade_id":"T1","instrument_id":"BTCUSDT.BINANCE","last_qty":"1","last_px":"50000",
        "commission_amount":"0.05005000","commission_currency":"USDT","ts_event_ns":1000000000
    }]))
    assert x["reconciliation"]["reservationResolution"] == "POST_PENDING_TRANSFER"


def test_cancel_releases():
    x = reconcile_nautilus_episode(episode("CANCELED"))
    assert x["reconciliation"]["standing"] == "RECONCILED_ZERO_FILL_TERMINAL"
    assert x["reconciliation"]["reservationResolution"] == "VOID_PENDING_TRANSFER"


def test_local_deny_maps_to_terminal_reject_and_releases():
    x = reconcile_nautilus_episode(episode("DENIED"))
    assert x["reality"]["orderHistory"][0]["status"] == "REJECTED"
    assert x["reconciliation"]["reservationResolution"] == "VOID_PENDING_TRANSFER"


def test_unknown_after_submission_retains():
    x = reconcile_unknown_after_submission(client_order_id="C1", quantity="1")
    assert x["reconciliation"]["standing"] == "UNKNOWN"
    assert x["reconciliation"]["reservationResolution"] == "NO_MUTATION"


def test_nautilus_partial_fill_is_not_full_reservation_post():
    x = reconcile_nautilus_episode(
        episode(
            "PARTIALLY_FILLED", filled="0.4",
            fills=[{
                "client_order_id": "C1", "venue_order_id": "V1",
                "trade_id": "T-partial", "instrument_id": "BTCUSDT.BINANCE",
                "last_qty": "0.4", "last_px": "50000",
                "commission_amount":"0.002","commission_currency":"BTC","ts_event_ns":1000000000,
            }],
        )
    )
    assert x["reconciliation"]["standing"] == "PARTIAL_EXECUTION_UNSETTLED"
    assert x["reconciliation"]["reservationResolution"] == "NO_MUTATION"

def test_native_fill_facts_are_not_overwritten():
    raw = episode("FILLED", filled="1", fills=[{
        "client_order_id":"C1","venue_order_id":"V1","trade_id":"T1",
        "instrument_id":"BTCUSDT.BINANCE","last_qty":"1","last_px":"50000",
        "commission_amount":"0.05005000","commission_currency":"USDT",
        "ts_event_ns":1234567890,
    }])
    result = reconcile_nautilus_episode(raw)["reality"]
    fill = result["fills"][0]
    assert (fill["commission"], fill["commissionAsset"], fill["venueTimestampMs"]) == ("0.05005000","USDT",1234)
    assert result["orderHistory"][0]["venueTimestampMs"] == 1000
    raw["fills"][0]["commission_amount"] = "-0.001"
    raw["fills"][0]["commission_currency"] = "BTC"
    fill = reconcile_nautilus_episode(raw)["reality"]["fills"][0]
    assert (fill["commission"], fill["commissionAsset"]) == ("-0.001","BTC")


@pytest.mark.parametrize("field", ["commission_amount","commission_currency","ts_event_ns","trade_id","instrument_id","venue_order_id","last_qty","last_px"])
def test_missing_native_fill_fact_is_not_invented(field):
    row = {"client_order_id":"C1","venue_order_id":"V1","trade_id":"T1",
           "instrument_id":"BTCUSDT.BINANCE","last_qty":"1","last_px":"50000",
           "commission_amount":"0.01","commission_currency":"USDT","ts_event_ns":1000000000}
    del row[field]
    with pytest.raises(module.NonLiveQualificationError):
        reconcile_nautilus_episode(episode("FILLED", filled="1", fills=[row]))


def test_native_account_position_snapshot_is_consumed_without_reconstruction():
    raw = episode("CANCELED")
    raw["nativeAccount"] = {
        "accountId": "BINANCE-001",
        "tsEventNs": 2000000000,
        "balances": [{"type": "AccountBalance", "currency": "USDT",
                      "total": "100.00000000", "free": "90.00000000", "locked": "10.00000000"}],
        "openPositions": [{"account_id": "BINANCE-001", "instrument_id": "BTCUSDT.BINANCE",
                           "position_id": "P1", "side": "LONG", "quantity": "0.001000",
                           "avg_px_open": "50050", "ts_last": 1000000000}],
    }
    result = reconcile_nautilus_episode(raw)["reality"]
    assert result["balances"] == [{"asset": "USDT", "total": "100.00000000",
                                   "available": "90.00000000", "locked": "10.00000000"}]
    assert result["positions"] == [{"accountId": "BINANCE-001", "positionId": "P1",
                                    "instrumentId": "BTCUSDT.BINANCE", "positionSide": "LONG",
                                    "quantity": "0.001000", "entryPx": "50050", "venueTimestampMs": 1000}]
    assert result["coverage"]["accountComplete"] is True
    assert result["coverage"]["positionsComplete"] is True
    assert result["accountId"] == "BINANCE-001"
    assert result["realMoney"] is False


@pytest.mark.parametrize("defect", ["wrong-account", "missing-balance", "duplicate-balance", "invalid-total", "inconsistent-total", "empty-balances", "wrong-order-account", "missing-position-set"])
def test_incomplete_native_account_evidence_cannot_claim_coverage(defect):
    raw = episode("CANCELED")
    balance = {"type": "AccountBalance", "currency": "USDT",
               "total": "100", "free": "90", "locked": "10"}
    raw["nativeAccount"] = {"accountId": "BINANCE-001", "tsEventNs": 1000000000,
                            "balances": [balance], "openPositions": []}
    a = raw["nativeAccount"]
    if defect == "wrong-account":
        a["openPositions"] = [{"account_id": "OTHER", "position_id": "P1",
                               "instrument_id": "BTCUSDT.BINANCE", "side": "LONG",
                               "quantity": "1", "avg_px_open": "50000", "ts_last": 1000000000}]
    elif defect == "missing-balance":
        del balance["free"]
    elif defect == "duplicate-balance":
        a["balances"].append(dict(balance))
    elif defect == "invalid-total":
        balance["total"] = "NaN"
    elif defect == "inconsistent-total":
        balance["total"] = "101"
    elif defect == "empty-balances":
        a["balances"] = []
    elif defect == "wrong-order-account":
        raw["orders"][0]["account_id"] = "OTHER"
    else:
        del a["openPositions"]
    with pytest.raises(module.NonLiveQualificationError):
        reconcile_nautilus_episode(raw)


def test_historical_episode_does_not_invent_account_coverage():
    result = reconcile_nautilus_episode(episode("CANCELED"))["reality"]
    assert result["balances"] == result["positions"] == []
    assert result["coverage"]["accountComplete"] is False
    assert result["coverage"]["positionsComplete"] is False
