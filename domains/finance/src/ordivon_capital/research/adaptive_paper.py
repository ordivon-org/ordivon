from decimal import Decimal as D
from enum import IntEnum
from typing import Literal, NotRequired, TypedDict

from ordivon_capital.research import conditional_edge as edge
from ordivon_capital.research import execution_routing as routing
from ordivon_capital.research import joint_execution as joint
from ordivon_capital.research import passive_queue as maker
from ordivon_capital.research import stopping_study
from ordivon_capital.research.flow_exit import Resume, State
from ordivon_capital.research.opportunity_execution import Plan
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.trading.usdm_protocol import require


class Action(IntEnum):
    SKIP = 0
    PROBE = 1
    SELECT = 2
    RECOVER = 3
    INVALID = 4


def choice(fresh, candidate, linked, early, qualified, thin, residual, effects):
    require(
        all(
            type(x) is bool
            for x in (fresh, candidate, linked, early, qualified, thin, residual, effects)
        ),
        "INVALID_DECISION",
    )
    if not linked or (qualified and thin):
        return Action.INVALID
    if residual:
        return Action.RECOVER
    if not (effects and fresh and candidate):
        return Action.SKIP
    if qualified:
        return Action.SELECT
    return Action.PROBE if early and thin else Action.SKIP


def reduction(enabled, current, pg, capture, state, seq, limit):
    if enabled and current and pg and capture:
        if state == "READY" and seq < 2 * limit:
            return "PLAN"
        if state == "DUE":
            return "SETTLE"
    return "REVIEW"


class Settings(TypedDict):
    lookbackRounds: int
    reduceAttempts: int
    probeRounds: int
    holdsMs: list[int]
    edge: edge.Policy
    maker: maker.Policy


Settings.__pydantic_config__ = {"strict": True, "extra": "forbid"}
DEFAULT = Settings(
    lookbackRounds=512,
    reduceAttempts=3,
    probeRounds=3,
    holdsMs=[5000, 20000],
    edge=edge.DEFAULT,
    maker=maker.DEFAULT,
)


def validate(x) -> Settings:
    require(type(x) is dict and x.keys() == Settings.__required_keys__, "INVALID_ADAPTIVE")
    n = x["probeRounds"]
    h = x["holdsMs"]
    require(
        type(n) is int
        and 0 <= n <= 10080
        and type(h) is list
        and len(h) <= 6
        and all(type(v) is int and 2000 <= v <= 30000 for v in h)
        and len(set(h)) == len(h),
        "INVALID_ADAPTIVE",
    )
    size, limit = x["lookbackRounds"], x["reduceAttempts"]
    require(
        type(size) is type(limit) is int and 1 <= size <= 10080 and 0 <= limit <= 10080,
        "INVALID_ADAPTIVE",
    )
    return Settings(
        lookbackRounds=size,
        reduceAttempts=limit,
        probeRounds=n,
        holdsMs=sorted(h),
        edge=edge.validate(x["edge"]),
        maker=maker.validate(x["maker"]),
    )


class Trial(TypedDict):
    joint: NotRequired[joint.Report]
    holdMs: int
    plan: Plan
    edge: edge.Report
    unresolved: int


class Panel(TypedDict):
    study: NotRequired[stopping_study.Decision]
    route: NotRequired[Literal["TAKER", "MAKER", "ABSTAIN"]]
    mode: Literal["SELECT", "PROBE", "SKIP"]
    signal: str | None
    holdMs: int | None
    pressureBps: str | None
    spreadBps: str | None
    windowDigest: str | None
    trials: list[Trial]
    reasons: list[str]
    evaluated: int
    labelDigest: str
    historyRoot: str


class Outcome(TypedDict):
    basisUSDT: NotRequired[str]
    takerFillBps: NotRequired[str]
    bucket: edge.Bucket
    holdMs: int
    state: str
    reasons: list[str]
    evidenceDigest: str
    sample: edge.Sample | None
    passive: maker.Report | None


class Labels(TypedDict):
    study: NotRequired[stopping_study.Label]
    experiment: str
    ordinal: int
    decisionReceipt: str
    atMs: int
    outcomes: list[Outcome]


