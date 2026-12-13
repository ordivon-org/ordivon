"""Pure read projection of the research IOC settlement schedule."""

from decimal import Decimal
from typing import Literal, TypedDict

TAPE_FLUSH_MS = 3_000
RETRY_DELAY_MS = 30_000
RETRY_WINDOW_MS = 300_000
RETRY_REASONS = (
    "ENTRY_MISSING_ARRIVAL_BOOK",
    "EXIT_MISSING_ARRIVAL_BOOK",
    "ENTRY_MISSING_DECISION_BOOK",
    "EXIT_MISSING_DECISION_BOOK",
)

ResumeAction = Literal[
    "WAIT_FOR_SWEEP",
    "READY_TO_SETTLE",
    "CHECK_MISSING_BOOK",
    "EXCLUDE_INTERVAL",
    "REVIEW_REMAINDER",
    "REVIEW_RULES",
    "COMPLETE",
]


class Resume(TypedDict):
    nextAction: ResumeAction
    retryAtMs: int | None
    retryUntilMs: int | None


def ready_ms(spec: dict) -> int:
    return spec["exit_ms"] + spec["latency_ms"] + spec["max_gap_ms"] + TAPE_FLUSH_MS


def decision(row: dict, now_ms: int) -> Resume:
    if type(now_ms) is not int or now_ms < 0:
        raise ValueError("INVALID_RESUME_TIME")
    action: ResumeAction
    at = until = None
    match row["state"]:
        case "REGISTERED":
            at = ready_ms(row["spec"])
            action = "WAIT_FOR_SWEEP" if now_ms < at else "READY_TO_SETTLE"
        case "INCOMPLETE":
            reasons = row["evidence"]["reasons"]
            remaining = Decimal(row["evidence"].get("remaining", "0"))
            action = "REVIEW_REMAINDER" if remaining > 0 else "EXCLUDE_INTERVAL"
            if reasons and reasons[0] in RETRY_REASONS:
                ready = ready_ms(row["spec"])
                until = ready + RETRY_WINDOW_MS
                first = max(ready, row["settledMs"] + RETRY_DELAY_MS)
                if max(now_ms, first) <= until:
                    at = first
                    action = "CHECK_MISSING_BOOK" if now_ms < at else "READY_TO_SETTLE"
        case "OPEN":
            action = "REVIEW_REMAINDER"
        case "REJECTED":
            action = "REVIEW_RULES"
        case "NO_ENTRY" | "CLOSED":
            action = "COMPLETE"
        case _:
            raise ValueError("INVALID_OPPORTUNITY_STATE")
    return Resume(nextAction=action, retryAtMs=at, retryUntilMs=until)
