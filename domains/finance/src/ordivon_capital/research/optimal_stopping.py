from dataclasses import dataclass
from decimal import Decimal as D
from enum import IntEnum
from fractions import Fraction as Q
from heapq import heappop, heappush
from typing import Annotated, Literal, NotRequired, TypedDict, get_args, get_type_hints

from ordivon_capital.research import conditional_edge as edge
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.stopping_cost import EntryState, Point
from ordivon_capital.research.strategy_program import _Range
from ordivon_capital.trading.usdm_protocol import require


class Action(IntEnum):
    CENSORED = -1
    EXIT = 0
    HOLD = 1


def step(visible, last, floor_hit, supported, now, future, margin):
    if not visible:
        return Action.CENSORED
    if last or floor_hit or not supported or future <= now + margin:
        return Action.EXIT
    return Action.HOLD


def admit(fit, complete, oos, tail, payoff, robust, edge, effects):
    return all(v is True for v in (fit, complete, oos, tail, payoff, robust, edge, effects))


class Policy(TypedDict):
    validationBlocks: Annotated[int, _Range(1, 10080)]
    minTrain: Annotated[int, _Range(3, 10080)]
    minCell: Annotated[int, _Range(1, 10080)]
    stopLossBps: Annotated[int, _Range(1, 100000)]
    binWidthBps: Annotated[int, _Range(1, 100000)]
    marginBps: Annotated[int, _Range(0, 100000)]
    downsideWeightBps: Annotated[int, _Range(10000, 100000)]
    minPayoffBps: Annotated[int, _Range(10001, 1000000)]
    minTailRatioBps: Annotated[int, _Range(10001, 1000000)]


Policy.__pydantic_config__ = {"strict": True, "extra": "forbid"}
_BOUNDS = {k: get_args(v)[1] for k, v in get_type_hints(Policy, include_extras=True).items()}
DEFAULT = Policy(
    validationBlocks=4,
    minTrain=12,
    minCell=3,
    stopLossBps=30,
    binWidthBps=8,
    marginBps=0,
    downsideWeightBps=15000,
    minPayoffBps=30000,
    minTailRatioBps=20000,
)


def validate(x):
    require(
        type(x) is dict
        and x.keys() == _BOUNDS.keys()
        and all(type(v) is int and _BOUNDS[k].lower <= v <= _BOUNDS[k].upper for k, v in x.items()),
        "INVALID_STOP_POLICY",
    )
    return x.copy()


class Path(TypedDict):
    key: str
    startMs: int
    endMs: int
    atMs: int
    symbol: str
    riskUSDT: str
    points: list[Point | None]
    marks: NotRequired[list[str | None]]
    entryState: NotRequired[EntryState]
    throughMs: NotRequired[int]


class Cell(TypedDict):
    count: int
    immediate: str
    continuation: str
    hold: bool


class Fit(TypedDict):
    estimator: NotRequired[Literal["PREQUENTIAL_V1"]]
    key: str
    grid: list[int]
    throughMs: int
    trained: bool
    count: int
    censored: int
    cells: dict[str, Cell]
    policy: Policy
    historyDigest: str
    digest: str


class Tick(TypedDict):
    holdMs: int
    action: Literal["CENSORED", "EXIT", "HOLD"]
    reason: Literal[
        "NO_MARK", "NO_ENTRY", "HORIZON", "STOP_LOSS", "SPARSE", "CONTINUATION", "EXERCISE"
    ]
    markBps: str | None
    cell: str | None


class Receipt(TypedDict):
    state: Literal["CENSORED", "CLOSED", "NO_ENTRY"]
    holdMs: int | None
    point: Point | None
    trace: list[Tick]
    fitDigest: str
    digest: str


def _bucket(h, mark, cfg):
    return f"{h}/{Q(mark) // cfg['binWidthBps']}"


def _utility(p, cfg):
    x = Q(p["stressedBps"])
    return x if x >= 0 else x * cfg["downsideWeightBps"] / 10000


@dataclass(slots=True)
class _Cell:
    count: int = 0
    exercise_sum: Q = Q(0)
    future_sum: Q = Q(0)

    def holds(self, trained: bool, cfg: Policy) -> bool:
        return (
            step(
                True,
                False,
                False,
                trained and self.count >= cfg["minCell"],
                self.exercise_sum,
                self.future_sum,
                self.count * cfg["marginBps"],
            )
            == Action.HOLD
        )

    def report(self, trained: bool, cfg: Policy) -> Cell:
        return Cell(
            count=self.count,
            immediate=edge._display(self.exercise_sum / self.count),
            continuation=edge._display(self.future_sum / self.count),
            hold=self.holds(trained, cfg),
        )


@dataclass(frozen=True, slots=True)
class _Target:
    cell: str
    exercise: Q
    continuation: Q


def _prefix(path: Path, cfg: Policy) -> tuple[list[Point], bool]:
    used = []
    for point in path["points"]:
        if not point:
            return used, False
        if point["state"] == "NO_ENTRY":
            require(not used, "STOP_ENTRY_MISMATCH")
            return [], True
        used.append(point)
        if Q(point["markBps"]) <= -cfg["stopLossBps"]:
            break
    return used, True


