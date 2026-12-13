from collections import Counter, defaultdict
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction as Q
from typing import Literal, TypedDict

from ordivon_capital.markets import stopping_funding as funding
from ordivon_capital.research import (
    conditional_edge as edge,
)
from ordivon_capital.research import (
    flow_credibility as cred,
)
from ordivon_capital.research import (
    market_regime as regime,
)
from ordivon_capital.research import (
    optimal_stopping as stop,
)
from ordivon_capital.research import (
    sequential_allocation as allocation,
)
from ordivon_capital.research import (
    stopping_cost as cash,
)
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.trading.usdm_protocol import require


class Review(TypedDict):
    state: Literal["QUALIFIED", "ABSTAIN", "INSUFFICIENT"]
    reasons: list[
        Literal[
            "TRAINING_SPARSE",
            "CENSORED_OOS",
            "OOS_GATE",
            "TAIL_ASYMMETRY",
            "STRESSED_PAYOFF",
            "TRIMMED_EDGE",
            "PAIRED_BASELINE",
            "EFFECT_OUTSIDE_GOAL",
        ]
    ]
    tested: int
    batchIndex: int
    batchCapacity: int
    completedTests: int
    censored: int
    wins: int
    losses: int
    stressedPayoff: str | None
    upperTailBps: str | None
    lowerTailBps: str | None
    trimmedBps: str | None
    meanBps: str | None
    baselineBps: str | None
    paired: int
    pairedAdvantageBps: str | None
    credibility: cred.Report
    submissionAllowed: Literal[False]


class Decision(TypedDict):
    regime: regime.Report
    allocation: allocation.Report
    model: stop.Fit
    validation: Review
    action: Literal["OBSERVE", "ENTER"]
    windowStartMs: int
    digest: str


class Label(TypedDict):
    path: stop.Path
    receipt: stop.Receipt
    funding: funding.Proof
    decisionDigest: str
    trained: bool
    action: Literal["OBSERVE", "ENTER"]
    baseline: int


def _mean(xs):
    return edge._display(edge._mean(xs))


