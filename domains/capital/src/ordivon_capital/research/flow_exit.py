from decimal import Decimal as D
from decimal import localcontext
from typing import Literal, TypedDict

from ordivon_capital.research.execution_realism import (
    Leg,
    PaperOrder,
    _match,
    _product,
    _s,
    _Tape,
    _value,
)
from ordivon_capital.research.ioc_journal import OpenPosition, _post, execution_ledger
from ordivon_capital.research.opportunity_execution import validate_leg
from ordivon_capital.research.opportunity_resume import TAPE_FLUSH_MS, decision
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.trading.usdm_protocol import require

MS = 1_000_000
LEAD_MS = 12_000
State = Literal["COMPENSATED", "BLOCKED", "READY", "WAIT", "DUE"]
Action = Literal["PLAN", "SETTLE"]
Effect = Literal["PUBLIC_CAPTURE", "RESEARCH_PG"]
STATES: tuple[State, ...] = ("COMPENSATED", "BLOCKED", "READY", "WAIT", "DUE")


def route(residual: bool, frozen: bool, pending: bool, due: bool) -> State:
    if not residual:
        return "COMPENSATED"
    if not frozen:
        return "BLOCKED"
    if not pending:
        return "READY"
    return "DUE" if due else "WAIT"


def accepts(state: int, plan: bool, same: bool, pg: bool, focus: bool) -> bool:
    return same and pg and (focus and state == 2 if plan else state == 4)


def close(stable: bool, fresh: bool, opposite: bool, qty: D, request: D, fill: D) -> bool:
    return stable and fresh and opposite and qty > 0 and request == qty and 0 <= fill <= qty


class ExitPlan(TypedDict):
    registeredMs: int
    decisionMs: int
    readyMs: int
    quantity: str
    side: Literal["BUY", "SELL"]
    latencyMs: int
    maxGapMs: int
    depthFraction: str
    rulesDigest: str
    contractDigest: str
    takerFee: str
    feeObservedMs: int
    limitRule: Literal["LAST_VISIBLE_DECISION_LEVEL"]


class Commit(TypedDict):
    experiment: str
    opportunity: str
    action: Action
    expected: str
    allowedEffects: list[Effect]


class Call(TypedDict):
    tool: Literal["finance_flow_exit_apply"]
    args: Commit
    effects: list[Effect]


class Query(TypedDict):
    experiment: str
    opportunity: str | None


class Resume(TypedDict):
    tool: Literal["finance_flow_exit"]
    args: Query
    effects: list[Literal["READ"]]


class Report(TypedDict):
    state: State | Literal["EMPTY"]
    reasons: list[str]
    experiment: str
    opportunity: str | None
    receipt: str
    original: OpenPosition | None
    remaining: str
    signedBasisUSDT: str
    syntheticCashFlowUSDT: str
    feesUSDT: str
    realizedNetUSDT: str
    plan: ExitPlan | None
    readyMs: int | None
    lastLeg: Leg | None
    tapeDigest: str | None
    eventCount: int
    call: Call | None
    resume: Resume
    mode: Literal["RESIDUAL_ONLY_PAPER"]
    fundingIncluded: Literal[False]
    financialWrites: Literal[False]
    originalAmended: Literal[False]


def empty(eid: str, oid: str | None = None) -> Report:
    return Report(
        state="EMPTY",
        reasons=["NO_RESIDUAL"],
        experiment=eid,
        opportunity=oid,
        receipt=digest(["paper.exit.v1", eid, oid]),
        original=None,
        remaining="0",
        signedBasisUSDT="0",
        syntheticCashFlowUSDT="0",
        feesUSDT="0",
        realizedNetUSDT="0",
        plan=None,
        readyMs=None,
        lastLeg=None,
        tapeDigest=None,
        eventCount=0,
        call=None,
        resume=Resume(
            tool="finance_flow_exit", args=Query(experiment=eid, opportunity=oid), effects=["READ"]
        ),
        mode="RESIDUAL_ONLY_PAPER",
        fundingIncluded=False,
        financialWrites=False,
        originalAmended=False,
    )


