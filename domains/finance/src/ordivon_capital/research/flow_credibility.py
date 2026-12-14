import re
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Context, localcontext
from decimal import Decimal as D
from typing import Annotated, Literal, TypedDict, get_args, get_type_hints

from ordivon_capital.research.opportunity import ZERO, amount
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.strategy_program import _Range
from ordivon_capital.trading.usdm_protocol import require


class Sample(TypedDict):
    startMs: int
    endMs: int
    netUSDT: str
    stressedNetUSDT: str
    riskUSDT: str


class Policy(TypedDict):
    minGroups: Annotated[int, _Range(3, 1000000)]
    folds: Annotated[int, _Range(2, 20)]
    embargoMs: Annotated[int, _Range(0, 86400000)]
    dropBest: Annotated[int, _Range(1, 999999)]
    maxDrawdownR: str
    minPayoff: str
    alphaPpm: Annotated[int, _Range(1, 999999)]


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
_BOUNDS = {
    k: get_args(v)[1] for k, v in get_type_hints(Policy, include_extras=True).items() if get_args(v)
}
DEFAULT = Policy(
    minGroups=24,
    folds=3,
    embargoMs=1000,
    dropBest=2,
    maxDrawdownR="5",
    minPayoff="1.5",
    alphaPpm=50000,
)


class Fold(TypedDict):
    trainCount: int
    testCount: int
    purgedTrain: int
    purgedTest: int
    embargoed: int
    trainEndMs: int
    testStartMs: int
    testEndMs: int
    trainStressedUSDT: str
    testStressedUSDT: str


class Multiplicity(TypedDict):
    method: Literal["STRESSED_CLIPPED_R_BET_HALF"]
    null: Literal["CONDITIONAL_MEAN_CLIP_R_MINUS_1_TO_4_LE_ZERO"]
    trialWeight: Literal["ONE_OVER_M_TIMES_M_PLUS_ONE"]
    assumptions: list[
        Literal[
            "PRECOMMITTED_FAMILY_ORDER", "CHRONOLOGICAL_CLOSED_PREFIX", "COMPLETE_TRIAL_REGISTRY"
        ]
    ]
    assumptionsVerified: Literal[False]
    eLower: str
    threshold: int


State = Literal["INSUFFICIENT", "REJECTED", "PAPER_ONLY"]
Reason = Literal[
    "NOT_ENOUGH_GROUPS",
    "FOLD_COVERAGE",
    "PAYOFF_UNDEFINED",
    "NONPOSITIVE_NET",
    "STRESS_NOT_POSITIVE",
    "BEST_GROUP_DOMINANCE",
    "DRAWDOWN_LIMIT",
    "LOW_PAYOFF",
    "UNSTABLE_FOLDS",
    "MULTIPLICITY_THRESHOLD",
]
REASONS: tuple[Reason, ...] = get_args(Reason)


class Report(TypedDict):
    state: State
    reasons: list[Reason]
    policy: Policy
    trials: int
    sampleCount: int
    groupCount: int
    netUSDT: str
    stressedNetUSDT: str
    excludingBestUSDT: str
    drawdownBasis: Literal["CLOSED_GROUP_STRESSED_R"]
    maxDrawdownR: str
    payoffRatio: str | None
    folds: list[Fold]
    minPerFold: int
    multiplicity: Multiplicity
    independentGroupsAssumed: Literal[False]
    submissionAllowed: Literal[False]
    digest: str


def verdict(*facts: bool) -> tuple[State, list[Reason]]:
    require(
        len(facts) == len(REASONS) and all(type(x) is bool for x in facts),
        "INVALID_CREDIBILITY_FACTS",
    )
    reasons = [k for k, ok in zip(REASONS, facts, strict=True) if not ok]
    if not all(facts[:3]):
        return "INSUFFICIENT", reasons
    return ("REJECTED" if reasons else "PAPER_ONLY"), reasons


def _number(s: str) -> D:
    require(
        type(s) is str and re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,48})?(?:[Ee]-[0-9]{1,2})?", s),
        "INVALID_CREDIBILITY_AMOUNT",
    )
    x = D(s)
    require(x.as_tuple().exponent >= -48, "INVALID_CREDIBILITY_PRECISION")
    return x


def _between(n: int, low: int, high: int) -> bool:
    return type(n) is int and low <= n <= high


def validate(policy: Policy) -> None:
    require(
        type(policy) is dict and set(policy) == Policy.__required_keys__,
        "INVALID_CREDIBILITY_POLICY",
    )
    require(
        all(_between(policy[k], v.lower, v.upper) for k, v in _BOUNDS.items())
        and max(policy["folds"], policy["dropBest"]) < policy["minGroups"]
        and min(_number(policy["maxDrawdownR"]), _number(policy["minPayoff"])) > 0,
        "INVALID_CREDIBILITY_POLICY",
    )


@dataclass(slots=True)
class _Group:
    start: int
    end: int
    net: D
    stressed: D
    risk: D


