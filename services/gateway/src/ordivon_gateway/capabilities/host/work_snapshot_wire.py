"""Canonical Host snapshot wire model; Gateway projection is generated from this file."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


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
        return {
            "objective": self.objective,
            "frontier": self.frontier,
            "established": list(self.established),
            "unresolved": list(self.unresolved),
            "rejected": list(self.rejected),
            "constraints": list(self.constraints),
            "nextActions": list(self.next_actions),
            "referenceRefs": list(self.reference_refs),
        }
