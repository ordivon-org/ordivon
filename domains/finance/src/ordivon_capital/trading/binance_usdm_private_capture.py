from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from ordivon_capital.binance_sdk import unwrap_sdk_oneof


class BinanceUsdmPrivateCaptureError(RuntimeError):
    pass


_READ_FAILURES = {
    "UnauthorizedError": "SIGNED_REQUEST_UNAUTHORIZED",
    "ForbiddenError": "SIGNED_REQUEST_FORBIDDEN",
    "NetworkError": "SIGNED_READ_NETWORK_FAILED",
    "TooManyRequestsError": "SIGNED_REQUEST_RATE_LIMITED",
    "RateLimitBanError": "SIGNED_REQUEST_RATE_LIMITED",
    "BadRequestError": "SIGNED_REQUEST_REJECTED",
    "ServerError": "SIGNED_READ_PROVIDER_FAILED",
    "ConnectionError": "SIGNED_READ_NETWORK_FAILED",
    "TimeoutError": "SIGNED_READ_NETWORK_FAILED",
}


def _error_type(value: Any) -> str:
    # Historical snapshots may contain raw provider text even in the error slot.
    if isinstance(value, str) and (value in _READ_FAILURES or value in {"ValueError", "TypeError"}):
        return value
    return "Exception"


def _call(name: str, fn: Callable[..., Any], **kwargs: Any) -> dict[str, Any]:
    try:
        return {"ok": True, "data": unwrap_sdk_oneof(fn(**kwargs).data())}
    except Exception as exc:
        # Transport errors can contain a complete signed URL or provider response.
        return {"ok": False, "errorType": _error_type(type(exc).__name__)}


def _bound_directory() -> Path:
    return Path(os.environ.get("CREDENTIALS_DIRECTORY") or "/run/ordivon/inputs/binance-observer")


def _observer_files(credential_dir: Path) -> tuple[Path, Path]:
    api_key_path = credential_dir / "api_key"
    private_key_path = credential_dir / "private.pem"
    if not api_key_path.is_file() or not private_key_path.is_file():
        raise BinanceUsdmPrivateCaptureError("bound observer credential files are missing")
    return api_key_path, private_key_path


def _open_observer(
    credential_dir: Path,
    *,
    usdm_proxy_host: str,
    usdm_proxy_port: int,
    retries: int | None = None,
) -> Any:
    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
        DerivativesTradingUsdsFutures,
    )

    api_key_path, private_key_path = _observer_files(credential_dir)

    api_key = api_key_path.read_text().strip()
    private_key = private_key_path.read_bytes()
    if not api_key or not private_key:
        raise BinanceUsdmPrivateCaptureError("bound observer credential files are empty")

    api = DerivativesTradingUsdsFutures(
        config_rest_api=ConfigurationRestAPI(
            api_key=api_key,
            api_secret=None,
            private_key=private_key,
            timeout=10_000,
            **({} if retries is None else {"retries": retries}),
            proxy={"protocol": "http", "host": usdm_proxy_host, "port": usdm_proxy_port},
        )
    ).rest_api
    if retries == 0:
        # The locked upstream account client shares this requests.Session with its account API.
        # Reject redirections before a second send; do not accept ambient HTTP proxy or CA overrides.
        api._session.max_redirects = 0
        api._session.trust_env = False
    return api


def _read_access_standing(bound: Path) -> str:
    """Check just the signed account-config GET. Do not emit provider data or error text."""
    try:
        usdm = _open_observer(bound, usdm_proxy_host="127.0.0.1", usdm_proxy_port=19287, retries=0)
    except BinanceUsdmPrivateCaptureError:
        return "BOUND_OBSERVER_MATERIAL_UNAVAILABLE"
    except ImportError:
        return "OFFICIAL_SDK_UNAVAILABLE"
    except Exception:
        return "OBSERVER_CLIENT_SETUP_FAILED"
    try:
        response = usdm.futures_account_configuration(recv_window=5000)
        if response.status == 200:
            config = unwrap_sdk_oneof(response.data())
            # The SDK allows an empty model. False permissions are still a successful read.
            if isinstance(config, dict) and (
                any(
                    type(config.get(k)) is bool
                    for k in (
                        "can_trade",
                        "can_deposit",
                        "can_withdraw",
                        "dual_side_position",
                        "multi_assets_margin",
                    )
                )
                or any(
                    type(config.get(k)) is int
                    for k in ("fee_tier", "update_time", "trade_group_id")
                )
            ):
                return "SIGNED_READ_CONFIRMED"
        return "SIGNED_READ_RESPONSE_UNRECOGNIZED"
    except Exception as exc:
        return _READ_FAILURES.get(type(exc).__name__, "SIGNED_READ_NOT_CONFIRMED")


