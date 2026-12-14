import re
import sqlite3
import zlib
from contextlib import closing
from decimal import Context, DecimalException, localcontext
from decimal import Decimal as D
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

from ordivon_capital.markets import flow_window
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.stopping_funding import LAG_MS, Event, Proof, covers
from ordivon_capital.research import execution_realism as ioc
from ordivon_capital.research.opportunity import amount
from ordivon_capital.research.opportunity_execution import Plan, evidence_trip, plan, validate_leg
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.registration_protocol import identity
from ordivon_capital.trading.usdm_protocol import decimal, require

MS = 1_000_000
INVALID = (ValueError, TypeError, LookupError, AttributeError, DecimalException, OverflowError)


EntryState = Literal["NO_ENTRY", "ENTERED", "UNKNOWN"]


class Point(TypedDict):
    exitReceivedMs: NotRequired[int]
    state: Literal["CLOSED", "NO_ENTRY"]
    holdMs: int
    markBps: str
    netBps: str
    stressedBps: str
    grossUSDT: str
    netUSDT: str
    feesUSDT: str
    fundingUSDT: str
    stressUSDT: str


def _bps(value, basis):
    return amount(value * 10_000 / basis)


def _entry_qty(spec: Plan, e: dict) -> D:
    entry = e["entry"]
    rate = decimal(e["takerFee"])
    requested = decimal(spec["quantity"])
    gap = spec["max_gap_ms"] * MS
    start, stop = spec["entry_ms"] * MS, spec["exit_ms"] * MS
    sign = 1 if spec["side"] == "LONG" else -1
    require(
        plan(**spec) == spec
        and e["symbol"] == spec["symbol"]
        and e["leg"] == spec["side"]
        and e["decisionNs"] == start
        and e["exitDecisionNs"] == stop
        and 0 <= rate < 1
        and not entry["depthTruncated"]
        and entry["receivedNs"] < stop,
        "STOP_ENTRY_BINDING",
    )
    return validate_leg(
        entry,
        requested,
        "BUY" if sign == 1 else "SELL",
        decimal(spec["entry_limit"]),
        rate,
        start,
        spec["latency_ms"] * MS,
        gap,
    )


def entry_state(spec: Plan, e: dict, mark: str | None) -> EntryState:
    if mark is None:
        return "UNKNOWN"
    try:
        with localcontext(Context(prec=72)):
            return "ENTERED" if _entry_qty(spec, e) else "NO_ENTRY"
    except INVALID:
        return "UNKNOWN"


def _mark(spec, e):
    qty = _entry_qty(spec, e)
    if not qty:
        return "0"
    entry = e["entry"]
    rate = decimal(e["takerFee"])
    requested = decimal(spec["quantity"])
    gap = spec["max_gap_ms"] * MS
    stop = spec["exit_ms"] * MS
    sign = 1 if spec["side"] == "LONG" else -1
    quote = e["exit"]
    stamp = quote["decisionReceivedNs"]
    touch = decimal(quote["decisionTouch"])
    require(
        type(stamp) is int and max(entry["receivedNs"], stop - gap) <= stamp <= stop and touch > 0,
        "STOP_QUOTE_UNAVAILABLE",
    )
    liquidation = qty * touch
    cash = sign * (liquidation - decimal(entry["notionalUSDT"]))
    fees = decimal(entry["feeUSDT"]) + liquidation * rate
    return _bps(cash - fees, requested * decimal(entry["decisionMid"]))


def visible(spec: Plan, e: dict) -> str | None:
    try:
        with localcontext(Context(prec=72)):
            return _mark(spec, e)
    except INVALID:
        return None


def _carry(spec, e, proof: Proof):
    start, end, asof = proof["startMs"], proof["endMs"], proof["asOfMs"]
    opened = e["entry"]["receivedNs"]
    closed = e["exit"]["receivedNs"] if e["exit"] else spec["exit_ms"] * MS
    require(
        proof.keys() == Proof.__required_keys__
        and covers(proof, closed // MS)
        and proof["source"] == "BINANCE_USDM_PUBLIC_FUNDING_HISTORY"
        and proof["venueCompleteness"] == "UNKNOWN"
        and proof["symbol"] == spec["symbol"]
        and type(start) is type(end) is type(asof) is int
        and 0 < start <= spec["entry_ms"]
        and closed // MS <= end
        and end + LAG_MS <= asof < 2**63
        and type(proof["events"]) is list
        and proof["digest"] == digest({k: v for k, v in proof.items() if k != "digest"}),
        "INVALID_FUNDING_BINDING",
    )
    qty = decimal(e["entry"]["filled"])
    signed = qty if spec["side"] == "LONG" else -qty
    cursor = start - 1
    actual = stressed = D(0)
    for row in proof["events"]:
        ts = row["time"]
        require(
            row.keys() == Event.__required_keys__
            and type(ts) is int
            and cursor < ts <= end
            and re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,18})?", row["rate"])
            and re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,18})?", row["markPrice"]),
            "INVALID_FUNDING_EVENT",
        )
        cursor = ts
        rate, mark = decimal(row["rate"]), decimal(row["markPrice"])
        require(abs(rate) < 1 and mark > 0, "INVALID_FUNDING_EVENT")
        if opened < ts * MS <= closed:
            payment = -signed * rate * mark
            actual += payment
            stressed += min(payment, 0)
    return actual, stressed