def review(rows, model, cfg, effects, trials) -> Review:
    params = model["policy"]
    tests = [r for r in rows if r["trained"]]
    capacity = cfg["credibility"]["minGroups"] * params["validationBlocks"]
    batch = max(0, len(tests) - 1) // capacity
    live = tests[batch * capacity :]
    # Disjoint, predetermined blocks. Assign a new family budget even after a censored block.
    family = trials // 10
    diagonal = family + batch - 1
    trials = 10 * (diagonal * (diagonal + 1) // 2 + batch + 1)
    samples = []
    values = []
    fixed = []
    deltas = []
    for r in live:
        v = r["receipt"]["point"]
        if not v:
            continue
        p = r["path"]
        samples.append(
            cred.Sample(
                startMs=p["startMs"],
                endMs=p["endMs"],
                riskUSDT=p["riskUSDT"],
                netUSDT=v["netUSDT"],
                stressedNetUSDT=v["stressUSDT"],
            )
        )
        values.append(Q(v["stressedBps"]))
        b = p["points"][r["baseline"]]
        if b:
            fixed.append(Q(b["stressedBps"]))
            deltas.append(values[-1] - fixed[-1])
    result = cred.assess(samples, trials, cfg["credibility"])
    ordered = sorted(values)
    wins = [x for x in values if x > 0]
    losses = [-x for x in values if x < 0]
    payoff = edge._mean(wins) / edge._mean(losses) if losses and wins else None
    trimmed = edge._mean(ordered[: -cfg["credibility"]["dropBest"]])
    policy = cfg["adaptive"]["edge"]
    mass = policy["tailMassBps"]
    low = edge._left_tail(ordered, mass) if ordered else None
    high = -edge._left_tail([-x for x in reversed(ordered)], mass) if ordered else None
    censored = len(live) - len(values)
    flags = dict(
        TRAINING_SPARSE=model["trained"] and model["key"].startswith("SPLIT_WINDOW/"),
        CENSORED_OOS=not censored,
        OOS_GATE=result["state"] == "PAPER_ONLY",
        TAIL_ASYMMETRY=low is not None
        and -policy["maxTailLossBps"] <= low < 0
        and high * 10000 >= -low * params["minTailRatioBps"],
        STRESSED_PAYOFF=payoff is not None and payoff * 10000 >= params["minPayoffBps"],
        TRIMMED_EDGE=trimmed is not None and trimmed > policy["minEdgeBps"],
        PAIRED_BASELINE=bool(deltas) and len(deltas) == len(values) and sum(deltas) >= 0,
        EFFECT_OUTSIDE_GOAL=effects,
    )
    allowed = stop.admit(*flags.values())
    state = (
        "QUALIFIED"
        if allowed
        else "INSUFFICIENT"
        if not model["trained"] or result["state"] == "INSUFFICIENT"
        else "ABSTAIN"
    )
    return Review(
        state=state,
        reasons=[k for k, v in flags.items() if not v],
        batchIndex=batch,
        batchCapacity=capacity,
        completedTests=len(tests),
        tested=len(live),
        censored=censored,
        wins=len(wins),
        losses=len(losses),
        stressedPayoff=edge._display(payoff),
        upperTailBps=edge._display(high),
        lowerTailBps=edge._display(low),
        meanBps=_mean(values),
        trimmedBps=edge._display(trimmed),
        baselineBps=_mean(fixed),
        paired=len(deltas),
        pairedAdvantageBps=_mean(deltas),
        credibility=result,
        submissionAllowed=False,
    )


def _key(r):
    return "/".join([r["source"], r["key"], r["side"]])


def grid(cfg):
    return sorted(h for h in {cfg["holdMs"], *cfg["adaptive"]["holdsMs"]} if h > cfg["latencyMs"])


def decide(
    ranked: list, history: list[Label], cfg: dict, now: int, effects: bool, families: int
) -> Decision:
    start = min(item["window"]["startMs"] for item in ranked)
    cutoff = start - max(cfg["credibility"]["embargoMs"], cfg["adaptive"]["edge"]["embargoMs"])
    past = [r for r in history if r["path"]["atMs"] <= cutoff]
    limit = cfg["adaptive"]["lookbackRounds"]
    groups = defaultdict(list)
    for row in past:
        groups[row["path"]["key"]].append(row)
    arms = []
    cache = {}
    states = []
    for item in ranked:
        c = item["candidate"]
        state = regime.classify(c, item["window"], now, cfg["regime"])
        states.append(state)
        key = _key(state)
        if key not in cache:
            rows = groups[key]
            model = stop.fit(
                [r["path"] for r in rows[-limit:]], key, grid(cfg), cutoff, cfg["stopping"]
            )
            cache[key] = (model, review(rows, model, cfg, effects, 10 * families))
        _, test = cache[key]
        arms.append(
            allocation.Arm(
                symbol=c["symbol"],
                side=c["side"],
                regime=key,
                qualified=test["state"] == "QUALIFIED",
                scoreBps=test["trimmedBps"] or "0",
            )
        )

    def observation(r):
        p = r["path"]
        base = p["points"][r["baseline"]]
        return allocation.Observation(
            symbol=p["symbol"],
            side=p["key"].split("/")[-1],
            regime=p["key"],
            atMs=p["atMs"],
            rewardBps=base["stressedBps"] if base else None,
        )

    a = allocation.choose(arms, [observation(r) for r in past[-limit:]], cutoff, cfg["allocation"])
    i = a["index"]
    m, v = cache[arms[i]["regime"]]
    d = Decision(
        regime=states[i],
        allocation=a,
        model=m,
        validation=v,
        windowStartMs=start,
        action="ENTER" if arms[i]["qualified"] else "OBSERVE",
        digest="",
    )
    d["digest"] = digest(d)
    return d


def validate(d: Decision, plans, cfg, at, allowed):
    a = d["allocation"]
    arm = a["arms"][a["index"]]
    m = d["model"]
    require(
        d["digest"] == digest(d | dict(digest=""))
        and m["digest"] == digest(m | dict(digest=""))
        and m["policy"] == cfg["stopping"]
        and m["grid"] == grid(cfg)
        and m["throughMs"]
        == a["cutoffMs"]
        == d["windowStartMs"]
        - max(cfg["credibility"]["embargoMs"], cfg["adaptive"]["edge"]["embargoMs"])
        and d["windowStartMs"] < d["regime"]["observedMs"] <= at < plans[0]["entry_ms"]
        and m["key"] == arm["regime"] == _key(d["regime"])
        and arm["symbol"] == plans[0]["symbol"]
        and arm["side"] == plans[0]["side"] == d["regime"]["side"]
        and d["action"] in ("ENTER", "OBSERVE")
        and a["policy"] == cfg["allocation"]
        and d["validation"]["credibility"]["policy"] == cfg["credibility"]
        and (d["action"] == "ENTER")
        == arm["qualified"]
        == (d["validation"]["state"] == "QUALIFIED")
        and (
            d["action"] == "OBSERVE"
            or (
                m["trained"]
                and not d["validation"]["reasons"]
                and d["validation"]["credibility"]["state"] == "PAPER_ONLY"
                and set(allowed) == {"PUBLIC_CAPTURE", "RESEARCH_PG"}
            )
        )
        and [p["exit_ms"] - p["entry_ms"] for p in plans] == m["grid"]
        and all(p | dict(exit_ms=0) == plans[0] | dict(exit_ms=0) for p in plans),
        "STOP_BINDING",
    )


def label(d: Decision, plans, evidence, proof, at, cfg, *, root) -> Label:
    first = plans[0]
    known = {digest([e["entry"], e["takerFee"]]) for e in evidence if e["entry"]}
    require(len(known) <= 1 and proof["asOfMs"] <= at, "STOP_PREFIX_MISMATCH")
    points = [
        cash.point(p, e, proof, cfg["joint"]["missPenaltyBps"])
        for p, e in zip(plans, evidence, strict=True)
    ]
    marks = [cash.mark_at(root, p, e) for p, e in zip(plans, evidence, strict=True)]
    points = [p if p and p["markBps"] == m else None for p, m in zip(points, marks, strict=True)]
    path = stop.Path(
        key=d["model"]["key"],
        startMs=first["entry_ms"],
        endMs=plans[-1]["exit_ms"] + first["latency_ms"] + first["max_gap_ms"],
        atMs=at,
        symbol=first["symbol"],
        riskUSDT=first["planned_risk_usdt"],
        marks=marks,
        points=points,
    )
    return Label(
        path=path,
        receipt=stop.settle(d["model"], path),
        funding=proof,
        decisionDigest=d["digest"],
        trained=d["model"]["trained"],
        action=d["action"],
        baseline=grid(cfg).index(cfg["holdMs"]),
    )


class Ledger(TypedDict):
    source: Literal["PRECOMMITTED_OPTIMAL_STOPPING_IOC"]
    modes: dict[str, int]
    states: dict[str, int]
    exitReasons: dict[str, int]
    pending: int
    censored: int
    tested: int
    entered: int
    settledEntries: int
    grossUSDT: str
    feesUSDT: str
    fundingUSDT: str
    netUSDT: str
    shadowNetUSDT: str
    unobservedFunding: int
    partialFunding: int
    digest: str
    financialWrites: Literal[False]


def actual(labels, families, cfg):
    samples = []
    for bundle in labels.values():
        row = bundle.get("study")
        if not row or row["action"] != "ENTER":
            continue
        v = row["receipt"]["point"]
        if v is None:
            break
        p = row["path"]
        samples.append(
            cred.Sample(
                startMs=p["startMs"],
                endMs=p["endMs"],
                riskUSDT=p["riskUSDT"],
                netUSDT=v["netUSDT"],
                stressedNetUSDT=v["stressUSDT"],
            )
        )
    return cred.assess(samples, 10 * max(1, families), cfg["credibility"])


def reconcile(label: Label, decision: Decision) -> bool:
    proof = label["funding"]
    path = label["path"]
    if not (
        proof["digest"] == digest({k: v for k, v in proof.items() if k != "digest"})
        and proof["symbol"] == path["symbol"]
        and proof["startMs"] == path["startMs"]
        and proof["endMs"] == path["endMs"]
        and path["endMs"] + funding.LAG_MS <= proof["asOfMs"] <= path["atMs"]
        and len(path["marks"]) == len(path["points"]) == len(decision["model"]["grid"])
    ):
        return False
    with localcontext(prec=96):
        for h, v, m in zip(decision["model"]["grid"], path["points"], path["marks"], strict=True):
            if not v:
                continue
            if not (
                funding.covers(proof, v.get("exitReceivedMs", proof["endMs"]))
                and v.get("exitReceivedMs", proof["endMs"]) >= path["startMs"] + h
                and v["markBps"] == m
                and v["holdMs"] == h
                and D(v["feesUSDT"]) >= 0
                and D(v["grossUSDT"]) + D(v["fundingUSDT"]) - D(v["feesUSDT"])
                == D(v["netUSDT"])
                >= D(v["stressUSDT"])
                and D(v["netBps"]) >= D(v["stressedBps"])
            ):
                return False
    return True


def ledger(panels, labels):
    decisions = [p["study"] for _, p in panels.values() if "study" in p]
    rows = [b["study"] for b in labels.values() if "study" in b]
    selected = [r for r in rows if r["action"] == "ENTER" and r["receipt"]["point"]]
    modes = Counter(d["action"] for d in decisions)
    states = Counter(r["receipt"]["state"] for r in rows)

    def total(key):
        return sum((D(r["receipt"]["point"][key]) for r in selected), D(0))

    with localcontext(prec=96):
        require(
            total("grossUSDT") + total("fundingUSDT") - total("feesUSDT") == total("netUSDT"),
            "STOP_CONSERVATION",
        )
        return Ledger(
            source="PRECOMMITTED_OPTIMAL_STOPPING_IOC",
            modes=dict(modes),
            states=dict(states),
            pending=len(decisions) - len(rows),
            censored=states["CENSORED"],
            tested=sum(r["trained"] for r in rows),
            entered=modes["ENTER"],
            settledEntries=len(selected),
            exitReasons=dict(Counter(r["receipt"]["trace"][-1]["reason"] for r in rows)),
            **{
                k: format(total(k), "f")
                for k in ("grossUSDT", "feesUSDT", "netUSDT", "fundingUSDT")
            },
            shadowNetUSDT=format(
                sum(
                    (
                        D(r["receipt"]["point"]["netUSDT"])
                        for r in rows
                        if r["receipt"]["point"] and r["action"] == "OBSERVE"
                    ),
                    D(0),
                ),
                "f",
            ),
            partialFunding=sum(r["funding"]["state"] == "PREFIX" for r in rows),
            unobservedFunding=sum(r["funding"]["state"] == "UNKNOWN" for r in rows),
            digest=digest([[d["digest"] for d in decisions], [digest(r) for r in rows]]),
            financialWrites=False,
        )