def _query_order_exact(
    usdm: Any,
    *,
    symbol: str,
    client_order_id: str,
    trade_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Ask the venue for one order by client id (FIX Order Status Request analogue).

    A lookup miss records visibility only. Trade coverage is a separate fact.
    """
    lookup: dict[str, Any] = {
        "venue": "BINANCE",
        "clientOrderId": client_order_id,
        "authoritative": True,
        "querySucceeded": False,
        "orderFound": False,
        "fillFound": None,
    }
    try:
        response = usdm.query_order(
            symbol=symbol, orig_client_order_id=client_order_id, recv_window=5000
        )
    except Exception as exc:
        code = exc.args[0] if exc.args else None
        if code == -2013 or "Order does not exist" in str(exc):
            lookup["querySucceeded"] = True
            return lookup, None
        lookup["reason"] = type(exc).__name__
        return lookup, None
    if getattr(response, "status", None) != 200:
        lookup["reason"] = f"HTTP_{getattr(response, 'status', 'UNKNOWN')}"
        return lookup, None
    data = unwrap_sdk_oneof(response.data())
    if not isinstance(data, dict) or data.get("order_id") is None:
        lookup["reason"] = "UNRECOGNIZED_RESPONSE"
        return lookup, None
    if data.get("symbol") != symbol or data.get("client_order_id") != client_order_id:
        lookup["reason"] = "ORDER_IDENTITY_MISMATCH"
        return lookup, None
    lookup["querySucceeded"] = True
    lookup["orderFound"] = True
    lookup["venueOrderId"] = str(data.get("order_id"))
    lookup["fillFound"] = any(
        str(row.get("order_id")) == lookup["venueOrderId"] for row in trade_rows
    )
    return lookup, data


def _order_trades(client, symbol, order):
    """Start at the order, then traverse by trade ID. Never infer coverage from a page."""

    order_id = int(order["order_id"])
    cursor = None
    seen = {}
    for _ in range(32):
        key = {"order_id": order_id} if cursor is None else {"from_id": cursor}
        page = _call(
            "account_trade_list",
            client.account_trade_list,
            symbol=symbol,
            recv_window=5000,
            limit=1000,
            **key,
        )
        rows = page.get("data")
        if not isinstance(rows, list):
            return None
        for r in rows:
            if r.get("symbol") != symbol or r.get("id") is None:
                return None
            if str(r.get("order_id")) != str(order_id):
                continue
            trade_id = int(r["id"])
            if trade_id in seen and seen[trade_id] != r:
                return None
            seen[trade_id] = r
        if len(rows) < 1000:
            qty = sum((Decimal(r["qty"]) for r in seen.values()), Decimal(0))
            if qty != Decimal(order["executed_qty"]):
                return None
            return list(seen.values())
        next_id = max(int(r["id"]) for r in rows) + 1
        if cursor is not None and next_id <= cursor:
            return None
        cursor = next_id
    return None


def capture(
    *,
    symbol: str,
    credential_dir: Path,
    usdm_proxy_host: str = "127.0.0.1",
    usdm_proxy_port: int = 19287,
    client_order_id: str | None = None,
) -> dict[str, Any]:
    usdm = _open_observer(
        credential_dir,
        usdm_proxy_host=usdm_proxy_host,
        usdm_proxy_port=usdm_proxy_port,
    )
    envelope: dict[str, Any] = {
        "schemaVersion": 2,
        "kind": "ordivon.capital.trading.binance-usdm-private-observer",
        "provider": "BINANCE",
        "product": "USDⓈ-M_FUTURES",
        "symbol": symbol,
        "officialSdk": {
            "usdm": "binance-sdk-derivatives-trading-usds-futures==17.4.0",
        },
        "credentialBinding": "RUNTIME_DIGEST_BOUND_INPUT_AUTHORITY",
        "calls": {},
        "standing": "USER_DATA_GET_PENDING",
        "privateAccountDataUsed": False,
        "externalFinancialWriteAttempted": False,
    }

    calls = {
        "account_information_v3": _call(
            "account_information_v3", usdm.account_information_v3, recv_window=5000
        ),
        "futures_account_balance_v3": _call(
            "futures_account_balance_v3", usdm.futures_account_balance_v3, recv_window=5000
        ),
        "futures_account_configuration": _call(
            "futures_account_configuration", usdm.futures_account_configuration, recv_window=5000
        ),
        "get_current_multi_assets_mode": _call(
            "get_current_multi_assets_mode", usdm.get_current_multi_assets_mode, recv_window=5000
        ),
        "get_current_position_mode": _call(
            "get_current_position_mode", usdm.get_current_position_mode, recv_window=5000
        ),
        "notional_and_leverage_brackets": _call(
            "notional_and_leverage_brackets",
            usdm.notional_and_leverage_brackets,
            symbol=symbol,
            recv_window=5000,
        ),
        "position_adl_quantile_estimation": _call(
            "position_adl_quantile_estimation",
            usdm.position_adl_quantile_estimation,
            symbol=symbol,
            recv_window=5000,
        ),
        "position_information_v3": _call(
            "position_information_v3",
            usdm.position_information_v3,
            symbol=symbol,
            recv_window=5000,
        ),
        "current_all_open_orders": _call(
            "current_all_open_orders",
            usdm.current_all_open_orders,
            symbol=symbol,
            recv_window=5000,
        ),
        "account_trade_list": _call(
            "account_trade_list",
            usdm.account_trade_list,
            symbol=symbol,
            limit=100,
            recv_window=5000,
        ),
    }
    envelope["calls"].update(calls)
    # Exact, client-order-scoped lookup so a filled order is not invisible just
    # because it left the open-order set and the broad snapshot keeps no history.
    if client_order_id:
        trade_data = unwrap_sdk_oneof(calls["account_trade_list"].get("data"))
        exact, order_row = _query_order_exact(
            usdm,
            symbol=symbol,
            client_order_id=client_order_id,
            trade_rows=trade_data if isinstance(trade_data, list) else [],
        )
        envelope["exactLookup"] = exact
        if order_row is not None:
            envelope["calls"]["query_order"] = {"ok": True, "data": order_row}
            if (
                order_row.get("status")
                in {"FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"}
                and order_row.get("executed_qty") is not None
            ):
                scoped = _order_trades(usdm, symbol, order_row)
                if scoped is not None:
                    envelope["calls"]["account_trade_list"] = {"ok": True, "data": scoped}
                    exact.update(fillsComplete=True, fillFound=bool(scoped))

    # Ask the venue what this key may do. A successful GET is not a grant set.
    # The wallet egress route is chosen inside the attestation module.
    from ordivon_capital.trading.binance_key_permission import probe_or_unavailable

    envelope["credentialRestrictions"] = probe_or_unavailable(
        credential_dir,
        proxy_host=usdm_proxy_host,
    )

    required = (
        "account_information_v3",
        "futures_account_balance_v3",
        "futures_account_configuration",
        "get_current_multi_assets_mode",
        "get_current_position_mode",
        "notional_and_leverage_brackets",
        "position_information_v3",
        "current_all_open_orders",
    )
    envelope["privateAccountDataUsed"] = any(call["ok"] for call in calls.values())
    envelope["standing"] = (
        "READ_ONLY_PRIVATE_REALITY_CAPTURED"
        if all(calls[name]["ok"] for name in required)
        else "READ_ONLY_PRIVATE_REALITY_PARTIAL"
        if envelope["privateAccountDataUsed"]
        else "USER_DATA_GET_FAILED"
    )
    return envelope


def qualification_summary(result: dict[str, Any]) -> dict[str, Any]:
    calls = result.get("calls") or {}

    def observed(name: str) -> Any:
        call = calls.get(name)
        if isinstance(call, dict) and call.get("ok") is True:
            return unwrap_sdk_oneof(call.get("data"))
        return None

    def flag(data: Any, field: str) -> bool | None:
        value = data.get(field) if isinstance(data, dict) else None
        return value if type(value) is bool else None

    def rows(name: str) -> list:
        values = observed(name)
        return values if isinstance(values, list) else []

    positions = rows("position_information_v3")
    orders = rows("current_all_open_orders")
    trades = rows("account_trade_list")
    config = observed("futures_account_configuration")

    return {
        "schemaVersion": 2,
        "kind": "ordivon.capital.trading.binance-usdm-private-qualification-summary",
        "provider": "BINANCE",
        "product": "USDⓈ-M_FUTURES",
        "symbol": result.get("symbol"),
        "standing": result.get("standing"),
        "callStatus": {
            name: {
                "ok": call.get("ok") is True,
                "errorType": None if call.get("ok") is True else _error_type(call.get("errorType")),
            }
            for name, call in calls.items()
            if isinstance(call, dict)
        },
        "accountConfigurationObserved": isinstance(config, dict),
        "accountCanTradeProviderField": flag(config, "can_trade"),
        "multiAssetsMode": flag(observed("get_current_multi_assets_mode"), "multi_assets_margin"),
        "dualSidePosition": flag(observed("get_current_position_mode"), "dual_side_position"),
        "leverageBracketObserved": (calls.get("notional_and_leverage_brackets") or {}).get("ok")
        is True,
        "positionAdlObserved": (calls.get("position_adl_quantile_estimation") or {}).get("ok")
        is True,
        "positionPresent": any(
            isinstance(row, dict)
            and row.get("symbol") == result.get("symbol")
            and Decimal(row.get("position_amt", "0")) != 0
            for row in positions
        ),
        "positionRowCount": len(positions),
        "openOrderCount": len(orders),
        "tradeRowCount": len(trades),
        "tradFiAgreementStanding": "UNKNOWN_NO_READ_ONLY_STATUS_API",
        "tradeEligibilityStanding": "NOT_INFERRED_FROM_READ_SURFACE",
        "privateAccountDataUsed": result.get("privateAccountDataUsed") is True,
        "exactLookup": (
            {
                "clientOrderId": exact.get("clientOrderId"),
                "querySucceeded": exact.get("querySucceeded") is True,
                "orderFound": exact.get("orderFound") is True,
                "fillFound": exact.get("fillFound") is True,
            }
            if isinstance(exact := result.get("exactLookup"), dict)
            else None
        ),
        "externalFinancialWriteAttempted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol")
    parser.add_argument("--credential-dir", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--check-read-access",
        action="store_true",
        help="one signed account-config GET using bound observer materials; status only",
    )
    parser.add_argument(
        "--client-order-id",
        help="exact order-status lookup for one client order id (GET /fapi/v1/order)",
    )
    args = parser.parse_args()

    bound = _bound_directory()
    if args.check_read_access:
        if args.credential_dir is not None or args.output is not None:
            parser.error(
                "--check-read-access only uses bound credentials and does not write a report"
            )
        standing = _read_access_standing(bound)
        print(
            json.dumps(
                {
                    "method": "futures_account_configuration",
                    "standing": standing,
                    "externalFinancialWriteAttempted": False,
                },
                sort_keys=True,
            )
        )
        return 0 if standing == "SIGNED_READ_CONFIRMED" else 3
    if not args.symbol:
        parser.error("--symbol is required for private instrument capture")
    result = capture(
        symbol=args.symbol,
        credential_dir=args.credential_dir or bound,
        client_order_id=args.client_order_id,
    )

    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    print(json.dumps(qualification_summary(result), sort_keys=True))
    return 0 if result["standing"] == "READ_ONLY_PRIVATE_REALITY_CAPTURED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
