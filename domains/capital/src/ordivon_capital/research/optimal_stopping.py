from collections import defaultdict
from decimal import Decimal as D
from enum import IntEnum
from fractions import Fraction as Q
from typing import Annotated, Literal, NotRequired, TypedDict, get_args, get_type_hints

from ordivon_capital.research import conditional_edge as edge
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.stopping_cost import Point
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


class Cell(TypedDict):
    count: int
    immediate: str
    continuation: str
    hold: bool


class Fit(TypedDict):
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
            p["startMs"] < p["endMs"] <= p["atMs"]
            and len(p["points"]) == len(grid)
            and all(not v or v["holdMs"] == h for h, v in zip(grid, p["points"], strict=True))
            for p in past
        ),
        "INVALID_STOP_HISTORY",
    )

    def prefix(path):
        used = []
        for point in path["points"]:
            if not point:
                return None
            used.append(point)
            if point["state"] == "NO_ENTRY" or Q(point["markBps"]) <= -cfg["stopLossBps"]:
                break
        return used

    complete = [v for p in past if (v := prefix(p))]
    rows = [row for row in complete if row[0]["state"] == "CLOSED"]
    trained = len(rows) >= cfg["minTrain"]
    values = [_utility(row[-1], cfg) for row in rows]
    cells = {}
    for j in reversed(range(len(grid) - 1)):
        groups = defaultdict(list)
        now = {}
        for i, row in enumerate(rows):
            if j >= len(row) - 1:
                continue
            groups[_bucket(grid[j], row[j]["markBps"], cfg)].append(i)
            now[i] = _utility(row[j], cfg)
        for name, ids in sorted(groups.items()):
            n = len(ids)
            exercise = sum(now[i] for i in ids) / n
            future = sum(values[i] for i in ids) / n
            stay = (
                step(
                    True,
                    False,
                    False,
                    trained and n >= cfg["minCell"],
                    exercise,
                    future,
                    cfg["marginBps"],
                )
                == Action.HOLD
            )
            cells[name] = Cell(
                count=n,
                immediate=edge._display(exercise),
                continuation=edge._display(future),
                hold=stay,
            )
            for i in ids:
                if not stay:
                    values[i] = now[i]
    model = Fit(
        key=key,
        grid=grid,
        throughMs=through,
        trained=trained,
        count=len(rows),
        censored=len(past) - len(complete),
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
        and len(grid) == len(path["points"])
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