def _event(r: Report, action: Action, at: int, **fields) -> dict:
    body = dict(
        experiment=r["experiment"],
        opportunity=r["opportunity"],
        source=r["original"]["receipt"],
        previous=r["receipt"],
        sequence=r["eventCount"],
        action=action,
        atMs=at,
        remaining=r["remaining"],
        financialWrites=False,
        **fields,
    )
    return body | dict(receipt=digest(body))


def _contract(contract: dict, at: int, symbol: str):
    product = _product(contract["instrument"])
    require(
        product.symbol == symbol
        and 0 < contract["feeObservedMs"] * MS <= contract["receivedNs"] <= at * MS
        and at * MS - contract["receivedNs"] <= 3600 * 1000 * MS
        and _value(contract["takerFee"]) < 1,
        "INVALID_EXIT_CONTRACT",
    )
    return product


def propose(head: dict, r: Report, at: int, contract: dict) -> dict:
    spec = head["spec"]
    require(
        r["state"] == "READY"
        and r["original"]["receipt"] == head["receipt"]
        and type(at) is int
        and at >= head["settledMs"]
        and decision(head, at)["nextAction"] == "REVIEW_REMAINDER",
        "EXIT_SOURCE_NOT_FROZEN",
    )
    product = _contract(contract, at, spec["symbol"])
    qty = D(r["remaining"])
    require(
        product.min_qty <= qty <= product.max_qty and qty % product.step == 0, "INVALID_QUANTITY"
    )
    latency = max(100, spec["latency_ms"])
    gap = min(2000, spec["max_gap_ms"])
    t = at + LEAD_MS
    rules = contract["instrument"]
    require(
        rules.get("onboardDate", 0) <= at and t + latency + gap < rules.get("deliveryDate", 2**63),
        "OUTSIDE_LISTING",
    )
    p = ExitPlan(
        registeredMs=at,
        decisionMs=t,
        readyMs=t + latency + gap + TAPE_FLUSH_MS,
        quantity=r["remaining"],
        side="SELL" if spec["side"] == "LONG" else "BUY",
        latencyMs=latency,
        maxGapMs=gap,
        depthFraction=spec["depth_fraction"],
        rulesDigest=digest(contract["instrument"]),
        contractDigest=contract["digest"],
        feeObservedMs=contract["feeObservedMs"],
        takerFee=contract["takerFee"],
        limitRule="LAST_VISIBLE_DECISION_LEVEL",
    )
    return _event(r, "PLAN", at, plan=p, contract=contract)


def complete(
    r: Report, at: int, rows: list[dict], contract: dict | None, failure: str | None = None
) -> dict:
    p = r["plan"]
    require(r["state"] == "DUE" and type(at) is int and at >= p["readyMs"], "EXIT_NOT_DUE")
    leg = None
    original = r["original"]
    symbol = original["symbol"]
    try:
        if failure:
            require(not rows and contract is None, "INVALID_EXIT_FAILURE")
            raise ValueError(failure)
        with localcontext(prec=72):
            product = _contract(contract, p["decisionMs"], symbol)
            stable = (
                digest(contract["instrument"]) == p["rulesDigest"]
                and contract["takerFee"] == p["takerFee"]
            )
            require(stable, "EXIT_CONTRACT_CHANGED")
            t = p["decisionMs"] * MS
            lag = p["latencyMs"] * MS
            gap = p["maxGapMs"] * MS
            window = _Tape(symbol, lag, gap, product.tick, product.step).select(rows, t)
            levels = window.decision.bids if p["side"] == "SELL" else window.decision.asks
            limit = _s(D(levels[-1][0]))
            order = PaperOrder(symbol, original["side"], r["remaining"], limit, opening=False)
            order.check(product)
            fee = _value(p["takerFee"])
            matched = _match(order, window, product.step, fee, _value(p["depthFraction"]))
            qty = D(r["remaining"])
            fill = validate_leg(matched, qty, p["side"], D(limit), fee, t, lag, gap)
            fresh = all(
                p["registeredMs"] * MS < frame.event_ms * MS <= frame.received_ns
                for frame in (window.decision, window.arrival)
            )
            require(
                close(stable, fresh, order.side == p["side"], qty, D(matched["requested"]), fill),
                "EXIT_NOT_REDUCING",
            )
            leg = matched
        reasons = [] if matched["status"] == "FILLED" else ["EXIT_" + matched["status"]]
    except ValueError as exc:
        reasons = [str(exc)]
    return _event(
        r,
        "SETTLE",
        at,
        leg=leg,
        rows=rows,
        contract=contract,
        failure=failure,
        tapeDigest=digest(rows),
        reasons=reasons,
    )


