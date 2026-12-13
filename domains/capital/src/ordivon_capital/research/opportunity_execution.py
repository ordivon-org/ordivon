"""Registered public L2 experiments. Never accept a client-submitted P&L."""

from __future__ import annotations

import re
from decimal import Decimal as D
from decimal import localcontext
from typing import TypedDict

from ordivon_capital.research.opportunity import Side, Trip
from ordivon_capital.trading.usdm_protocol import Intent, canonical, decimal, require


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
    first, second = ("BUY", "SELL") if side == "LONG" else ("SELL", "BUY")
    Intent(symbol, "entry", first, side, quantity, entry_limit)
    Intent(symbol, "exit", second, side, quantity, exit_limit)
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


def validate_leg(leg: dict, qty: D, side: str, limit: D, rate: D, decision: int, delay: int) -> D:
    require(
        leg["side"] == side
        and decimal(leg["limit"]) == limit
        and decimal(leg["requested"]) == qty
        and leg["decisionReceivedNs"] <= decision
        and leg["receivedNs"] >= decision + delay,
        "IOC_LEG_MISMATCH",
    )
    filled = value = D(0)
    for fill in leg["fills"]:
        price, size, fee = map(decimal, (fill["price"], fill["quantity"], fill["feeUSDT"]))
        require(
            price > 0
            and size > 0
            and (price <= limit if side == "BUY" else price >= limit)
            and fee == price * size * rate,
            "IOC_FILL_MISMATCH",
        )
        filled += size
        value += size * price
    require(
        0 <= filled <= qty
        and filled == decimal(leg["filled"])
        and qty - filled == decimal(leg["unfilled"])
        and value == decimal(leg["notionalUSDT"])
        and value * rate == decimal(leg["feeUSDT"])
        and leg["status"] == ("FILLED" if filled == qty else "PARTIAL" if filled else "UNFILLED"),
        "IOC_TOTAL_MISMATCH",
    )
    return filled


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


def reduce_legs(oid, spec, e, t, u, lag):
    state = e["state"]
    first, second = ("BUY", "SELL") if spec["side"] == "LONG" else ("SELL", "BUY")
    rate = decimal(e["takerFee"])
    require(0 <= rate < 1, "IOC_FEE")
    opened, closed = e["entry"], e["exit"]
    qty = gone = D(0)
    if opened:
        qty = validate_leg(opened, D(spec["quantity"]), first, D(spec["entry_limit"]), rate, t, lag)
        require(opened["receivedNs"] < u, "IOC_LATE_ENTRY")
    if closed:
        require(qty > 0 and opened["epoch"] == closed["epoch"], "IOC_EPOCH_BREAK")
        gone = validate_leg(closed, qty, second, D(spec["exit_limit"]), rate, u, lag)
    fees = sum((decimal(r["feeUSDT"]) for r in (opened, closed) if r), D(0))
    require(
        decimal(e["feesUSDT"]) == fees and decimal(e["remaining"]) == qty - gone,
        "IOC_RESIDUAL_MISMATCH",
    )
    if state != "CLOSED":
        require(
            e["netUSDT"] is None
            and e["grossUSDT"] is None
            and (
                state == "INCOMPLETE"
                or state == "NO_ENTRY"
                and opened
                and not qty
                or state == "REJECTED"
                and not opened
                or state == "OPEN"
                and qty > gone
            ),
            "IOC_FALSE_TERMINAL",
        )
        return None
    require(
        qty == gone > 0 and not opened["depthTruncated"] and not closed["depthTruncated"],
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
        and decimal(r["netUSDT"]) == decimal(e["netUSDT"]),
        "IOC_CASH_MISMATCH",
    )
    return trip
