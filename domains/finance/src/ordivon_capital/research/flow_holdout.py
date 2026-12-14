from collections import Counter
from decimal import Decimal as D
from decimal import localcontext
from typing import Literal, TypedDict

from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.stopping_cost import Point
from ordivon_capital.trading.usdm_protocol import require


class Trial(TypedDict):
    ordinal: int
    decisionMs: int
    throughMs: int
    startMs: int
    endMs: int
    availableMs: int | None
    action: Literal["OBSERVE", "ENTER"]
    matched: bool
    choices: dict[str, Point | None]


class Metrics(TypedDict):
    priced: int
    observedNetUSDT: str
    completeNetUSDT: str | None
    grossUSDT: str
    feesUSDT: str
    fundingUSDT: str
    stressUSDT: str
    maxDrawdownUSDT: str | None
    foldNetUSDT: list[str | None]
    positiveFolds: int
    wins: int
    losses: int
    excludingBestTwoUSDT: str | None


class Report(TypedDict):
    state: Literal["EMPTY", "WAIT", "UNSUPPORTED", "INCOMPLETE", "COMPLETE"]
    trainBeforeMs: int
    endExclusiveMs: int
    asOfMs: int
    folds: int
    observations: int
    foldSizes: list[int]
    proposedEntries: int
    entered: int
    unsupported: int
    pending: int
    methods: dict[str, Metrics]
    inputDigest: str
    financialWrites: Literal[False]
    submissionAllowed: Literal[False]


def _amount(x):
    return format(x.normalize(), "f") if x else "0"


def _method(points, indices, sizes, finished, closed_folds):
    cash = peak = drawdown = D(0)
    totals = Counter()
    values = []
    fold_cash = Counter()
    priced = Counter()
    for p, j in zip(points, indices, strict=True):
        if p is None:
            continue
        n, g, f, k, t = (
            D(p[key]) for key in ("netUSDT", "grossUSDT", "feesUSDT", "fundingUSDT", "stressUSDT")
        )
        require(
            all(x.is_finite() for x in (g, n, f, k, t)) and f >= 0 and g - f + k == n >= t,
            "OOS_CASH",
        )
        totals.update(dict(gross=g, fees=f, funding=k, stress=t))
        values.append(n)
        fold_cash[j] += n
        priced[j] += 1
        cash += n
        peak = max(peak, cash)
        drawdown = max(drawdown, peak - cash)
    complete = finished and bool(values) and len(values) == len(points)
    fold_net = [
        _amount(fold_cash[j]) if j < closed_folds and size and size == priced[j] else None
        for j, size in enumerate(sizes)
    ]
    return Metrics(
        priced=len(values),
        observedNetUSDT=_amount(cash),
        completeNetUSDT=_amount(cash) if complete else None,
        grossUSDT=_amount(totals["gross"]),
        feesUSDT=_amount(totals["fees"]),
        fundingUSDT=_amount(totals["funding"]),
        stressUSDT=_amount(totals["stress"]),
        maxDrawdownUSDT=_amount(drawdown) if complete else None,
        foldNetUSDT=fold_net,
        positiveFolds=sum(n is not None and D(n) > 0 for n in fold_net),
        wins=sum(x > 0 for x in values),
        losses=sum(x < 0 for x in values),
        excludingBestTwoUSDT=_amount(cash - sum(sorted(values)[-2:]))
        if complete and len(values) > 2
        else None,
    )


def assess(
    rows: list[Trial], train_before_ms: int, end_exclusive_ms: int, as_of_ms: int, folds: int
) -> Report:
    require(
        all(
            type(x) is int and 0 < x < 2**63
            for x in (train_before_ms, end_exclusive_ms, as_of_ms, folds)
        )
        and train_before_ms < end_exclusive_ms
        and folds <= 64,
        "OOS_CUT",
    )
    data = []
    last = previous = 0
    for r in rows:
        at = r["decisionMs"]
        known = r["availableMs"]
        require(
            r["ordinal"] > last
            and previous < at
            and 0 < r["throughMs"] < at < r["startMs"] < r["endMs"]
            and (known is None or known >= r["endMs"])
            and r["action"] in {"ENTER", "OBSERVE"}
            and type(r["matched"]) is bool
            and bool(r["choices"]),
            "OOS_TIMELINE",
        )
        last, previous = r["ordinal"], at
        if train_before_ms <= at < end_exclusive_ms and at <= as_of_ms:
            if known is None or known > as_of_ms:
                r = r | dict(availableMs=None, choices=dict.fromkeys(r["choices"]))
            data.append(r)
    keys = sorted(data[0]["choices"]) if data else []
    require(all(sorted(r["choices"]) == keys for r in data), "OOS_METHODS")
    indices = [
        folds * (r["decisionMs"] - train_before_ms) // (end_exclusive_ms - train_before_ms)
        for r in data
    ]
    counts = Counter(indices)
    sizes = [counts[i] for i in range(folds)]
    pending = sum(r["availableMs"] is None for r in data)
    unsupported = sum(not r["matched"] for r in data)
    wait = bool(pending) or as_of_ms < end_exclusive_ms
    closed_folds = folds * (as_of_ms - train_before_ms) // (end_exclusive_ms - train_before_ms)
    with localcontext(prec=96):
        methods = {
            k: _method(
                [r["choices"][k] if r["matched"] else None for r in data],
                indices,
                sizes,
                not wait and all(sizes),
                closed_folds,
            )
            for k in keys
        }
    return Report(
        state="WAIT"
        if wait
        else "EMPTY"
        if not data
        else "UNSUPPORTED"
        if unsupported
        else "INCOMPLETE"
        if not all(sizes) or any(m["completeNetUSDT"] is None for m in methods.values())
        else "COMPLETE",
        trainBeforeMs=train_before_ms,
        endExclusiveMs=end_exclusive_ms,
        asOfMs=as_of_ms,
        folds=folds,
        observations=len(data),
        foldSizes=sizes,
        pending=pending,
        unsupported=unsupported,
        proposedEntries=sum(r["action"] == "ENTER" for r in data),
        entered=sum(r["matched"] and r["action"] == "ENTER" for r in data),
        methods=methods,
        inputDigest=digest([train_before_ms, end_exclusive_ms, folds, data]),
        financialWrites=False,
        submissionAllowed=False,
    )


def choices(grid: list[int], label: dict | None) -> dict[str, Point | None]:
    cash = Point(
        state="NO_ENTRY",
        holdMs=0,
        markBps="0",
        netBps="0",
        stressedBps="0",
        grossUSDT="0",
        netUSDT="0",
        feesUSDT="0",
        fundingUSDT="0",
        stressUSDT="0",
    )
    points = label["path"]["points"] if label else [None] * len(grid)
    chosen = label["receipt"]["point"] if label else None
    return {
        "CASH": cash,
        "POLICY": chosen if label and label["action"] == "ENTER" else cash,
        "PREQUENTIAL": chosen,
        **{f"FIXED_{h}MS": p for h, p in zip(grid, points, strict=True)},
    }


class Readback(TypedDict):
    experiment: str
    revision: str
    sourceReceipt: str
    designDigest: str
    basis: Literal["LOGGED_DECISIONS_ONLY"]
    timing: Literal["POSTHOC_PARTITION"]
    skippedRounds: int
    result: Report
    financialWrites: Literal[False]
    submissionAllowed: Literal[False]


def design_digest(experiment: str, train_before_ms: int, end_exclusive_ms: int, folds: int) -> str:
    return digest(["finance.flow.holdout.v1", experiment, train_before_ms, end_exclusive_ms, folds])