class Learning(TypedDict):
    pending: int
    readyMs: int | None
    closed: int
    outcomes: dict[str, int]
    modes: dict[str, int]
    passive: dict[str, int]
    labelDigest: str
    source: Literal["PROSPECTIVE_SHADOW_IOC"]
    independentLedger: Literal[True]


def history_root(labels):
    key = digest([])
    for row in labels:
        key = digest([key, digest(row)])
    return key


def evaluate(ranked, config, ordinal, labels, cutoff, fresh, effects):
    params = config["adaptive"]
    horizons = sorted({config["holdMs"], *params["holdsMs"]})
    horizons = [ms for ms in horizons if ms > config["latencyMs"]]
    rows = {ms: [] for ms in horizons}
    used = []
    labels = [b for b in labels if b["atMs"] <= cutoff and b["ordinal"] < ordinal]
    for bundle in labels:
        if (
            bundle["atMs"] > cutoff
            or not 0 < ordinal - bundle["ordinal"] <= params["lookbackRounds"]
        ):
            continue
        used.append(digest(bundle))
        for result in bundle["outcomes"]:
            hold = result["holdMs"]
            rows[hold].append(
                joint.Pair(
                    atMs=bundle["atMs"],
                    bucket=result["bucket"],
                    state=result["state"],
                    sample=result["sample"],
                    passive=result.get("passive"),
                    basisUSDT=result.get("basisUSDT"),
                    takerFillBps=result.get("takerFillBps"),
                )
            )
    panel = Panel(
        mode="SKIP",
        route="ABSTAIN",
        signal=None,
        holdMs=None,
        pressureBps=None,
        spreadBps=None,
        windowDigest=None,
        trials=[],
        evaluated=len(ranked),
        reasons=[],
        labelDigest=digest(used),
        historyRoot=history_root(labels),
    )
    if not fresh or not ranked:
        panel["reasons"] = ["STALE_INPUT" if not fresh else "NO_READY_CANDIDATE"]
        return panel, None, []
    options = []
    best = None
    for index, item in enumerate(ranked):
        c, w = item["candidate"], item["window"]
        tests = []
        for h in horizons:
            report = joint.assess(
                c, w, rows[h], cutoff, params["edge"], config.get("joint", joint.DEFAULT)
            )
            lost = report["unresolved"]
            tests.append((h, report, lost))
            action = choice(
                fresh,
                True,
                True,
                ordinal <= params["probeRounds"] and h == config["holdMs"],
                report["state"] == "QUALIFIED" and not lost,
                report["state"] == "INSUFFICIENT" and not lost,
                False,
                effects,
            )
            key = (
                action.value,
                D(report["scoreBps"]) if action == Action.SELECT else D(0),
                -index,
                -h,
            )
            if best is None or key > best[0]:
                best = key, action, index, h
        options.append(tests)
    _, action, index, h = best
    subject = ranked[index]
    c, w = subject["candidate"], subject["window"]
    tests = options[index]
    routes = config.get("probeRoutes", routing.PROBES)
    chosen = next(v for horizon, v, _ in tests if horizon == h)
    execution = routing.route(
        fresh,
        True,
        effects,
        effects,
        chosen["state"] == "INSUFFICIENT",
        action == Action.PROBE,
        routes[(ordinal - 1) % len(routes)] == "MAKER",
        chosen["route"] == "TAKER",
        chosen["route"] == "MAKER",
    )
    require(bool(execution) == bool(action), "EXECUTION_DIVERGENCE")
    panel.update(
        route=execution.name,
        mode=action.name,
        signal=c["symbol"],
        holdMs=h if action else None,
        pressureBps=c["pressureBps"],
        spreadBps=c["spreadBps"],
        windowDigest=w["digest"],
    )
    if not action:
        panel["reasons"] = sorted({r for _, report, _ in tests for r in report["reasons"]})
        if not effects:
            panel["reasons"].append("EFFECT_OUTSIDE_GOAL")
    return panel, subject, tests


class Residual(TypedDict):
    state: State
    opportunity: str
    symbol: str
    remaining: str
    reasons: list[str]
    feesUSDT: str
    realizedNetUSDT: str
    receipt: str
    readyMs: int | None
    nextAction: Literal["REVIEW", "PLAN", "SETTLE"]
    resume: Resume
