from typing import NotRequired, TypedDict

from ordivon_capital.markets import coverage_rotation as rotation_model
from ordivon_capital.markets import flow_window
from ordivon_capital.markets.usdm_universe import CaptureBudget
from ordivon_capital.research import adaptive_paper as ap
from ordivon_capital.research import execution_routing as routing
from ordivon_capital.research import flow_credibility as cred
from ordivon_capital.research import flow_lifecycle as life
from ordivon_capital.research import (
    flow_program,
    market_regime,
    optimal_stopping,
    sequential_allocation,
)
from ordivon_capital.research import joint_execution as joint
from ordivon_capital.trading.usdm_protocol import require


class Config(life.Timing):
    regime: NotRequired[market_regime.Policy]
    allocation: NotRequired[sequential_allocation.Policy]
    stopping: NotRequired[optimal_stopping.Policy]
    joint: NotRequired[joint.Policy]
    probeRoutes: NotRequired[list[routing.Style]]
    adaptive: NotRequired[ap.Settings]
    rotation: NotRequired[rotation_model.Policy]
    program: flow_program.Policy
    credibility: cred.Policy


Config.__pydantic_config__ = {"extra": "forbid", "strict": True}


def normalize(raw):
    require(type(raw) is dict, "INVALID_FLOW_CONFIG")
    x = raw.copy()
    policy = flow_program.validate(x.pop("program", flow_program.DEFAULT))
    confidence = x.pop("credibility", cred.DEFAULT)
    cred.validate(confidence)
    adaptive = ap.validate(x.pop("adaptive", ap.DEFAULT))
    rotation = rotation_model.validate(x.pop("rotation", rotation_model.DEFAULT))
    routes = x.pop("probeRoutes", routing.PROBES)
    require(
        type(routes) is list
        and 0 < len(routes) <= 10080
        and all(v in ("TAKER", "MAKER") for v in routes),
        "INVALID_PROBE_ROUTES",
    )
    cost = joint.validate(x.pop("joint", joint.DEFAULT))
    regime = market_regime.validate(x.pop("regime", market_regime.DEFAULT))
    stopping = optimal_stopping.validate(x.pop("stopping", optimal_stopping.DEFAULT))
    allocation = sequential_allocation.validate(x.pop("allocation", sequential_allocation.DEFAULT))
    timing = life.validate(x)
    require(
        stopping["minTrain"] <= adaptive["lookbackRounds"]
        and stopping["minCell"] <= adaptive["lookbackRounds"],
        "STOP_UNREACHABLE_TRAINING",
    )
    return Config(
        **timing,
        regime=regime,
        allocation=allocation,
        stopping=stopping,
        joint=cost,
        probeRoutes=list(routes),
        program=policy,
        credibility=confidence,
        adaptive=adaptive,
        rotation=rotation,
    )


class Ranked(TypedDict):
    candidate: flow_program.Candidate
    window: flow_window.Window
    takerFee: str
    feeSource: str


class Scan(TypedDict):
    atMs: int
    endMs: int
    screen: str | None
    expiresMs: int | None
    total: int
    valid: int
    eligible: int
    byType: dict[str, int]
    exclusions: dict[str, int]
    selected: dict[str, str]
    measured: list[str]
    blocked: dict[str, list[str]]
    ranked: list[Ranked]
    rotation: str | None
    coverage: rotation_model.Report | None
    capture: CaptureBudget | None
    reasons: list[str]
