from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from mcp.server import MCPServer

from .collaboration_inputs import (
    MessageInput,
    MessageKind,
    MessageRelationInput,
    MessageRelationKind,
    TopicChangeSequence,
)
from .collection_pagination import (
    DEFAULT_COLLECTION_MAX_BYTES,
    DEFAULT_MESSAGE_COLLECTION_MAX_BYTES,
)
from .mcp_domain_errors import _project_domain_errors
from .social_contracts import (
    MessageReadResponse,
    MessageRelationResponse,
    MessageRelationsResponse,
    MessageResponse,
    MessageSearchResponse,
)
from .social_store import SocialStore
from .wire_common import (
    ExactCursorWire,
    HostCollectionBytes,
    HostMessageCollectionBytes,
    HostPageLimit,
    HostSmallPageLimit,
    NonnegativeHostInteger,
    PositivePostgresReadSelector,
)


def register_message_tools(
    mcp: MCPServer, social: SocialStore, request_id: Callable[[str, object], str]
) -> None:
    """Bind immutable Message journal and causal-relation tools."""

    @mcp.tool(name="message.post")
    @_project_domain_errors
    def message_post(
        messageRef: str,
        spaceRef: str,
        topicRef: str,
        authorActorRef: str,
        body: str,
        recordedAtMs: NonnegativeHostInteger,
        messageKind: Literal[
            "note", "question", "proposal", "warning", "finding", "handoff"
        ] = "note",
        expectedTopicChangeSequence: TopicChangeSequence | None = None,
    ) -> MessageResponse:
        request = {
            "messageRef": messageRef,
            "spaceRef": spaceRef,
            "topicRef": topicRef,
            "authorActorRef": authorActorRef,
            "body": body,
            "recordedAtMs": recordedAtMs,
            "messageKind": messageKind,
        }
        if expectedTopicChangeSequence is not None:
            request["expectedTopicChangeSequence"] = expectedTopicChangeSequence
        client_request_id = request_id("message-post", request)
        value = MessageInput(
            message_ref=messageRef,
            client_request_id=client_request_id,
            space_ref=spaceRef,
            topic_ref=topicRef,
            author_actor_ref=authorActorRef,
            body=body,
            recorded_at_ms=recordedAtMs,
            expected_topic_change_sequence=expectedTopicChangeSequence,
            message_kind=MessageKind(messageKind),
        )
        return social.post_message(value)

    @mcp.tool(name="message.get")
    @_project_domain_errors
    def message_get(
        messageRef: str,
        expectedDigest: str | None = None,
    ) -> MessageReadResponse:
        return social.get_message(messageRef, expected_digest=expectedDigest)

    @mcp.tool(name="message.search")
    @_project_domain_errors
    def message_search(
        query: str,
        spaceRef: str | None = None,
        topicRef: str | None = None,
        beforeSequence: PositivePostgresReadSelector | None = None,
        limit: HostSmallPageLimit = 50,
        maxBytes: HostMessageCollectionBytes = DEFAULT_MESSAGE_COLLECTION_MAX_BYTES,
    ) -> MessageSearchResponse:
        return social.search_messages(
            query,
            space_ref=spaceRef,
            topic_ref=topicRef,
            before_sequence=beforeSequence,
            limit=limit,
            max_bytes=maxBytes,
        )

    @mcp.tool(name="message.relation.add")
    @_project_domain_errors
    def message_relation_add(
        sourceMessageRef: str,
        relation: Literal[
            "reply_to", "mentions", "references", "acknowledges", "supersedes", "about"
        ],
        targetRef: str,
        actorRef: str,
    ) -> MessageRelationResponse:
        value = MessageRelationInput(
            source_message_ref=sourceMessageRef,
            relation=MessageRelationKind(relation),
            target_ref=targetRef,
            actor_ref=actorRef,
        )
        return social.add_message_relation(
            value,
            client_request_id=request_id("message-relation-add", value.model_dump(mode="json")),
        )

    @mcp.tool(name="message.relation.list")
    @_project_domain_errors
    def message_relation_list(
        messageRef: str,
        direction: Literal["outgoing", "incoming", "both"] = "both",
        relation: Literal[
            "reply_to", "mentions", "references", "acknowledges", "supersedes", "about"
        ]
        | None = None,
        afterChangeSequence: ExactCursorWire = 0,
        limit: HostPageLimit = 100,
        maxBytes: HostCollectionBytes = DEFAULT_COLLECTION_MAX_BYTES,
    ) -> MessageRelationsResponse:
        return social.list_message_relations(
            messageRef,
            direction=direction,
            relation=None if relation is None else MessageRelationKind(relation),
            after_change_sequence=afterChangeSequence,
            limit=limit,
            max_bytes=maxBytes,
        )
