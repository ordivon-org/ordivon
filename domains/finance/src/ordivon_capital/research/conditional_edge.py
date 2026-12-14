import re
from decimal import Decimal
from fractions import Fraction as Q
from typing import Annotated, Literal, TypedDict, get_args, get_type_hints

from ordivon_capital.markets.usdm_public import valid_symbol
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.strategy_program import _Range
from ordivon_capital.trading.usdm_protocol import require

BP = 10000
Side = Literal["LONG", "SHORT"]


class Sample(TypedDict):
    symbol: str
    side: Side
    startMs: int
    endMs: int
    pressureBps: str
    spreadBps: str
    netBps: str
    stressedBps: str


class Policy(TypedDict):
    minSamples: Annotated[int, _Range(3, 1000000)]
    pressureBinBps: Annotated[int, _Range(1, BP)]
    spreadBinBps: Annotated[int, _Range(1, BP)]
    embargoMs: Annotated[int, _Range(0, 86400000)]
    tailMassBps: Annotated[int, _Range(1, BP - 1)]
    maxTailLossBps: Annotated[int, _Range(1, 1000000)]
    minPayoffBps: Annotated[int, _Range(1, 1000000)]
    minEdgeBps: Annotated[int, _Range(0, 1000000)]
    dropBest: Annotated[int, _Range(1, 999999)]


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
_BOUNDS = {k: get_args(v)[1] for k, v in get_type_hints(Policy, include_extras=True).items()}
DEFAULT = Policy(
    minSamples=24,
    pressureBinBps=2500,
    spreadBinBps=4,
    embargoMs=1000,
    tailMassBps=1000,
    maxTailLossBps=30,
    minPayoffBps=15000,
    minEdgeBps=0,
    dropBest=2,
)


def validate(policy: Policy) -> Policy:
    require(
        type(policy) is dict
        and policy.keys() == _BOUNDS.keys()
        and all(
            type(v) is int and _BOUNDS[k].lower <= v <= _BOUNDS[k].upper for k, v in policy.items()
        )
        and policy["dropBest"] < policy["minSamples"],
        "INVALID_EDGE_POLICY",
    )
    return policy.copy()


State = Literal["INSUFFICIENT", "ABSTAIN", "QUALIFIED"]
Reason = Literal[
    "SPARSE_BUCKET", "PAYOFF_UNDEFINED", "BEST_DEPENDENCE", "RECENT_LOSS", "TAIL_LOSS", "LOW_PAYOFF"
]
_REASONS = get_args(Reason)


class Bucket(TypedDict):
    side: Side
    pressureIndex: int
    spreadIndex: int


class Report(TypedDict):
    state: State
    reasons: list[Reason]
    policy: Policy
    bucket: Bucket
    count: int
    symbols: int
    winCount: int
    lossCount: int
    latestEndMs: int | None
    eligibleThroughMs: int
    netMeanBps: str | None
    stressedMeanBps: str | None
    stressPenaltyBps: str | None
    stressedMedianBps: str | None
    excludingBestBps: str | None
    recentBps: str | None
    tailMeanBps: str | None
    payoffRatio: str | None
    scoreBps: str
    sampleDigest: str
    digest: str
    costBasis: Literal["NET_AFTER_EXECUTION_COSTS"]
    submissionAllowed: Literal[False]


def verdict(*checks: bool) -> tuple[State, list[Reason]]:
    require(
        len(checks) == len(_REASONS) and all(type(v) is bool for v in checks), "INVALID_EDGE_CHECKS"
    )
    reasons = [s for s, ok in zip(_REASONS, checks, strict=True) if not ok]
    if not all(checks[:2]):
        return "INSUFFICIENT", reasons
    return ("ABSTAIN" if reasons else "QUALIFIED"), reasons


def _number(s: str) -> Q:
    require(
        type(s) is str
        and re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,128})?(?:[Ee][+-]?[0-9]{1,3})?", s),
        "INVALID_EDGE_NUMBER",
    )
    n = Decimal(s)
    require(n.adjusted() <= 24 and n.as_tuple().exponent >= -160, "INVALID_EDGE_PRECISION")
    return Q(n)


def _display(x: Q | None):
    if x is None:
        return None
    # Floor only after exact decisions, including at empirical tail boundaries.
    n = (x * 10**12).__floor__()
    whole, frac = divmod(abs(n), 10**12)
    return ("-" if n < 0 else "") + f"{whole}.{frac:012}".rstrip("0").rstrip(".")


