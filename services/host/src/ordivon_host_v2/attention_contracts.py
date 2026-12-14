from __future__ import annotations

from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import Field

from .wire_common import (
    AdmissionWire,
    AttentionChangeSequence,
    AttentionContinuation,
    TopicContinuation,
    TopicMessageSequence,
)


class SubscriptionResponse(TypedDict):
    schemaVersion: int
    kind: Literal["ordivon.host-subscription", "ordivon.host-subscription-unfollow"]
    admission: AdmissionWire
    actorRef: str
    targetKind: Literal["work", "space", "topic"]
    targetRef: str
    createdAt: NotRequired[str]
    changeSequence: NotRequired[int]
    truthBoundary: str


class AttentionEventWire(TypedDict):
    changeSequence: AttentionChangeSequence
    eventKind: str
    sourceRef: str
    contextRef: str
    reasons: list[str]
    navigationKind: Literal["work", "space", "topic", "subject"]
    navigationRef: str


class AttentionDeltaResponse(TypedDict):
    schemaVersion: int
    kind: Literal["ordivon.host-attention-delta-r1"]
    actorRef: str
    afterSequence: AttentionChangeSequence
    snapshotHighSequence: AttentionChangeSequence
    events: list[AttentionEventWire]
    hasMore: bool
    nextAfterSequence: AttentionChangeSequence
    nextCursor: AttentionContinuation
    rankingApplied: Literal[False]
    truthBoundary: str


class AttentionAckResponse(TypedDict):
    schemaVersion: int
    kind: Literal["ordivon.host-attention-ack"]
    actorRef: str
    previousCursor: AttentionChangeSequence
    cursor: AttentionChangeSequence
    truthBoundary: str


class _NavigationGroup(TypedDict):
    navigationRef: str
    latestChangeSequence: AttentionChangeSequence
    eventKinds: list[str]
    reasons: list[str]
    eventCount: Annotated[int, Field(strict=True, gt=0)]


class TopicNavigation(_NavigationGroup, closed=True):
    navigationKind: Literal["topic"]
    resumeAfterSequence: TopicMessageSequence
    resumeCursor: TopicContinuation


class OtherNavigation(_NavigationGroup, closed=True):
    navigationKind: Literal["work", "space", "subject"]


type ReentryItem = Annotated[TopicNavigation | OtherNavigation, Field(discriminator="navigationKind")]


class AttentionReentryResponse(TypedDict):
    schemaVersion: int
    kind: Literal["ordivon.host-attention-reentry-r1"]
    actorRef: str
    afterSequence: AttentionChangeSequence
    snapshotHighSequence: AttentionChangeSequence
    items: list[ReentryItem]
    rawEventCount: int
    hasMore: bool
    nextAfterSequence: AttentionChangeSequence
    nextCursor: AttentionContinuation
    rankingApplied: Literal[False]
    truthBoundary: str


class SubscriptionListResponse(TypedDict):
    schemaVersion: int
    kind: Literal["ordivon.host-subscription-list"]
    actorRef: str
    subscriptions: list[dict[str, Any]]
    hasMore: bool
    truncated: bool
    nextAfterTargetKind: str | None
    nextAfterTargetRef: str | None
    rankingApplied: Literal[False]
    truthBoundary: str