def _groups(rows: list[Sample]) -> list[_Group]:
    result = []
    for x in rows:
        require(
            type(x) is dict
            and set(x) == Sample.__required_keys__
            and _between(x["startMs"], 0, 2**63 - 2)
            and _between(x["endMs"], x["startMs"] + 1, 2**63 - 1),
            "INVALID_FLOW_SAMPLE",
        )
    for x in sorted(rows, key=lambda r: r["startMs"]):
        net, stress, risk = (_number(x[k]) for k in ("netUSDT", "stressedNetUSDT", "riskUSDT"))
        require(risk > 0 and stress <= net, "INVALID_FLOW_STRESS")
        if not result or x["startMs"] >= result[-1].end:
            result.append(_Group(x["startMs"], x["endMs"], net, stress, risk))
        else:
            g = result[-1]
            g.end = max(g.end, x["endMs"])
            g.net += net
            g.stressed += stress
            g.risk += risk
    return result


def _folds(groups: list[_Group], policy: Policy) -> list[Fold]:
    if not groups:
        return []
    count = policy["folds"]
    start = groups[0].start
    duration = groups[-1].end - start
    bounds = [start + duration * i // (count + 1) for i in range(1, count + 2)]
    folds = []
    for left, right in zip(bounds, bounds[1:]):
        cut = min(left + policy["embargoMs"], right)
        train = [g for g in groups if g.end <= left]
        test = [g for g in groups if g.start >= cut and g.end <= right]
        folds.append(
            Fold(
                trainEndMs=left,
                testStartMs=cut,
                testEndMs=right,
                trainCount=len(train),
                testCount=len(test),
                trainStressedUSDT=amount(sum((g.stressed for g in train), ZERO)),
                testStressedUSDT=amount(sum((g.stressed for g in test), ZERO)),
                purgedTrain=sum(g.start < left < g.end for g in groups),
                purgedTest=sum(cut <= g.start < right < g.end for g in groups),
                embargoed=sum(left <= g.start < cut for g in groups),
            )
        )
    return folds


def _bet(groups: list[_Group], trials: int, alpha: int) -> tuple[Multiplicity, D]:
    # At most alpha/(m*(m+1)) per pre-ordered trial. A larger observed m is conservative.
    boundary = (1_000_000 * trials * (trials + 1) + alpha - 1) // alpha
    with localcontext(rounding=ROUND_FLOOR):
        wealth = D(1)
        underwater = drawdown = ZERO
        for g in groups:
            change = g.stressed / g.risk
            wealth *= 1 + max(-1, min(4, change)) / D(2)
            underwater = min(ZERO, underwater + change)
            drawdown = max(drawdown, underwater.copy_negate())
        return Multiplicity(
            method="STRESSED_CLIPPED_R_BET_HALF",
            null="CONDITIONAL_MEAN_CLIP_R_MINUS_1_TO_4_LE_ZERO",
            trialWeight="ONE_OVER_M_TIMES_M_PLUS_ONE",
            assumptions=[
                "PRECOMMITTED_FAMILY_ORDER",
                "CHRONOLOGICAL_CLOSED_PREFIX",
                "COMPLETE_TRIAL_REGISTRY",
            ],
            assumptionsVerified=False,
            eLower=format(wealth, ".24E"),
            threshold=boundary,
        ), drawdown


def assess(rows: list[Sample], trials: int, policy: Policy = DEFAULT) -> Report:
    validate(policy)
    require(_between(trials, 1, 2**63 - 1) and type(rows) is list, "INVALID_FLOW_TRIALS")
    with localcontext(Context(prec=180)):
        groups = _groups(rows)
        folds = _folds(groups, policy)
        minimum = max(1, policy["minGroups"] // (2 * (1 + policy["folds"])))
        covered = bool(folds) and all(
            min(f["trainCount"], f["testCount"]) >= minimum for f in folds
        )
        values = sorted(g.net for g in groups)
        net = sum(values, ZERO)
        stressed = sum((g.stressed for g in groups), ZERO)
        except_best = sum(values[: -policy["dropBest"]], ZERO)
        wins = [v for v in values if v > 0]
        losses = [-v for v in values if v < 0]
        numerator = sum(wins, ZERO) * len(losses)
        denominator = sum(losses, ZERO) * len(wins)
        payoff = numerator / denominator if denominator else None
        test, drawdown = _bet(groups, trials, policy["alphaPpm"])
        state, reasons = verdict(
            len(groups) >= policy["minGroups"],
            covered,
            payoff is not None,
            net > 0,
            stressed > 0,
            except_best > 0,
            drawdown <= D(policy["maxDrawdownR"]),
            payoff is None or numerator >= denominator * D(policy["minPayoff"]),
            all(
                D(f["trainStressedUSDT"]) > 0 and D(f["testStressedUSDT"]) > 0
                for f in folds
                if min(f["trainCount"], f["testCount"]) >= minimum
            ),
            D(test["eLower"]) >= test["threshold"],
        )
        report = Report(
            state=state,
            reasons=reasons,
            policy=policy.copy(),
            trials=trials,
            sampleCount=len(rows),
            groupCount=len(values),
            netUSDT=amount(net),
            stressedNetUSDT=amount(stressed),
            excludingBestUSDT=amount(except_best),
            drawdownBasis="CLOSED_GROUP_STRESSED_R",
            maxDrawdownR=amount(drawdown),
            payoffRatio=amount(payoff) if payoff is not None else None,
            minPerFold=minimum,
            folds=folds,
            multiplicity=test,
            independentGroupsAssumed=False,
            submissionAllowed=False,
            digest="",
        )
        report["digest"] = digest([sorted(map(digest, rows)), report])
        return report
