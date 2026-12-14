"""Exact, signed, one-times linear USD-M Paper product rules."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, replace
from decimal import ROUND_HALF_EVEN
from decimal import Decimal as D
from pathlib import Path

from ordivon_capital.markets.equity_perp_product import Book, Rules, number, require

SCALE = 10**8
SEED = 10000 * SCALE
SIGNAL = "hourly-existing-v1"
DIRECTIONAL = "hourly-directional-v2"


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
    clip_lots: int = 1

    @property
    def signed(self):
        return self.signal == DIRECTIONAL

    def __post_init__(self):
        require(bool(re.fullmatch(r"[A-Z0-9]+USDT", self.symbol)), "unsupported Paper symbol")
        require(
            self.stream == f"finance-{self.symbol.lower()}-usd-m-hourly-v{2 if self.signed else 1}",
            "invalid Paper stream identity",
        )
        require(D(0) < number(self.lot) <= D(1), "invalid lot")
        self.fee_schedule
        require(self.signal in (SIGNAL, DIRECTIONAL), "unsupported strategy")
        require(
            type(self.clip_lots) is int
            and 0 < self.clip_lots
            and (self.signed or self.clip_lots == 1),
            "invalid clip size",
        )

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
        return self.symbol, self.stream, self.lot, self.signal, self.clip_lots

    @classmethod
    def load(cls, path: Path) -> RunConfig:
        return cls(**json.loads(path.read_text()))


@dataclass(frozen=True)
class Plan:
    close: int
    target: int
    side: int
    book: Book
    mark: str
    rules: Rules
    position_side: int = 1
    requested_lots: int = 1

    @classmethod
    def towards(
        cls,
        config: RunConfig,
        lots: int,
        close: int,
        target: int,
        book: Book,
        mark: str,
        rules: Rules,
    ) -> Plan:
        destination = target * config.clip_lots
        require(destination != lots, "already at target")
        side = 1 if destination > lots else -1
        leg = side if not lots else (1 if lots > 0 else -1)
        needed = abs(lots) if lots * destination < 0 else abs(destination - lots)
        return cls(close, target, side, book, mark, rules, leg, min(needed, config.clip_lots))

    def __post_init__(self):
        require(type(self.side) is int and self.side in (-1, 1), "invalid fill side")
        require(
            type(self.target) is int and self.target in (-2, 0, 1, 2), "invalid strategy target"
        )
        require(number(self.mark) > 0, "invalid mark price")

    @classmethod
    def parse(cls, doc: dict) -> Plan:
        return cls(**{**doc, "book": Book(**doc["book"]), "rules": Rules(**doc["rules"])})

    def expected_fill(self, config: RunConfig) -> dict:
        require(type(self.position_side) is int and self.position_side in (-1, 1), "invalid leg")
        require(
            type(self.requested_lots) is int and 0 < self.requested_lots <= config.clip_lots,
            "invalid clip",
        )
        require(
            (self.target in (-2, 0, 2))
            if config.signed
            else (self.position_side == 1 and self.target >= 0),
            "unsupported strategy side",
        )
        unit = number(config.lot)
        qty = unit * self.requested_lots
        price = number(self.book.ask if self.side == 1 else self.book.bid)
        depth = number(self.book.ask_qty if self.side == 1 else self.book.bid_qty)
        r = self.rules
        require(r.symbol == config.symbol, "foreign Paper instrument")
        require(
            number(r.min_qty) <= qty <= number(r.max_qty),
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
        if self.side == self.position_side:
            require(
                qty * min(price, number(self.mark)) >= number(r.min_notional),
                "below venue opening minimum",
            )
        lots = min(self.requested_lots, int(depth // unit))
        require(
            lots > 0 and (config.signed or lots == self.requested_lots),
            "quantity or visible depth unavailable",
        )
        if config.signed:
            require(
                unit == number(r.size_step) == number(r.market_step),
                "Paper unit must match venue step",
            )
        qty = lots * unit
        return {
            **({"canceled_lots": self.requested_lots - lots} if config.signed else {}),
            "price": str(price),
            "quantity": str(qty),
            "side": self.side,
            "fee_minor": minor(qty * price * number(config.taker_fee)),
        }

    def document(self) -> dict:
        return asdict(self)
