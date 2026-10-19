from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from ordivon_capital.trading.private_reality import (
    USDM_ACCOUNT_RISK_FIELDS,
    USDM_REQUIRED_ROW_FIELDS,
    validated_usdm_rows,
)


class BinanceUsdmPrivateCaptureError(RuntimeError):
    pass


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, list):
        return [_dump(v) for v in value]
    return value


def _oneof(value: Any) -> Any:
    data = _dump(value)
    if isinstance(data, dict) and "actual_instance" in data:
        return data["actual_instance"]
    return data


def _call(name: str, fn: Callable[..., Any], **kwargs: Any) -> dict[str, Any]:
    try:
        data = _oneof(fn(**kwargs).data())
        if name == "account_information_v3" and not (
            isinstance(data, dict)
            and all(data.get(field) not in (None, "") for field in USDM_ACCOUNT_RISK_FIELDS)
        ):
            return {
                "ok": False,
                "errorType": "ProviderPayloadShapeError",
                "error": "missing provider account risk fields",
            }
        if name in USDM_REQUIRED_ROW_FIELDS and validated_usdm_rows(name, data) is None:
            return {
                "ok": False,
                "errorType": "ProviderPayloadShapeError",
                "error": "unexpected provider record-list shape",
            }
        return {"ok": True, "data": data}
    except Exception as exc:
        return {
            "ok": False,
            "errorType": type(exc).__name__,
            "error": str(exc)[:1000],
        }


def capture(
    *,
    symbol: str | None,
    credential_dir: Path,
    usdm_proxy_host: str = "127.0.0.1",
    usdm_proxy_port: int = 19287,
) -> dict[str, Any]:
    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
        DerivativesTradingUsdsFutures,
    )

    api_key_path = credential_dir / "api_key"
    private_key_path = credential_dir / "private.pem"
    if not api_key_path.is_file() or not private_key_path.is_file():
        raise BinanceUsdmPrivateCaptureError("bound observer credential files are missing")

    api_key = api_key_path.read_text().strip()
    private_key = private_key_path.read_bytes()
    if not api_key or not private_key:
        raise BinanceUsdmPrivateCaptureError("bound observer credential files are empty")

    # Authenticated, signed USER_DATA queries below are provided by Binance's
    # official USD-M SDK. The observer never calls TRADE endpoints.
    usdm = DerivativesTradingUsdsFutures(
        config_rest_api=ConfigurationRestAPI(
            api_key=api_key,
            api_secret=None,
            private_key=private_key,
            timeout=10_000,
            proxy={"protocol": "http", "host": usdm_proxy_host, "port": usdm_proxy_port},
        )
    ).rest_api

    envelope: dict[str, Any] = {
        "schemaVersion": 2,
        "kind": "ordivon.capital.trading.binance-usdm-private-observer",
        "provider": "BINANCE",
        "product": "USDⓈ-M_FUTURES",
        "symbol": symbol,
        "officialSdk": {
            "usdm": "binance-sdk-derivatives-trading-usds-futures==17.4.0",
        },
        "credentialBinding": "CALLER_BOUND_OBSERVER_FILES",
        "calls": {},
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
        "position_information_v3": _call(
            "position_information_v3",
            usdm.position_information_v3,
            recv_window=5000,
        ),
        "current_all_open_orders": _call(
            "current_all_open_orders",
            usdm.current_all_open_orders,
            recv_window=5000,
        ),
        "current_all_algo_open_orders": _call(
            "current_all_algo_open_orders",
            usdm.current_all_algo_open_orders,
            symbol=symbol,
            recv_window=5000,
        ),
        "get_income_history": _call(
            "get_income_history",
            usdm.get_income_history,
            limit=100,
            recv_window=5000,
        ),
    }
    if symbol:
        calls.update(
            {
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
                "account_trade_list": _call(
                    "account_trade_list",
                    usdm.account_trade_list,
                    symbol=symbol,
                    limit=100,
                    recv_window=5000,
                ),
            }
        )
    envelope["calls"].update(calls)
    required = (
        "account_information_v3",
        "futures_account_balance_v3",
        "futures_account_configuration",
        "get_current_multi_assets_mode",
        "get_current_position_mode",
        "position_information_v3",
        "current_all_open_orders",
        "current_all_algo_open_orders",
    )
    if symbol:
        required = (*required, "notional_and_leverage_brackets")
    envelope["privateAccountDataUsed"] = any(call.get("ok") is True for call in calls.values())
    envelope["standing"] = (
        "READ_ONLY_PRIVATE_REALITY_CAPTURED"
        if all(calls[name]["ok"] for name in required)
        else "READ_ONLY_PRIVATE_REALITY_PARTIAL"
    )
    return envelope


