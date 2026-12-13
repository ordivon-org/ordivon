import hashlib
import re
import sqlite3
import time
import zlib
from bisect import bisect_right
from contextlib import closing
from decimal import Context, DecimalException, localcontext
from decimal import Decimal as D
from pathlib import Path
from typing import Literal, TypedDict

from ordivon_capital.markets import flow_window as flow
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import execution_realism as ioc
from ordivon_capital.research.opportunity_execution import Plan, evidence_trip, plan
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.registration_protocol import identity
from ordivon_capital.trading.usdm_protocol import canonical, require

MS = flow.MS


class Policy(TypedDict):
    makerFee: str
    queueBps: int


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
DEFAULT = Policy(makerFee="0", queueBps=10000)


class Report(TypedDict):
    state: Literal["UNAVAILABLE", "NO_FILL", "PARTIAL", "FILLED"]
    mode: Literal["PASSIVE_QUEUE_COUNTERFACTUAL"]
    reasons: list[str]
    policy: Policy
    makerFeeSource: Literal["ASSUMPTION"]
    fundingIncluded: Literal[False]
    financialWrites: Literal[False]
    submissionAllowed: Literal[False]
    digest: str
    marketDigest: str | None
    requested: str | None
    filled: str | None
    queueAhead: str | None
    aggressiveQuantity: str | None
    makerPrice: str | None
    makerFeeUSDT: str | None
    exitFeeUSDT: str | None
    grossUSDT: str | None
    netUSDT: str | None
    takerNetUSDT: str | None
    deltaUSDT: str | None
    adverseSelectionUSDT: str | None


def validate(policy: Policy) -> Policy:
    require(
        isinstance(policy, dict)
        and policy.keys() == Policy.__required_keys__
        and type(policy["queueBps"]) is int
        and policy["queueBps"] >= 10000
        and ioc._value(policy["makerFee"]) < 1,
        "INVALID_PASSIVE_POLICY",
    )
    return Policy(makerFee=canonical(policy["makerFee"]), queueBps=policy["queueBps"])


def hit(
    buy: bool,
    buyer_maker: bool,
    price: int,
    limit: int,
    arrival: int,
    event: int,
    received: int,
    stop: int,
) -> bool:
    return (
        buy == buyer_maker
        and (price <= limit if buy else price >= limit)
        and arrival < event <= received < stop
    )


def matched(wanted: int, ahead: int, aggressive: int) -> int:
    return max(0, min(wanted, aggressive - ahead))


def _windows(root: Path, spec: Plan, e: dict, proof):
    symbol = spec["symbol"]
    start, stop = e["decisionNs"], e["exitDecisionNs"]
    gap, lag = spec["max_gap_ms"] * MS, spec["latency_ms"] * MS
    initial = tape.contract_at(root, symbol, start)
    final = tape.contract_at(root, symbol, stop)
    require(
        all(initial[k] == final[k] for k in ("instrument", "takerFee"))
        and initial["digest"] == e["contractDigest"]
        and initial["feeObservedMs"] == e["feeObservedMs"],
        "IOC_CONTRACT_MISMATCH",
    )
    history: dict[int, ioc.BookFrame] = {}
    original = hashlib.sha256(digest([spec, initial["digest"]]).encode())

    def frames():
        with closing(
            tape.scan(root, symbol, flow.DEPTH, max(1, start - gap), stop + lag + gap + 1)
        ) as scan:
            for row in scan:
                data, ts = row["data"], row["received_ns"]
                require(
                    type(data["T"]) is int
                    and flow.causal(ts, row["event_ms"] * MS, data["T"] * MS, gap),
                    "DEPTH_DELIVERY",
                )
                original.update(bytes.fromhex(row["blockDigest"]))
                original.update(str(ts).encode())
                frame = ioc.BookFrame(
                    symbol,
                    row["event_ms"],
                    ts,
                    row["epoch"],
                    row["update_id"],
                    data["b"],
                    data["a"],
                    data["pu"],
                )
                history[ts] = frame
                yield frame

    with closing(frames()) as stream:
        simulated = ioc.replay_ioc(
            stream,
            symbol=symbol,
            leg=spec["side"],
            quantity=spec["quantity"],
            decision_ns=start,
            exit_ns=stop,
            entry_limit=spec["entry_limit"],
            exit_limit=spec["exit_limit"],
            planned_risk_usdt=spec["planned_risk_usdt"],
            rules=initial["instrument"],
            taker_fee=initial["takerFee"],
            latency_ms=spec["latency_ms"],
            depth_fraction=spec["depth_fraction"],
            max_gap_ms=spec["max_gap_ms"],
        )
    require(simulated["state"] == "CLOSED", next(iter(simulated["reasons"]), "IOC_INCOMPLETE"))
    require(
        original.hexdigest() == e["tapeDigest"]
        and len(history) == e["frameCount"]
        and all(e[k] == v for k, v in simulated.items()),
        "IOC_REPLAY_MISMATCH",
    )
    proof.update(original.digest())

    def window(leg):
        return ioc._Window(history[leg["decisionReceivedNs"]], history[leg["receivedNs"]])

    return ioc._product(initial["instrument"]), window(e["entry"]), window(e["exit"]), history