def project(head: dict, events: list[dict], at: int) -> Report:
    original = execution_ledger([head])["openPositions"]
    r = empty(head["experiment"], head["opportunity"])
    if not original:
        require(not events, "EXIT_SOURCE_CONFLICT")
        return r
    source = original[0]
    r.update(original=source, receipt=digest(["paper.exit.v1", source]), reasons=[])
    evidence = head["evidence"]
    prior = evidence["exit"]
    gone = D(prior["filled"]) if prior else D(0)
    proceeds = D(prior["notionalUSDT"]) if prior else D(0)
    fees = D(evidence["feesUSDT"])
    remaining = D(evidence["remaining"])
    last = head["settledMs"]
    with localcontext(prec=72):
        for event in events:
            require(
                digest({key: v for key, v in event.items() if key != "receipt"})
                == event["receipt"],
                "EXIT_RECEIPT_CONFLICT",
            )
            ts = event["atMs"]
            require(type(ts) is int and last <= ts <= at and remaining > 0, "EXIT_TIME_OR_QUANTITY")
            r["remaining"] = _s(remaining)
            if r["plan"] is None:
                require(event["action"] == "PLAN", "EXIT_PLAN_REQUIRED")
                r["state"] = "READY"
                expected = propose(head, r, ts, event["contract"])
                require(expected == event, "EXIT_PLAN_CONFLICT")
                r.update(plan=expected["plan"], reasons=[])
            else:
                require(event["action"] == "SETTLE", "EXIT_SETTLEMENT_REQUIRED")
                r["state"] = "DUE"
                expected = complete(r, ts, event["rows"], event["contract"], event["failure"])
                require(expected == event, "EXIT_SETTLEMENT_CONFLICT")
                leg = expected["leg"]
                if leg:
                    qty = D(leg["filled"])
                    remaining -= qty
                    gone += qty
                    proceeds += D(leg["notionalUSDT"])
                    fees += D(leg["feeUSDT"])
                r.update(
                    plan=None, lastLeg=leg, tapeDigest=event["tapeDigest"], reasons=event["reasons"]
                )
            last = ts
            r.update(receipt=event["receipt"], eventCount=r["eventCount"] + 1)
        synthetic = evidence | dict(
            remaining=_s(remaining),
            feesUSDT=_s(fees),
            exit=dict(filled=_s(gone), notionalUSDT=_s(proceeds)),
        )
        _, basis, cost, cash, realized = _post(synthetic)
        require(cash + basis == realized and cost == fees, "EXIT_CASH_IMBALANCE")
        r.update(
            remaining=_s(remaining),
            signedBasisUSDT=_s(basis),
            feesUSDT=_s(cost),
            syntheticCashFlowUSDT=_s(cash),
            realizedNetUSDT=_s(realized),
        )
    p = r["plan"]
    status = decision(head, at)
    frozen = at >= last and status["nextAction"] == "REVIEW_REMAINDER"
    r["readyMs"] = p["readyMs"] if p else None
    r["state"] = route(remaining > 0, frozen, p is not None, p is not None and at >= p["readyMs"])
    if r["state"] == "BLOCKED":
        r["reasons"] = ["SOURCE_RETRY_PENDING" if at >= last else "EXIT_CLOCK_REGRESSION"]
        until = status["retryUntilMs"]
        r["readyMs"] = until + 1 if until else last
    if r["state"] in ("READY", "DUE"):
        action = "PLAN" if r["state"] == "READY" else "SETTLE"
        effects = ["PUBLIC_CAPTURE", "RESEARCH_PG"] if action == "PLAN" else ["RESEARCH_PG"]
        args = Commit(
            experiment=head["experiment"],
            opportunity=head["opportunity"],
            action=action,
            expected=r["receipt"],
            allowedEffects=effects,
        )
        r["call"] = Call(tool="finance_flow_exit_apply", args=args, effects=effects)
    return r
