from fractions import Fraction as Q
from typing import Annotated, Literal, TypedDict, get_args, get_type_hints

from ordivon_capital.research import conditional_edge as edge
from ordivon_capital.research import passive_queue
from ordivon_capital.research.execution_realism import State
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.strategy_program import _Range
from ordivon_capital.trading.usdm_protocol import require

BP = edge.BP
Route = Literal["ABSTAIN", "TAKER", "MAKER"]


class Policy(TypedDict):
    minFillBps: Annotated[int, _Range(1, BP)]
    minAdvantageBps: Annotated[int, _Range(0, 1000000)]
    missPenaltyBps: Annotated[int, _Range(1, 1000000)]
    maxAdverseBps: Annotated[int, _Range(0, 1000000)]


Policy.__pydantic_config__ = {"extra": "forbid", "strict": True}
_BOUNDS = {k: get_args(v)[1] for k, v in get_type_hints(Policy, include_extras=True).items()}
DEFAULT = Policy(minFillBps=5000, minAdvantageBps=0, missPenaltyBps=1, maxAdverseBps=30)


def validate(policy: Policy) -> Policy:
    require(
        type(policy) is dict
        and policy.keys() == _BOUNDS.keys()
        and all(
            type(v) is int and _BOUNDS[k].lower <= v <= _BOUNDS[k].upper for k, v in policy.items()
        ),
        "INVALID_JOINT_POLICY",
    )
    return policy.copy()


class Pair(TypedDict):
    atMs: int
    bucket: edge.Bucket
    state: State
    sample: edge.Sample | None
    passive: passive_queue.Report | None
    basisUSDT: str | None
    takerFillBps: str | None


class Report(TypedDict):
    route: Route
    state: edge.State
    scoreBps: str
    reasons: list[str]
    policy: Policy
    taker: edge.Report
    maker: edge.Report
    unresolved: int
    makerMissing: int
    makerFillBps: str | None
    takerFillBps: str | None
    pairedAdvantageBps: str | None
    adverseTailBps: str | None
    makerReasons: list[str]
    sampleDigest: str
    digest: str
    submissionAllowed: Literal[False]


def choose(
    resolved: bool, taker: bool, maker: bool, paired: bool, fills: bool, tail: bool, better: bool
) -> Route:
    if not resolved:
        return "ABSTAIN"
    if maker and paired and fills and tail and better:
        return "MAKER"
    return "TAKER" if taker else "ABSTAIN"


def stress(net: Q, extra: Q, adverse: Q, miss: Q) -> Q:
    return net - extra - max(adverse, 0) - miss


def _passive(row: Pair, cfg: Policy) -> tuple[Q, Q, Q, Q] | None:
    m = row["passive"]
    basis = row["basisUSDT"]
    if not m or m["state"] == "UNAVAILABLE" or basis is None or row["state"] != "CLOSED":
        return None
    amount = edge._number(basis)
    requested, filled, net, maker_fee, exit_fee, adverse = (
        edge._number(m[k])
        for k in (
            "requested",
            "filled",
            "netUSDT",
            "makerFeeUSDT",
            "exitFeeUSDT",
            "adverseSelectionUSDT",
        )
    )
    require(
        amount > 0
        and 0 <= filled <= requested
        and requested > 0
        and maker_fee >= 0
        and exit_fee >= 0
        and m["state"] == ("FILLED" if filled == requested else "PARTIAL" if filled else "NO_FILL")
        and (filled or net == maker_fee == exit_fee == adverse == 0),
        "INVALID_PASSIVE_PAIR",
    )
    scale = BP / amount
    fraction = filled / requested
    loss = max(Q(0), adverse * scale)
    # Passive replay already accounts for partial size. Reserve one additional fee
    # shock, adverse selection and only the unexecuted fraction of the miss cost.
    stressed = stress(
        net * scale, (maker_fee + exit_fee) * scale, loss, (1 - fraction) * cfg["missPenaltyBps"]
    )
    return fraction * BP, loss, net * scale, stressed


