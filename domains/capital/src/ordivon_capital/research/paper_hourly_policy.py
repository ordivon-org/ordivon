"""Continuous paper-only hourly policy derived from the frozen R5 research rule.

A target is an intent, not a position or a fill. Source close times are UTC
hour-end milliseconds. Missing observation intervals invalidate the lookback.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

HOUR_MS = 3_600_000
WINDOW = 169


@dataclass(frozen=True)
class HourlyPaperState:
    last_close_ms: int | None = None
    origin_close_ms: int | None = None
    prices: tuple[Decimal, ...] = ()
    target: int = 0
    locked: bool = False
    signed: bool = False

    def document(self) -> dict:
        return {
            "last_close_ms": self.last_close_ms,
            "origin_close_ms": self.origin_close_ms,
            "prices": [str(x) for x in self.prices],
            "target": self.target,
            "locked": self.locked,
            **({"signed":True} if self.signed else {}),
        }

    @classmethod
    def restore(cls, document: dict) -> HourlyPaperState:
        signed = document.get("signed",False)
        if type(signed) is not bool or set(document) - {"signed"} != {"last_close_ms", "origin_close_ms", "prices", "target", "locked"}:
            raise ValueError("invalid policy fields")
        t, origin = document["last_close_ms"], document["origin_close_ms"]
        target, locked = document["target"], document["locked"]
        raw = document["prices"]
        if type(target) is not int or target not in ((-2,0,2) if signed else (0,1,2)) or type(locked) is not bool:
            raise ValueError("invalid policy state")
        if not isinstance(raw, list) or len(raw) > WINDOW or any(not isinstance(x, str) for x in raw):
            raise ValueError("invalid price history")
        prices = tuple(Decimal(x) for x in raw)
        if any(not x.is_finite() or x <= 0 for x in prices):
            raise ValueError("invalid price history")
        if (t is None) != (not prices):
            raise ValueError("missing close identity")
        for value in (t, origin):
            if value is not None and (type(value) is not int or value < 0 or value % HOUR_MS != HOUR_MS - 1):
                raise ValueError("invalid close identity")
        if origin is not None and (t is None or origin > t):
            raise ValueError("invalid policy origin")
        if locked and target or len(prices) < WINDOW and target:
            raise ValueError("target not admissible")
        return cls(t, origin, prices, target, locked, signed)

    def step(self, close_ms: int, price: Decimal) -> tuple[HourlyPaperState, str]:
        if type(close_ms) is not int or close_ms < 0 or close_ms % HOUR_MS != HOUR_MS - 1:
            raise ValueError("expected complete UTC hourly close")
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            raise ValueError("invalid close price")
        if self.last_close_ms is not None:
            if close_ms == self.last_close_ms:
                if price == self.prices[-1]:
                    return self, "DUPLICATE"
                raise ValueError("conflicting close")
            if close_ms < self.last_close_ms:
                raise ValueError("out-of-order close")
            if close_ms != self.last_close_ms + HOUR_MS:
                return HourlyPaperState(close_ms, self.origin_close_ms, (price,), 0, True, self.signed), "GAP_EXIT_INTENT"
        prices = (*self.prices, price)[-WINDOW:]
        origin = self.origin_close_ms
        target, locked = self.target, self.locked
        reason = "WARMUP"
        if len(prices) == WINDOW:
            if origin is None:
                origin = close_ms
            peak = max(prices[-24:])
            positive = (price > prices[-25], price > prices[-169])
            reason = "HOLD"
            trough = min(prices[-24:])
            bearish = self.signed and price < min(prices[-25],prices[-169])
            if (target > 0 and price <= peak * Decimal(".97")) or (
                target < 0 and price >= trough * Decimal("1.03")
            ):
                target, locked, reason = 0, True, "RISK_EXIT"
            elif (close_ms - origin) % (24 * HOUR_MS) == 0:
                if locked:
                    if all(positive) and price >= peak * Decimal(".99"):
                        target, locked, reason = 2, False, "REENTRY"
                    elif bearish and price <= trough * Decimal("1.01"):
                        target, locked, reason = -2, False, "REENTRY"
                else:
                    target = (2 if all(positive) else -2 if bearish else 0) if self.signed else sum(positive)
                    reason = "REBALANCE"
        return HourlyPaperState(close_ms, origin, prices, target, locked, self.signed), reason
