from __future__ import annotations

import pytest

from ordivon_capital.governance.read_circuit import (
    ReadCircuitError,
    compile_readonly_circuit,
    run_readonly_circuit,
)
from ordivon_capital.trading.binance_usdm_private_capture import qualification_summary
from ordivon_capital.trading.private_reality import (
    normalize_binance_observer,
    normalize_binance_usdm_observer,
)


def test_usdm_malformed_success_is_not_complete_account_coverage():
    snapshot = normalize_binance_usdm_observer(
        {
            "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
            "externalFinancialWriteAttempted": False,
            "calls": {
                "position_information_v3": {"ok": True, "data": {"message": "not a position list"}},
                "current_all_open_orders": {"ok": True, "data": {"error": "not an order list"}},
            },
        }
    )
    assert snapshot["positions"] == []
    assert snapshot["openOrders"] == []
    assert snapshot["coverage"]["positionsComplete"] is False
    assert snapshot["coverage"]["openOrdersComplete"] is False


def test_spot_success_does_not_imply_account_or_all_symbol_coverage():
    snapshot = normalize_binance_observer(
        {
            "status": "success",
            "extensions": {"externalFinancialWriteAttempted": False},
            "calls": {
                "account_get_account": {
                    "ok": True, "response": {"data": {"balances": {"USDT": "10"}}}
                },
                "instrument:BTCUSDT:account_open_orders": {
                    "ok": True, "response": {"data": []}
                },
            },
        }
    )
    assert snapshot["coverage"]["accountComplete"] is False
    assert snapshot["coverage"]["openOrdersComplete"] is False
    assert snapshot["coverage"]["openOrdersScope"] == "SYMBOL_SCOPED"


def test_qualification_summary_does_not_turn_failed_or_malformed_reads_into_zero():
    result = {
        "symbol": "SOXLUSDT",
        "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "externalFinancialWriteAttempted": False,
        "calls": {
            "position_information_v3": {"ok": True, "data": {"unexpected": "shape"}},
            "current_all_open_orders": {"ok": False, "errorType": "TimeoutError"},
            "account_trade_list": {"ok": True, "data": []},
            "get_income_history": {"ok": True, "data": []},
        },
    }
    summary = qualification_summary(result)
    assert summary["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"
    assert summary["positionRowCount"] is None
    assert summary["activePositionCount"] is None
    assert summary["openOrderCount"] is None
    assert summary["tradeRowCount"] == 0
    assert summary["incomeSampleRowCount"] == 0


def test_risk_circuit_must_not_silently_drop_open_orders_from_exposure():
    circuit = compile_readonly_circuit(goal={"kind": "PORTFOLIO_RISK_R1"})
    portfolio = {
        "equityUsd": "100",
        "availableEquityUsd": "10",
        "positions": [],
        "openOrders": [
            {"instrumentId": "SOXLUSDT", "side": "BUY", "originalQty": "4.18", "price": "90"}
        ],
    }
    with pytest.raises(ReadCircuitError, match="openOrders"):
        run_readonly_circuit(circuit=circuit, inputs={"portfolio": portfolio})


def test_spot_per_symbol_history_and_fills_are_not_whole_account_coverage():
    snapshot = normalize_binance_observer(
        {
            "status": "success",
            "extensions": {"externalFinancialWriteAttempted": False},
            "calls": {
                "account_get_account": {
                    "ok": True, "response": {"data": {"balances": []}}
                },
                "instrument:BTCUSDT:account_all_orders": {
                    "ok": True, "response": {"data": []}
                },
                "instrument:BTCUSDT:account_my_trades": {
                    "ok": True, "response": {"data": []}
                },
            },
        }
    )
    assert snapshot["coverage"]["accountComplete"] is True
    assert snapshot["coverage"]["orderHistoryComplete"] is False
    assert snapshot["coverage"]["fillsComplete"] is False
    assert snapshot["coverage"]["orderHistoryScope"] == "SYMBOL_SCOPED"
    assert snapshot["coverage"]["fillsScope"] == "SYMBOL_SCOPED"


def test_usdm_valid_empty_lists_are_confirmed_zero_not_unknown():
    summary = qualification_summary(
        {
            "symbol": "SOXLUSDT",
            "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
            "calls": {
                "position_information_v3": {"ok": True, "data": []},
                "current_all_open_orders": {"ok": True, "data": []},
            },
        }
    )
    assert summary["positionRowCount"] == 0
    assert summary["activePositionCount"] == 0
    assert summary["openOrderCount"] == 0
    # Known zero rows do not establish whole-account completeness.
    assert summary["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"


def test_usdm_capture_marks_malformed_success_payload_as_failed_observation():
    from ordivon_capital.trading.binance_usdm_private_capture import _call

    class MalformedResponse:
        def data(self):
            return {"message": "unexpected object for order array"}

    observed = _call("current_all_open_orders", lambda: MalformedResponse())
    assert observed["ok"] is False
    assert observed["errorType"] == "ProviderPayloadShapeError"
    assert "data" not in observed


def test_usdm_capture_accepts_genuine_empty_list_observation():
    from ordivon_capital.trading.binance_usdm_private_capture import _call

    class EmptyResponse:
        def data(self):
            return []

    assert _call("current_all_open_orders", lambda: EmptyResponse()) == {
        "ok": True, "data": []
    }


def test_usdm_partial_account_object_does_not_invent_zero_wallet_or_margin():
    snapshot = normalize_binance_usdm_observer(
        {
            "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
            "externalFinancialWriteAttempted": False,
            "calls": {
                "account_information_v3": {
                    "ok": True, "data": {"can_trade": True}
                }
            },
        }
    )
    assert snapshot["coverage"]["accountComplete"] is False
    assert snapshot["accountRisk"]["totalWalletBalance"] is None
    assert snapshot["accountRisk"]["availableBalance"] is None
    assert snapshot["accountRisk"]["totalInitialMargin"] is None


def test_usdm_summary_complete_requires_all_mandatory_sdk_gets():
    required = (
        "account_information_v3", "futures_account_balance_v3",
        "futures_account_configuration", "get_current_multi_assets_mode",
        "get_current_position_mode", "position_information_v3",
        "current_all_open_orders", "current_all_algo_open_orders",
    )
    calls = {name: {"ok": True, "data": {}} for name in required}
    calls["account_information_v3"]["data"] = {
        "total_initial_margin": "0", "total_maint_margin": "0",
        "total_wallet_balance": "0", "total_unrealized_profit": "0",
        "total_margin_balance": "0", "available_balance": "0",
    }
    for name in ("futures_account_balance_v3", "position_information_v3", "current_all_open_orders", "current_all_algo_open_orders"):
        calls[name]["data"] = []
    summary = qualification_summary({
        "symbol": None, "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED", "calls": calls,
    })
    assert summary["positionRowCount"] == 0
    assert summary["openOrderCount"] == 0
    assert summary["standing"] == "READ_ONLY_PRIVATE_REALITY_CAPTURED"
