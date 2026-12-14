"""Registration knowledge after a read of the original operation. No I/O."""

from enum import Enum

from ordivon_capital.research.opportunity_resume import ready_ms
from ordivon_capital.research.perp_experiment import digest


class Knowledge(Enum):
    ABSENT = 0
    COMMITTED = 1
    CONFLICTING = 2
    UNKNOWN = 3


class Phase(Enum):
    MISSING = 0
    PENDING = 1
    CONFIRMED = 2


class Action(Enum):
    RETAIN = 0
    CONFIRM = 1
    COMPENSATE = 2
    REVIEW = 3


def transition(pg: Knowledge, local: Phase, *, fenced: bool) -> Action:
    if not isinstance(pg, Knowledge) or not isinstance(local, Phase) or type(fenced) is not bool:
        raise ValueError("INVALID_REGISTRATION_OBSERVATION")
    if pg is Knowledge.CONFLICTING:
        return Action.REVIEW
    if not fenced or pg is Knowledge.UNKNOWN:
        return Action.RETAIN
    if local is Phase.PENDING:
        return Action.CONFIRM if pg is Knowledge.COMMITTED else Action.COMPENSATE
    if (local is Phase.CONFIRMED) != (pg is Knowledge.COMMITTED):
        return Action.REVIEW
    return Action.RETAIN


def identity(spec: dict) -> str:
    return digest([spec[k] for k in ("experiment", "symbol", "side", "entry_ms")])


def binding(spec: dict) -> dict:
    return dict(
        opportunity=identity(spec),
        experiment=spec["experiment"],
        spec_digest=digest(spec),
        symbol=spec["symbol"],
        until_ms=ready_ms(spec),
    )


def knowledge(head, claim, *, fenced: bool) -> Knowledge:
    if not head:
        return Knowledge.ABSENT if fenced else Knowledge.UNKNOWN
    if claim and any(claim[k] != v for k, v in binding(head["spec"]).items()):
        return Knowledge.CONFLICTING
    return Knowledge.COMMITTED


def effect_witness(head, claim):
    """Expected normalized facts and independent readbacks, for a local consumer only."""
    keys = ("opportunity", "experiment", "spec_digest", "symbol", "until_ms")
    local = {k: claim[k] for k in keys} if claim else None
    pg = binding(head["spec"]) if head else None
    base = pg or local
    if base is None:
        raise ValueError("NO_OPERATION_BINDING")
    operation = "finance:ioc:" + base["opportunity"]
    registration = f"effect:{operation}:registration"
    capture = f"effect:{operation}:capture"

    def witness(ref, key):
        return "sha256:" + digest([ref, key]) if key else None

    effects = {key: witness(key, base) for key in (registration, capture)}
    observed = {
        registration: witness(registration, pg),
        capture: witness(capture, local)
        if claim and (claim["phase"] == "CONFIRMED" or local != base)
        else None,
    }
    return dict(operationRef=operation, effects=effects, observed=observed, goalRefs=list(effects))