def _bucket(row, policy) -> Bucket:
    require(type(row) is dict and valid_symbol(row.get("symbol")), "INVALID_EDGE_SYMBOL")
    p, s = _number(row.get("pressureBps")), _number(row.get("spreadBps"))
    require(
        0 < abs(p) <= BP and 0 <= s <= 2 * BP and row.get("side") == ("LONG" if p > 0 else "SHORT"),
        "INVALID_EDGE_FEATURES",
    )
    return Bucket(
        side=row["side"],
        pressureIndex=abs(p) // policy["pressureBinBps"],
        spreadIndex=s // policy["spreadBinBps"],
    )


def _history(rows, symbol, bucket, through, policy):
    selected = []
    for r in rows:
        require(
            type(r) is dict
            and r.keys() == Sample.__required_keys__
            and type(r["startMs"]) is type(r["endMs"]) is int
            and 0 <= r["startMs"] < r["endMs"] < 2**63,
            "INVALID_EDGE_SAMPLE",
        )
        if r["endMs"] > through or _bucket(r, policy) != bucket or r["symbol"] != symbol:
            continue
        net, stress = _number(r["netBps"]), _number(r["stressedBps"])
        require(stress <= net, "INVALID_EDGE_STRESS")
        selected.append((r, net, stress))
    selected.sort(key=lambda item: item[0]["startMs"])
    require(
        all(i[0]["endMs"] <= j[0]["startMs"] for i, j in zip(selected, selected[1:])),
        "EDGE_SAMPLE_OVERLAP",
    )
    return selected


def _mean(values):
    return sum(values, Q(0)) / len(values) if values else None


def _left_tail(ordered, mass):
    k, remainder = divmod(len(ordered) * mass, BP)
    boundary = ordered[k] * remainder if remainder else Q(0)
    return (sum(ordered[:k], Q(0)) * BP + boundary) / (len(ordered) * mass)


def assess(
    candidate: dict, window: dict, rows: list[Sample], cutoff_ms: int, policy: Policy = DEFAULT
) -> Report:
    cfg = validate(policy)
    bucket = _bucket(candidate, cfg)
    require(
        not candidate.get("reasons")
        and type(window) is dict
        and window.get("symbol") == candidate["symbol"]
        and isinstance(window.get("digest"), str)
        and re.fullmatch(r"[a-f0-9]{64}", window["digest"]),
        "INVALID_EDGE_SUBJECT",
    )
    start, end = window.get("startMs"), window.get("endMs")
    require(
        type(rows) is list
        and type(start) is type(end) is type(cutoff_ms) is int
        and 0 <= start < end <= cutoff_ms < 2**63,
        "EDGE_NOT_CLOSED",
    )
    through = start - cfg["embargoMs"]
    selected = _history(rows, candidate["symbol"], bucket, through, cfg)
    n = len(selected)
    values = [r[2] for r in selected]
    ordered = sorted(values)
    trimmed = _mean(ordered[: -cfg["dropBest"]])
    recent = _mean(values[n // 2 :])
    score = min(trimmed, recent) if trimmed is not None else Q(0)
    tail = _left_tail(ordered, cfg["tailMassBps"]) if n else None
    wins = [v for v in ordered if v > 0]
    losses = [-v for v in ordered if v < 0]
    payoff = (sum(wins, Q(0)) / len(wins) / _mean(losses) if wins else Q(0)) if losses else None
    state, reasons = verdict(
        n >= cfg["minSamples"],
        payoff is not None,
        trimmed is None or trimmed > cfg["minEdgeBps"],
        recent is None or recent > cfg["minEdgeBps"],
        tail is None or tail >= -cfg["maxTailLossBps"],
        payoff is None or payoff * BP >= cfg["minPayoffBps"],
    )
    result = Report(
        state=state,
        reasons=reasons,
        policy=cfg,
        bucket=bucket,
        count=n,
        symbols=len({r[0]["symbol"] for r in selected}),
        winCount=len(wins),
        lossCount=len(losses),
        latestEndMs=selected[-1][0]["endMs"] if n else None,
        eligibleThroughMs=through,
        netMeanBps=_display(_mean([r[1] for r in selected])),
        stressedMeanBps=_display(_mean(values)),
        stressPenaltyBps=_display(_mean([a - b for _, a, b in selected])),
        stressedMedianBps=_display(ordered[(n - 1) // 2]) if n else None,
        excludingBestBps=_display(trimmed),
        recentBps=_display(recent),
        tailMeanBps=_display(tail),
        payoffRatio=_display(payoff),
        scoreBps=_display(score),
        costBasis="NET_AFTER_EXECUTION_COSTS",
        sampleDigest=digest([r[0] for r in selected]),
        submissionAllowed=False,
    )
    result["digest"] = digest(["conditional.edge.v2", candidate, window, cutoff_ms, result])
    return result