def _queue(opened, buy, step, queue_bps):
    starting = opened.decision.bids if buy else opened.decision.asks
    arriving = opened.arrival.bids if buy else opened.arrival.asks
    price, size = map(D, starting[0])
    tail = D(arriving[-1][0])
    require(price >= tail if buy else price <= tail, "QUEUE_OUTSIDE_VISIBLE_DEPTH")
    shown = next((D(q) for p, q in arriving if D(p) == price), D(0))
    ahead = (int(max(size, shown) / step) * queue_bps + 9999) // 10000
    crossed = price >= opened.arrival.touch("BUY") if buy else price <= opened.arrival.touch("SELL")
    return price, ahead, crossed


def _fills(root, spec, e, proof, history, product, price, ahead, crossed):
    start, stop = e["entry"]["receivedNs"], e["exitDecisionNs"]
    gap = spec["max_gap_ms"] * MS
    with closing(tape.reader(root)) as db:
        public, market = db.execute("""SELECT
            coalesce((SELECT max(last_ns) FROM blocks WHERE source='public'),0),
            coalesce((SELECT max(last_ns) FROM blocks WHERE source='market'),0)""").fetchone()
    now = time.time_ns()
    require(now >= e["exit"]["receivedNs"], "WAIT_FOR_EXIT_WINDOW")
    require(flow.closed(start, stop, now, public, market), "AGG_NOT_FLUSHED")
    buy = spec["side"] == "LONG"
    step, tick = product.step, product.tick
    wanted = int(D(spec["quantity"]) / step)
    limit = int(price / tick)
    times = list(history)
    filled = aggressive = last_time = 0
    adverse = D(0)
    last_id = None
    end_mid = D(e["exit"]["decisionMid"])
    with closing(
        flow._events(
            root, spec["symbol"], flow.AGG, start, stop, gap, proof, as_of=min(now, stop + gap)
        )
    ) as rows:
        for row in rows:
            data = row["data"]
            event = data["T"] * MS
            require(event >= last_time, "NON_MONOTONE_TRADE")
            last_time = event
            if "f" in data or "l" in data:
                lo, hi = data["f"], data["l"]
                require(
                    type(lo) is type(hi) is int
                    and 0 <= lo <= hi
                    and (last_id is None or lo == last_id + 1),
                    "AGG_TRADE_RANGE",
                )
                last_id = hi
            else:
                last_id = None
            amount, p = flow._amount(data["q"]), flow._amount(data["p"])
            require(not amount % step and not p % tick, "OFF_GRID_TRADE")
            require(type(data["m"]) is bool, "AGG_INVALID_SIDE")
            if crossed or not hit(
                buy, data["m"], int(p / tick), limit, start, event, row["received_ns"], stop
            ):
                continue
            aggressive += int(amount / step)
            total = matched(wanted, ahead, aggressive)
            if total > filled:
                frame = history[times[bisect_right(times, event) - 1]]
                mid = (frame.touch("BUY") + frame.touch("SELL")) / 2
                adverse += (1 if buy else -1) * (total - filled) * step * (mid - end_mid)
                filled = total
    return filled * step, aggressive * step, adverse


