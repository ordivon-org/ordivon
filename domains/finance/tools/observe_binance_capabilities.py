"""Operator-side, bounded acquisition. stdout contains no raw provider records or key IDs."""

from __future__ import annotations

import argparse
import json
import re
import runpy
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

from ordivon_capital.binance_sdk import unwrap_sdk_oneof
from ordivon_capital.trading.binance_key_permission import (
    BinanceKeyPermissionError,
    account_binding,
    attest,
    permission_facts,
    probe_or_unavailable,
)


def observe(call):
    try:
        response = call()
        if response.status != 200:
            return {"result": "ERROR", "http": response.status}, None
        return {"result": "OK", "http": 200}, unwrap_sdk_oneof(response.data())
    except Exception as err:
        code = getattr(err, "error_code", None)
        if not isinstance(code, int):
            code = next((arg for arg in err.args if type(arg) is int), None)
        return {"result": "ERROR", "error": type(err).__name__, "code": code}, None


def rule(row):
    for f in row.get("filters", []):
        f = f.get("actual_instance") or f
        if f.get("filter_type") in {"MIN_NOTIONAL", "NOTIONAL"}:
            value = f.get("notional") or f.get("min_notional")
            return str(value) if value is not None else None
    return None


def usdm(bound, precheck, symbols):
    from ordivon_capital.trading.binance_usdm_private_capture import _open_observer

    c = _open_observer(bound, usdm_proxy_host="127.0.0.1", usdm_proxy_port=19287, retries=0)
    permission = probe_or_unavailable(bound, proxy_host="127.0.0.1")
    signed, account = observe(lambda: c.account_information_v3(recv_window=5000))
    _, info = observe(c.exchange_information)
    _, mode = observe(lambda: c.futures_account_configuration(recv_window=5000))
    out = {"ACCOUNT": {"accountRead": signed}}
    for sym in symbols:
        rec = next((r for r in (info or {}).get("symbols", []) if r["symbol"] == sym), {})
        position_read, rows = observe(
            lambda: c.position_information_v3(symbol=sym, recv_window=5000)
        )
        position = (
            any(Decimal(r["position_amt"]) != 0 for r in rows) if isinstance(rows, list) else None
        )
        orders, open_rows = observe(lambda: c.current_all_open_orders(symbol=sym, recv_window=5000))
        algo, algo_rows = observe(
            lambda: c.current_all_algo_open_orders(symbol=sym, recv_window=5000)
        )
        trades, _ = observe(lambda: c.account_trade_list(symbol=sym, limit=10, recv_window=5000))
        income, _ = observe(lambda: c.get_income_history(symbol=sym, limit=10, recv_window=5000))
        available = (account or {}).get("available_balance")
        legs = None
        if isinstance(rows, list):
            legs = sorted({r["position_side"] for r in rows if Decimal(r["position_amt"]) != 0})
        stage = {
            "accountRead": signed,
            "positionRead": position_read,
            "recentTradesRead": trades,
            "recentIncomeRead": income,
            "openOrdersRead": orders,
            "algoOrdersRead": algo,
            "openOrderCount": len(open_rows) if isinstance(open_rows, list) else None,
            "algoOrderCount": len(algo_rows) if isinstance(algo_rows, list) else None,
            "positionSides": legs,
            "hedgeMode": (mode or {}).get("dual_side_position"),
            "multiAsset": (mode or {}).get("multi_assets_margin"),
            "positiveMargin": Decimal(available) > 0 if available is not None else None,
            "underlyingType": rec.get("underlying_type"),
            "contractType": rec.get("contract_type"),
            "hasPosition": position,
            "minimum": rule(rec),
            "marketStatus": rec.get("status"),
            "accountCanTrade": (mode or {}).get("can_trade"),
        }
        if (
            precheck
            and sym == "DOGEUSDT"
            and rec.get("status") == "TRADING"
            and isinstance(mode, dict)
        ):
            _, mark = observe(lambda: c.mark_price(symbol=sym))
            if not mark:
                out[sym] = stage
                continue
            filters = {f["filter_type"]: f for f in rec["filters"]}
            tick = Decimal(filters["PRICE_FILTER"]["tick_size"])
            step = Decimal(filters["LOT_SIZE"]["step_size"])
            price = (Decimal(mark["mark_price"]) / tick).to_integral_value(
                rounding=ROUND_DOWN
            ) * tick
            qty = (1 / (price * step)).to_integral_value(rounding=ROUND_DOWN) * step
            if 0 < qty * price <= 1:
                result, _ = observe(
                    lambda: c.test_order(
                        symbol=sym,
                        side="BUY",
                        type="LIMIT",
                        position_side="LONG" if mode["dual_side_position"] else "BOTH",
                        quantity=float(qty),
                        price=float(price),
                        time_in_force="GTX",
                        recv_window=5000,
                    )
                )
                stage["orderTest"] = {
                    **result,
                    "quoteNotional": str(qty * price),
                    "matching": False,
                }
        out[sym] = stage
    return out, permission_facts(permission)


