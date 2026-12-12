from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Transitional import compatibility: the ActorRef schema is owned by references.
from .references.actor_inputs import ActorKind as ActorKind
from .references.actor_inputs import ActorRefInput as ActorRefInput


class WorkState(StrEnum):
    OPEN = "open"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class WorkRelationKind(StrEnum):
    PARENT_OF = "parent_of"
    DEPENDS_ON = "depends_on"
    BLOCKS = "blocks"
    RELATES_TO = "relates_to"


class WorkGoalContinuation(BaseModel):
    """Opt-in frozen goal and finite coordination-round budget, not effect authority."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    obligation_set_digest: str = Field(
        alias="obligationSetDigest", pattern=r"^sha256:[0-9a-f]{64}$"
    )
    remaining_rounds: int = Field(
        alias="remainingRounds", strict=True, ge=0, le=1_000_000
    )


class WorkSnapshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    objective: str = Field(min_length=1, max_length=4096)
    frontier: str = Field(min_length=1, max_length=4096)
    established: list[str] = Field(default_factory=list, max_length=128)
    unresolved: list[str] = Field(default_factory=list, max_length=128)
    rejected: list[str] = Field(default_factory=list, max_length=128)
    constraints: list[str] = Field(default_factory=list, max_length=128)
    next_actions: list[str] = Field(default_factory=list, max_length=128, alias="nextActions")
    reference_refs: list[str] = Field(default_factory=list, max_length=256, alias="referenceRefs")
    goal_continuation: WorkGoalContinuation | None = Field(
        default=None, alias="goalContinuation", exclude_if=lambda value: value is None
    )

    @field_validator("objective", "frontier")
    @classmethod
    def validate_postgres_jsonb_text(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("snapshot text must not contain NUL")
        return value

    @field_validator(
        "established",
        "unresolved",
        "rejected",
        "constraints",
        "next_actions",
        "reference_refs",
    )
    @classmethod
    def validate_string_lists(cls, values: list[str]) -> list[str]:
        for value in values:
            if not value or value != value.strip():
                raise ValueError("snapshot list entries must be non-empty trimmed text")
            if "\x00" in value:
                raise ValueError("snapshot list entries must not contain NUL")
        return values

    def canonical_payload(self) -> dict[str, Any]:
        payload = {
            "objective": self.objective,
            "frontier": self.frontier,
            "established": list(self.established),
            "unresolved": list(self.unresolved),
            "rejected": list(self.rejected),
            "constraints": list(self.constraints),
            "nextActions": list(self.next_actions),
            "referenceRefs": list(self.reference_refs),
        }
        if self.goal_continuation is not None:
            payload["goalContinuation"] = self.goal_continuation.model_dump(
                mode="json", by_alias=True
            )
        return payload


def validate_goal_continuation(
    predecessor: dict[str, Any], successor: WorkSnapshotInput, state: WorkState
) -> None:
    """Enforce only Host coordination continuity; evidence remains owner-verified.

    A legacy Work may opt in at an open revision. Once opted in, the exact
    objective and obligation set are frozen and each new non-abandoning
    revision spends one round. A zero budget permits abandonment, not another
    open or completed revision. Idempotent replays are handled by WorkStore.
    """
    previous = predecessor.get("goalContinuation")
    current = successor.goal_continuation
    if previous is None:
        return
    frozen = WorkGoalContinuation.model_validate(previous)
    if current is None:
        raise ValueError("frozen goal continuation cannot be removed")
    if (
        successor.objective != predecessor["objective"]
        or current.obligation_set_digest != frozen.obligation_set_digest
    ):
        raise ValueError("frozen objective or obligation set changed")
    expected = max(0, frozen.remaining_rounds - 1)
    if frozen.remaining_rounds == 0 and state is not WorkState.ABANDONED:
        raise ValueError("goal coordination budget exhausted")
    if current.remaining_rounds != expected:
        raise ValueError("goal coordination round must consume exactly one remaining slot")


class WorkCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_ref: str = Field(min_length=3, max_length=1024)
    kind: str = Field(min_length=1, max_length=128)
    actor_ref: str = Field(min_length=3, max_length=512)
    initial_snapshot: WorkSnapshotInput

    @field_validator("work_ref", "kind", "actor_ref")
    @classmethod
    def validate_trimmed(cls, value: str) -> str:
        if value != value.strip() or any(ord(ch) < 0x20 for ch in value):
            raise ValueError("identifier fields must be trimmed printable text")
        return value


class WorkRelationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_work_ref: str = Field(min_length=3, max_length=1024)
    relation: WorkRelationKind
    target_work_ref: str = Field(min_length=3, max_length=1024)
    actor_ref: str = Field(min_length=3, max_length=512)

    @field_validator("source_work_ref", "target_work_ref", "actor_ref")
    @classmethod
    def validate_trimmed(cls, value: str) -> str:
        if value != value.strip() or any(ord(ch) < 0x20 for ch in value):
            raise ValueError("relation identifiers must be trimmed printable text")
        return value

    def validate_not_self_relation(self) -> None:
        if self.source_work_ref == self.target_work_ref:
            raise ValueError("work relation cannot target itself")
