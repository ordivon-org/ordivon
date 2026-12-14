"""Point-in-time public venue screen for linear hedge IOC research."""

import json
from collections import Counter
from dataclasses import asdict, dataclass
from decimal import ROUND_CEILING, DecimalException
from decimal import Decimal as D
from pathlib import Path
from typing import TypedDict

from ordivon_capital.markets.equity_perp_product import number, require
from ordivon_capital.markets.market_sensors import qualified_public_bbo
from ordivon_capital.markets.usdm_prints import PERIOD, REQUEST_INTERVAL_NS, N
from ordivon_capital.markets.usdm_public import Product, parse_product, valid_symbol
from ordivon_capital.markets.usdm_tape import CHANNELS

MAX_WS_STREAMS = 1024
MAX_WS_SLOTS = MAX_WS_STREAMS // max(map(len, CHANNELS.values()))
MAX_REST_SLOTS = PERIOD * N // REQUEST_INTERVAL_NS

ROOT = Path(__file__).resolve().parents[3] / "config"


@dataclass(frozen=True)
class Policy:
    notionalUSDT: str
    minDailyQuoteUSDT: str
    minDailyTrades: int
    maxSpreadBps: str
    minTopPerSideUSDT: str
    maxQuoteAgeMs: int
    maxTickerAgeMs: int
    refreshSec: int
    maxAgeSec: int
    slots: int
    continuity: list[str]
    paperTakerFee: str
    restSlots: int = MAX_REST_SLOTS

    def __post_init__(self):
        require(
            all(
                type(n) is int and n > 0
                for n in (
                    self.minDailyTrades,
                    self.maxQuoteAgeMs,
                    self.maxTickerAgeMs,
                    self.refreshSec,
                    self.maxAgeSec,
                    self.slots,
                )
            )
            and self.maxAgeSec >= self.refreshSec >= 60
            and len(self.continuity) < self.slots <= MAX_WS_SLOTS
            and type(self.restSlots) is int
            and len(self.continuity) <= self.restSlots <= MAX_REST_SLOTS
            and len(set(self.continuity)) == len(self.continuity)
            and all(map(valid_symbol, self.continuity)),
            "INVALID_CAPACITY_POLICY",
        )
        require(
            all(
                number(v) > 0
                for v in (
                    self.notionalUSDT,
                    self.minDailyQuoteUSDT,
                    self.minTopPerSideUSDT,
                    self.maxSpreadBps,
                )
            )
            and 0 <= number(self.paperTakerFee) < 1,
            "INVALID_SCREEN",
        )


def policy():
    return Policy(**json.loads((ROOT / "usdm_universe.json").read_text()))


def fmt(value):
    return format(value, "f")


def economics(
    p: Product, ticker: dict, book: dict, now: int, c: Policy, *, ticker_as_of_ms: int | None = None
) -> dict:
    screening_time = now if ticker_as_of_ms is None else ticker_as_of_ms
    bid, ask = qualified_public_bbo(book["bidPrice"], book["askPrice"], source="usdm")
    volume = number(ticker["quoteVolume"])
    trades = ticker["count"]
    bid_qty, ask_qty = number(book["bidQty"]), number(book["askQty"])
    require(
        type(trades) is int and trades >= 0 and min(volume, bid_qty, ask_qty) >= 0,
        "INVALID_LIQUIDITY",
    )
    require(type(book["time"]) is int and type(ticker["closeTime"]) is int, "INVALID_QUOTE_TIME")
    require(
        p.min_price <= bid < ask <= p.max_price and bid % p.tick == ask % p.tick == 0,
        "INVALID_QUOTE_GRID",
    )
    qty = (
        max(p.min_qty / p.step, p.min_notional / (bid * p.step)).to_integral_value(
            rounding=ROUND_CEILING
        )
        * p.step
    )
    cost = qty * ask
    spread = 20000 * (ask - bid) / (ask + bid)
    depth = min(bid_qty * bid, ask_qty * ask)
    reasons = []
    for valid, reason in (
        (0 <= now - book["time"] <= c.maxQuoteAgeMs, "STALE_BBO"),
        (0 <= screening_time - ticker["closeTime"] <= c.maxTickerAgeMs, "STALE_TICKER"),
        (volume >= number(c.minDailyQuoteUSDT), "LOW_QUOTE_VOLUME"),
        (trades >= c.minDailyTrades, "LOW_TRADE_COUNT"),
        (spread <= number(c.maxSpreadBps), "WIDE_SPREAD"),
        (qty <= p.max_qty and cost <= number(c.notionalUSDT), "OVER_PAPER_NOTIONAL"),
        (depth >= number(c.minTopPerSideUSDT) and min(bid_qty, ask_qty) >= qty, "THIN_BOOK"),
    ):
        if not valid:
            reasons.append(reason)
    return dict(
        reasons=reasons,
        quoteVolume=fmt(volume),
        tradeCount=trades,
        spreadBps=fmt(spread.quantize(D("0.000001"))),
        topPerSideUSDT=fmt(depth),
        minNotionalUSDT=fmt(p.min_notional),
        minQuantity=fmt(qty),
        ticketUSDT=fmt(cost),
        bid=fmt(bid),
        ask=fmt(ask),
        tick=fmt(p.tick),
        step=fmt(p.step),
        quoteMs=book["time"],
        tickerMs=ticker["closeTime"],
    )


