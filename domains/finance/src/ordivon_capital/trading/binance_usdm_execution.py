"""Read-only verification of historical Binance receipts."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from ordivon_capital.binance_sdk import unwrap_sdk_oneof


class ExecutionError(RuntimeError):
    """The venue response cannot be verified."""


def _dec(value: Any, *, name: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ExecutionError(f"{name} must be decimal-compatible") from exc
    if not parsed.is_finite():
        raise ExecutionError(f"{name} must be finite")
    return parsed


def _status(response: Any) -> int | None:
    value = getattr(response, "status", None)
    return value if type(value) is int else None


def _error_code(exc: BaseException) -> Any:
    return exc.args[0] if exc.args else None


def query(client: Any, *, symbol: str, client_id: str) -> dict[str, Any] | None:
    """A miss is an observation, never a settlement decision."""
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
    """Read exact order facts. Cancellation is a separate authorized operation."""
    symbol = receipt.get("symbol")
    submit_info = receipt.get("submit") or {}
    venue_id = receipt.get("venueOrderId") or submit_info.get("orderId")
    client_id = (
        receipt.get("clientOrderId")
        or (receipt.get("intent") or {}).get("clientOrderId")
        or submit_info.get("clientOrderId")
    )
    result = {
        "kind": "ordivon.capital.trading.binance-order-verification",
        "symbol": symbol,
        "venueOrderId": venue_id,
        "standing": "UNKNOWN",
        "canceledByVerifier": False,
    }
    if not symbol or not (venue_id or client_id):
        return result
    if venue_id:
        row = query_by_order_id(client, symbol=symbol, order_id=venue_id)
    else:
        row = query(client, symbol=symbol, client_id=client_id)
    if row:
        if (
            client_id
            and row.get("client_order_id") != client_id
            or venue_id
            and str(row.get("order_id")) != str(venue_id)
            or row.get("symbol") != symbol
            or row.get("order_id") is None
        ):
            return {**result, "standing": "CONTRADICTORY"}
        venue_id = str(row["order_id"])
        status = row.get("status")
        result.update(
            venueOrderId=venue_id, finalStatus=status, executedQty=row.get("executed_qty")
        )
        if row.get("executed_qty") is not None and row.get("orig_qty") is not None:
            original = _dec(row["orig_qty"], name="orig_qty")
            executed = _dec(row["executed_qty"], name="executed_qty")
            if original <= 0 or executed < 0 or executed > original:
                result["standing"] = "CONTRADICTORY"
            elif status == "FILLED":
                result["standing"] = "VERIFIED_FILLED" if executed == original else "CONTRADICTORY"
            elif status in {"CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"}:
                if executed == original or status == "REJECTED" and executed:
                    result["standing"] = "CONTRADICTORY"
                elif executed:
                    result["standing"] = "VERIFIED_PARTIAL_TERMINAL"
                else:
                    result["standing"] = "VERIFIED_" + status
            elif status in {"NEW", "PARTIALLY_FILLED", "PENDING_CANCEL"}:
                if (
                    executed == original
                    or status == "NEW"
                    and executed
                    or status == "PARTIALLY_FILLED"
                    and not executed
                ):
                    result["standing"] = "CONTRADICTORY"
                else:
                    result["standing"] = "VERIFIED_STILL_OPEN"
    response = client.current_all_open_orders(symbol=symbol, recv_window=5000)
    rows = unwrap_sdk_oneof(response.data()) if _status(response) == 200 else None
    if not isinstance(rows, list):
        return {**result, "standing": "UNKNOWN"}
    foreign = [
        {"orderId": str(x.get("order_id")), "clientOrderId": x.get("client_order_id")}
        for x in rows
        if str(x.get("order_id")) != str(venue_id)
        and (not client_id or x.get("client_order_id") != client_id)
    ]
    result["openOrderCountAfter"] = len(rows)
    if foreign:
        result.update(
            orderStanding=result["standing"],
            standing="LEFTOVER_FOREIGN_ORDER",
            foreignOpenOrders=foreign,
        )
    return result