def spot(bound, precheck, symbols):
    from binance_common.utils import send_request
    from binance_sdk_spot.spot import ConfigurationRestAPI, Spot

    c = Spot(
        config_rest_api=ConfigurationRestAPI(
            api_key=(bound / "api_key").read_text().strip(),
            private_key=(bound / "private.pem").read_bytes(),
            timeout=10000,
            retries=0,
            proxy={"protocol": "http", "host": "127.0.0.1", "port": 19290},
        )
    ).rest_api
    c._session.max_redirects = 0
    c._session.trust_env = False
    signed, account = observe(lambda: c.get_account(omit_zero_balances=True))
    out = {}
    for sym in symbols:
        _, info = observe(lambda: c.exchange_info(symbol=sym))
        rows = (info or {}).get("symbols", [])
        rec = rows[0] if rows else {}
        available = (
            any(
                r.get("asset") == rec.get("base_asset") and Decimal(r["free"]) > 0
                for r in account["balances"]
            )
            if account and rec
            else None
        )
        stage = {
            "accountRead": signed,
            "minimum": rule(rec),
            "marketStatus": rec.get("status"),
            "hasBaseInventory": available,
            "accountCanTrade": (account or {}).get("can_trade"),
        }
        if precheck and sym == "BTCUSDT":
            result, _ = observe(
                lambda: c.order_test(
                    symbol=sym, side="BUY", type="MARKET", quote_order_qty=1, recv_window=5000
                )
            )
            stage["orderTest"] = {**result, "quoteNotional": "1", "matching": False}
        out[sym] = stage

    def signed_get(endpoint):
        return observe(
            lambda: send_request(
                c._session, c.configuration, "GET", endpoint, {}, is_signed=True, signer=c._signer
            )
        )

    read, _ = signed_get("/sapi/v1/equity/order/open-orders")
    _, raw = signed_get("/sapi/v1/account/apiRestrictions")
    try:
        grants = permission_facts(attest(raw))
    except BinanceKeyPermissionError:
        grants = {}
    out["ACCOUNT"] = {"openOrdersRead": read, "accountRead": signed}
    return out, grants


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("product", choices=["spot", "usdm"])
    p.add_argument("--test-one-usdt", action="store_true")
    p.add_argument("--symbol", action="append", default=[])
    args = p.parse_args()
    symbols = list(dict.fromkeys(args.symbol))
    if len(symbols) > 8 or any(
        not re.fullmatch("[A-Z0-9]{2,40}", s) or s == "ACCOUNT" for s in symbols
    ):
        p.error("expected at most eight uppercase venue symbols")
    if args.test_one_usdt and not symbols:
        symbols = ["DOGEUSDT" if args.product == "usdm" else "BTCUSDT"]
    capital = Path(__file__).resolve().parents[1]
    policy = json.loads((capital / "config/live_test_account_policy.json").read_text())
    if args.test_one_usdt and (
        not policy["canaryModes"]["nonMatchingValidation"]["authorized"]
        or Decimal(policy["maxTestNotionalQuote"]) < 1
    ):
        p.error("one USDT nonmatching probe outside policy")
    binding = runpy.run_path(str(capital / "scripts/check-network-v2-public-data"))
    cfg = json.loads(binding["CFG"].read_text())
    authorities = ["binanceWalletRest"] + (["binanceUsdmRest"] if args.product == "usdm" else [])
    for name in authorities:
        binding["verify_authority"](
            name, cfg["authorities"][name], cfg, binding["NETWORK"] / "consumers/finance/config"
        )
    bound = account_binding(capital)
    observed = datetime.now(UTC).isoformat()
    data, grants = (spot if args.product == "spot" else usdm)(bound, args.test_one_usdt, symbols)
    print(json.dumps({"observedAt": observed, "instruments": data, "grants": grants}))
