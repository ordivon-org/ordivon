from typing import TypedDict

from ordivon_capital.markets import flow_window
from ordivon_capital.research import flow_credibility as cred
from ordivon_capital.research import flow_lifecycle as life
from ordivon_capital.research import flow_program
from ordivon_capital.trading.usdm_protocol import require


class Config(life.Timing):
    program: flow_program.Policy
    credibility: cred.Policy


Config.__pydantic_config__ = {"extra": "forbid", "strict": True}


def normalize(raw):
    require(type(raw) is dict, "INVALID_FLOW_CONFIG")
    x = raw.copy()
    policy = flow_program.validate(x.pop("program", flow_program.DEFAULT))
    confidence = x.pop("credibility", cred.DEFAULT)
    cred.validate(confidence)
    return Config(**life.validate(x), program=policy, credibility=confidence)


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
    reasons: list[str]
