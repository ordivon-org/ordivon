"""One bounded live write used to prove the Binance order path, not an OMS.

The provider is authoritative: an ACK is not a fill, a lost reply is UNKNOWN, and
UNKNOWN is resolved by an exact client-order lookup, never by resubmitting.

This module deliberately implements a single intent shape (post-only limit, one
symbol, one client order id) because its purpose is a path smoke test. Broker
logic, strategy, position management and retries belong to a later, admitted
execution client.
"""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ordivon_capital.binance_sdk import unwrap_sdk_oneof


class ExecutionError(RuntimeError):
    """The smoke intent cannot be formed or is not installed."""


class OrderRejected(ExecutionError):
    def __init__(self, code: Any, message: str) -> None:
        super().__init__(f"venue rejected the order: {code}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class VenueRules:
    symbol: str
    min_notional: Decimal
    step_size: Decimal
    tick_size: Decimal
    percent_down: Decimal


@dataclass(frozen=True)
class SmokeIntent:
    symbol: str
    side: str
    position_side: str
    quantity: Decimal
    price: Decimal
    client_order_id: str
    notional: Decimal


def _dec(value: Any, *, name: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ExecutionError(f"{name} must be decimal-compatible") from exc
    if not parsed.is_finite():
        raise ExecutionError(f"{name} must be finite")
    return parsed


def _round_down(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _round_up(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def fetch_rules(client: Any, symbol: str) -> VenueRules:
    """Read the current filters from the venue; never trust recorded minima."""
    data = unwrap_sdk_oneof(client.exchange_information().data())
    rows = data.get("symbols") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ExecutionError("exchange information unavailable")
    row = next((r for r in rows if isinstance(r, dict) and r.get("symbol") == symbol), None)
    if row is None:
        raise ExecutionError(f"symbol not listed at the venue: {symbol}")
    filters: dict[str, dict[str, Any]] = {}
    for item in row.get("filters") or []:
        if isinstance(item, dict) and isinstance(item.get("filter_type"), str):
            filters[item["filter_type"]] = item
    try:
        return VenueRules(
            symbol=symbol,
            min_notional=_dec(filters["MIN_NOTIONAL"]["notional"], name="minNotional"),
            step_size=_dec(filters["LOT_SIZE"]["step_size"], name="stepSize"),
            tick_size=_dec(filters["PRICE_FILTER"]["tick_size"], name="tickSize"),
            percent_down=_dec(
                (filters.get("PERCENT_PRICE") or {}).get("multiplier_down", "0")
                or "0",
                name="percentPriceDown",
            ),
        )
    except KeyError as exc:
        raise ExecutionError(f"venue filter missing for {symbol}: {exc}") from exc


def client_order_id() -> str:
    """Bounded, unique, and within the venue's 36-character limit."""
    return "ordivon-smoke-" + secrets.token_hex(8)


def build_intent(
    *,
    rules: VenueRules,
    mark_price: Any,
    max_notional: Any,
    price_distance_fraction: Any = "0.02",
    client_id: str | None = None,
) -> SmokeIntent:
    mark = _dec(mark_price, name="mark_price")
    cap = _dec(max_notional, name="max_notional")
    distance = _dec(price_distance_fraction, name="price_distance_fraction")
    if mark <= 0 or cap <= 0:
        raise ExecutionError("mark price and notional cap must be positive")
    if not (Decimal("0") < distance < Decimal("1")):
        raise ExecutionError("price_distance_fraction must be in (0, 1)")
    if rules.percent_down > 0 and (Decimal("1") - distance) < rules.percent_down:
        raise ExecutionError("requested price is outside the venue percent-price band")
    price = _round_down(mark * (Decimal("1") - distance), rules.tick_size)
    if price <= 0:
        raise ExecutionError("computed limit price is not positive")
    needed = max(rules.min_notional, Decimal("0")) * Decimal("1.02")
    if needed > cap:
        raise ExecutionError(
            "notional cap cannot cover the venue minimum: "
            f"cap={cap} minNotional={rules.min_notional}"
        )
    quantity = _round_up(needed / price, rules.step_size)
    notional = quantity * price
    if notional > cap:
        raise ExecutionError(f"computed notional {notional} exceeds cap {cap}")
    if notional < rules.min_notional:
        raise ExecutionError(f"computed notional {notional} is below minNotional")
    return SmokeIntent(
        symbol=rules.symbol,
        side="BUY",
        position_side="LONG",
        quantity=quantity,
        price=price,
        client_order_id=client_id or client_order_id(),
        notional=notional,
    )


def _status(response: Any) -> int | None:
    value = getattr(response, "status", None)
    return value if type(value) is int else None


def _error_code(exc: BaseException) -> Any:
    return exc.args[0] if exc.args else None


def submit(client: Any, intent: SmokeIntent) -> dict[str, Any]:
    """One POST. A non-2xx answer is classified; nothing is ever resubmitted."""
    try:
        response = client.new_order(
            symbol=intent.symbol,
            side=intent.side,
            type="LIMIT",
            position_side=intent.position_side,
            time_in_force="GTX",
            quantity=float(intent.quantity),
            price=float(intent.price),
            new_client_order_id=intent.client_order_id,
            new_order_resp_type="RESULT",
            recv_window=5000,
        )
    except Exception as exc:  # the venue SDK does not expose one stable error base
        name = type(exc).__name__
        if name in {
            "BadRequestError",
            "UnauthorizedError",
            "ForbiddenError",
            "TooManyRequestsError",
            "RateLimitBanError",
        }:
            raise OrderRejected(_error_code(exc), name) from exc
        return {
            "standing": "UNKNOWN",
            "reason": name,
            "orderSubmissionAttempted": True,
            "externalFinancialWriteAttempted": True,
        }
    status = _status(response)
    if status != 200:
        return {
            "standing": "UNKNOWN",
            "reason": f"HTTP_{status}",
            "orderSubmissionAttempted": True,
            "externalFinancialWriteAttempted": True,
        }
    data = unwrap_sdk_oneof(response.data())
    return {
        "standing": "ACKNOWLEDGED",
        "orderId": str(data.get("order_id")) if isinstance(data, dict) else None,
        "clientOrderId": intent.client_order_id,
        "status": data.get("status") if isinstance(data, dict) else None,
        "orderSubmissionAttempted": True,
        "externalFinancialWriteAttempted": True,
    }


def query(client: Any, *, symbol: str, client_id: str) -> dict[str, Any] | None:
    """Exact client-order lookup; -2013 is an authoritative absence."""
    try:
        response = client.query_order(
            symbol=symbol, orig_client_order_id=client_id, recv_window=5000
        )
    except Exception as exc:
        if _error_code(exc) == -2013 or "Order does not exist" in str(exc):
            return None
        raise ExecutionError(f"order query failed: {type(exc).__name__}") from exc
    if _status(response) != 200:
        raise ExecutionError(f"order query failed: HTTP_{_status(response)}")
    data = unwrap_sdk_oneof(response.data())
    return data if isinstance(data, dict) else None


def query_by_order_id(client: Any, *, symbol: str, order_id: Any) -> dict[str, Any] | None:
    try:
        response = client.query_order(symbol=symbol, order_id=int(order_id), recv_window=5000)
    except Exception as exc:
        if _error_code(exc) == -2013 or "Order does not exist" in str(exc):
            return None
        raise ExecutionError(f"order query failed: {type(exc).__name__}") from exc
    if _status(response) != 200:
        raise ExecutionError(f"order query failed: HTTP_{_status(response)}")
    data = unwrap_sdk_oneof(response.data())
    return data if isinstance(data, dict) else None


def verify_receipt(client: Any, receipt: dict[str, Any]) -> dict[str, Any]:
    """Independent after-run check: cancel a live order, report foreign leftovers.

    Runs in the provider-SDK environment, outside the trading engine, so a crashed
    node cannot leave an unverified order behind.
    """
    symbol = receipt.get("symbol") or "DOGEUSDT"
    venue_order_id = receipt.get("venueOrderId")
    result: dict[str, Any] = {
        "kind": "ordivon.capital.trading.binance-order-verification",
        "symbol": symbol,
        "venueOrderId": venue_order_id,
        "standing": "VERIFIED_ABSENT",
        "canceledByVerifier": False,
    }
    if venue_order_id is not None:
        row = query_by_order_id(client, symbol=symbol, order_id=venue_order_id)
        if row is not None:
            status = row.get("status")
            result["finalStatus"] = status
            result["executedQty"] = row.get("executed_qty")
            if status in {"NEW", "PARTIALLY_FILLED"}:
                cancel(client, symbol=symbol, client_id=str(row.get("client_order_id")))
                result["canceledByVerifier"] = True
                row = query_by_order_id(client, symbol=symbol, order_id=venue_order_id)
                status = None if row is None else row.get("status")
                result["finalStatus"] = status
            if status == "FILLED":
                result["standing"] = "VERIFIED_FILLED"
            elif status in {"CANCELED", "EXPIRED", "REJECTED"}:
                result["standing"] = "VERIFIED_CANCELED"
            elif status is None:
                result["standing"] = "VERIFIED_ABSENT"
            else:
                result["standing"] = "VERIFIED_STILL_OPEN"
    open_rows = unwrap_sdk_oneof(
        client.current_all_open_orders(symbol=symbol, recv_window=5000).data()
    ) or []
    foreign = [
        {"orderId": str(r.get("order_id")), "clientOrderId": r.get("client_order_id")}
        for r in open_rows
        if str(r.get("order_id")) != str(venue_order_id)
    ]
    result["openOrderCountAfter"] = len(open_rows)
    if foreign:
        result["standing"] = "LEFTOVER_FOREIGN_ORDER"
        result["foreignOpenOrders"] = foreign
    return result



def cancel(client: Any, *, symbol: str, client_id: str) -> dict[str, Any]:
    try:
        response = client.cancel_order(
            symbol=symbol, orig_client_order_id=client_id, recv_window=5000
        )
    except Exception as exc:
        if _error_code(exc) == -2011:
            return {"standing": "ALREADY_GONE"}
        raise ExecutionError(f"cancel failed: {type(exc).__name__}") from exc
    if _status(response) != 200:
        raise ExecutionError(f"cancel failed: HTTP_{_status(response)}")
    data = unwrap_sdk_oneof(response.data())
    return {
        "standing": "CANCELED",
        "status": data.get("status") if isinstance(data, dict) else None,
    }


def cancel_until_gone(
    client: Any, *, symbol: str, client_id: str, attempts: int = 2
) -> dict[str, Any]:
    """Bounded cancel confirmation. Cancellation is idempotent; submission is not."""
    last: dict[str, Any] = {"standing": "NOT_ATTEMPTED"}
    for _ in range(max(1, attempts)):
        last = cancel(client, symbol=symbol, client_id=client_id)
        row = query(client, symbol=symbol, client_id=client_id)
        state = None if row is None else row.get("status")
        if row is None:
            return {"standing": "CANCELED_AND_ABSENT", "venueStatus": None}
        if state in {"CANCELED", "EXPIRED", "REJECTED"}:
            return {"standing": "CANCELED", "venueStatus": state}
        if state == "FILLED":
            return {"standing": "FILLED_DURING_SMOKE", "venueStatus": state}
        if state in {"NEW", "PARTIALLY_FILLED"} and last.get("standing") == "CANCELED":
            # cancel acked but the order is still live; one more bounded attempt
            continue
    return {"standing": "CANCEL_UNCONFIRMED", "venueStatus": None, "last": last}


def smoke(
    client: Any,
    *,
    symbol: str,
    max_notional: Any,
    price_distance_fraction: Any = "0.02",
    settle_seconds: int = 1,
) -> dict[str, Any]:
    rules = fetch_rules(client, symbol)
    mark = unwrap_sdk_oneof(client.mark_price(symbol=symbol).data())
    mark_price = mark.get("mark_price") if isinstance(mark, dict) else None
    intent = build_intent(
        rules=rules,
        mark_price=mark_price,
        max_notional=max_notional,
        price_distance_fraction=price_distance_fraction,
    )
    receipt: dict[str, Any] = {
        "kind": "ordivon.capital.trading.binance-usdm-live-smoke",
        "venue": "BINANCE",
        "symbol": intent.symbol,
        "intent": {
            "side": intent.side,
            "positionSide": intent.position_side,
            "type": "LIMIT",
            "timeInForce": "GTX",
            "quantity": format(intent.quantity, "f"),
            "price": format(intent.price, "f"),
            "notional": format(intent.notional, "f"),
            "clientOrderId": intent.client_order_id,
        },
        "venueRules": {
            "minNotional": format(rules.min_notional, "f"),
            "stepSize": format(rules.step_size, "f"),
            "tickSize": format(rules.tick_size, "f"),
            "percentDown": format(rules.percent_down, "f"),
        },
    }
    try:
        ack = submit(client, intent)
    except OrderRejected as exc:
        receipt.update({"standing": "REJECTED_BY_VENUE", "venueCode": exc.code})
        return receipt
    receipt["submit"] = ack
    if ack["standing"] == "UNKNOWN":
        row = query(client, symbol=intent.symbol, client_id=intent.client_order_id)
        if row is None:
            receipt.update({"standing": "NOT_CREATED", "query": "authoritative absence"})
            return receipt
        receipt["unknownEffectResolvedByQuery"] = True
        receipt["submittedOrder"] = {
            "orderId": str(row.get("order_id")),
            "status": row.get("status"),
        }
    time.sleep(max(0, settle_seconds))
    receipt["settle"] = cancel_until_gone(
        client, symbol=intent.symbol, client_id=intent.client_order_id
    )
    if receipt["settle"]["standing"] == "FILLED_DURING_SMOKE":
        receipt["standing"] = "FILLED_DURING_SMOKE"
    elif receipt["settle"]["standing"] in {"CANCELED", "CANCELED_AND_ABSENT"}:
        receipt["standing"] = "SUBMITTED_AND_CANCELED"
    else:
        receipt["standing"] = "SUBMITTED_CANCEL_UNCONFIRMED"
    return receipt


def open_client(
    credential_dir: Path,
    *,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 19287,
    timeout_ms: int = 10_000,
) -> Any:
    """Write-capable client with retries and redirects disabled."""
    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_derivatives_trading_usds_futures.derivatives_trading_usds_futures import (
        DerivativesTradingUsdsFutures,
    )

    api_key = (credential_dir / "api_key").read_text().strip()
    private_key = (credential_dir / "private.pem").read_bytes()
    rest = DerivativesTradingUsdsFutures(
        config_rest_api=ConfigurationRestAPI(
            api_key=api_key,
            api_secret=None,
            private_key=private_key,
            timeout=timeout_ms,
            retries=0,
            proxy={"protocol": "http", "host": proxy_host, "port": proxy_port},
        )
    ).rest_api
    # A redirect or ambient proxy would turn one intent into a second send.
    rest._session.max_redirects = 0
    rest._session.trust_env = False
    return rest


def load_canary_policy(path: Path) -> dict[str, Any]:
    policy = json.loads(path.read_text())
    canary = (policy.get("canaryModes") or {}).get("liveSmokeTest") or {}
    if canary.get("authorized") is not True:
        raise ExecutionError("live smoke test is not authorized by policy")
    return canary


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    from ordivon_capital.trading.binance_key_permission import probe_key_permission

    root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description="One bounded live Binance order, then cancel")
    parser.add_argument("--symbol", default="DOGEUSDT")
    parser.add_argument("--max-notional", default=None)
    parser.add_argument("--price-distance", default=None)
    parser.add_argument("--credential-dir", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--confirm-live", action="store_true",
                        help="acknowledge that this sends a real order to the live venue")
    parser.add_argument("--accept-mixed-credential-risk", action="store_true",
                        help="proceed although the key can also move funds")
    parser.add_argument("--verify-receipt", type=Path,
                        help="independent after-run verification of a smoke receipt")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parents[3]
    bound = args.credential_dir or Path(
        os.environ.get("CREDENTIALS_DIRECTORY", "/run/ordivon/inputs/binance-observer")
    )
    if args.verify_receipt is not None:
        receipt = json.loads(args.verify_receipt.read_text())
        result = verify_receipt(open_client(bound), receipt)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["standing"].startswith("VERIFIED") else 3

    policy_path = root / "config/live_test_account_policy.json"
    canary = load_canary_policy(policy_path)
    if not args.confirm_live:
        raise SystemExit("refusing to write without --confirm-live")
    if args.symbol not in set(canary.get("allowedSymbols") or []):
        raise SystemExit(f"symbol not authorized for the smoke test: {args.symbol}")
    permission = probe_key_permission(bound, proxy_port=19290)

    if permission.get("fundSafe") is not True and not args.accept_mixed_credential_risk:
        raise SystemExit(
            "credential can move funds (permitsUniversalTransfer/withdrawals); "
            "remove that grant or pass --accept-mixed-credential-risk"
        )
    client = open_client(bound)
    receipt = smoke(
        client,
        symbol=args.symbol,
        max_notional=args.max_notional or canary.get("maxNotionalQuote") or "6",
        price_distance_fraction=args.price_distance or canary.get("priceDistanceFraction") or "0.02",
        settle_seconds=int(canary.get("settleSeconds") or 1),
    )
    receipt["credential"] = {
        "class": permission.get("class"),
        "fundSafe": permission.get("fundSafe"),
        "mixedCredentialRiskAccepted": permission.get("fundSafe") is not True
        and args.accept_mixed_credential_risk,
    }
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    print(rendered, end="")
    return 0 if receipt["standing"] in {
        "SUBMITTED_AND_CANCELED", "NOT_CREATED", "REJECTED_BY_VENUE", "FILLED_DURING_SMOKE"
    } else 3


if __name__ == "__main__":
    raise SystemExit(main())