def qualification_summary(result: dict[str, Any]) -> dict[str, Any]:
    calls = result.get("calls") or {}

    def observed_rows(name: str) -> list[dict[str, Any]] | None:
        call = calls.get(name)
        if not isinstance(call, dict) or call.get("ok") is not True:
            return None
        data = call.get("data")
        if isinstance(data, dict):
            data = data.get("actual_instance")
        if isinstance(data, list) and all(isinstance(row, dict) for row in data):
            return data
        return None

    positions = observed_rows("position_information_v3")
    orders = observed_rows("current_all_open_orders")
    algo_orders = observed_rows("current_all_algo_open_orders")
    trades = observed_rows("account_trade_list")
    income = observed_rows("get_income_history")
    standing = result.get("standing")
    account_call = calls.get("account_information_v3") or {}
    account_data = account_call.get("data")
    account_valid = isinstance(account_data, dict) and all(
        account_data.get(field) not in (None, "") for field in USDM_ACCOUNT_RISK_FIELDS
    )
    mandatory = (
        "account_information_v3",
        "futures_account_balance_v3",
        "futures_account_configuration",
        "get_current_multi_assets_mode",
        "get_current_position_mode",
        "position_information_v3",
        "current_all_open_orders",
    )
    if result.get("symbol"):
        mandatory += ("notional_and_leverage_brackets",)
    if (
        positions is None
        or orders is None
        or algo_orders is None
        or not account_valid
        or not all(
            isinstance(calls.get(name), dict) and calls[name].get("ok") is True
            for name in mandatory
        )
    ):
        standing = "READ_ONLY_PRIVATE_REALITY_PARTIAL"

    config = (calls.get("futures_account_configuration") or {}).get("data")
    multi = (calls.get("get_current_multi_assets_mode") or {}).get("data")
    posmode = (calls.get("get_current_position_mode") or {}).get("data")

    return {
        "schemaVersion": 2,
        "kind": "ordivon.capital.trading.binance-usdm-private-qualification-summary",
        "provider": "BINANCE",
        "product": "USDⓈ-M_FUTURES",
        "symbol": result.get("symbol"),
        "standing": standing,
        "callStatus": {
            name: {
                "ok": call.get("ok") is True,
                "errorType": call.get("errorType") if call.get("ok") is not True else None,
                "error": call.get("error") if call.get("ok") is not True else None,
            }
            for name, call in calls.items()
            if isinstance(call, dict)
        },
        "accountConfigurationObserved": isinstance(config, dict),
        "accountCanTradeProviderField": config.get("can_trade")
        if isinstance(config, dict)
        else None,
        "multiAssetsMode": multi.get("multi_assets_margin") if isinstance(multi, dict) else None,
        "dualSidePosition": posmode.get("dual_side_position")
        if isinstance(posmode, dict)
        else None,
        "leverageBracketObserved": (calls.get("notional_and_leverage_brackets") or {}).get("ok")
        is True,
        "positionAdlObserved": (calls.get("position_adl_quantile_estimation") or {}).get("ok")
        is True,
        "sndkPositionPresent": (
            any(
                row.get("symbol") == result.get("symbol")
                and Decimal(str(row.get("position_amt", "0"))) != 0
                for row in positions
            )
            if positions is not None
            else None
        ),
        "positionRowCount": len(positions) if positions is not None else None,
        "activePositionCount": (
            sum(Decimal(str(row.get("position_amt", "0"))) != 0 for row in positions)
            if positions is not None
            else None
        ),
        "openOrderCount": len(orders) if orders is not None else None,
        "algoOrdersObserved": algo_orders is not None,
        "algoOrdersScope": "SYMBOL" if result.get("symbol") else "ACCOUNT",
        "algoOpenOrderCount": len(algo_orders) if algo_orders is not None else None,
        "tradeRowCount": len(trades) if trades is not None else None,
        "incomeSampleRowCount": len(income) if income is not None else None,
        "incomeHistoryComplete": False,
        "tradFiAgreementStanding": "UNKNOWN_NO_READ_ONLY_STATUS_API",
        "tradeEligibilityStanding": "NOT_INFERRED_FROM_READ_SURFACE",
        "privateAccountDataUsed": result.get("privateAccountDataUsed") is True,
        "externalFinancialWriteAttempted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", default=None)
    bound_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    parser.add_argument(
        "--credential-dir",
        type=Path,
        default=Path(bound_dir) if bound_dir else None,
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.credential_dir is None:
        parser.error("requires a systemd CREDENTIALS_DIRECTORY or explicit --credential-dir")
    result = capture(symbol=args.symbol, credential_dir=args.credential_dir)
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    print(json.dumps(qualification_summary(result), sort_keys=True))
    return 0 if result["standing"] == "READ_ONLY_PRIVATE_REALITY_CAPTURED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
