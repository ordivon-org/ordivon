"""Shared MCP wire vocabulary; no cross-domain owner state or cursor persistence."""

from typing import Annotated, Literal, TypedDict

from pydantic import Field

from .postgres_bounds import HOST_WIRE_INT_MAX, POSTGRES_BIGINT_MAX

AdmissionWire = Literal["committed", "existing"]

# Exact integer on the incoming MCP wire. FastMCP otherwise silently converts
# True, 1.0 and "1" into cursor 1 before Store-level checks can run.
# Expose the actual interoperable numeric domain in native tools/list.
NonnegativeHostInteger = Annotated[int, Field(strict=True, ge=0, le=HOST_WIRE_INT_MAX)]
# Search ceilings are SQL selectors, not persisted or echoed JCS coordinates.
PositivePostgresReadSelector = Annotated[int, Field(strict=True, ge=1, le=POSTGRES_BIGINT_MAX)]
ExactCursorWire = NonnegativeHostInteger

# Distinct $refs on tools/list. Coordinates retain their exact integer wire encoding.
type AttentionChangeSequence = ExactCursorWire
type TopicMessageSequence = ExactCursorWire


class AttentionContinuation(TypedDict, closed=True):
    actorRef: str
    afterSequence: AttentionChangeSequence


class TopicContinuation(TypedDict, closed=True):
    topicRef: str
    afterSequence: TopicMessageSequence
