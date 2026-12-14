"""Total, pure next-step relation for the research-only Paper boundary."""

from dataclasses import dataclass
from enum import Enum
from typing import Literal

from ordivon_capital.research.perp_experiment import EDGES, Phase


class Step(Enum):
    STOP = 0
    PROPOSE = 1
    FREEZE = 2
    VALIDATE = 3
    TEST = 4
    ADMIT_PAPER = 5
    OBSERVE_PAPER = 6
    SYNC = 7
    WAIT = 8
    SATISFIED = 9
    ELIMINATED = 10
    DENIED = 11


Effect = Literal["RESEARCH_PG", "PUBLIC_READ"]
Target = Literal["PAPER", "PAPER_LEDGER"]
WRITE = frozenset(
    {
        Step.PROPOSE,
        Step.FREEZE,
        Step.VALIDATE,
        Step.TEST,
        Step.ADMIT_PAPER,
        Step.OBSERVE_PAPER,
        Step.SYNC,
    }
)


@dataclass(frozen=True)
class Facts:
    phase: Phase | None
    ledger_goal: bool
    observed: bool
    synced: bool
    due: bool
    current: bool
    pending: bool = False


def resolve(f: Facts) -> Step:
    if type(f.phase) not in (type(None), Phase) or any(
        type(x) is not bool
        for x in (f.ledger_goal, f.observed, f.synced, f.due, f.current, f.pending)
    ):
        raise ValueError("INVALID_GOAL_FACTS")
    if f.phase == Phase.ELIMINATED:
        return Step.ELIMINATED
    if f.phase in (None, Phase.PROPOSED, Phase.FROZEN, Phase.VALIDATED, Phase.OOS_PASSED):
        if not f.current:
            return Step.STOP
        return Step.PROPOSE if f.phase is None else Step[EDGES[f.phase][0].value]
    if not f.ledger_goal:
        return Step.SATISFIED
    if f.observed:
        return Step.SATISFIED if f.synced and not f.pending else Step.SYNC
    if f.phase != Phase.PAPER:
        return Step.STOP
    if f.due:
        return Step.OBSERVE_PAPER
    return Step.SYNC if f.pending else Step.WAIT


def effects(step: Step) -> list[Effect]:
    if step not in WRITE:
        return []
    return (
        ["PUBLIC_READ", "RESEARCH_PG"]
        if step in (Step.FREEZE, Step.OBSERVE_PAPER)
        else ["RESEARCH_PG"]
    )


def limit(step: Step, allowed: list[Effect]) -> Step:
    return step if set(effects(step)) <= set(allowed) else Step.DENIED
