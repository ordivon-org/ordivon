from collections import defaultdict
from fractions import Fraction as Q
from typing import Annotated, Literal, TypedDict, get_args, get_type_hints

from ordivon_capital.markets.usdm_public import valid_symbol
from ordivon_capital.research import conditional_edge as edge
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.strategy_program import _Range
from ordivon_capital.trading.usdm_protocol import require


class Policy(TypedDict):
    priorCount: Annotated[int, _Range(1, 10080)]
    clipBps: Annotated[int, _Range(1, 1000000)]
    explorationBps: Annotated[int, _Range(0, 1000000)]
    missingPenaltyBps: Annotated[int, _Range(1, 1000000)]


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
_BOUNDS = {k: get_args(v)[1] for k, v in get_type_hints(Policy, include_extras=True).items()}
DEFAULT = Policy(priorCount=1, clipBps=60, explorationBps=8, missingPenaltyBps=30)


def validate(policy: Policy) -> Policy:
    require(
        type(policy) is dict
        and policy.keys() == _BOUNDS.keys()
        and all(
            type(v) is int and _BOUNDS[k].lower <= v <= _BOUNDS[k].upper for k, v in policy.items()
        ),
        "INVALID_ALLOCATION_POLICY",
    )
    return policy.copy()


class Context(TypedDict):
    symbol: str
    side: edge.Side
    regime: str


class Arm(Context):
    qualified: bool
    scoreBps: str


class Observation(Context):
    atMs: int
    rewardBps: str | None


class Estimate(Arm):
    count: int
    missing: int
    posteriorBps: str
    bonusBps: str
    indexBps: str


class Report(TypedDict):
    index: int
    mode: Literal["QUALIFIED", "EXPLORE", "EXPLOIT"]
    arms: list[Estimate]
    policy: Policy
    cutoffMs: int
    observations: int
    historyDigest: str
    digest: str
    submissionAllowed: Literal[False]


def _key(x: Context) -> tuple[str, str, str]:
    require(
        valid_symbol(x["symbol"])
        and type(x["side"]) is str
        and x["side"] in ("LONG", "SHORT")
        and type(x["regime"]) is str
        and x["regime"],
        "INVALID_ALLOCATION_CONTEXT",
    )
    return x["symbol"], x["side"], x["regime"]


def _past(history: list[Observation], cutoff: int, cfg: Policy):
    grouped = defaultdict(list)
    past = {}
    bound = cfg["clipBps"]
    for row in history:
        require(
            type(row) is dict and type(row.get("atMs")) is int and 0 <= row["atMs"] < 2**63,
            "INVALID_ALLOCATION_TIME",
        )
        at = row["atMs"]
        if at > cutoff:
            continue
        require(
            row.keys() == Observation.__required_keys__ and at not in past,
            "INVALID_ALLOCATION_OBSERVATION",
        )
        past[at] = row
        reward = row["rewardBps"]
        grouped[_key(row)].append(
            None if reward is None else max(-bound, min(bound, edge._number(reward)))
        )
    return grouped, [past[t] for t in sorted(past)]


def choose(
    arms: list[Arm],
    history: list[Observation],
    cutoff_ms: int,
    policy: Policy = DEFAULT,
) -> Report:
    cfg = validate(policy)
    require(
        type(arms) is list and arms and type(history) is list and type(cutoff_ms) is int,
        "INVALID_ALLOCATION_INPUT",
    )
    grouped, past = _past(history, cutoff_ms, cfg)
    # The budget grows as ceil(log2(1 + mature rounds)); it cannot earn promotion.
    budget = cfg["explorationBps"] * len(past).bit_length()
    seen = set()
    estimates = []
    ranks = []
    means = []
    for arm in arms:
        require(
            type(arm) is dict
            and arm.keys() == Arm.__required_keys__
            and type(arm["qualified"]) is bool,
            "INVALID_ALLOCATION_ARM",
        )
        key = _key(arm)
        require(key not in seen, "DUPLICATE_ALLOCATION_ARM")
        seen.add(key)
        score = edge._number(arm["scoreBps"])
        samples = grouped[key]
        n = len(samples)
        missing = samples.count(None)
        total = (
            sum((v for v in samples if v is not None), Q(0)) - missing * cfg["missingPenaltyBps"]
        )
        mass = n + cfg["priorCount"]
        mean = total / mass
        bonus = Q(budget, mass)
        index = mean + bonus
        means.append(mean)
        # First maximum preserves the upstream signal order on exact ties.
        qualified = arm["qualified"] and n > missing
        ranks.append((qualified, score if qualified else index, mean if qualified else 0))
        estimates.append(
            Estimate(
                **(arm | dict(qualified=qualified)),
                count=n,
                missing=missing,
                posteriorBps=edge._display(mean),
                bonusBps=edge._display(bonus),
                indexBps=edge._display(index),
            )
        )
    winner = max(range(len(arms)), key=ranks.__getitem__)
    greedy = max(range(len(arms)), key=means.__getitem__)
    mode = (
        "QUALIFIED"
        if estimates[winner]["qualified"]
        else ("EXPLORE" if winner != greedy or not estimates[winner]["count"] else "EXPLOIT")
    )
    result = Report(
        index=winner,
        mode=mode,
        arms=estimates,
        policy=cfg,
        cutoffMs=cutoff_ms,
        observations=len(past),
        historyDigest=digest(past),
        submissionAllowed=False,
    )
    result["digest"] = digest(["sequential.allocation.v2", result])
    return result
