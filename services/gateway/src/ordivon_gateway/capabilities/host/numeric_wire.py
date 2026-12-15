"""Exact projection of the Host numeric and continuation wire domains.

Host remains authoritative for scope equality, current horizons and acceptance.
The native Host/Gateway SDK schema and forwarding tests qualify this projection.
"""

from typing import Annotated, TypedDict

from pydantic import Field

HOST_WIRE_INT_MAX = (1 << 53) - 1
POSTGRES_BIGINT_MAX = (1 << 63) - 1

HostReadBigint = Annotated[int, Field(strict=True, ge=1, le=POSTGRES_BIGINT_MAX)]
HostNonnegativeInteger = Annotated[int, Field(strict=True, ge=0, le=HOST_WIRE_INT_MAX)]
HostPositiveInteger = Annotated[int, Field(strict=True, ge=1, le=HOST_WIRE_INT_MAX)]
HostPositiveWorkRevision = HostPositiveInteger
TopicChangeSequence = HostPositiveInteger
HostAdvancableRevision = Annotated[int, Field(strict=True, ge=1, le=HOST_WIRE_INT_MAX - 1)]

type AttentionChangeSequence = HostNonnegativeInteger
type TopicMessageSequence = HostNonnegativeInteger


class AttentionContinuation(TypedDict, closed=True):
    actorRef: str
    afterSequence: AttentionChangeSequence


class TopicContinuation(TypedDict, closed=True):
    topicRef: str
    afterSequence: TopicMessageSequence
