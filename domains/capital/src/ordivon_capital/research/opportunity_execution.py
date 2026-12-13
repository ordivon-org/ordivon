"""Registered public L2 experiments. Never accept a client-submitted P&L."""

from __future__ import annotations

import re
from decimal import Decimal as D
from decimal import localcontext
from typing import TypedDict

from ordivon_capital.research.execution_realism import PaperOrder
from ordivon_capital.research.opportunity import Side, Trip
from ordivon_capital.trading.usdm_protocol import canonical, decimal, require


class Plan(TypedDict):
    experiment: str
    symbol: str
    side: Side
    quantity: str
    entry_ms: int
    exit_ms: int
    entry_limit: str
    exit_limit: str
    planned_risk_usdt: str
    latency_ms: int
    depth_fraction: str
    max_gap_ms: int


def plan(
    experiment: str,
    symbol: str,
    side: Side,
    quantity: str,
    entry_ms: int,
    exit_ms: int,
    entry_limit: str,
    exit_limit: str,
    planned_risk_usdt: str,
    latency_ms: int,
    depth_fraction: str,
    max_gap_ms: int,
) -> Plan:
    require(re.fullmatch("[a-f0-9]{64}", experiment), "INVALID_EXPERIMENT")
    require(
        all(type(v) is int for v in [entry_ms, exit_ms, latency_ms, max_gap_ms])
        and 0 < entry_ms < exit_ms
        and 0 <= latency_ms < exit_ms - entry_ms
        and max_gap_ms > 0
        and (exit_ms + latency_ms + max_gap_ms) * 1_000_000 < 2**63,
        "INVALID_TIMING",
    )
    PaperOrder(symbol, side, quantity, entry_limit, opening=True)
    PaperOrder(symbol, side, quantity, exit_limit, opening=False)
    require(
        all(
            isinstance(x, str) and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,16})?", x)
            for x in (planned_risk_usdt, depth_fraction)
        )
        and decimal(planned_risk_usdt) > 0
        and 0 <= decimal(depth_fraction) <= 1,
        "INVALID_RISK_OR_DEPTH",
    )
    return Plan(
        experiment=experiment,
        symbol=symbol,
        side=side,
        quantity=canonical(quantity),
        entry_ms=entry_ms,
        exit_ms=exit_ms,
        entry_limit=canonical(entry_limit),
        exit_limit=canonical(exit_limit),
        planned_risk_usdt=canonical(planned_risk_usdt),
        latency_ms=latency_ms,
        depth_fraction=canonical(depth_fraction),
        max_gap_ms=max_gap_ms,
    )


def validate_leg(
    leg: dict, qty: D, side: str, limit: D, rate: D, decision: int, delay: int, gap: int
) -> D:
    require(
        leg["side"] == side
        and decimal(leg["limit"]) == limit
        and decimal(leg["requested"]) == qty
        and all(
            type(leg[key]) is int and leg[key] > 0
            for key in ("decisionReceivedNs", "receivedNs", "eventMs", "updateId")
        )
        and type(leg["depthTruncated"]) is bool
        and decision - gap <= leg["decisionReceivedNs"] <= decision
        and decision + delay <= leg["receivedNs"] <= decision + delay + gap
        and 0 <= leg["receivedNs"] - leg["eventMs"] * 1000000 <= gap,
        "IOC_LEG_MISMATCH",
    )
    sign = 1 if side == "BUY" else -1
    midpoint = decimal(leg["decisionMid"])
    touch = decimal(leg["decisionTouch"])
    arrival = decimal(leg["arrivalTouch"])
    require(
        min(midpoint, touch, arrival) > 0 and sign * (touch - midpoint) >= 0, "IOC_TOUCH_MISMATCH"
    )
    previous = None
    filled = value = D(0)
    for fill in leg["fills"]:
        price, size, fee = map(decimal, (fill["price"], fill["quantity"], fill["feeUSDT"]))
        require(
            price > 0
            and size > 0
            and sign * (price - arrival) >= 0
            and (previous is None or sign * (price - previous) > 0)
            and (price <= limit if side == "BUY" else price >= limit)
            and fee == price * size * rate,
            "IOC_FILL_MISMATCH",
        )
        previous = price
        filled += size
        value += size * price
    require(
        0 <= filled <= qty
        and (not leg["depthTruncated"] or filled < qty)
        and filled == decimal(leg["filled"])
        and qty - filled == decimal(leg["unfilled"])
        and value == decimal(leg["notionalUSDT"])
        and value * rate == decimal(leg["feeUSDT"])
        and leg["status"] == ("FILLED" if filled == qty else "PARTIAL" if filled else "UNFILLED"),
        "IOC_TOTAL_MISMATCH",
    )
    require(
        (decimal(leg["vwap"]) == value / filled if filled else leg["vwap"] is None)
        and decimal(leg["impactUSDT"]) == sign * (value - filled * arrival)
        and decimal(leg["timingUSDT"]) == sign * filled * (arrival - touch)
        and decimal(leg["spreadUSDT"]) == sign * filled * (touch - midpoint),
        "IOC_ATTRIBUTION_MISMATCH",
    )
    return filled


