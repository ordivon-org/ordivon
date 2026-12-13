from fractions import Fraction as F
from typing import Literal, TypedDict

from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_selection import can_reserve


class Policy(TypedDict):
    ageBandRounds: int
    moveScaleBps: int
    volumeWeight: int
    tradesWeight: int
    depthWeight: int
    spreadWeight: int
    moveWeight: int


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
DEFAULT = Policy(
    ageBandRounds=3,
    moveScaleBps=50,
    volumeWeight=2,
    tradesWeight=1,
    depthWeight=2,
    spreadWeight=2,
    moveWeight=3,
)


def validate(policy: Policy) -> Policy:
    require(
        isinstance(policy, dict)
        and policy.keys() == DEFAULT.keys()
        and all(type(n) is int and n >= 0 for n in policy.values())
        and policy["ageBandRounds"] > 0
        and policy["moveScaleBps"] > 0
        and any(n for k, n in policy.items() if k.endswith("Weight")),
        "INVALID_ROTATION_POLICY",
    )
    return policy.copy()


class Components(TypedDict):
    volume: int
    trades: int
    depth: int
    spread: int
    move: int


class Report(TypedDict):
    state: Literal["ROTATE", "BLOCKED", "EXHAUSTED"]
    symbol: str | None
    reasons: list[str]
    eligibleCount: int
    poolCount: int
    unvisitedCount: int
    cohortCount: int
    reservedSlots: int
    availableSlots: int
    lastRound: int | None
    ageRounds: int | None
    previousQuoteMs: int | None
    score: int | None
    components: Components | None


def _merit(
    row: dict, prior: dict | None, limits: dict, policy: Policy
) -> tuple[Components, int | None]:
    def gain(value, floor):
        x = F(value)
        return x / (x + F(floor))

    delta = F(0)
    quote_ms = None
    if prior and prior["quoteMs"] < row["quoteMs"]:
        mid = F(row["ask"]) + F(row["bid"])
        base = F(prior["ask"]) + F(prior["bid"])
        quote_ms = prior["quoteMs"]
        delta = min(F(1), abs(mid / base - 1) * 10000 / policy["moveScaleBps"])
    weights = sum(n for k, n in policy.items() if k.endswith("Weight"))

    def scaled(value, weight):
        return int(value * weight * 10000 // weights)

    return Components(
        volume=scaled(
            gain(row["quoteVolume"], limits["minDailyQuoteUSDT"]), policy["volumeWeight"]
        ),
        trades=scaled(gain(row["tradeCount"], limits["minDailyTrades"]), policy["tradesWeight"]),
        depth=scaled(
            gain(row["topPerSideUSDT"], limits["minTopPerSideUSDT"]), policy["depthWeight"]
        ),
        spread=scaled(
            max(F(0), 1 - F(row["spreadBps"]) / F(limits["maxSpreadBps"])), policy["spreadWeight"]
        ),
        move=scaled(delta, policy["moveWeight"]),
    ), quote_ms


def choose(
    snapshot: dict,
    selected: dict[str, str],
    leases: dict[str, int],
    visited: dict[str, int],
    now_ms: int,
    excluded: set[str],
    policy: Policy = DEFAULT,
    previous: dict | None = None,
) -> Report:
    policy = validate(policy)
    require(all(type(n) is int and n > 0 for n in visited.values()), "INVALID_VISIT_ROUND")
    report = Report(
        state="BLOCKED",
        symbol=None,
        reasons=[],
        eligibleCount=0,
        poolCount=0,
        unvisitedCount=0,
        cohortCount=0,
        reservedSlots=0,
        availableSlots=0,
        lastRound=None,
        ageRounds=None,
        previousQuoteMs=None,
        score=None,
        components=None,
    )
    if (
        not snapshot
        or snapshot.get("state") != "CURRENT"
        or not snapshot["observedMs"] <= now_ms < snapshot["expiresMs"]
    ):
        report["reasons"] = ["STALE_SCREEN"]
        return report
    limits = snapshot["policy"]
    reserved = set(limits["continuity"]) | {s for s, end in leases.items() if end > now_ms}
    eligible = {
        r["symbol"]: r
        for r in snapshot["products"]
        if r["eligible"]
        and r["productValid"]
        and r["quoteMs"] <= snapshot["observedMs"]
        and r["tickerMs"] <= snapshot["observedMs"]
    }
    pool = eligible.keys() - reserved - selected.keys() - excluded
    report.update(
        eligibleCount=len(eligible),
        poolCount=len(pool),
        unvisitedCount=len(pool - visited.keys()),
        reservedSlots=len(reserved),
        availableSlots=max(0, limits["slots"] - len(reserved)),
    )
    if not pool:
        report.update(
            state="EXHAUSTED",
            reasons=["NO_ROTATION_CANDIDATE" if eligible else "NO_ELIGIBLE_PRODUCT"],
        )
        return report
    if not can_reserve(snapshot, leases, min(pool), now_ms):
        report["reasons"] = ["FOCUS_CAPACITY"]
        return report
    prior = {}
    if previous and previous["observedMs"] < snapshot["observedMs"] <= previous["expiresMs"]:
        prior = {
            r["symbol"]: r
            for r in previous["products"]
            if r["eligible"] and r["quoteMs"] <= previous["observedMs"]
        }
    oldest = min(visited.get(s, 0) for s in pool)
    cutoff = oldest + policy["ageBandRounds"] if oldest else 1
    cohort = {
        s: _merit(eligible[s], prior.get(s), limits, policy)
        for s in pool
        if visited.get(s, 0) < cutoff
    }
    winner = min(cohort, key=lambda s: (-sum(cohort[s][0].values()), visited.get(s, 0), s))
    components, quote_ms = cohort[winner]
    last = visited.get(winner)
    report.update(
        state="ROTATE",
        symbol=winner,
        reasons=["UNVISITED" if not oldest else "OLDEST_COHORT"],
        cohortCount=len(cohort),
        lastRound=last,
        ageRounds=max(visited.values()) - last if last else None,
        previousQuoteMs=quote_ms,
        score=sum(components.values()),
        components=components,
    )
    return report
