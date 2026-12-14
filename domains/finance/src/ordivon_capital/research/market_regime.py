import re
from fractions import Fraction as Q
from typing import Annotated, Literal, TypedDict, get_args, get_type_hints

from ordivon_capital.markets.flow_window import Split, Window
from ordivon_capital.markets.usdm_public import valid_symbol
from ordivon_capital.research.flow_program import Candidate
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.strategy_program import _Range
from ordivon_capital.trading.usdm_protocol import require

BP = 10000
Source = Literal["INSUFFICIENT", "SUMMARY_ONLY", "SPLIT_WINDOW"]
Flag = Literal["LIQUIDITY_CONTRACTION", "REVERSAL", "VOLATILITY_EXPANSION", "FLOW_SHOCK"]
Key = Literal[Flag, "BALANCED", "UNRESOLVED"]


class Policy(TypedDict):
    minHalfFrames: Annotated[int, _Range(2, 100000)]
    maxDepthRetentionBps: Annotated[int, _Range(1, BP - 1)]
    minLegBps: Annotated[int, _Range(1, BP)]
    minVolatilityBps: Annotated[int, _Range(1, BP)]
    minVarianceRatioBps: Annotated[int, _Range(BP + 1, 1000000)]
    minLateNetBps: Annotated[int, _Range(1, BP)]
    minFlowShiftBps: Annotated[int, _Range(1, BP)]
    minSummaryFlowBps: Annotated[int, _Range(1, BP)]


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
_BOUNDS = {k: get_args(v)[1] for k, v in get_type_hints(Policy, include_extras=True).items()}
DEFAULT = Policy(
    minHalfFrames=2,
    maxDepthRetentionBps=6500,
    minLegBps=2,
    minVolatilityBps=3,
    minVarianceRatioBps=22500,
    minLateNetBps=2000,
    minFlowShiftBps=5000,
    minSummaryFlowBps=8000,
)


def validate(x: Policy) -> Policy:
    require(
        type(x) is dict
        and x.keys() == _BOUNDS.keys()
        and all(type(v) is int and _BOUNDS[k].lower <= v <= _BOUNDS[k].upper for k, v in x.items()),
        "INVALID_REGIME_POLICY",
    )
    return x.copy()


class Report(TypedDict):
    key: Key
    side: Literal["LONG", "SHORT"]
    flags: list[Flag]
    source: Source
    observedMs: int
    windowDigest: str
    digest: str


def conditions(source, depth, early, late, v1, v2, flow, shift, policy):
    if source != "SPLIT_WINDOW":
        return (
            False,
            False,
            False,
            source == "SUMMARY_ONLY" and abs(flow) >= policy["minSummaryFlowBps"],
        )
    return (
        depth <= policy["maxDepthRetentionBps"],
        early * late < 0 and min(abs(early), abs(late)) >= policy["minLegBps"],
        v2 >= policy["minVolatilityBps"] ** 2 and v2 * BP >= v1 * policy["minVarianceRatioBps"],
        flow * shift > 0
        and abs(flow) >= policy["minLateNetBps"]
        and abs(shift) >= policy["minFlowShiftBps"],
    )


def pick(source, contraction, reversal, expansion, shock) -> Key:
    if source == "SPLIT_WINDOW":
        if contraction:
            return "LIQUIDITY_CONTRACTION"
        if reversal:
            return "REVERSAL"
        if expansion:
            return "VOLATILITY_EXPANSION"
        return "FLOW_SHOCK" if shock else "BALANCED"
    return "FLOW_SHOCK" if source == "SUMMARY_ONLY" and shock else "UNRESOLVED"


def _number(value):
    require(
        type(value) is str and re.fullmatch(r"-?[0-9]{1,100}(?:\.[0-9]{1,192})?", value),
        "INVALID_REGIME_SPLIT",
    )
    return Q(value)


def _signals(window, policy):
    missing = "INSUFFICIENT", (False,) * 4
    if "quietIntervals" in window and window["quietIntervals"] and "observedMs" not in window:
        return missing
    if "split" not in window:
        if "flow" not in window:
            return missing
        f = _number(window["flow"])
        require(abs(f) <= 1, "INVALID_REGIME_SPLIT")
        return "SUMMARY_ONLY", conditions("SUMMARY_ONLY", 0, 0, 0, 0, 0, f * BP, 0, policy)
    x = window["split"]
    require(type(x) is dict and x.keys() == Split.__required_keys__, "INVALID_REGIME_SPLIT")
    n, m = x["earlyFrames"], x["lateFrames"]
    require(
        type(n) is type(m) is int and min(n, m) >= 0 and n + m == window.get("frames"),
        "INVALID_REGIME_SPLIT",
    )
    if min(n, m) < policy["minHalfFrames"]:
        return missing
    depth, e, h, a, b, f, j = (
        _number(x[k])
        for k in (
            "depthRetentionBps",
            "earlyMoveBps",
            "lateMoveBps",
            "earlyVarianceBps2",
            "lateVarianceBps2",
            "lateNetBps",
            "lateShiftBps",
        )
    )
    require(depth > 0 and min(a, b) >= 0 and max(abs(f), abs(j)) <= BP, "INVALID_REGIME_SPLIT")
    return "SPLIT_WINDOW", conditions("SPLIT_WINDOW", depth, e, h, a, b, f, j, policy)


def classify(
    candidate: Candidate, window: Window, cutoff_ms: int, policy: Policy = DEFAULT
) -> Report:
    cfg = validate(policy)
    require(
        type(candidate) is dict
        and type(window) is dict
        and not candidate.get("reasons")
        and candidate.get("side") in ("LONG", "SHORT")
        and valid_symbol(candidate.get("symbol"))
        and candidate["symbol"] == window.get("symbol")
        and type(window.get("digest")) is str
        and re.fullmatch(r"[a-f0-9]{64}", window["digest"]),
        "INVALID_REGIME_SUBJECT",
    )
    start, end = window.get("startMs"), window.get("endMs")
    at = window.get("observedMs", end)
    require(
        type(start) is type(end) is type(at) is type(cutoff_ms) is int
        and 0 <= start < end <= at <= cutoff_ms < 2**63,
        "REGIME_NOT_CLOSED",
    )
    source, mask = _signals(window, cfg)
    key = pick(source, *mask)
    flags = [k for k, active in zip(get_args(Flag), mask, strict=True) if active]
    return Report(
        key=key,
        side=candidate["side"],
        flags=flags,
        source=source,
        observedMs=at,
        windowDigest=window["digest"],
        digest=digest(["market.regime.v1", window, candidate["side"], cfg, key, flags, source]),
    )