def validate_extension(previous: dict | None, current: dict) -> None:
    """Only missing observations can be supplied by a late replay."""
    if previous is None:
        return
    for key in ("entry", "exit"):
        if previous[key] is not None:
            require(
                previous[key] == current[key]
                and previous["takerFee"] == current["takerFee"]
                and previous.get("contractDigest") == current.get("contractDigest"),
                "IOC_PREFIX_CONFLICT",
            )


def evidence_trip(oid: str, spec: Plan, e: dict) -> Trip | None:
    """The simulator embeds spread, timing and impact in fill prices. Do not charge twice."""
    state = e["state"]
    t, u, lag = [spec[k] * 1000000 for k in ("entry_ms", "exit_ms", "latency_ms")]
    require(
        state in ("CLOSED", "OPEN", "NO_ENTRY", "INCOMPLETE", "REJECTED")
        and e["financialWrites"] is False
        and e["fundingIncluded"] is False
        and e["symbol"] == spec["symbol"]
        and e["leg"] == spec["side"]
        and e["mode"] == "VISIBLE_L2_IOC_SIMULATION"
        and re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", e["tapeDigest"])
        and e["decisionNs"] == t
        and e["exitDecisionNs"] == u
        and e["latencyMs"] == spec["latency_ms"]
        and e["maxGapMs"] == spec["max_gap_ms"]
        and decimal(e["depthFraction"]) == D(spec["depth_fraction"])
        and decimal(e["plannedRiskUSDT"]) == D(spec["planned_risk_usdt"]),
        "IOC_BINDING_MISMATCH",
    )
    with localcontext(prec=72):
        return reduce_legs(oid, spec, e, t, u, lag)


def _admissible_state(state, entry, exit_leg, entered, reduced):
    if not entry:
        return state in ("INCOMPLETE", "REJECTED")
    if entry["depthTruncated"]:
        return state == "INCOMPLETE" and not exit_leg
    if not entered:
        return state == "NO_ENTRY"
    if not exit_leg:
        return state in ("OPEN", "INCOMPLETE")
    if entered == reduced:
        return state == "CLOSED"
    return state == ("INCOMPLETE" if exit_leg["depthTruncated"] else "OPEN")


def reduce_legs(oid, spec, e, t, u, lag):
    state = e["state"]
    first, second = ("BUY", "SELL") if spec["side"] == "LONG" else ("SELL", "BUY")
    rate = decimal(e["takerFee"])
    require(0 <= rate < 1, "IOC_FEE")
    opened, closed = e["entry"], e["exit"]
    qty = gone = D(0)
    gap = spec["max_gap_ms"] * 1000000
    if opened:
        qty = validate_leg(
            opened, D(spec["quantity"]), first, D(spec["entry_limit"]), rate, t, lag, gap
        )
        require(opened["receivedNs"] < u, "IOC_LATE_ENTRY")
    if closed:
        require(
            qty > 0 and not opened["depthTruncated"] and opened["epoch"] == closed["epoch"],
            "IOC_EPOCH_BREAK",
        )
        gone = validate_leg(closed, qty, second, D(spec["exit_limit"]), rate, u, lag, gap)
        require(
            closed["decisionReceivedNs"] >= opened["receivedNs"]
            and closed["updateId"] > opened["updateId"]
            and closed["eventMs"] >= opened["eventMs"],
            "IOC_BOOK_ORDER",
        )
    for key in ("impactUSDT", "timingUSDT", "spreadUSDT"):
        require(
            decimal(e[key]) == sum((decimal(leg[key]) for leg in (opened, closed) if leg), D(0)),
            "IOC_ATTRIBUTION_MISMATCH",
        )
    fees = sum((decimal(r["feeUSDT"]) for r in (opened, closed) if r), D(0))
    require(
        decimal(e["feesUSDT"]) == fees and decimal(e["remaining"]) == qty - gone,
        "IOC_RESIDUAL_MISMATCH",
    )
    if state != "CLOSED":
        require(
            e["netUSDT"] is None
            and e["netR"] is None
            and bool(e["reasons"])
            and e["grossUSDT"] is None
            and _admissible_state(state, opened, closed, qty, gone),
            "IOC_FALSE_TERMINAL",
        )
        return None
    require(
        e["reasons"] == [] and _admissible_state(state, opened, closed, qty, gone),
        "IOC_NOT_FLAT",
    )
    trip = Trip(
        oid,
        spec["symbol"],
        opened["receivedNs"],
        closed["receivedNs"],
        qty if first == "BUY" else -qty,
        decimal(opened["notionalUSDT"]),
        decimal(closed["notionalUSDT"]),
        fees,
        D(0),
        D(0),
        "IOC",
    )
    r = trip.record()
    require(
        decimal(r["grossUSDT"]) == decimal(e["grossUSDT"])
        and decimal(r["netUSDT"]) == decimal(e["netUSDT"])
        and decimal(e["netR"]) == decimal(r["netUSDT"]) / decimal(e["plannedRiskUSDT"]),
        "IOC_CASH_MISMATCH",
    )
    return trip
