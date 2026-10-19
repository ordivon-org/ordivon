from pathlib import Path

from ordivon_capital.trading.binance_usdm_private_capture import qualification_summary

ROOT = Path(__file__).resolve().parents[1]


def test_private_capture_source_has_no_trade_or_mutation_calls():
    source = (ROOT / "src/ordivon_capital/trading/binance_usdm_private_capture.py").read_text()
    forbidden = (
        ".new_order(",
        ".change_initial_leverage(",
        ".change_margin_type(",
        ".change_position_mode(",
        ".change_multi_assets_mode(",
        ".modify_",
        ".cancel_",
        "stock/contract",
    )
    assert all(token not in source for token in forbidden)


def test_private_runner_defaults_to_systemd_bound_credential_path():
    source = (ROOT / "src/ordivon_capital/trading/binance_usdm_private_capture.py").read_text()
    assert 'os.environ.get("CREDENTIALS_DIRECTORY")' in source
    assert "/run/ordivon/inputs/binance-observer" not in source
    assert "/root/.config/ordivon/secrets/binance" not in source


def test_cli_prefers_systemd_bound_credential_directory(monkeypatch, capsys):
    import sys

    from ordivon_capital.trading import binance_usdm_private_capture as module

    observed = {}

    def fake_capture(**kwargs):
        observed.update(kwargs)
        return {"standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED"}

    monkeypatch.setenv("CREDENTIALS_DIRECTORY", "/run/credentials/capture-bound-test")
    monkeypatch.setattr(module, "capture", fake_capture)
    monkeypatch.setattr(module, "qualification_summary", lambda result: {
        "standing": result["standing"]
    })
    monkeypatch.setattr(sys, "argv", ["capture-binance-usdm-private-r1", "--symbol", "SOXLUSDT"])
    assert module.main() == 0
    assert observed["credential_dir"] == Path("/run/credentials/capture-bound-test")
    assert "READ_ONLY_PRIVATE_REALITY_CAPTURED" in capsys.readouterr().out


def test_cli_rejects_missing_credential_binding(monkeypatch):
    import sys

    import pytest

    from ordivon_capital.trading import binance_usdm_private_capture as module

    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setattr(sys, "argv", ["capture-binance-usdm-private-r1"])
    monkeypatch.setattr(module, "capture", lambda **kwargs: pytest.fail("unbound capture"))
    with pytest.raises(SystemExit) as error:
        module.main()
    assert error.value.code == 2


def test_qualification_summary_omits_account_values_and_order_trade_details():
    result = {
        "symbol": "SNDKUSDT",
        "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "privateAccountDataUsed": True,
        "calls": {
            "account_information_v3": {"ok": True, "data": {"total_wallet_balance": "SECRETISH"}},
            "futures_account_configuration": {"ok": True, "data": {"can_trade": True}},
            "get_current_multi_assets_mode": {"ok": True, "data": {"multi_assets_margin": False}},
            "get_current_position_mode": {"ok": True, "data": {"dual_side_position": False}},
            "notional_and_leverage_brackets": {"ok": True, "data": {"actual_instance": []}},
            "position_adl_quantile_estimation": {"ok": True, "data": {"symbol": "SNDKUSDT"}},
            "position_information_v3": {
                "ok": True,
                "data": [{"symbol": "SNDKUSDT", "position_amt": "0.1", "entry_price": "SECRETISH"}],
            },
            "current_all_open_orders": {
                "ok": True,
                "data": [{"order_id": 123, "price": "SECRETISH"}],
            },
            "account_trade_list": {"ok": True, "data": [{"id": 1, "price": "SECRETISH"}]},
            "get_income_history": {"ok": True, "data": [{"income": "SECRETISH"}]},
        },
    }
    out = qualification_summary(result)
    rendered = str(out)
    assert "SECRETISH" not in rendered
    assert out["sndkPositionPresent"] is True
    assert out["positionRowCount"] == 1
    assert out["activePositionCount"] == 1
    assert out["openOrderCount"] == 1
    assert out["tradeRowCount"] == 1
    assert out["incomeSampleRowCount"] == 1
    assert out["incomeHistoryComplete"] is False
    assert out["externalFinancialWriteAttempted"] is False


def test_broad_position_reads_use_official_sdk_without_symbol_filter():
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1]
        / "src/ordivon_capital/trading/binance_usdm_private_capture.py"
    ).read_text()
    assert "usdm.position_information_v3,\n            recv_window=5000" in src
    assert "usdm.current_all_open_orders,\n            recv_window=5000" in src
    assert 'parser.add_argument("--symbol", default=None)' in src


def test_binance_runner_uses_network_owner_native_readiness():
    runner = (ROOT / "scripts/capture-binance-usdm-private-r1").read_text()
    assert "/usr/local/libexec/network-v2/finance-ready" in runner
    assert "check-network-v2-public-data" not in runner
    assert "finance-ready binance-wallet" not in runner