def _robust(values: list[Q], drop: int) -> Q | None:
    if len(values) <= drop:
        return None
    return min(edge._mean(sorted(values)[:-drop]), edge._mean(values[len(values) // 2 :]))


def assess(
    candidate: dict,
    window: dict,
    rows: list[Pair],
    cutoff_ms: int,
    edge_policy: edge.Policy = edge.DEFAULT,
    policy: Policy = DEFAULT,
) -> Report:
    cfg = validate(policy)
    subject = edge.assess(candidate, window, [], cutoff_ms, edge_policy)
    require(type(rows) is list, "INVALID_JOINT_HISTORY")
    eligible = []
    for row in rows:
        require(
            type(row) is dict
            and row.keys() == Pair.__required_keys__
            and type(row["atMs"]) is int
            and 0 <= row["atMs"] < 2**63,
            "INVALID_JOINT_ROW",
        )
        if row["atMs"] > cutoff_ms or row["bucket"] != subject["bucket"]:
            continue
        s = row["sample"]
        if s is not None:
            require(
                type(s) is dict
                and s.keys() == edge.Sample.__required_keys__
                and type(s["startMs"]) is type(s["endMs"]) is int
                and 0 <= s["startMs"] < s["endMs"] < 2**63,
                "INVALID_JOINT_SAMPLE",
            )
            if s["endMs"] > subject["eligibleThroughMs"]:
                continue
            require(
                s["endMs"] <= row["atMs"]
                and edge._bucket(s, edge_policy) == row["bucket"]
                and row["state"] in ("CLOSED", "NO_ENTRY"),
                "INVALID_JOINT_SAMPLE",
            )
        eligible.append(row)
    eligible.sort(key=lambda row: (row["sample"]["startMs"] if row["sample"] else -1, row["atMs"]))
    takers, makers, taker_fills, maker_fills, adverse, deltas = [], [], [], [], [], []
    unresolved = missing = 0
    for row in eligible:
        sample = row["sample"]
        if sample is None:
            unresolved += 1
            continue
        net, stressed = edge._number(sample["netBps"]), edge._number(sample["stressedBps"])
        require(stressed <= net, "INVALID_EDGE_STRESS")
        if row["takerFillBps"] is not None:
            fill = edge._number(row["takerFillBps"])
            require(
                (0 < fill <= BP if row["state"] == "CLOSED" else fill == net == stressed == 0),
                "INVALID_TAKER_FILL",
            )
            taker_fills.append(fill)
            if fill < BP:
                stressed = stress(stressed, Q(0), Q(0), (1 - fill / BP) * cfg["missPenaltyBps"])
                sample = sample | {"stressedBps": edge._display(stressed)}
        else:
            require(row["state"] == "CLOSED", "INVALID_TAKER_FILL")
        takers.append(sample)
        outcome = _passive(row, cfg)
        if outcome is None or row["takerFillBps"] is None:
            missing += 1
            continue
        fill, loss, passive_net, passive_stress = outcome
        maker_fills.append(fill)
        adverse.append(-loss)
        makers.append(
            sample
            | dict(netBps=edge._display(passive_net), stressedBps=edge._display(passive_stress))
        )
        # A more severe IOC stress must never manufacture passive superiority.
        deltas.append(min(passive_net - net, passive_stress - stressed))
    taker = edge.assess(candidate, window, takers, cutoff_ms, edge_policy) if takers else subject
    maker = (
        edge.assess(candidate, window, makers, cutoff_ms, edge_policy) if makers else subject.copy()
    )
    rate = edge._mean(maker_fills)
    ioc_rate = edge._mean(taker_fills) if len(takers) == len(taker_fills) else None
    tail = -edge._left_tail(sorted(adverse), edge_policy["tailMassBps"]) if adverse else None
    advantage = _robust(deltas, edge_policy["dropBest"])
    paired = not missing and len(deltas) >= edge_policy["minSamples"]
    fills = rate is not None and rate >= cfg["minFillBps"]
    tail_ok = tail is not None and tail <= cfg["maxAdverseBps"]
    better = advantage is not None and advantage > cfg["minAdvantageBps"]
    ioc_ok = not taker_fills or edge._mean(taker_fills) >= cfg["minFillBps"]
    route = choose(
        not unresolved,
        taker["state"] == "QUALIFIED" and ioc_ok,
        maker["state"] == "QUALIFIED",
        paired,
        fills,
        tail_ok,
        better,
    )
    maker_reasons: list[str] = list(maker["reasons"])
    if unresolved:
        maker_reasons.append("CENSORED_OUTCOMES")
    if missing:
        maker_reasons.append("MISSING_PASSIVE_PAIRS")
    if not fills:
        maker_reasons.append("LOW_PASSIVE_FILL")
    if not tail_ok:
        maker_reasons.append("ADVERSE_SELECTION_TAIL")
    if not better:
        maker_reasons.append("NO_PAIRED_ADVANTAGE")
    reasons: list[str] = []
    state: edge.State = "QUALIFIED"
    if route == "ABSTAIN":
        state = "INSUFFICIENT" if taker["state"] == "INSUFFICIENT" and not unresolved else "ABSTAIN"
        reasons = list(taker["reasons"])
        if not ioc_ok:
            reasons.append("LOW_TAKER_FILL")
        if unresolved:
            reasons.append("CENSORED_OUTCOMES")
    result = Report(
        route=route,
        state=state,
        scoreBps=maker["scoreBps"]
        if route == "MAKER"
        else taker["scoreBps"]
        if route == "TAKER"
        else "0",
        reasons=reasons,
        policy=cfg,
        taker=taker,
        maker=maker,
        unresolved=unresolved,
        makerMissing=missing,
        makerFillBps=edge._display(rate),
        takerFillBps=edge._display(ioc_rate),
        pairedAdvantageBps=edge._display(advantage),
        adverseTailBps=edge._display(tail),
        makerReasons=maker_reasons,
        sampleDigest=digest(eligible),
        submissionAllowed=False,
    )
    result["digest"] = digest(["joint.execution.v1", result])
    return result
