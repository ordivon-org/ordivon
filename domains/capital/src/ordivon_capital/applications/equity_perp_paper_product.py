"""Exact, long-only, one-times linear USD-M Paper product rules."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from decimal import ROUND_HALF_EVEN
from decimal import Decimal as D
from pathlib import Path

SCALE = 10**8
SEED = 10000 * SCALE
SIGNAL = "hourly-existing-v1"


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def number(raw: str) -> D:
    require(isinstance(raw, str), "expected an exact decimal string")
    value = D(raw)
    require(value.is_finite(), "non-finite price or quantity")
    return value


def minor(value: D) -> int:
    return int((value * SCALE).to_integral_value(rounding=ROUND_HALF_EVEN))


@dataclass(frozen=True)
class FeeSchedule:
    maker: str
    taker: str
    observed_at_ms: int | None = None

    def __post_init__(self):
        require(abs(number(self.maker)) <= D(".01"), "invalid Paper maker fee")
        require(D(0) <= number(self.taker) <= D(".01"), "invalid Paper taker fee")
        require(
            self.observed_at_ms is None
            or type(self.observed_at_ms) is int
            and self.observed_at_ms > 0,
            "invalid commission observation timestamp",
        )


@dataclass(frozen=True)
class RunConfig:
    symbol: str
    stream: str
    lot: str
    taker_fee: str
    signal: str
    maker_fee: str | None = None
    fees_observed_at_ms: int | None = None

    def __post_init__(self):
        require(bool(re.fullmatch(r"[A-Z0-9]+USDT", self.symbol)), "unsupported Paper symbol")
        require(
            self.stream == f"finance-{self.symbol.lower()}-usd-m-hourly-v1",
            "invalid Paper stream identity",
        )
        require(D(0) < number(self.lot) <= D(1), "invalid lot")
        self.fee_schedule
        require(self.signal == SIGNAL, "unsupported strategy")

    @property
    def fee_schedule(self) -> FeeSchedule:
        return FeeSchedule(
            self.taker_fee if self.maker_fee is None else self.maker_fee,
            self.taker_fee,
            self.fees_observed_at_ms,
        )

    def with_fees(self, fees: FeeSchedule) -> RunConfig:
        return replace(
            self,
            maker_fee=fees.maker,
            taker_fee=fees.taker,
            fees_observed_at_ms=fees.observed_at_ms,
        )

    @property
    def stream_contract(self):
        return self.symbol, self.stream, self.lot, self.signal

    @classmethod
    def load(cls, path: Path) -> RunConfig:
        return cls(**json.loads(path.read_text()))


@dataclass(frozen=True)
class Rules:
    symbol: str
    base: str
    price_tick: str
    size_step: str
    market_step: str
    min_qty: str
    max_qty: str
    min_notional: str

    def __post_init__(self):
        require(
            all(
                number(x) > 0
                for x in (
                    self.price_tick,
                    self.size_step,
                    self.market_step,
                    self.min_qty,
                    self.max_qty,
                    self.min_notional,
                )
            ),
            "missing positive venue filter",
        )
        require(self.symbol == self.base + "USDT", "unexpected contract denomination")

    @classmethod
    def from_symbol(cls, row: dict) -> Rules:
        require(
            row["status"] == "TRADING"
            and row["contractType"] == "TRADIFI_PERPETUAL"
            and row["underlyingType"] == "EQUITY"
            and row["quoteAsset"] == row["marginAsset"] == "USDT",
            "not a traded linear equity perpetual",
        )
        filters = {f["filterType"]: f for f in row["filters"]}
        market = filters["MARKET_LOT_SIZE"]
        return cls(
            row["symbol"],
            row["baseAsset"],
            filters["PRICE_FILTER"]["tickSize"],
            filters["LOT_SIZE"]["stepSize"],
            market["stepSize"],
            market["minQty"],
            market["maxQty"],
            filters["MIN_NOTIONAL"]["notional"],
        )


@dataclass(frozen=True)
class Book:
    ts: int
    bid: str
    ask: str
    bid_qty: str
    ask_qty: str

    def __post_init__(self):
        require(type(self.ts) is int and self.ts > 0, "invalid quote timestamp")
        require(D(0) < number(self.bid) <= number(self.ask), "invalid BBO")
        require(number(self.bid_qty) > 0 and number(self.ask_qty) > 0, "invalid BBO size")


@dataclass(frozen=True)
class Funding:
    ts: int
    rate: str
    mark: str

    def __post_init__(self):
        require(type(self.ts) is int and self.ts > 0, "invalid funding timestamp")
        require(number(self.mark) > 0 and abs(number(self.rate)) < 1, "invalid funding settlement")


@dataclass(frozen=True)
class Plan:
    close: int
    target: int
    side: int
    book: Book
    mark: str
    rules: Rules

    def __post_init__(self):
        require(type(self.side) is int and self.side in (-1, 1), "invalid fill side")
        require(type(self.target) is int and self.target in (0, 1, 2), "invalid strategy target")
        require(number(self.mark) > 0, "invalid mark price")

    @classmethod
    def parse(cls, doc: dict) -> Plan:
        return cls(**{**doc, "book": Book(**doc["book"]), "rules": Rules(**doc["rules"])})

    def expected_fill(self, config: RunConfig) -> dict:
        qty = number(config.lot)
        price = number(self.book.ask if self.side == 1 else self.book.bid)
        depth = number(self.book.ask_qty if self.side == 1 else self.book.bid_qty)
        r = self.rules
        require(r.symbol == config.symbol, "foreign Paper instrument")
        require(
            number(r.min_qty) <= qty <= min(number(r.max_qty), depth),
            "quantity or visible depth unavailable",
        )
        require(
            qty % number(r.market_step) == 0 and qty % number(r.size_step) == 0,
            "invalid venue quantity step",
        )
        require(
            all(number(p) % number(r.price_tick) == 0 for p in (self.book.bid, self.book.ask)),
            "invalid venue price tick",
        )
        if self.side == 1:
            require(
                qty * min(price, number(self.mark)) >= number(r.min_notional),
                "below venue opening minimum",
            )
        return {
            "price": str(price),
            "quantity": str(qty),
            "side": self.side,
            "fee_minor": minor(qty * price * number(config.taker_fee)),
        }

    def document(self) -> dict:
        return asdict(self)
