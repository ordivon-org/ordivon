from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Transitional import compatibility: the ActorRef schema is owned by references.
from .references.actor_inputs import ActorKind as ActorKind
from .references.actor_inputs import ActorRefInput as ActorRefInput
from .work_snapshot_wire import WorkSnapshotInput as WorkSnapshotInput


class WorkState(StrEnum):
    OPEN = "open"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class WorkRelationKind(StrEnum):
    PARENT_OF = "parent_of"
    DEPENDS_ON = "depends_on"
    BLOCKS = "blocks"
    RELATES_TO = "relates_to"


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
