from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from typing import Any

from ordivon_capital.trading.execution_reconciliation import reconcile_fix_intent


class NonLiveQualificationError(ValueError):
    pass


_NAUTILUS_TO_BINANCE = {
    "FILLED": "FILLED",
    "PARTIALLY_FILLED": "PARTIALLY_FILLED",
    "CANCELED": "CANCELED",
    "DENIED": "REJECTED",
    "REJECTED": "REJECTED",
    "ACCEPTED": "NEW",
    "SUBMITTED": "NEW",
}


def _missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return str(value).strip().lower() in {"", "nan", "none", "nat"}


def build_fix_intent(*, client_order_id: str, quantity: str, side: str = "BUY") -> dict[str, Any]:
    if not client_order_id:
        raise NonLiveQualificationError("client_order_id required")
    q = Decimal(str(quantity))
    if q <= 0:
        raise NonLiveQualificationError("quantity must be positive")
    return {
        "protocol": "FIX.4.4",
        "msgType": "D",
        "clOrdId": client_order_id,
        "exDestination": "BINANCE",
        "symbol": "BTCUSDT",
        "side": "1" if side.upper() == "BUY" else "2",
        "ordType": "1",
        "orderQty": format(q, "f"),
    }


def nautilus_episode_to_reality(episode: dict[str, Any]) -> dict[str, Any]:
    orders = episode.get("orders") or []
    fills = episode.get("fills") or []
    if not isinstance(orders, list) or not isinstance(fills, list):
        raise NonLiveQualificationError("episode orders/fills must be lists")

    normalized_orders: list[dict[str, Any]] = []
    for row in orders:
        if not isinstance(row, dict):
            raise NonLiveQualificationError("native order report must be an object")
        status = str(row.get("status") or "").upper()
        mapped = _NAUTILUS_TO_BINANCE.get(status)
        if mapped is None:
            raise NonLiveQualificationError(f"unsupported Nautilus order status: {status}")
        venue_order_id = row.get("venue_order_id")
        if _missing(venue_order_id):
            if status != "DENIED":
                raise NonLiveQualificationError("missing native venue order identity")
            venue_order_id = f"LOCAL-DENIAL:{row.get('client_order_id')}"
        for field in ("client_order_id", "instrument_id", "side", "type", "time_in_force", "quantity", "filled_qty"):
            if _missing(row.get(field)):
                raise NonLiveQualificationError(f"missing native order {field}")
        ts_last = row.get("ts_last")
        if type(ts_last) is not int or ts_last < 0:
            raise NonLiveQualificationError("missing native order timestamp")
        avg_px = row.get("avg_px")
        normalized_orders.append({
            "venueOrderId": str(venue_order_id),
            "clientOrderId": str(row.get("client_order_id")),
            "instrumentId": str(row["instrument_id"]),
            "side": str(row["side"]),
            "orderType": str(row["type"]),
            "timeInForce": str(row["time_in_force"]),
            "status": mapped,
            "originalQty": str(row["quantity"]),
            "executedQty": str(row["filled_qty"]),
            "price": "0" if _missing(avg_px) else str(avg_px),
            "venueTimestampMs": ts_last // 1_000_000,
        })

    normalized_fills: list[dict[str, Any]] = []
    order_id_by_client = {r["clientOrderId"]: r["venueOrderId"] for r in normalized_orders}
    for row in fills:
        if not isinstance(row, dict):
            raise NonLiveQualificationError("native fill report must be an object")
        for field in ("client_order_id", "venue_order_id", "trade_id", "instrument_id",
                      "last_qty", "last_px", "commission_amount", "commission_currency"):
            if _missing(row.get(field)):
                raise NonLiveQualificationError(f"missing native fill {field}")
        ts_event = row.get("ts_event_ns")
        if type(ts_event) is not int or ts_event < 0:
            raise NonLiveQualificationError("missing native fill timestamp")
        venue_order_id = str(row["venue_order_id"])
        if order_id_by_client.get(str(row["client_order_id"])) != venue_order_id:
            raise NonLiveQualificationError("native fill/order identity mismatch")
        try:
            if not all(Decimal(str(row[k])).is_finite()
                       for k in ("last_qty", "last_px", "commission_amount")):
                raise NonLiveQualificationError("nonfinite native fill amount")
        except InvalidOperation as exc:
            raise NonLiveQualificationError("invalid native fill amount") from exc
        normalized_fills.append({
            "venueTradeId": str(row["trade_id"]),
            "venueOrderId": venue_order_id,
            "instrumentId": str(row["instrument_id"]),
            "qty": str(row["last_qty"]),
            "price": str(row["last_px"]),
            "commission": str(row["commission_amount"]),
            "commissionAsset": str(row["commission_currency"]),
            "venueTimestampMs": ts_event // 1_000_000,
        })

    return {
        "schemaVersion": 2,
        "kind": "ordivon.capital.trading.private-reality-snapshot",
        "venue": "BINANCE",
        "product": "SPOT",
        "sourceAuthority": "NAUTILUS_SIMULATED_EXCHANGE_EPISODE",
        "sourceStatus": "QUALIFIED_NONLIVE_PROVIDER",
        "permissionStanding": "READ_ONLY_VERIFIED",
        "balances": [],
        "positions": [],
        "openOrders": [],
        "orderHistory": normalized_orders,
        "fills": normalized_fills,
        "coverage": {
            "accountComplete": False,
            "positionsComplete": False,
            "openOrdersComplete": True,
            "orderHistoryComplete": True,
            "fillsComplete": True,
        },
        "externalFinancialWriteAttempted": False,
        "nonLiveProviderWriteAttempted": True,
        "realMoney": False,
        "liveEndpoint": False,
    }


def reconcile_nautilus_episode(episode: dict[str, Any]) -> dict[str, Any]:
    orders = episode.get("orders") or []
    if not orders:
        raise NonLiveQualificationError("episode has no order report")
    order = orders[-1]
    intent = build_fix_intent(
        client_order_id=str(order.get("client_order_id")),
        quantity=str(order.get("quantity") or "0"),
        side=str(order.get("side") or "BUY"),
    )
    reality = nautilus_episode_to_reality(episode)
    result = reconcile_fix_intent(intent=intent, reality=reality)
    return {"intent": intent, "reality": reality, "reconciliation": result}


def reconcile_unknown_after_submission(*, client_order_id: str, quantity: str) -> dict[str, Any]:
    intent = build_fix_intent(client_order_id=client_order_id, quantity=quantity)
    reality = {
        "venue": "BINANCE",
        "permissionStanding": "NOT_VERIFIED",
        "openOrders": [],
        "orderHistory": [],
        "fills": [],
        "coverage": {"fillsComplete": False},
        "externalFinancialWriteAttempted": False,
        "nonLiveProviderWriteAttempted": True,
        "realMoney": False,
        "liveEndpoint": False,
    }
    result = reconcile_fix_intent(intent=intent, reality=reality)
    return {"intent": intent, "reality": reality, "reconciliation": result}