def _evaluate(root: Path, spec: Plan, e: dict, report: Report):
    require(e["state"] == "CLOSED", "CLOSED_IOC_REQUIRED")
    require(plan(**spec) == spec, "INVALID_IOC_SPEC")
    evidence_trip(identity(spec), spec, e)
    proof = hashlib.sha256()
    product, opened, closed, history = _windows(root, spec, e, proof)
    buy = spec["side"] == "LONG"
    policy = report["policy"]
    price, ahead, crossed = _queue(opened, buy, product.step, policy["queueBps"])
    maker = ioc.PaperOrder(spec["symbol"], spec["side"], spec["quantity"], ioc._s(price), True)
    maker.check(product)
    filled, aggressive, adverse = _fills(
        root, spec, e, proof, history, product, price, ahead, crossed
    )
    fee = price * filled * D(policy["makerFee"])
    gross = exit_fee = D(0)
    if filled:
        order = ioc.PaperOrder(
            spec["symbol"], spec["side"], ioc._s(filled), spec["exit_limit"], False
        )
        order.check(product)
        exit_leg = ioc._match(
            order, closed, product.step, D(e["takerFee"]), D(spec["depth_fraction"])
        )
        require(exit_leg["status"] == "FILLED", "PASSIVE_EXIT_INCOMPLETE")
        gross = (1 if buy else -1) * (D(exit_leg["notionalUSDT"]) - price * filled)
        exit_fee = D(exit_leg["feeUSDT"])
    net = gross - fee - exit_fee
    report.update(
        state="FILLED" if filled == D(spec["quantity"]) else "PARTIAL" if filled else "NO_FILL",
        reasons=["POST_ONLY_WOULD_CROSS"]
        if crossed
        else ["QUEUE_NOT_CLEARED"]
        if not filled
        else [],
        requested=spec["quantity"],
        filled=ioc._s(filled),
        queueAhead=ioc._s(ahead * product.step),
        aggressiveQuantity=ioc._s(aggressive),
        makerPrice=maker.price,
        makerFeeUSDT=ioc._s(fee),
        exitFeeUSDT=ioc._s(exit_fee),
        grossUSDT=ioc._s(gross),
        netUSDT=ioc._s(net),
        takerNetUSDT=e["netUSDT"],
        deltaUSDT=ioc._s(net - D(e["netUSDT"])),
        adverseSelectionUSDT=ioc._s(adverse),
        marketDigest=proof.hexdigest(),
    )


def compare(root: Path, spec: dict, evidence: dict, policy: Policy = DEFAULT) -> Report:
    with localcontext(Context(prec=72)):
        report = Report(
            state="UNAVAILABLE",
            mode="PASSIVE_QUEUE_COUNTERFACTUAL",
            reasons=[],
            policy=validate(policy),
            makerFeeSource="ASSUMPTION",
            fundingIncluded=False,
            financialWrites=False,
            submissionAllowed=False,
            digest="",
            marketDigest=None,
            requested=None,
            filled=None,
            queueAhead=None,
            aggressiveQuantity=None,
            makerPrice=None,
            makerFeeUSDT=None,
            exitFeeUSDT=None,
            grossUSDT=None,
            netUSDT=None,
            takerNetUSDT=None,
            deltaUSDT=None,
            adverseSelectionUSDT=None,
        )
        sample_digest = None
        try:
            sample_digest = digest([spec, evidence])
            _evaluate(root, spec, evidence, report)
        except (
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            DecimalException,
            OverflowError,
            AttributeError,
        ) as exc:
            code = str(exc)
            report["reasons"] = [
                code if re.fullmatch("[A-Z][A-Z0-9_]+", code) else "INVALID_SAMPLE"
            ]
        except OSError, zlib.error, sqlite3.Error:
            report["reasons"] = ["TAPE_UNAVAILABLE"]
        report["digest"] = digest(["PassiveQueueR1", sample_digest, report])
        return report
