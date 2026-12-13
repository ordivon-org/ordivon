"""Explain changes to scoped inputs. Scope membership has no global deletion semantics."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from .json_evidence import canonical_digest

type Section = Literal[
    "manifest",
    "stages",
    "edges",
    "gateRequirements",
    "methodBindings",
    "capabilityBindings",
    "verifierIdentity",
]


class InputChange(TypedDict):
    section: Section
    id: str
    change: Literal["ENTERED_SCOPE", "LEFT_SCOPE", "EDITED"]
    fieldPointers: list[str]
    previousDigest: str | None
    currentDigest: str | None


def manifest_context(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        key: manifest[key]
        for key in (
            "schemaVersion",
            "kind",
            "circuitId",
            "objectiveRef",
            "unresolvedAssumptions",
            "nonClaims",
        )
    }


def _fields(old: dict[str, Any], new: dict[str, Any], prefix: str = "") -> list[str]:
    # Relative JSON Pointers. A sequence is one field, including its ordering.
    changed = []
    for key in sorted(old.keys() | new.keys()):
        path = prefix + "/" + key.replace("~", "~0").replace("/", "~1")
        if key not in old or key not in new:
            changed.append(path)
        elif isinstance(old[key], dict) and isinstance(new[key], dict):
            changed.extend(_fields(old[key], new[key], path))
        elif canonical_digest(old[key]) != canonical_digest(new[key]):
            changed.append(path)
    return changed


def input_change(
    section: Section, identity: str, old: dict[str, Any] | None, new: dict[str, Any] | None
) -> InputChange:
    return {
        "section": section,
        "id": identity,
        "change": "ENTERED_SCOPE" if old is None else "LEFT_SCOPE" if new is None else "EDITED",
        "fieldPointers": _fields(old, new) if old is not None and new is not None else [],
        "previousDigest": None if old is None else canonical_digest(old),
        "currentDigest": None if new is None else canonical_digest(new),
    }


def scope_changes(before: dict[str, Any], after: dict[str, Any]) -> list[InputChange]:
    # Use the normalized values actually hashed, including sorted scoped assumptions.
    previous, current = manifest_context(before), manifest_context(after)
    rows: list[InputChange] = []
    if canonical_digest(previous) != canonical_digest(current):
        rows.append(input_change("manifest", current["circuitId"], previous, current))
    tables: dict[str, Section] = {
        "stages": "stages",
        "methodBindings": "methodBindings",
        "capabilityBindings": "capabilityBindings",
        "incomingEdges": "edges",
        "upstreamGates": "gateRequirements",
    }
    for table, section in tables.items():
        old = {item["id"]: item for item in before[table]}
        new = {item["id"]: item for item in after[table]}
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) != new.get(key):
                rows.append(input_change(section, key, old.get(key), new.get(key)))
    return rows