def _cash(n: D):
    s = amount(n.normalize())
    require(re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,48})?", s), "STOP_CASH_PRECISION")
    return s


def point(spec: Plan, e: dict, funding: Proof, miss_penalty_bps: int) -> Point | None:
    try:
        if e["state"] not in {"CLOSED", "NO_ENTRY"}:
            return None
        with localcontext(Context(prec=72)):
            evidence_trip(identity(spec), spec, e)
            mark = _mark(spec, e)
            require(
                type(miss_penalty_bps) is int and 0 <= miss_penalty_bps <= 1_000_000,
                "INVALID_MISS_PENALTY",
            )
            # evidence_trip bound the zero quantity to an unfilled IOC.
            held = e["state"] == "CLOSED"
            carry, debit = _carry(spec, e, funding) if held else (D(0), D(0))
            entry = e["entry"]
            requested = decimal(spec["quantity"])
            mid = decimal(entry["decisionMid"])
            basis = requested * mid
            fees = decimal(e["feesUSDT"])
            gross = decimal(e["grossUSDT"] or "0")
            net = gross - fees + carry
            misses = (requested - decimal(entry["filled"])) * mid * miss_penalty_bps / 10_000
            extra = fees + sum(
                max(decimal(e[k]), 0) for k in ("impactUSDT", "timingUSDT", "spreadUSDT")
            )
            stress = gross - fees + debit - extra - misses
            result = Point(
                state=e["state"],
                holdMs=spec["exit_ms"] - spec["entry_ms"],
                markBps=mark,
                netBps=_bps(net, basis),
                stressedBps=_bps(stress, basis),
                grossUSDT=_cash(gross),
                netUSDT=_cash(net),
                feesUSDT=_cash(fees),
                fundingUSDT=_cash(carry),
                stressUSDT=_cash(stress),
            )
            if held and funding["state"] == "PREFIX":
                result["exitReceivedMs"] = (
                    e["exit"]["receivedNs"] // MS if e["exit"] else spec["exit_ms"]
                )
            return result
    except INVALID:
        return None


def _book(row):
    data = row["data"]
    return ioc.BookFrame(
        row["symbol"],
        row["event_ms"],
        row["received_ns"],
        row["epoch"],
        row["update_id"],
        data["b"],
        data["a"],
        data["pu"],
        data["T"] or 0,
    )


def _decision(root: Path, spec: Plan, e: dict):
    symbol = spec["symbol"]
    start, stop = spec["entry_ms"] * MS, spec["exit_ms"] * MS
    gap, lag = spec["max_gap_ms"] * MS, spec["latency_ms"] * MS
    initial = tape.contract_at(root, symbol, start)
    require(
        initial["digest"] == e["contractDigest"]
        and initial["feeObservedMs"] == e["feeObservedMs"]
        and initial["takerFee"] == e["takerFee"],
        "STOP_CONTRACT_MISMATCH",
    )
    product = ioc._product(initial["instrument"])
    entry_tape = ioc._Tape(symbol, lag, gap, product.tick, product.step)
    prefix = ioc._Tape(symbol, 0, gap, product.tick, product.step)
    order = ioc.PaperOrder(symbol, spec["side"], spec["quantity"], spec["entry_limit"], True)
    order.check(product)
    with closing(tape.scan(root, symbol, flow_window.DEPTH, max(1, start - gap), stop + 1)) as rows:
        frames = map(_book, rows)
        opened = entry_tape.select(frames, start)
        entry = ioc._match(
            order, opened, product.step, decimal(e["takerFee"]), decimal(spec["depth_fraction"])
        )
        require(entry == e["entry"], "STOP_ENTRY_MISMATCH")
        if entry["status"] == "UNFILLED":
            return _mark(spec, e)
        final = tape.contract_at(root, symbol, stop)
        require(
            all(initial[k] == final[k] for k in ("instrument", "takerFee")),
            "STOP_CONTRACT_MISMATCH",
        )
        anchor = opened.arrival
        for frame in frames:
            anchor = prefix.select((frame,), frame.received_ns, anchor).decision
    touch = anchor.touch("SELL" if spec["side"] == "LONG" else "BUY")
    quote = dict(
        decisionReceivedNs=anchor.received_ns,
        decisionTouch=ioc._s(touch),
        decisionMid=ioc._s((anchor.touch("SELL") + anchor.touch("BUY")) / 2),
    )
    if e["exit"] is not None:
        require(all(e["exit"][k] == v for k, v in quote.items()), "STOP_QUOTE_MISMATCH")
    return _mark(spec, e | dict(exit=quote))


def mark_at(root: Path, spec: Plan, e: dict) -> str | None:
    try:
        with localcontext(Context(prec=72)):
            return _decision(root, spec, e)
    except (*INVALID, OSError, zlib.error, sqlite3.Error):
        return None
