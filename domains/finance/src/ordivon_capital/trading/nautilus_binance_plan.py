"""Pure planning facts for the NautilusTrader Binance canary (no engine import)."""

from __future__ import annotations

import json
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any


class QualificationError(RuntimeError):
    """The canary cannot be formed, or the engine reported an unusable state."""


def load_canary_policy(path: Path) -> dict[str, Any]:
    policy = json.loads(path.read_text())
    canary = (policy.get("canaryModes") or {}).get("liveSmokeTest") or {}
    if canary.get("authorized") is not True:
        raise QualificationError("live smoke test is not authorized by policy")
    return canary


def client_plan(*, symbol: str, proxy_url: str, max_retries: int = 0) -> dict[str, Any]:
    """Engine client settings, with no credential material and no venue writes."""
    instrument_id = f"{symbol}-PERP.BINANCE"
    provider = {"load_all": False, "load_ids": [instrument_id]}
    return {
        "instrumentId": instrument_id,
        "venue": "BINANCE",
        "data": {
            "productType": "USD_M",
            "environment": "LIVE",
            "proxyUrl": proxy_url,
            "instrumentProvider": provider,
            "maxRetries": max_retries,
        },
        "exec": {
            "accountId": "BINANCE-001",
            "productType": "USD_M",
            "environment": "LIVE",
            "proxyUrl": proxy_url,
            "useWsTrading": False,
            "maxRetries": max_retries,
            "omsType": "HEDGING",
            "usePositionIds": True,
            "instrumentProvider": provider,
        },
    }


def _dec(value: Any, *, name: str) -> Decimal:
    try:
        parsed = Decimal(str(value))
    except Exception as exc:  # noqa: BLE001 - venue numbers are not trusted input
        raise QualificationError(f"{name} must be decimal-compatible") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise QualificationError(f"{name} must be positive and finite")
    return parsed


def order_terms(
    *,
    mark_price: Any,
    max_notional: Any,
    price_distance_fraction: Any,
    tick_size: Any,
    step_size: Any,
    min_notional: Any,
) -> dict[str, str]:
    """Post-only limit below mark, rounded to the venue's own increments."""
    mark = _dec(mark_price, name="mark_price")
    cap = _dec(max_notional, name="max_notional")
    distance = _dec(price_distance_fraction, name="price_distance_fraction")
    tick = _dec(tick_size, name="tick_size")
    step = _dec(step_size, name="step_size")
    minimum = _dec(min_notional, name="min_notional")
    if not (Decimal("0") < distance < Decimal("1")):
        raise QualificationError("price_distance_fraction must be in (0, 1)")
    price = (mark * (Decimal("1") - distance) / tick).to_integral_value(
        rounding=ROUND_DOWN
    ) * tick
    if price <= 0:
        raise QualificationError("computed limit price is not positive")
    needed = minimum * Decimal("1.02")
    if needed > cap:
        raise QualificationError(
            f"notional cap cannot cover the venue minimum: cap={cap} minNotional={minimum}"
        )
    quantity = (needed / price / step).to_integral_value(rounding=ROUND_CEILING) * step
    notional = quantity * price
    if notional < minimum or notional > cap:
        raise QualificationError(f"computed notional {notional} is outside [min, cap]")
    return {
        "price": format(price, "f"),
        "quantity": format(quantity, "f"),
        "notional": format(notional, "f"),
    }


def _instrument_min_notional(instrument: Any, fallback: Any) -> tuple[Decimal, str]:
    value = getattr(instrument, "min_notional", None)
    if value is not None:
        candidate = getattr(value, "as_double", lambda: value)()
        if candidate:
            return _dec(candidate, name="instrument.min_notional"), "INSTRUMENT"
    return _dec(fallback, name="policy.min_notional"), "POLICY_EVIDENCE"


def standing_from_events(events: list[str]) -> str:
    joined = "|".join(events)
    if "event=OrderCanceled" in joined:
        return "SUBMITTED_AND_CANCELED"
    if "event=OrderFilled" in joined:
        return "FILLED_DURING_SMOKE"
    if "event=OrderRejected" in joined:
        return "REJECTED_BY_VENUE"
    if "event=OrderAccepted" in joined:
        return "SUBMITTED_CANCEL_UNCONFIRMED"
    return "NOT_SUBMITTED"
