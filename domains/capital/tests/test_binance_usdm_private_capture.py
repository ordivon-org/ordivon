from pathlib import Path

from ordivon_capital.trading.binance_usdm_private_capture import (
    qualification_summary,
)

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


def test_private_runner_defaults_to_runtime_bound_credential_path():
    source = (ROOT / "src/ordivon_capital/trading/binance_usdm_private_capture.py").read_text()
    assert "/run/ordivon/inputs/binance-observer" in source
    assert "/root/.config/ordivon/secrets/binance" not in source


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
            "position_information_v3": {"ok": True, "data": [{"symbol": "SNDKUSDT", "position_amt": "0.1", "entry_price": "SECRETISH"}]},
            "current_all_open_orders": {"ok": True, "data": [{"order_id": 123, "price": "SECRETISH"}]},
            "account_trade_list": {"ok": True, "data": [{"id": 1, "price": "SECRETISH"}]},
        },
    }
    out = qualification_summary(result)
    rendered = str(out)
    assert "SECRETISH" not in rendered
    assert out["positionPresent"] is True
    assert out["positionRowCount"] == 1
    assert out["openOrderCount"] == 1
    assert out["tradeRowCount"] == 1
    assert out["externalFinancialWriteAttempted"] is False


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
    monkeypatch.setattr(sys, "argv", ["capture-binance-usdm-private-r1", "--symbol", "SOXLUSDT"])
    assert m.main() == 3
    output = capsys.readouterr().out
    assert "PRIVATE_ACCOUNT_DO_NOT_PRINT" not in output
    reported = json.loads(output)
    assert reported["standing"] == "READ_ONLY_PRIVATE_REALITY_PARTIAL"
    assert "calls" not in reported

def test_cli_prefers_systemd_bound_credentials(monkeypatch, capsys):
    import sys

    from ordivon_capital.trading import binance_usdm_private_capture as m

    observed = []

    def capture(**kwargs):
        observed.append(kwargs["credential_dir"])
        return {"symbol": "TEST", "standing": "READ_ONLY_PRIVATE_REALITY_PARTIAL", "calls": {}}

    monkeypatch.setattr(m, "capture", capture)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", "/synthetic/operator-bound")
    monkeypatch.setattr(sys, "argv", ["capture", "--symbol", "TEST"])
    assert m.main() == 3
    assert observed[-1] == Path("/synthetic/operator-bound")

    monkeypatch.setattr(sys, "argv", ["capture", "--credential-dir", "/synthetic/explicit","--symbol","TEST"])
    assert m.main() == 3
    assert observed[-1] == Path("/synthetic/explicit")

    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    monkeypatch.setattr(sys, "argv", ["capture","--symbol","TEST"])
    assert m.main() == 3
    assert observed[-1] == Path("/run/ordivon/inputs/binance-observer")
    assert "calls" not in capsys.readouterr().out

def test_capture_delegates_capability_attestation_to_one_module():
    import ast
    source = (ROOT / "src/ordivon_capital/trading/binance_usdm_private_capture.py").read_text()
    module = ast.parse(source)
    # The capture never calls the wallet permission endpoint itself: one module
    # owns capability attestation, the capture only embeds its result.
    assert "get_api_key_permission" not in source
    assert "probe_or_unavailable" in source
    assert "permission_gate" not in {n.name for n in module.body if isinstance(n, ast.FunctionDef)}

    expected = {"account_information_v3", "futures_account_balance_v3",
                "futures_account_configuration", "get_current_multi_assets_mode",
                "get_current_position_mode", "notional_and_leverage_brackets",
                "position_adl_quantile_estimation", "position_information_v3",
                "current_all_open_orders", "account_trade_list",
                "query_order"}

    actual = {n.attr for n in ast.walk(module) if isinstance(n, ast.Attribute)
              and isinstance(n.value, ast.Name) and n.value.id == "usdm"}
    assert actual == expected


