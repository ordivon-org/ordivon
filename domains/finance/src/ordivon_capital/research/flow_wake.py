"""Paper deadlines request a recheck only. The journals own admission."""

from typing import Literal, TypedDict

Reason = Literal["IOC_SETTLEMENT", "IOC_RETRY", "SHADOW_REPLAY", "RESIDUAL", "ROUND"]


class Schedule(TypedDict):
    observedMs: int
    readyMs: int | None
    reasons: list[Reason]
    overdueMs: int | None


def first(a: int | None, b: int | None) -> int | None:
    if a is None:
        return b
    return a if b is None else min(a, b)


def delay_ms(start: int, now: int, due: int | None) -> int:
    if due is None:
        return 60_000
    if due <= start:
        # An unchanged overdue row (e.g. a lock failure) must not spin.
        return 1_000
    return min(60_000, max(0, due - now))