def _backup(
    row: list[Point], cells: dict[str, _Cell], trained: bool, cfg: Policy, last: int
) -> list[_Target]:
    # Compare exercise with a downstream policy frozen before this path began.
    # An unobserved suffix has no continuation value until an observable exit.
    targets = []
    value = None
    for point in reversed(row):
        immediate = _utility(point, cfg)
        if point["holdMs"] == last or Q(point["markBps"]) <= -cfg["stopLossBps"]:
            value = immediate
            continue
        cell = _bucket(point["holdMs"], point["markBps"], cfg)
        if value is not None:
            targets.append(_Target(cell, immediate, value))
        prior = cells.get(cell)
        if not prior or not prior.holds(trained, cfg):
            value = immediate
    return targets


def _cutoff(path: Path) -> int:
    # Legacy paths have no decision cutoff. They only witness strict pre-entry order.
    return path.get("throughMs", path["startMs"] - 1)


def _prequential(past: list[Path], cfg: Policy, last: int) -> tuple[dict[str, Cell], int, int]:
    cells: dict[str, _Cell] = {}
    pending: list[tuple[int, int, bool, list[_Target]]] = []
    complete = censored = 0

    def disclose(through: int | None) -> None:
        nonlocal complete
        while pending and (through is None or pending[0][0] <= through):
            _, _, eligible, targets = heappop(pending)
            complete += eligible
            for t in targets:
                stats = cells.setdefault(t.cell, _Cell())
                stats.count += 1
                stats.exercise_sum += t.exercise
                stats.future_sum += t.continuation

    for path in sorted(past, key=_cutoff):
        start = path["startMs"]
        disclose(_cutoff(path))
        row, observed = _prefix(path, cfg)
        censored += not observed
        if row:
            targets = _backup(row, cells, complete >= cfg["minTrain"], cfg, last)
            heappush(pending, (path["atMs"], start, observed, targets))
    disclose(None)
    trained = complete >= cfg["minTrain"]
    return {k: v.report(trained, cfg) for k, v in sorted(cells.items())}, complete, censored


def fit(paths: list[Path], key: str, grid: list[int], through: int, policy: Policy) -> Fit:
    cfg = validate(policy)
    require(
        grid and grid == sorted(set(grid)) and all(type(h) is int and h > 0 for h in grid),
        "INVALID_STOP_GRID",
    )
    past = sorted(
        (p for p in paths if p["atMs"] <= through and p["key"] == key), key=lambda p: p["startMs"]
    )
    require(
        all(a["endMs"] < b["startMs"] for a, b in zip(past, past[1:]))
        and all(
            type(_cutoff(p)) is int
            and _cutoff(p) < p["startMs"] < p["endMs"] <= p["atMs"]
            and len(p["points"]) == len(grid)
            and all(not v or v["holdMs"] == h for h, v in zip(grid, p["points"], strict=True))
            for p in past
        ),
        "INVALID_STOP_HISTORY",
    )

    cells, count, censored = _prequential(past, cfg, grid[-1])
    model = Fit(
        estimator="PREQUENTIAL_V1",
        key=key,
        grid=grid,
        throughMs=through,
        trained=count >= cfg["minTrain"],
        count=count,
        censored=censored,
        cells=cells,
        policy=cfg,
        historyDigest=digest(past),
        digest="",
    )
    model["digest"] = digest(model)
    return model


def settle(model: Fit, path: Path) -> Receipt:
    grid = model["grid"]
    require(
        model["key"] == path["key"]
        and model["throughMs"] < path["startMs"]
        and ("estimator" not in model or model["estimator"] == "PREQUENTIAL_V1")
        and ("throughMs" not in path or path["throughMs"] == model["throughMs"])
        and len(grid) == len(path["points"])
        and ("marks" not in path or len(path["marks"]) == len(grid))
        and model["digest"] == digest(model | dict(digest="")),
        "INVALID_STOP_BINDING",
    )
    trace = []
    cfg = model["policy"]
    for j, h in enumerate(grid):
        point = path["points"][j]
        mark = path["marks"][j] if "marks" in path else point["markBps"] if point else None
        require(
            not point or (h == point["holdMs"] and mark == point["markBps"]), "STOP_POINT_MISMATCH"
        )
        cell = _bucket(h, mark, cfg) if mark is not None else None
        stats = model["cells"].get(cell)
        last = j == len(grid) - 1
        loss = mark is not None and D(mark) <= -cfg["stopLossBps"]
        known = model["trained"] and stats and stats["count"] >= cfg["minCell"]
        if "entryState" in path:
            entry = path["entryState"]
            miss = entry == "NO_ENTRY"
            require(
                entry in ("ENTERED", "UNKNOWN", "NO_ENTRY")
                and (j > 0 or (entry == "UNKNOWN") == (mark is None))
                and (not point or (point["state"] == "NO_ENTRY") == miss)
                and (not miss or (point and mark == "0")),
                "STOP_ENTRY_MISMATCH",
            )
        else:
            # Stored original paths encode the entry only in their settlement points.
            miss = point and point["state"] == "NO_ENTRY"
        action = step(
            mark is not None, last or miss, loss, known, 0, int(bool(stats and stats["hold"])), 0
        )
        reason = (
            "NO_MARK"
            if mark is None
            else "NO_ENTRY"
            if miss
            else "HORIZON"
            if last
            else "STOP_LOSS"
            if loss
            else "SPARSE"
            if not known
            else "CONTINUATION"
            if action == Action.HOLD
            else "EXERCISE"
        )
        trace.append(Tick(holdMs=h, action=action.name, reason=reason, markBps=mark, cell=cell))
        if action != Action.HOLD:
            break
    result = Receipt(
        state=point["state"] if point else "CENSORED",
        holdMs=h if mark is not None else None,
        point=point,
        trace=trace,
        fitDigest=model["digest"],
        digest="",
    )
    result["digest"] = digest(result)
    return result