def test_old_permission_gate_is_absent_from_observer_source():
    source = (ROOT / "src/ordivon_capital/trading/binance_usdm_private_capture.py").read_text()
    for obsolete in (
        "WRITE_CAPABLE_PERMISSION_FIELDS",
        "permission_gate(",
        "credentialReadOnly",
        "writeCapablePermissions",
        "permissionGate",
        "get_api_key_permission",
        "PERMISSION_NOT_READ_ONLY",
    ):
        assert obsolete not in source


def test_sdk_read_is_truth_source_not_permissions_metadata():
    from ordivon_capital.trading.private_reality import normalize_binance_usdm_observer

    x = normalize_binance_usdm_observer(
        {
            "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
            "externalFinancialWriteAttempted": False,
            "permissionGate": {"safe": False},
            "calls": {"account_information_v3": {"ok": True, "data": {}}},
        }
    )
    assert x["permissionStanding"] == "USER_DATA_GET_VERIFIED"


def test_legacy_permission_metadata_cannot_claim_success_without_provider_get():
    from ordivon_capital.trading.private_reality import normalize_binance_usdm_observer

    snapshot = normalize_binance_usdm_observer(
        {
            "standing": "READ_ONLY_PRIVATE_REALITY_PARTIAL",
            "externalFinancialWriteAttempted": False,
            "permissionGate": {"safe": True},
            "calls": {},
        }
    )
    assert snapshot["permissionStanding"] == "NOT_VERIFIED"



def test_algo_orders_are_required_separately_from_regular_open_orders():
    snapshot = {
        "symbol": "SOXLUSDT",
        "standing": "READ_ONLY_PRIVATE_REALITY_CAPTURED",
        "privateAccountDataUsed": True,
        "calls": {
            "account_information_v3": {"ok": True, "data": {
                "total_wallet_balance": "100", "total_unrealized_profit": "0",
                "total_maint_margin": "0",
                "total_margin_balance": "100", "total_initial_margin": "0",
                "available_balance": "100",
            }},
            "futures_account_balance_v3": {"ok": True, "data": []},
            "futures_account_configuration": {"ok": True, "data": {"can_trade": True}},
            "get_current_multi_assets_mode": {"ok": True, "data": {"multi_assets_margin": True}},
            "get_current_position_mode": {"ok": True, "data": {"dual_side_position": True}},
            "position_information_v3": {"ok": True, "data": []},
            "current_all_open_orders": {"ok": True, "data": []},
            "notional_and_leverage_brackets": {"ok": True, "data": []},
        },
        "externalFinancialWriteAttempted": False,
    }
    partial = qualification_summary(snapshot)
    assert partial["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"
    assert partial["algoOrdersObserved"] is False
    assert partial["algoOpenOrderCount"] is None
    snapshot["calls"]["current_all_algo_open_orders"] = {"ok": True, "data": [
        {"symbol": "SOXLUSDT", "algo_id": 88, "trigger_price": "123.45"},
    ]}
    complete = qualification_summary(snapshot)
    assert complete["algoOrdersObserved"] is True
    assert complete["algoOpenOrderCount"] == 1
    assert complete["openOrderCount"] == 0
    assert "123.45" not in str(complete)
    snapshot["calls"]["current_all_algo_open_orders"] = {"ok": True, "data": {"orders": []}}
    assert qualification_summary(snapshot)["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"


def test_private_capture_must_query_independent_open_algo_orders_with_official_sdk():
    source = (ROOT / "src/ordivon_capital/trading/binance_usdm_private_capture.py").read_text()
    assert "usdm.current_all_algo_open_orders" in source
    assert '"current_all_algo_open_orders"' in source



def test_cli_stdout_never_contains_raw_private_account_payload(monkeypatch, capsys):
    import json
    import sys

    from ordivon_capital.trading import binance_usdm_private_capture as m

    monkeypatch.setattr(m, "capture", lambda **kwargs: {
        "symbol": "SOXLUSDT",
        "standing": "READ_ONLY_PRIVATE_REALITY_PARTIAL",
        "privateAccountDataUsed": True,
        "externalFinancialWriteAttempted": False,
        "calls": {
            "account_information_v3": {
                "ok": True,
                "data": {"total_wallet_balance": "PRIVATE_ACCOUNT_DO_NOT_PRINT"},
            }
        },
    })
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", "/run/credentials/fake-observer")
    monkeypatch.setattr(sys, "argv", ["capture-binance-usdm-private-r1", "--symbol", "SOXLUSDT"])
    assert m.main() == 3
    output = capsys.readouterr().out
    assert "PRIVATE_ACCOUNT_DO_NOT_PRINT" not in output
    reported = json.loads(output)
    assert reported["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"
    assert "calls" not in reported
