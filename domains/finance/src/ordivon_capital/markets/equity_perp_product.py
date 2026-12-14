"""Exact venue rules and price observations for linear equity perpetuals."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal as D


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def number(raw: str) -> D:
    require(isinstance(raw, str), "expected an exact decimal string")
    value = D(raw)
    require(value.is_finite(), "non-finite price or quantity")
    return value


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
