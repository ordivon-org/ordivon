from decimal import Decimal
from enum import IntEnum
from typing import NamedTuple, TypedDict

from ordivon_capital.trading.usdm_protocol import require


class Backlog(NamedTuple):
    shadow: bool
    residual: bool

    def recover(self, ioc: bool, spent: bool, due: bool) -> bool:
        return ioc or (self.shadow and (spent or due)) or (self.residual and spent)


def finished(measured: bool, spent: bool, work: bool, settled: bool) -> bool:
    return measured and spent and not work and settled


class Step(IntEnum):
    DENIED = 0
    START = 1
    PAUSED = 2
    VERSION = 3
    RECOVER = 4
    COMPLETE = 5
    WAIT = 6
    REFRESH = 7
    SAMPLE = 8
    REGISTER = 9


def advance(known, active, version, pending, spent, due, fresh, candidate, pg, capture) -> Step:
    require(
        all(
            type(i) is bool
            for i in (known, active, version, pending, spent, due, fresh, candidate, pg, capture)
        ),
        "INVALID_FLOW_FACTS",
    )
    permitted = pg and capture
    if not known:
        return Step.START if permitted else Step.DENIED
    if not active:
        return Step.PAUSED
    if not version:
        return Step.VERSION
    if pending:
        return Step.RECOVER
    if spent:
        return Step.COMPLETE
    if not due:
        return Step.WAIT
    if not permitted:
        return Step.DENIED
    if not fresh:
        return Step.REFRESH
    return Step.REGISTER if candidate else Step.SAMPLE


class Timing(TypedDict):
    intervalSec: int
    cycles: int
    seconds: int
    lagMs: int
    leadMs: int
    holdMs: int
    latencyMs: int
    maxGapMs: int
    depthFraction: str
    rotationMinutes: int


DEFAULT = Timing(
    intervalSec=60,
    cycles=1440,
    seconds=10,
    lagMs=4000,
    leadMs=4500,
    holdMs=10000,
    latencyMs=150,
    maxGapMs=2000,
    depthFraction="0.25",
    rotationMinutes=3,
)

BOUNDS = dict(
    intervalSec=(1, 3600),
    cycles=(1, 10080),
    seconds=(3, 120),
    lagMs=(1000, 15000),
    leadMs=(1000, 15000),
    holdMs=(2000, 30000),
    latencyMs=(0, 5000),
    maxGapMs=(250, 5000),
    rotationMinutes=(0, 60),
)


def validate(values) -> Timing:
    require(isinstance(values, dict) and set(values) <= set(DEFAULT), "INVALID_FLOW_CONFIG")
    v = DEFAULT | values
    for k, (low, high) in BOUNDS.items():
        require(type(v[k]) is int and low <= v[k] <= high, "INVALID_FLOW_" + k.upper())
    fraction = v["depthFraction"]
    require(
        isinstance(fraction, str)
        and fraction in {"0.1", "0.25", "0.5", "1"}
        and Decimal(fraction) > 0,
        "INVALID_DEPTH_FRACTION",
    )
    require(v["latencyMs"] < v["holdMs"], "INVALID_TIMING")
    return v
