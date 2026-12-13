from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from mcp.server import MCPServer

from .attention_contracts import (
    AttentionAckResponse,
    AttentionDeltaResponse,
    AttentionReentryResponse,
    SubscriptionListResponse,
    SubscriptionResponse,
)
from .attention_store import AttentionStore
from .collection_pagination import DEFAULT_COLLECTION_MAX_BYTES
from .mcp_domain_errors import _project_domain_errors, bound_sequence
from .wire_common import (
    AttentionContinuation,
    ExactCursorWire,
    HostCollectionBytes,
    HostPageLimit,
)


def register_attention_tools(
    mcp: MCPServer,
    attention: AttentionStore,
    request_id: Callable[[str, object], str],
) -> None:
    """Register actor-scoped subscription and attention tools via their native store."""

    @mcp.tool(name="subscription.follow")
    @_project_domain_errors
    def subscription_follow(
        actorRef: str,
        targetKind: Literal["work", "space", "topic"],
        targetRef: str,
    ) -> SubscriptionResponse:
        request = {"actorRef": actorRef, "targetKind": targetKind, "targetRef": targetRef}
        return attention.follow(
            actor_ref=actorRef,
            target_kind=targetKind,
            target_ref=targetRef,
            client_request_id=request_id("subscription-follow", request),
        )

    @mcp.tool(name="subscription.list")
    @_project_domain_errors
    def subscription_list(
        actorRef: str,
        targetKind: Literal["work", "space", "topic"] | None = None,
        afterTargetKind: str | None = None,
        afterTargetRef: str | None = None,
        limit: HostPageLimit = 200,
        maxBytes: HostCollectionBytes = DEFAULT_COLLECTION_MAX_BYTES,
    ) -> SubscriptionListResponse:
        return attention.list_subscriptions(
            actorRef,
            target_kind=targetKind,
            after_target_kind=afterTargetKind,
            after_target_ref=afterTargetRef,
            limit=limit,
            max_bytes=maxBytes,
        )

    @mcp.tool(name="subscription.unfollow")
    @_project_domain_errors
    def subscription_unfollow(
        actorRef: str,
        targetKind: Literal["work", "space", "topic"],
        targetRef: str,
    ) -> SubscriptionResponse:
        request = {"actorRef": actorRef, "targetKind": targetKind, "targetRef": targetRef}
        return attention.unfollow(
            actor_ref=actorRef,
            target_kind=targetKind,
            target_ref=targetRef,
            client_request_id=request_id("subscription-unfollow", request),
        )

    @mcp.tool(name="attention.get")
    @_project_domain_errors
    def attention_get(
        actorRef: str, limit: HostPageLimit = 100, maxBytes: HostCollectionBytes = DEFAULT_COLLECTION_MAX_BYTES
    ) -> AttentionDeltaResponse:
        return attention.get(actorRef, limit=limit, max_bytes=maxBytes)

    @mcp.tool(name="attention.delta")
    @_project_domain_errors
    def attention_delta(
        actorRef: str,
        afterSequence: ExactCursorWire | AttentionContinuation,
        limit: HostPageLimit = 100,
        maxBytes: HostCollectionBytes = DEFAULT_COLLECTION_MAX_BYTES,
    ) -> AttentionDeltaResponse:
        position = bound_sequence(afterSequence, "actorRef", actorRef)
        return attention.delta(actorRef, after_sequence=position, limit=limit, max_bytes=maxBytes)

    @mcp.tool(name="attention.reentry")
    @_project_domain_errors
    def attention_reentry(
        actorRef: str,
        afterSequence: ExactCursorWire | AttentionContinuation | None = None,
        limit: HostPageLimit = 100,
        maxBytes: HostCollectionBytes = DEFAULT_COLLECTION_MAX_BYTES,
    ) -> AttentionReentryResponse:
        position = None if afterSequence is None else bound_sequence(afterSequence, "actorRef", actorRef)
        return attention.reentry(actorRef, after_sequence=position, limit=limit, max_bytes=maxBytes)

    @mcp.tool(name="attention.ack")
    @_project_domain_errors
    def attention_ack(actorRef: str, cursor: ExactCursorWire) -> AttentionAckResponse:
        request = {"actorRef": actorRef, "cursor": cursor}
        return attention.ack(
            actorRef,
            cursor=cursor,
            client_request_id=request_id("attention-ack", request),
        )
