#!/usr/bin/env python3
"""Build a frozen, idempotent Temporal Agent continuation proposal from a verified market event.

No Temporal call, account read, browser use, or financial effect is performed here.
Existing Agent Automation owns actual campaign/session binding and dispatch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


def _sha256_id(value: Any) -> str:
    if not isinstance(value, str) or not value.startswith("sha256:") or len(value) != 71:
        raise ValueError("event requires one exact SHA-256 identity")
    try:
        bytes.fromhex(value[7:])
    except ValueError as exc:
        raise ValueError("invalid SHA-256 identity") from exc
    return value


def _event_uuid7(identity: str, event_time_ms: int) -> str:
    if (
        isinstance(event_time_ms, bool)
        or not isinstance(event_time_ms, int)
        or not 0 <= event_time_ms < 2**48
    ):
        raise ValueError("invalid triggerCloseTimeMs")
    digest = hashlib.sha256(identity.encode("ascii")).digest()
    payload = bytearray(digest[:16])
    payload[:6] = event_time_ms.to_bytes(6, "big")
    payload[6] = 0x70 | (payload[6] & 0x0F)
    payload[8] = 0x80 | (payload[8] & 0x3F)
    return str(uuid.UUID(bytes=bytes(payload)))


def prepare_finance_review_wakeup(event: dict[str, Any]) -> dict[str, Any]:
    """Prepare the exact existing Temporal continuation identity without dispatch."""
    if event.get("schemaVersion") != 1 or event.get("kind") != "ordivon.capital.markets.closed-price-plan-event":
        raise ValueError("unexpected producer event schema or kind")
    if event.get("standing") != "WAKE_REVIEW":
        raise ValueError("only triggered reviews can wake an Agent")
    if event.get("sourceClass") != "BINANCE_OFFICIAL_USDM_TRADE_KLINE_GET":
        raise ValueError("fixture/unverified price observations cannot wake an Agent")
    if event.get("action") != "WAKE_REVIEW":
        raise ValueError("market event cannot carry a trade order")
    if event.get("effectAllowed") is not False:
        raise ValueError("market observation cannot carry effect authority")
    if event.get("orderSubmissionAttempted") is not False:
        raise ValueError("market observation already attempted an order effect")
    identity = _sha256_id(event.get("eventId"))
    plan = _sha256_id(event.get("planDigest"))
    symbol, interval = event.get("instrumentId"), event.get("interval")
    end = event.get("triggerCloseTimeMs")
    if not isinstance(symbol, str) or not symbol.isupper() or not symbol.isalnum():
        raise ValueError("missing canonical instrument identity")
    if interval not in {"4h", "1d"} or not isinstance(end, int) or isinstance(end, bool):
        raise ValueError("invalid market clock identity")
    expected = "sha256:" + hashlib.sha256(
        f"{plan}|{symbol}|{interval}|{end}".encode()
    ).hexdigest()
    if identity != expected:
        raise ValueError("event identity does not match frozen plan and candle")
    # Independently recompute the exact Capital source plan and crossing,
    # rather than trusting a caller's WAKE_REVIEW standing or claimed digest.
    span = {"4h": 14_400_000, "1d": 86_400_000}[interval]
    if end < 0 or (end + 1) % span:
        raise ValueError("event close time does not align with Binance candle")
    plan_id = event.get("planId")
    age_limit = event.get("maxAgeMs")
    direction = event.get("direction")
    if not isinstance(plan_id, str) or not 4 <= len(plan_id) <= 80:
        raise ValueError("missing frozen planId")
    if type(age_limit) is not int or not 0 < age_limit <= span:
        raise ValueError("missing or invalid frozen maxAgeMs")
    if direction not in {"ABOVE", "BELOW"}:
        raise ValueError("invalid frozen crossing direction")
    prices = []
    for key in ("level", "priorClose", "currentClose"):
        raw = event.get(key)
        if raw is None or isinstance(raw, bool):
            raise ValueError("invalid finite crossing price")
        try:
            price = Decimal(str(raw))
        except (ValueError, InvalidOperation, TypeError) as exc:
            raise ValueError("invalid finite crossing price") from exc
        if not price.is_finite() or price <= 0:
            raise ValueError("invalid finite crossing price")
        prices.append(price)
    level, prior, current = prices
    crossed = (
        prior < level <= current
        if direction == "ABOVE"
        else prior > level >= current
    )
    if not crossed:
        raise ValueError("claimed review event does not cross frozen price")
    frozen_plan = {
        "planId": plan_id,
        "symbol": symbol,
        "interval": interval,
        "direction": direction,
        "level": format(level, "f"),
        "action": "WAKE_REVIEW",
        "maxAgeMs": age_limit,
    }
    canonical = json.dumps(
        frozen_plan, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode()
    if plan != "sha256:" + hashlib.sha256(canonical).hexdigest():
        raise ValueError("plan digest does not match claimed frozen plan")
    observed = event.get("observedAtMs")
    if type(observed) is not int or observed <= end:
        raise ValueError("event observation precedes closed candle")
    if observed - (end + 1) > age_limit:
        raise ValueError("expired market review event")

    text = (
        "Ordivon Finance 关键K线事件唤醒。仅做只读复核，不允许自动下单、改单、"
        "撤单、提现或划转。\n"
        f"计划摘要：{plan}\n"
        f"事件：{identity}\n"
        f"标的：{symbol}，周期：{interval}，已收盘时间戳：{end}\n"
        "重新核对官方行情、实际仓位、普通及Algo条件订单，并输出 HOLD / "
        "建议调整 / UNKNOWN 的证据；不要把唤醒当作执行许可。"
    )
    return {
        "schemaVersion": 1,
        "kind": "ordivon.finance.temporal-agent-review-proposal",
        "workflowType": "ordivon.agent.continue",
        "workflowOwner": "BROWSERLESS_AGENT_AUTOMATION_ONLY",
        "financeDispatchStanding": "HOLD_OWNER_AGENT_BINDING_UNQUALIFIED",
        "dispatchEligible": False,
        "turnRequestId": _event_uuid7(identity, end + 1),
        "sourceEventId": identity,
        "frozenPlanDigest": plan,
        "prompt": text,
        "executionAuthorized": False,
        "ownerAgentBindingRequired": True,
        "temporalDispatchAttempted": False,
        "financialWriteAttempted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--event-json", type=Path, required=True)
    args = parser.parse_args()
    result = prepare_finance_review_wakeup(
        json.loads(args.event_json.read_text(encoding="utf-8"))
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
