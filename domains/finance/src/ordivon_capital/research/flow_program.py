import re
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, localcontext
from decimal import Decimal as D
from typing import Annotated, Literal, TypedDict, get_args, get_type_hints

from ordivon_capital.markets.usdm_public import valid_symbol
from ordivon_capital.research.execution_realism import PaperOrder
from ordivon_capital.research.strategy_program import _Range
from ordivon_capital.trading.usdm_protocol import canonical, require

BP = 10_000


class Policy(TypedDict):
    flowWeightBps: Annotated[int, _Range(0, BP)]
    minPressureBps: Annotated[int, _Range(1, BP)]
    minFlowUSDT: Annotated[int, _Range(1, 10**12)]
    maxSpreadBps: Annotated[int, _Range(1, BP)]
    maxTicketUSDT: Annotated[int, _Range(1, 10**9)]
    upsideBps: Annotated[int, _Range(1, BP)]
    downsideBps: Annotated[int, _Range(1, BP)]
    minPayoffBps: Annotated[int, _Range(BP + 1, 10**6)]
    slippageBps: Annotated[int, _Range(0, BP)]
    iocBufferBps: Annotated[int, _Range(0, BP - 1)]


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
_BOUNDS = {k: get_args(v)[1] for k, v in get_type_hints(Policy, include_extras=True).items()}

DEFAULT = Policy(
    flowWeightBps=6500,
    minPressureBps=500,
    minFlowUSDT=100,
    maxSpreadBps=8,
    maxTicketUSDT=100,
    upsideBps=72,
    downsideBps=12,
    minPayoffBps=15000,
    slippageBps=1,
    iocBufferBps=25,
)


class Candidate(TypedDict):
    symbol: str
    side: Literal["LONG", "SHORT"] | None
    reasons: list[str]
    score: str
    pressureBps: str
    spreadBps: str
    frictionBps: str
    scenarioPayoff: str
    scenarioRewardUSDT: str
    riskUSDT: str
    quantity: str
    entryLimit: str
    exitLimit: str
    basis: Literal["REFERENCE_MID_SCENARIO"]
    exit: Literal["TIMED_IOC"]


def validate(policy: Policy) -> Policy:
    require(
        type(policy) is dict
        and policy.keys() == _BOUNDS.keys()
        and all(
            type(x) is int and _BOUNDS[k].lower <= x <= _BOUNDS[k].upper for k, x in policy.items()
        ),
        "INVALID_FLOW_POLICY",
    )
    return policy.copy()


def _num(raw):
    require(
        isinstance(raw, str) and re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,96})?", raw),
        "INVALID_FLOW_NUMBER",
    )
    return D(raw)


def _ratio(n):
    return _s(n.quantize(D("1e-12")))


def _s(n):
    return canonical(str(n))


def evaluate(product: dict, window: dict, policy: Policy, fee: str) -> Candidate:
    policy = validate(policy)
    with localcontext(Context(prec=128)):
        symbol = product["symbol"]
        require(valid_symbol(symbol) and window["symbol"] == symbol, "FLOW_SYMBOL_MISMATCH")
        rate = _num(fee)
        require(0 <= rate < 1 and _num(product["takerFee"]) == rate, "FLOW_FEE_MISMATCH")
        bid, ask, flow, imbalance, buy, sell = (
            _num(window[k]) for k in ("bid", "ask", "flow", "imbalance", "buyUSDT", "sellUSDT")
        )
        tick, step, minimum, base = (
            _num(product[k]) for k in ("tick", "step", "minNotionalUSDT", "minQuantity")
        )
        require(
            tick > 0
            and step > 0
            and minimum >= 0
            and base > 0
            and base % step == 0
            and 0 < bid < ask
            and bid % tick == ask % tick == 0,
            "INVALID_FLOW_GRID",
        )
        require(
            all(type(window[k]) is int and window[k] > 0 for k in ("frames", "prints", "endMs"))
            and min(buy, sell) >= 0
            and buy + sell > 0
            and max(abs(flow), abs(imbalance)) <= 1
            and abs(flow - (buy - sell) / (buy + sell)) <= D("1e-6"),
            "INVALID_FLOW_EVIDENCE",
        )

        w = policy["flowWeightBps"]
        pressure = flow * w + imbalance * (BP - w)
        long = pressure > 0
        mid = (bid + ask) / 2
        spread = ask - bid
        # Both legs use reference notional. These are scenario costs, never actual fills.
        friction = spread + mid * 2 * (rate + D(policy["slippageBps"]) / BP)
        reward = mid * policy["upsideBps"] / BP - friction
        risk = mid * policy["downsideBps"] / BP + friction
        ratio = reward / risk
        buffer = D(policy["iocBufferBps"]) / BP
        high = (ask * (1 + buffer) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
        low = (bid * (1 - buffer) / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
        require(low > 0, "INVALID_IOC_BUFFER")
        entry, exit_price = (high, low) if long else (low, high)
        lots = (minimum / (min(entry, bid) * step)).to_integral_value(rounding=ROUND_CEILING)
        size = max(base, lots * step)
        reasons = [
            reason
            for valid, reason in (
                (
                    product["eligible"] is True
                    and product["productValid"] is True
                    and product["reasons"] == [],
                    "EXCLUDED_BY_SCREEN",
                ),
                (size * high <= policy["maxTicketUSDT"], "OVER_PAPER_NOTIONAL"),
                (buy + sell >= policy["minFlowUSDT"], "LOW_FLOW_VOLUME"),
                (spread * BP <= mid * policy["maxSpreadBps"], "WIDE_SPREAD"),
                (abs(pressure) >= policy["minPressureBps"], "LOW_PRESSURE"),
                (reward * BP >= risk * policy["minPayoffBps"], "LOW_SCENARIO_PAYOFF"),
            )
            if not valid
        ]
        side = None if reasons else "LONG" if long else "SHORT"
        if side:
            for price, opening in ((entry, True), (exit_price, False)):
                PaperOrder(symbol, side, _s(size), _s(price), opening)
        return Candidate(
            symbol=symbol,
            side=side,
            reasons=reasons,
            score=_ratio(abs(pressure) * ratio / BP) if side else "0",
            pressureBps=_ratio(pressure),
            spreadBps=_ratio(spread * BP / mid),
            frictionBps=_ratio(friction * BP / mid),
            scenarioPayoff=_ratio(ratio),
            scenarioRewardUSDT=_s(size * reward),
            riskUSDT=_s((size * risk).quantize(D("1e-16"), rounding=ROUND_CEILING)),
            quantity=_s(size),
            entryLimit=_s(entry),
            exitLimit=_s(exit_price),
            basis="REFERENCE_MID_SCENARIO",
            exit="TIMED_IOC",
        )
