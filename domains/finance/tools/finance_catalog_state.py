"""Pure, clock-injected refresh, admission, and freshness transitions."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from finance_catalog_model import ROUTES, CatalogData, Source
from pydantic import AwareDatetime, BaseModel, Field

REFRESH_SECONDS = 300
TTL_SECONDS = 900
LEASE_SECONDS = 45
RETRY_MIN_SECONDS = 60
RETRY_MAX_SECONDS = 600

Problem = Literal[
    "NO_ROUTE",
    "AUTHORITY_MISMATCH",
    "CREDENTIAL_UNAVAILABLE",
    "TIMEOUT",
    "NETWORK",
    "RATE_LIMIT",
    "HTTP_AUTH_REJECTED",
    "HTTP_ERROR",
    "INVALID_PAYLOAD",
]
DataState = Literal["FRESH", "STALE", "UNAVAILABLE", "NO_ROUTE"]
Phase = Literal[
    "DUE",
    "WAITING",
    "IN_FLIGHT",
    "INTERRUPTED",
    "BACKOFF",
    "WAITING_FOR_BINDING",
    "SHARED_RATE_LIMIT",
]


class Admission(BaseModel):
    route: Literal["UNCHECKED", "MISSING", "INVALID", "VERIFIED"] = "UNCHECKED"
    credential: Literal["UNCHECKED", "NOT_REQUIRED", "UNBOUND", "KEY_HEADER_BOUND"] = "UNCHECKED"


class Attempt(BaseModel):
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    admission: Admission = Field(default_factory=Admission)
    problem: Problem | None = None
    http_status: int | None = None


class Partition(BaseModel):
    data: CatalogData | None = None
    attempt: Attempt | None = None
    next_due_at: AwareDatetime | None = None
    last_admission: Admission = Field(default_factory=Admission)
    last_problem: Problem | None = None
    failures: int = Field(default=0, ge=0)
    interrupted: int = Field(default=0, ge=0)


class Snapshot(BaseModel):
    version: Literal[2] = 2
    provider_gate_until: AwareDatetime | None = None
    partitions: dict[Source, Partition] = Field(default_factory=dict)


class SourceStatus(BaseModel):
    source: Source
    required: bool
    endpoint: str
    state: DataState
    refresh_phase: Phase
    observed_at: AwareDatetime | None = None
    next_due_at: AwareDatetime | None = None
    attempt: Attempt | None = None
    last_admission: Admission
    last_problem: Problem | None = None
    entries: int = 0
    failures: int = 0
    interrupted: int = 0


BINDING_ERRORS = {"NO_ROUTE", "AUTHORITY_MISMATCH", "CREDENTIAL_UNAVAILABLE", "HTTP_AUTH_REJECTED"}


def due(previous: Partition, now: datetime) -> bool:
    attempt = previous.attempt
    return (
        attempt is None
        or attempt.finished_at is None
        or attempt.finished_at > now
        or previous.next_due_at is None
        or now >= previous.next_due_at
    )


def begin(previous: Partition, now: datetime) -> Partition:
    interrupted = previous.attempt is not None and previous.attempt.finished_at is None
    return previous.model_copy(
        update={
            "attempt": Attempt(started_at=now),
            "next_due_at": None,
            "interrupted": previous.interrupted + interrupted,
        }
    )


def finish(
    current: Partition,
    now: datetime,
    admission: Admission,
    *,
    data: CatalogData | None = None,
    problem: Problem | None = None,
    http_status: int | None = None,
    retry_after_seconds: int = 0,
) -> Partition:
    attempt = current.attempt
    if attempt is None or attempt.finished_at is not None or (data is None) == (problem is None):
        raise ValueError("a running attempt must finish with exactly one result")
    if now < attempt.started_at:
        # A wall clock correction cannot publish future-dated data.
        now = attempt.started_at
    failures = current.failures + 1 if problem else 0
    if not problem:
        delay = REFRESH_SECONDS
    elif problem in BINDING_ERRORS:
        delay = TTL_SECONDS
    else:
        delay = min(RETRY_MAX_SECONDS, RETRY_MIN_SECONDS * 2 ** min(failures - 1, 4))
    return current.model_copy(
        update={
            "data": data if data is not None else current.data,
            "attempt": Attempt(
                started_at=attempt.started_at,
                finished_at=now,
                admission=admission,
                problem=problem,
                http_status=http_status,
            ),
            "failures": failures,
            "last_admission": admission,
            "last_problem": problem,
            "next_due_at": now + timedelta(seconds=max(delay, retry_after_seconds)),
        }
    )


def source_status(source: Source, part: Partition, now: datetime, gate_until=None) -> SourceStatus:
    attempt, data = part.attempt, part.data
    if part.last_problem == "NO_ROUTE":
        data_state = "NO_ROUTE"
    elif data is None:
        data_state = "UNAVAILABLE"
    elif 0 <= (now - data.observed_at).total_seconds() < TTL_SECONDS:
        data_state = "FRESH"
    else:
        data_state = "STALE"

    if attempt and attempt.finished_at is None:
        phase = (
            "IN_FLIGHT"
            if 0 <= (now - attempt.started_at).total_seconds() < LEASE_SECONDS
            else "INTERRUPTED"
        )
    elif gate_until is not None and now < gate_until and due(part, now):
        phase = "SHARED_RATE_LIMIT"
    elif due(part, now):
        phase = "DUE"
    elif attempt.problem in BINDING_ERRORS:
        phase = "WAITING_FOR_BINDING"
    elif attempt.problem:
        phase = "BACKOFF"
    else:
        phase = "WAITING"

    return SourceStatus(
        source=source,
        required=ROUTES[source].required,
        endpoint=ROUTES[source].url,
        state=data_state,
        refresh_phase=phase,
        observed_at=data.observed_at if data else None,
        next_due_at=part.next_due_at,
        attempt=attempt,
        last_admission=part.last_admission,
        last_problem=part.last_problem,
        entries=len(data.instruments) + len(data.tokens) if data else 0,
        failures=part.failures,
        interrupted=part.interrupted,
    )


def source_statuses(snapshot: Snapshot, now: datetime) -> list[SourceStatus]:
    return [
        source_status(s, snapshot.partitions.get(s, Partition()), now, snapshot.provider_gate_until)
        for s in ROUTES
    ]


CatalogHealth = Literal["READY", "DEGRADED", "UNAVAILABLE"]


def catalog_health(sources: list[SourceStatus]) -> CatalogHealth:
    required = [s for s in sources if s.required]
    if not any(s.state == "FRESH" for s in required):
        return "UNAVAILABLE"
    if any(s.state != "FRESH" or s.last_problem is not None for s in required):
        return "DEGRADED"
    return "READY"