def unique(rows):
    require(isinstance(rows, list) and rows, "EMPTY_SOURCE")
    result = {r["symbol"]: r for r in rows}
    require(len(result) == len(rows), "DUPLICATE_SYMBOL")
    return result


def screen(venue, tickers, books, now_ms: int, c: Policy):
    data, vol, quotes = map(unique, (venue, tickers, books))
    result = []
    contracts = {}
    for symbol, instrument in data.items():
        row = dict(
            symbol=symbol,
            kind=instrument.get("underlyingType", "UNKNOWN"),
            contractType=instrument.get("contractType", "UNKNOWN"),
            status=instrument.get("status", "UNKNOWN"),
            eligible=False,
            productValid=False,
        )
        try:
            p = parse_product(instrument)
            require(
                instrument.get("onboardDate", 0)
                <= now_ms
                < instrument.get("deliveryDate", 2**63 - 1),
                "OUTSIDE_LISTING",
            )
            row["productValid"] = True
            record = dict(
                instrument=instrument,
                takerFee=c.paperTakerFee,
                feeObservedMs=now_ms,
                feeSource="PAPER_ASSUMPTION",
            )
            if (
                symbol in c.continuity
                and (path := ROOT / "equity_perp_paper" / (symbol + ".json")).exists()
            ):
                cfg = json.loads(path.read_text())
                require(
                    cfg["symbol"] == symbol and cfg["fees_observed_at_ms"] <= now_ms,
                    "INVALID_FEE_BINDING",
                )
                record.update(
                    takerFee=cfg["taker_fee"],
                    feeObservedMs=cfg["fees_observed_at_ms"],
                    feeSource="FROZEN_PAPER_CONFIG",
                )
            contracts[symbol] = record
            row.update(feeSource=record["feeSource"], takerFee=record["takerFee"])
            require(symbol in vol and symbol in quotes, "MISSING_LIQUIDITY")
            row.update(economics(p, vol[symbol], quotes[symbol], now_ms, c))
            row["eligible"] = not row["reasons"]
        except (ValueError, TypeError, KeyError, DecimalException) as exc:
            code = str(exc)
            row["reasons"] = [
                code if code.isidentifier() and code.isupper() else "INVALID_MARKET_DATA"
            ]
        result.append(row)
    require(contracts and any(r.get("quoteMs") for r in result), "NO_USABLE_PRODUCTS")
    result.sort(
        key=lambda r: (
            not r["eligible"],
            not r["productValid"],
            -D(r.get("quoteVolume", "0")),
            r["symbol"],
        )
    )
    return dict(
        observedMs=now_ms,
        expiresMs=now_ms + c.maxAgeSec * 1000,
        policy=asdict(c),
        products=result,
        counts=dict(
            total=len(data),
            valid=len(contracts),
            eligible=sum(r["eligible"] for r in result),
            eligibleByType=dict(Counter(r["kind"] for r in result if r["eligible"])),
            exclusions=dict(Counter(reason for r in result for reason in r["reasons"])),
        ),
    ), contracts


def select(snapshot: dict, leases: dict[str, int], now_ms: int) -> dict[str, str]:
    c = snapshot["policy"]
    valid = {r["symbol"] for r in snapshot["products"] if r["productValid"]}
    chosen = {s: "CONTINUITY" for s in c["continuity"] if s in valid}
    chosen.update(
        {s: "FOCUS" for s, end in leases.items() if end > now_ms and s in valid and s not in chosen}
    )
    require(len(chosen) <= c["slots"], "FOCUS_CAPACITY")
    for row in snapshot["products"]:
        if len(chosen) >= c["slots"]:
            break
        if row["eligible"]:
            chosen.setdefault(row["symbol"], "RANKED")
    return chosen


class CaptureBudget(TypedDict):
    wsSlots: int
    restSlots: int
    wsMaxSlots: int
    restMaxSlots: int
    wsStreams: dict[str, int]
    restIntervalMs: int
    restTargetPeriodMs: int
    websocket: list[str]
    restTrades: list[str]
    websocketOnly: list[str]


def capture_budget(snapshot: dict, selected: dict[str, str]) -> CaptureBudget:
    c = snapshot["policy"]
    ws = c["slots"]
    limit = min(ws, c.get("restSlots", MAX_REST_SLOTS))
    require(
        0 <= limit <= MAX_REST_SLOTS and len(selected) <= ws <= MAX_WS_SLOTS,
        "INVALID_CAPTURE_BUDGET",
    )
    pinned = [s for s in c["continuity"] if s in selected]
    # Screen order is eligibility, listing validity, descending quote volume, then symbol.
    names = list(
        dict.fromkeys(
            pinned + [r["symbol"] for r in snapshot["products"] if r["symbol"] in selected]
        )
    )
    require(len(names) == len(selected) and len(pinned) <= limit, "INVALID_CAPTURE_BINDING")
    return CaptureBudget(
        wsSlots=ws,
        restSlots=limit,
        wsMaxSlots=MAX_WS_SLOTS,
        restMaxSlots=MAX_REST_SLOTS,
        wsStreams={k: len(v) * len(names) for k, v in CHANNELS.items()},
        restIntervalMs=REQUEST_INTERVAL_NS // 1000000,
        restTargetPeriodMs=PERIOD * 1000,
        websocket=names,
        restTrades=names[:limit],
        websocketOnly=names[limit:],
    )
