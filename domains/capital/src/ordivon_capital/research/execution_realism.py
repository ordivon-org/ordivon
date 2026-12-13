"""Causal, visible-depth hedge IOC simulation. This module has no broker or account interface."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal as D
from decimal import DecimalException, localcontext
from typing import Literal, TypedDict

from ordivon_capital.markets.market_sensors import qualified_public_bbo
from ordivon_capital.trading.usdm_protocol import SYMBOLS, Intent, canonical, check_rules, require

type Levels = Sequence[Sequence[str]]
type State = Literal["CLOSED", "OPEN", "NO_ENTRY", "INCOMPLETE", "REJECTED"]
type Epoch = str | int


def _value(x: str) -> D:
    require(
        isinstance(x, str) and re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,16})?", x), "INVALID_DECIMAL"
    )
    return D(x)


def _s(x: D) -> str:
    return canonical(str(x))


@dataclass(frozen=True)
class BookFrame:
    symbol: str
    event_ms: int
    received_ns: int
    epoch: Epoch
    update_id: int
    bids: Levels
    asks: Levels
    previous_update_id: int | None = None

    def __post_init__(self):
        require(
            self.symbol in SYMBOLS
            and all(
                type(x) is int and x > 0 for x in (self.event_ms, self.received_ns, self.update_id)
            ),
            "INVALID_IDENTITY",
        )
        require(
            (type(self.epoch) is int and self.epoch >= 0)
            or (isinstance(self.epoch, str) and self.epoch.strip()),
            "INVALID_EPOCH",
        )
        require(
            self.previous_update_id is None
            or (
                type(self.previous_update_id) is int
                and 0 <= self.previous_update_id < self.update_id
            ),
            "BAD_PREVIOUS_UPDATE",
        )
        for key, sign in (("bids", -1), ("asks", 1)):
            raw = getattr(self, key)
            require(
                isinstance(raw, (tuple, list))
                and all(isinstance(pair, (tuple, list)) and len(pair) == 2 for pair in raw),
                "MALFORMED_LEVEL",
            )
            levels = tuple(tuple(pair) for pair in raw)
            require(levels, "EMPTY_DEPTH")
            prior = None
            for price, quantity in levels:
                p = _value(price)
                require(
                    p > 0 and _value(quantity) > 0 and (prior is None or (p - prior) * sign > 0),
                    "INVALID_DEPTH",
                )
                prior = p
            object.__setattr__(self, key, levels)
        qualified_public_bbo(self.bids[0][0], self.asks[0][0], source=self.symbol)

    def touch(self, side: str) -> D:
        return D((self.asks if side == "BUY" else self.bids)[0][0])


class FillLevel(TypedDict):
    price: str
    quantity: str
    feeUSDT: str


class Leg(TypedDict):
    side: str
    status: Literal["FILLED", "PARTIAL", "UNFILLED"]
    requested: str
    filled: str
    unfilled: str
    limit: str
    vwap: str | None
    notionalUSDT: str
    feeUSDT: str
    impactUSDT: str
    timingUSDT: str
    spreadUSDT: str
    receivedNs: int
    eventMs: int
    updateId: int
    epoch: Epoch
    fills: list[FillLevel]
    depthTruncated: bool
    decisionReceivedNs: int
    decisionMid: str
    decisionTouch: str
    arrivalTouch: str


class Replay(TypedDict):
    state: State
    reasons: list[str]
    symbol: str
    leg: str
    decisionNs: int
    exitDecisionNs: int
    latencyMs: int
    depthFraction: str
    maxGapMs: int
    takerFee: str
    plannedRiskUSDT: str
    remaining: str
    feesUSDT: str
    impactUSDT: str
    timingUSDT: str
    spreadUSDT: str
    grossUSDT: str | None
    netUSDT: str | None
    netR: str | None
    fundingIncluded: Literal[False]
    financialWrites: Literal[False]
    mode: Literal["VISIBLE_L2_IOC_SIMULATION"]
    entry: Leg | None
    exit: Leg | None


type RawFrame = BookFrame | Mapping[str, object]


@dataclass(frozen=True)
class _Window:
    decision: BookFrame
    arrival: BookFrame


@dataclass(frozen=True)
class _Tape:
    symbol: str
    latency_ns: int
    gap_ns: int
    tick: D
    step: D

    def qualify(self, frame: BookFrame):
        require(
            abs(frame.received_ns - frame.event_ms * 1000000) <= self.gap_ns,
            "STALE_OR_FUTURE_EVENT",
        )
        for levels in (frame.bids, frame.asks):
            require(
                all(D(p) % self.tick == 0 and D(q) % self.step == 0 for p, q in levels),
                "OFF_GRID_DEPTH",
            )

    def select(self, rows: Iterable[RawFrame], at: int, prior: BookFrame | None = None) -> _Window:
        active = prior is not None
        anchor = prior
        for item in rows:
            frame = item if isinstance(item, BookFrame) else BookFrame(**item)
            require(frame.symbol == self.symbol, "WRONG_SYMBOL")
            ts = frame.received_ns
            if prior is not None:
                require(ts > prior.received_ns, "NON_MONOTONE_RECEIPT")
            # Previously completed epochs don't invalidate a later, independent replay.
            if not active and ts < at:
                prior = anchor = frame
                continue
            if not active:
                if ts == at:
                    prior = None
                else:
                    require(prior is not None, "MISSING_DECISION_BOOK")
                    self.qualify(prior)
            self.qualify(frame)
            if prior is not None:
                require(frame.epoch == prior.epoch, "EPOCH_BREAK")
                require(
                    frame.update_id > prior.update_id and frame.event_ms >= prior.event_ms,
                    "NON_MONOTONE_BOOK",
                )
                if prior.previous_update_id is not None or frame.previous_update_id is not None:
                    require(frame.previous_update_id == prior.update_id, "UPDATE_CHAIN_GAP")
                require(ts - prior.received_ns <= self.gap_ns, "RECEIPT_GAP")
            if ts <= at:
                anchor = frame
            if ts >= at + self.latency_ns:
                require(anchor is not None, "MISSING_DECISION_BOOK")
                return _Window(anchor, frame)
            active = True
            prior = frame
        raise ValueError("MISSING_ARRIVAL_BOOK")


def _rules(raw: Mapping) -> tuple[dict, D, D]:
    def snake(row):
        return {re.sub(r"(?<!^)(?=[A-Z])", "_", k).lower(): v for k, v in row.items()}

    instrument = snake(raw)
    rows = [snake(f.get("actual_instance") or f) for f in raw["filters"]]
    instrument["filters"] = rows
    filters = {f["filter_type"]: f for f in rows}
    require(len(filters) == len(rows), "AMBIGUOUS_FILTERS")
    tick = _value(filters["PRICE_FILTER"]["tick_size"])
    step = _value(filters["LOT_SIZE"]["step_size"])
    require(min(tick, step) > 0, "INVALID_RULES")
    return instrument, tick, step


def _match(order: Intent, window: _Window, step: D, fee: D, fraction: D) -> Leg:
    decision, book = window.decision, window.arrival
    buy = order.side == "BUY"
    sign = 1 if buy else -1
    levels = book.asks if buy else book.bids
    limit, requested = D(order.price), D(order.quantity)
    value = D(0)
    left = requested
    fills: list[FillLevel] = []
    for price, size in levels:
        p = D(price)
        if sign * (p - limit) > 0:
            break
        fill = min(left, ((D(size) * fraction) // step) * step)
        if not fill:
            continue
        left -= fill
        value += fill * p
        fills.append(FillLevel(price=price, quantity=_s(fill), feeUSDT=_s(fill * p * fee)))
        if not left:
            break
    taken = requested - left
    px = book.touch(order.side)
    ref = decision.touch(order.side)
    mid = (decision.touch("SELL") + decision.touch("BUY")) / 2
    impact = sign * (value - taken * px)
    timing = sign * taken * (px - ref)
    spread = sign * taken * (ref - mid)
    require(
        impact >= 0 and spread >= 0 and impact + timing + spread == sign * (value - taken * mid),
        "ATTRIBUTION_MISMATCH",
    )
    return Leg(
        side=order.side,
        status="FILLED" if not left else "PARTIAL" if taken else "UNFILLED",
        requested=order.quantity,
        filled=_s(taken),
        unfilled=_s(left),
        limit=order.price,
        vwap=_s(value / taken) if taken else None,
        notionalUSDT=_s(value),
        feeUSDT=_s(value * fee),
        impactUSDT=_s(impact),
        timingUSDT=_s(timing),
        spreadUSDT=_s(spread),
        receivedNs=book.received_ns,
        eventMs=book.event_ms,
        updateId=book.update_id,
        epoch=book.epoch,
        fills=fills,
        depthTruncated=left > 0 and sign * (limit - D(levels[-1][0])) > 0,
        decisionReceivedNs=decision.received_ns,
        decisionMid=_s(mid),
        decisionTouch=_s(ref),
        arrivalTouch=_s(px),
    )


def replay_ioc(
    frames: Iterable[RawFrame],
    *,
    symbol: str,
    leg: Literal["LONG", "SHORT"],
    quantity: str,
    decision_ns: int,
    entry_limit: str,
    exit_ns: int,
    exit_limit: str,
    planned_risk_usdt: str,
    rules: Mapping,
    taker_fee: str,
    latency_ms: int = 0,
    depth_fraction: str = "1",
    max_gap_ms: int = 2000,
) -> Replay:
    """First observed book at or after local decision plus delay. All costs exclude funding."""
    result = Replay(
        state="REJECTED",
        reasons=[],
        symbol=symbol,
        leg=leg,
        decisionNs=decision_ns,
        exitDecisionNs=exit_ns,
        latencyMs=latency_ms,
        depthFraction=depth_fraction,
        maxGapMs=max_gap_ms,
        takerFee=taker_fee,
        plannedRiskUSDT=planned_risk_usdt,
        remaining="0",
        feesUSDT="0",
        impactUSDT="0",
        timingUSDT="0",
        spreadUSDT="0",
        grossUSDT=None,
        netUSDT=None,
        netR=None,
        entry=None,
        exit=None,
        mode="VISIBLE_L2_IOC_SIMULATION",
        financialWrites=False,
        fundingIncluded=False,
    )
    stage = "INPUT"
    with localcontext() as ctx:
        ctx.prec = 72
        try:
            risk, rate, fraction = map(_value, (planned_risk_usdt, taker_fee, depth_fraction))
            require(risk > 0 and rate < 1 and fraction <= 1, "INVALID_ECONOMICS")
            require(
                all(type(x) is int for x in (decision_ns, exit_ns, latency_ms, max_gap_ms))
                and 0 < decision_ns < exit_ns
                and 0 <= latency_ms * 1000000 < exit_ns - decision_ns
                and max_gap_ms > 0,
                "INVALID_TIMING",
            )
            record, tick, step = _rules(rules)
            tape = _Tape(symbol, latency_ms * 1000000, max_gap_ms * 1000000, tick, step)
            enter = Intent(
                symbol,
                "research_entry",
                "BUY" if leg == "LONG" else "SELL",
                leg,
                quantity,
                entry_limit,
            )
            close_side = "SELL" if leg == "LONG" else "BUY"
            check_rules(enter, record)
            check_rules(
                Intent(symbol, "research_exit", close_side, leg, quantity, exit_limit), record
            )
            stage = "ENTRY"
            result["state"] = "INCOMPLETE"
            rows = iter(frames)
            opened = tape.select(rows, decision_ns)
            require(opened.arrival.received_ns < exit_ns, "EXIT_DECIDED_BEFORE_ENTRY")
            entry = _match(enter, opened, step, rate, fraction)
            result.update(
                entry=entry,
                remaining=entry["filled"],
                feesUSDT=entry["feeUSDT"],
                impactUSDT=entry["impactUSDT"],
                timingUSDT=entry["timingUSDT"],
                spreadUSDT=entry["spreadUSDT"],
            )
            require(not entry["depthTruncated"], "UNCOVERED_DEPTH")
            if entry["status"] == "UNFILLED":
                result.update(state="NO_ENTRY", reasons=["ENTRY_UNFILLED"])
                return result

            stage = "EXIT"
            exit_order = Intent(
                symbol, "research_exit", close_side, leg, entry["filled"], exit_limit
            )
            result["state"] = "OPEN"
            check_rules(exit_order, record)
            result["state"] = "INCOMPLETE"
            closed = tape.select(rows, exit_ns, opened.arrival)
            exit_fill = _match(exit_order, closed, step, rate, fraction)
            result.update(
                exit=exit_fill,
                remaining=exit_fill["unfilled"],
                feesUSDT=_s(D(entry["feeUSDT"]) + D(exit_fill["feeUSDT"])),
            )
            for k in ("spreadUSDT", "timingUSDT", "impactUSDT"):
                result[k] = _s(D(entry[k]) + D(exit_fill[k]))
            require(not exit_fill["depthTruncated"], "UNCOVERED_DEPTH")
            if exit_fill["status"] != "FILLED":
                result.update(state="OPEN", reasons=["EXIT_" + exit_fill["status"]])
                return result
            sign = 1 if leg == "LONG" else -1
            gross = sign * (D(exit_fill["notionalUSDT"]) - D(entry["notionalUSDT"]))
            net = gross - D(result["feesUSDT"])
            benchmark = (
                sign * D(entry["filled"]) * (D(exit_fill["decisionMid"]) - D(entry["decisionMid"]))
            )
            require(
                benchmark
                == gross + sum(D(result[k]) for k in ("impactUSDT", "timingUSDT", "spreadUSDT")),
                "ROUND_TRIP_ATTRIBUTION_MISMATCH",
            )
            result.update(state="CLOSED", grossUSDT=_s(gross), netUSDT=_s(net), netR=_s(net / risk))
        except ValueError as exc:
            code = str(exc)
            result["reasons"] = [
                stage
                + "_"
                + (
                    code.upper().replace(" ", "_")
                    if re.fullmatch(r"[a-zA-Z_ ]{1,64}", code)
                    else "MALFORMED_DATA"
                )
            ]
        except TypeError, AttributeError, KeyError, DecimalException:
            result["reasons"] = [stage + "_MALFORMED_DATA"]
        return result