def test_cli_readiness_uses_only_one_bound_signed_read(monkeypatch, capsys):
    import json
    import sys
    from types import SimpleNamespace

    from ordivon_capital.trading import binance_usdm_private_capture as m

    seen = []
    bound = Path("/synthetic/systemd-bound")
    def open_observer(path, *, usdm_proxy_host, usdm_proxy_port, retries):
        seen.append((path, usdm_proxy_host, usdm_proxy_port, retries))
        def account(**kwargs):
            seen.append(kwargs)
            return SimpleNamespace(status=200, data=lambda: {"can_trade": False, "private": "DO_NOT_PRINT"})
        return SimpleNamespace(futures_account_configuration=account)

    monkeypatch.setattr(m, "_open_observer", open_observer, raising=False)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(bound))
    monkeypatch.setattr(sys, "argv", ["capture", "--check-read-access"])
    assert m.main() == 0
    assert seen == [(bound, "127.0.0.1", 19287, 0), {"recv_window": 5000}]
    out = capsys.readouterr()
    assert "DO_NOT_PRINT" not in out.out + out.err
    assert json.loads(out.out) == {
        "method": "futures_account_configuration",
        "standing": "SIGNED_READ_CONFIRMED",
        "externalFinancialWriteAttempted": False,
    }


def test_readiness_discloses_neither_sdk_exception_nor_unrecognized_payload(monkeypatch, capsys):
    import json
    import sys
    from types import SimpleNamespace

    from ordivon_capital.trading import binance_usdm_private_capture as m

    def failed(**kwargs):
        raise RuntimeError("SYNTHETIC_ERROR_DO_NOT_PRINT")

    monkeypatch.setattr(sys, "argv", ["capture", "--check-read-access"])
    for account, standing in (
        (failed, "SIGNED_READ_NOT_CONFIRMED"),
        (lambda **kw: SimpleNamespace(status=200, data=lambda: {"can_trade": "SYNTHETIC_BODY"}),
         "SIGNED_READ_RESPONSE_UNRECOGNIZED"),
    ):
        monkeypatch.setattr(m, "_open_observer", lambda *a, **kw: SimpleNamespace(
            futures_account_configuration=account))
        assert m.main() == 3
        out = capsys.readouterr()
        assert json.loads(out.out)["standing"] == standing
        assert "SYNTHETIC" not in out.out + out.err


def test_readiness_rejects_caller_selected_materials_and_file_output(monkeypatch):
    import sys

    import pytest

    from ordivon_capital.trading import binance_usdm_private_capture as m

    monkeypatch.setattr(m, "_open_observer", lambda *a, **kw: pytest.fail("no client before rejection"))
    for option in ("--credential-dir", "--output"):
        monkeypatch.setattr(sys, "argv", ["capture", "--check-read-access", option, "/synthetic"])
        with pytest.raises(SystemExit) as exc:
            m.main()
        assert exc.value.code == 2


def _fake_usdm(*, query=None, trades=()):
    from types import SimpleNamespace

    class Api:
        def __getattr__(self, name):
            def call(**kwargs):
                if name == "query_order" and query is not None:
                    return query()
                if name == "account_trade_list":
                    return SimpleNamespace(status=200, data=lambda: list(trades))
                if name == "futures_account_configuration":
                    return SimpleNamespace(status=200, data=lambda: {"can_trade": True})
                return SimpleNamespace(status=200, data=lambda: [])

            return call

    return Api()


def test_capability_attestation_is_an_adjunct_not_a_read_precondition(monkeypatch, tmp_path):
    from ordivon_capital.trading import binance_usdm_private_capture as m

    (tmp_path / "api_key").write_text("synthetic")
    (tmp_path / "private.pem").write_text("synthetic")
    monkeypatch.setattr(m, "_open_observer", lambda *a, **k: _fake_usdm())
    monkeypatch.setattr(
        "ordivon_capital.trading.binance_key_permission.probe_or_unavailable",
        lambda *a, **k: {"standing": "ATTESTATION_UNAVAILABLE", "observed": {},
                         "class": "UNATTESTED", "readAttested": False, "fundSafe": False},
    )
    result = m.capture(symbol="BTCUSDT", credential_dir=tmp_path)
    assert result["standing"] == "READ_ONLY_PRIVATE_REALITY_CAPTURED"
    assert result["credentialRestrictions"]["standing"] == "ATTESTATION_UNAVAILABLE"
    assert result["externalFinancialWriteAttempted"] is False
    assert result["privateAccountDataUsed"] is True


def _attest_ok():
    return {"standing": "ATTESTED", "observed": {"enableReading": True},
            "class": "EXECUTOR_ORDER_CAPABLE", "readAttested": True, "fundSafe": True}


