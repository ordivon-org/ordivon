from ordivon_capital.trading.binance_usdm_private_capture import _call, qualification_summary
from ordivon_capital.trading.private_reality import (
    normalize_binance_observer,
    normalize_binance_usdm_observer,
)


class _R:
    def __init__(self, v): self.v = v
    def data(self): return self.v


def test_private_sdk_rejects_error_record_inside_success_list():
    response = _call("current_all_open_orders", lambda: _R([{"error": "UNKNOWN_SYMBOL"}]))
    assert response["ok"] is False
    assert response["errorType"] == "ProviderPayloadShapeError"


def test_usdm_record_missing_position_amt_cannot_prove_zero_position():
    source = {
        "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "externalFinancialWriteAttempted": False,
        "calls": {"position_information_v3": {"ok": True, "data": [{"symbol": "SOXLUSDT"}]}}
    }
    snapshot = normalize_binance_usdm_observer(source)
    assert snapshot["coverage"]["positionsComplete"] is False
    assert snapshot["positions"] == []


def test_spot_account_missing_amounts_must_not_fabricate_zero():
    result = normalize_binance_observer({
       "status": "success",
       "extensions": {"externalFinancialWriteAttempted": False},
       "calls": {
           "account_get_account": {"ok": True, "response": {"data": {"balances": [{"asset": "USDT"}]}}}
       }
    })
    assert result["coverage"]["accountComplete"] is False
    assert result["balances"] == []


def test_summary_missing_required_account_get_not_full_capture():
    summary = qualification_summary({
        "symbol": "SOXLUSDT", "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "calls": {
            "position_information_v3": {"ok": True, "data": []},
            "current_all_open_orders": {"ok": True, "data": []},
            "account_information_v3": {"ok": False, "errorType": "NetworkError"}
        }
    })
    assert summary["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"


def test_usdm_summary_rejects_structurally_empty_account_success():
    required = (
        "account_information_v3", "futures_account_balance_v3",
        "futures_account_configuration", "get_current_multi_assets_mode",
        "get_current_position_mode", "position_information_v3",
        "current_all_open_orders",
    )
    calls = {name: {"ok": True, "data": {}} for name in required}
    calls["futures_account_balance_v3"]["data"] = []
    calls["position_information_v3"]["data"] = []
    calls["current_all_open_orders"]["data"] = []
    result = qualification_summary({
        "symbol": None, "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "calls": calls,
    })
    assert result["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"
