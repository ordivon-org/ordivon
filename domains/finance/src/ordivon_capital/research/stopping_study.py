from collections import Counter, defaultdict
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction as Q
from typing import Literal, NotRequired, TypedDict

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
from ordivon_capital.research.execution_realism import State as ExecutionState
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.trading.usdm_protocol import require


class PooledContext(TypedDict):
    state: Literal["QUALIFIED", "ABSTAIN", "INSUFFICIENT"]
    tested: int
    censored: int
    trials: int
    digest: str


class Review(TypedDict):
    symbol: NotRequired[str]
    armOrdinal: NotRequired[int | None]
    pooled: NotRequired[PooledContext]
    state: Literal["QUALIFIED", "ABSTAIN", "INSUFFICIENT"]
    reasons: list[
        Literal[
            "NO_ARM_SUPPORT",
            "POOLED_OOS",
            "UNSETTLED_ENTRY",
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
    executionStates: NotRequired[list[ExecutionState]]
    path: stop.Path
    receipt: stop.Receipt
    funding: funding.Proof
    decisionDigest: str
    trained: bool
    action: Literal["OBSERVE", "ENTER"]
    baseline: int


def _mean(xs):
    return edge._display(edge._mean(xs))


def _pair(i: int, j: int) -> int:
    return (i + j) * (i + j + 1) // 2 + j


def trial_budget(family: int, ordinal: int, batch: int) -> int:
    require(
        all(type(x) is int and x >= 0 for x in (family, ordinal, batch)) and family > 0,
        "INVALID_FLOW_TRIALS",
    )
    # Ten split-window regime/side tests per (experiment, symbol, block).
    # Ordinal zero belongs to the pooled group.
    level = family - 1 + ordinal + batch
    return 10 * (level * (level + 1) * (level + 2) // 6 + _pair(ordinal, batch) + 1)


def review(rows, model, cfg, effects, trials, *, ordinal=0) -> Review:
    params = model["policy"]
    tests = [r for r in rows if r["trained"]]
    capacity = cfg["credibility"]["minGroups"] * params["validationBlocks"]
    batch = max(0, len(tests) - 1) // capacity
    live = tests[batch * capacity :]
    # Disjoint, predetermined blocks. Assign a new family budget even after a censored block.
    require(type(trials) is int and trials % 10 == 0, "INVALID_FLOW_TRIALS")
    trials = trial_budget(trials // 10, ordinal, batch)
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
    past = sorted(
        (r for r in history if r["path"]["atMs"] <= cutoff),
        key=lambda r: r["path"]["atMs"],
    )
    limit = cfg["adaptive"]["lookbackRounds"]
    groups = defaultdict(list)
    local = defaultdict(list)
    ordinals = {}
    unsettled = set()
    recent = set()
    for row in past:
        path = row["path"]
        key, symbol = path["key"], path["symbol"]
        groups[key].append(row)
        local[key, symbol].append(row)
        ordinals.setdefault(symbol, len(ordinals) + 1)
        if row.get("action") == "ENTER" and row["receipt"]["point"] is None:
            unsettled.add(symbol)
    for row in past[-limit:]:
        path = row["path"]
        if path["points"][row["baseline"]] is not None:
            recent.add((path["key"], path["symbol"]))
    arms = []
    reviews = []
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
        model, pooled = cache[key]
        symbol = c["symbol"]
        ordinal = ordinals.get(symbol)
        test = review(local[key, symbol], model, cfg, effects, 10 * families, ordinal=ordinal or 0)
        test.update(
            symbol=symbol,
            armOrdinal=ordinal,
            pooled=PooledContext(
                state=pooled["state"],
                tested=pooled["tested"],
                censored=pooled["censored"],
                trials=pooled["credibility"]["trials"],
                digest=pooled["credibility"]["digest"],
            ),
        )
        if (key, symbol) not in recent:
            test["reasons"].append("NO_ARM_SUPPORT")
            test["state"] = "INSUFFICIENT"
        if pooled["state"] != "QUALIFIED":
            test["reasons"].append("POOLED_OOS")
        if symbol in unsettled:
            test["reasons"].append("UNSETTLED_ENTRY")
        if test["reasons"] and test["state"] == "QUALIFIED":
            test["state"] = "ABSTAIN"
        reviews.append(test)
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
    m, _ = cache[arms[i]["regime"]]
    d = Decision(
        regime=states[i],
        allocation=a,
        model=m,
        validation=reviews[i],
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
    r = d["validation"]
    if "estimator" in m or "symbol" in r:
        require(
            m.get("estimator") == "PREQUENTIAL_V1"
            and r.get("symbol") == arm["symbol"]
            and r.get("pooled") is not None
            and "armOrdinal" in r
            and (
                d["action"] != "ENTER"
                or (
                    type(r["armOrdinal"]) is int
                    and r["armOrdinal"] > 0
                    and r["pooled"]["state"] == "QUALIFIED"
                    and not r["pooled"]["censored"]
                    and not r["censored"]
                    and r["tested"]
                    == r["credibility"]["sampleCount"]
                    >= cfg["credibility"]["minGroups"]
                    and arm["count"] > arm["missing"]
                    and a["mode"] == "QUALIFIED"
                )
            ),
            "STOP_ARM_BINDING",
        )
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
    require(len(known) <= 1, "STOP_PREFIX_MISMATCH")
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
        throughMs=d["model"]["throughMs"],
        entryState=cash.entry_state(plans[0], evidence[0], marks[0]),
    )
    result = Label(
        executionStates=[e["state"] for e in evidence],
        path=path,
        receipt=stop.settle(d["model"], path),
        funding=proof,
        decisionDigest=d["digest"],
        trained=d["model"]["trained"],
        action=d["action"],
        baseline=grid(cfg).index(cfg["holdMs"]),
    )
    require(reconcile(result, d, evidence), "STOP_FUNDING_WINDOW")
    return result


class Coverage(TypedDict):
    selected: int
    settled: int
    pending: int
    open: int
    incomplete: int
    unpriced: int
    rejected: int
    unknown: int
    plannedRiskUSDT: str
    settledNetUSDT: str
    completeNetUSDT: str | None
    lossScenarioUSDT: str | None
    scenario: Literal["CENSORED_MINUS_PLANNED_RISK_NOT_A_BOUND"]


def coverage(rows, selected: int) -> Coverage:
    counts = Counter()
    net = D(0)
    risk = D(0)
    settled = 0
    with localcontext(prec=96):
        for row in rows:
            v = row["receipt"]["point"]
            if v:
                settled += 1
                net += D(v["netUSDT"])
                continue
            risk += D(row["path"]["riskUSDT"])
            index = len(row["receipt"]["trace"]) - 1
            states = row.get("executionStates", [])
            counts[states[index] if 0 <= index < len(states) else "UNKNOWN"] += 1
        pending = selected - len(rows)
        require(pending >= 0, "STOP_COVERAGE")
        return Coverage(
            selected=selected,
            settled=settled,
            pending=pending,
            open=counts["OPEN"],
            incomplete=counts["INCOMPLETE"],
            rejected=counts["REJECTED"],
            unpriced=counts["CLOSED"] + counts["NO_ENTRY"],
            unknown=counts["UNKNOWN"],
            plannedRiskUSDT=format(risk, "f"),
            settledNetUSDT=format(net, "f"),
            completeNetUSDT=format(net, "f") if selected == settled else None,
            lossScenarioUSDT=format(net - risk, "f") if not pending else None,
            scenario="CENSORED_MINUS_PLANNED_RISK_NOT_A_BOUND",
        )


class Ledger(TypedDict):
    coverage: dict[Literal["OBSERVE", "ENTER"], Coverage]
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
            # An unresolved entry invalidates any positive prefix.
            return cred.assess([], 10 * max(1, families), cfg["credibility"])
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


def reconcile(label: Label, decision: Decision, outcomes=None) -> bool:
    proof = label["funding"]
    path = label["path"]
    if "estimator" in decision["model"]:
        states = label.get("executionStates")
        if not (
            path.get("throughMs") == decision["model"]["throughMs"]
            and path.get("entryState") in ("UNKNOWN", "NO_ENTRY", "ENTERED")
            and isinstance(states, list)
            and len(states) == len(path["points"])
            and all(
                state in ("CLOSED", "OPEN", "INCOMPLETE", "REJECTED", "NO_ENTRY")
                for state in states
            )
            and all(
                not v or v["state"] == state
                for v, state in zip(path["points"], states, strict=True)
            )
            and (outcomes is None or states == [e["state"] for e in outcomes])
        ):
            return False
    if not (
        type(proof) is dict
        and proof.keys() == funding.Proof.__required_keys__
        and proof["state"] in ("OBSERVED", "PREFIX", "UNKNOWN")
        and proof["source"] == "BINANCE_USDM_PUBLIC_FUNDING_HISTORY"
        and proof["venueCompleteness"] == "UNKNOWN"
        and type(proof["startMs"]) is type(proof["endMs"]) is type(proof["asOfMs"]) is int
        and proof["digest"] == digest({k: v for k, v in proof.items() if k != "digest"})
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
            if v["state"] == "NO_ENTRY":
                if any(
                    D(v[key]) != 0
                    for key in (
                        "grossUSDT",
                        "feesUSDT",
                        "netUSDT",
                        "fundingUSDT",
                        "markBps",
                        "netBps",
                    )
                ):
                    return False
            elif not funding.covers(proof, v.get("exitReceivedMs", proof["endMs"])):
                return False
            if not (
                v.get("exitReceivedMs", proof["endMs"]) >= path["startMs"] + h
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
    by_action = defaultdict(list)
    for bundle in labels.values():
        if "study" not in bundle:
            continue
        row = bundle["study"]
        if "executionStates" not in row:
            row = row | dict(executionStates=[x["state"] for x in bundle.get("outcomes", [])])
        by_action[row["action"]].append(row)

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
            coverage={
                mode: coverage(by_action[mode], modes[mode]) for mode in ("OBSERVE", "ENTER")
            },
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