def test_exact_lookup_reports_authoritative_absence(monkeypatch, tmp_path):
    from ordivon_capital.trading import binance_usdm_private_capture as m

    class OrderDoesNotExist(Exception):
        def __init__(self):
            super().__init__(-2013, "Order does not exist.")

    def order_missing():
        raise OrderDoesNotExist()

    (tmp_path / "api_key").write_text("synthetic")
    (tmp_path / "private.pem").write_text("synthetic")
    monkeypatch.setattr(m, "_open_observer", lambda *a, **k: _fake_usdm(query=order_missing))
    monkeypatch.setattr(
        "ordivon_capital.trading.binance_key_permission.probe_or_unavailable",
        lambda *a, **k: _attest_ok(),
    )
    result = m.capture(symbol="BTCUSDT", credential_dir=tmp_path, client_order_id="c1")
    assert result["exactLookup"] == {
        "venue": "BINANCE",
        "clientOrderId": "c1",
        "authoritative": True,
        "querySucceeded": True,
        "orderFound": False,
        "fillFound": None,
    }
    assert "query_order" not in result["calls"]


def test_exact_lookup_transport_failure_is_not_proof_of_absence(monkeypatch, tmp_path):
    from ordivon_capital.trading import binance_usdm_private_capture as m

    def failed():
        raise RuntimeError("network down")

    (tmp_path / "api_key").write_text("synthetic")
    (tmp_path / "private.pem").write_text("synthetic")
    monkeypatch.setattr(m, "_open_observer", lambda *a, **k: _fake_usdm(query=failed))
    monkeypatch.setattr(
        "ordivon_capital.trading.binance_key_permission.probe_or_unavailable",
        lambda *a, **k: _attest_ok(),
    )
    result = m.capture(symbol="BTCUSDT", credential_dir=tmp_path, client_order_id="c1")
    assert result["exactLookup"]["querySucceeded"] is False
    assert result["exactLookup"]["orderFound"] is False
    assert result["exactLookup"]["reason"] == "RuntimeError"


def test_exact_lookup_returns_the_filled_order_and_its_fill(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from ordivon_capital.trading import binance_usdm_private_capture as m

    order = {
        "order_id": 42, "client_order_id": "c1", "symbol": "BTCUSDT",
        "status": "FILLED", "orig_qty": "0.1", "executed_qty": "0.1",
        "price": "0", "side": "BUY", "position_side": "BOTH", "type": "MARKET",
        "time_in_force": "GTC", "reduce_only": False, "close_position": False,
        "time": 1, "update_time": 2,
    }
    trade = {"id": 7, "order_id": 42, "symbol": "BTCUSDT", "qty": "0.1", "price": "100",
             "commission": "0.01", "commission_asset": "USDT", "side": "BUY"}

    (tmp_path / "api_key").write_text("synthetic")
    (tmp_path / "private.pem").write_text("synthetic")
    monkeypatch.setattr(
        m, "_open_observer",
        lambda *a, **k: _fake_usdm(
            query=lambda: SimpleNamespace(status=200, data=lambda: order), trades=[trade]
        ),
    )
    monkeypatch.setattr(
        "ordivon_capital.trading.binance_key_permission.probe_or_unavailable",
        lambda *a, **k: _attest_ok(),
    )
    result = m.capture(symbol="BTCUSDT", credential_dir=tmp_path, client_order_id="c1")
    assert result["exactLookup"]["querySucceeded"] is True
    assert result["exactLookup"]["orderFound"] is True
    assert result["exactLookup"]["venueOrderId"] == "42"
    assert result["exactLookup"]["fillFound"] is True
    assert result["calls"]["query_order"]["data"] is order




def test_trade_coverage_requires_all_pages_and_exact_sum(monkeypatch):
    from ordivon_capital.trading import binance_usdm_private_capture as module
    from types import SimpleNamespace
    client=SimpleNamespace(account_trade_list=None)
    calls=[]
    def page(name, fn, **kwargs):
        calls.append(kwargs)
        return {"data":[{"symbol":"QQQUSDT","order_id":9,"id":i,"qty":"0.01"} for i in (range(1000) if "order_id" in kwargs else [1000])]}
    monkeypatch.setattr(module,"_call",page)
    order={"order_id":9,"executed_qty":"10.01"}
    assert len(module._order_trades(client,"QQQUSDT",order))==1001
    assert calls[0]["order_id"]==9 and calls[1]["from_id"]==1000 and "order_id" not in calls[1]
    assert module._order_trades(client,"QQQUSDT",dict(order,executed_qty="10.02")) is None
    monkeypatch.setattr(module,"_call",lambda *a,**kw: {"ok":False})
    assert module._order_trades(client,"QQQUSDT",order) is None
