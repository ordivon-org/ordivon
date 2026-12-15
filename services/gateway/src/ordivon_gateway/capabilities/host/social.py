"""Register Host social tools without owning Host authority."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal
from uuid import UUID

from mcp.server import MCPServer

from ...logic.host_tool_contracts import (
    HostCollectionBytes,
    HostMessageBytes,
    HostPageLimit,
    HostSmallPageLimit,
    HostSpaceBytes,
    current_public_tool_call,
)
from .numeric_wire import (
    HostNonnegativeInteger,
    HostReadBigint,
    TopicChangeSequence,
    TopicContinuation,
)
from .read_outputs import MessageReadResponse


def register_host_social_tools(
    server: MCPServer,
    _host: Callable[[str, dict[str, Any]], Awaitable[Any]],
) -> None:
    @server.tool(name="space.create")
    async def space_create(
        spaceRef: str, purpose: str, actorRef: str, subjectRefs: list[str] | None = None
    ) -> dict[str, Any]:
        return await _host(
            "space.create",
            {
                "spaceRef": spaceRef,
                "purpose": purpose,
                "actorRef": actorRef,
                "subjectRefs": subjectRefs,
            },
        )

    @server.tool(name="space.get")
    async def space_get(
        spaceRef: str,
        participantLimit: HostSmallPageLimit = 200,
        topicLimit: HostSmallPageLimit = 200,
        maxBytes: HostSpaceBytes = 2_097_152,
    ) -> dict[str, Any]:
        return await _host(
            "space.get",
            {
                "spaceRef": spaceRef,
                "participantLimit": participantLimit,
                "topicLimit": topicLimit,
                "maxBytes": maxBytes,
            },
        )

    @server.tool(name="space.list")
    async def space_list(
        actorRef: str | None = None,
        subjectRef: str | None = None,
        limit: HostSmallPageLimit = 50,
        beforeCreatedAt: str | None = None,
        beforeSpaceRef: str | None = None,
        maxBytes: HostCollectionBytes = 262_144,
    ) -> dict[str, Any]:
        return await _host(
            "space.list",
            {
                "actorRef": actorRef,
                "subjectRef": subjectRef,
                "limit": limit,
                "beforeCreatedAt": beforeCreatedAt,
                "beforeSpaceRef": beforeSpaceRef,
                "maxBytes": maxBytes,
            },
        )

    @server.tool(name="space.subject.list")
    async def space_subject_list(
        spaceRef: str,
        afterSubjectRef: str | None = None,
        limit: HostPageLimit = 100,
        maxBytes: HostCollectionBytes = 262_144,
    ) -> dict[str, Any]:
        return await _host(
            "space.subject.list",
            {
                "spaceRef": spaceRef,
                "afterSubjectRef": afterSubjectRef,
                "limit": limit,
                "maxBytes": maxBytes,
            },
        )

    @server.tool(name="space.participation.list")
    async def space_participation_list(
        spaceRef: str,
        afterActorRef: str | None = None,
        limit: HostPageLimit = 100,
        maxBytes: HostCollectionBytes = 262_144,
    ) -> dict[str, Any]:
        return await _host(
            "space.participation.list",
            {
                "spaceRef": spaceRef,
                "afterActorRef": afterActorRef,
                "limit": limit,
                "maxBytes": maxBytes,
            },
        )

    @server.tool(name="space.participation.set")
    async def space_participation_set(
        spaceRef: str, actorRef: str, standing: Literal["joined", "left", "observer"]
    ) -> dict[str, Any]:
        return await _host(
            "space.participation.set",
            {
                "spaceRef": spaceRef,
                "actorRef": actorRef,
                "standing": standing,
            },
        )

    @server.tool(name="topic.create")
    async def topic_create(
        topicRef: str, spaceRef: str, title: str, actorRef: str
    ) -> dict[str, Any]:
        return await _host(
            "topic.create",
            {
                "topicRef": topicRef,
                "spaceRef": spaceRef,
                "title": title,
                "actorRef": actorRef,
            },
        )

    @server.tool(name="topic.state.set")
    async def topic_state_set(
        topicRef: str,
        actorRef: str,
        state: Literal["open", "closed", "archived"],
        expectedState: Literal["open", "closed", "archived"],
        expectedHighSequence: HostNonnegativeInteger,
        clientRequestId: UUID | None = None,
    ) -> dict[str, Any]:
        """Reuse clientRequestId for retries; choose a fresh UUID for a new intent."""
        # The SDK has validated the UUID. Preserve the bound JSON spelling and
        # distinguish omitted from explicit null; only Host normalizes intent IDs.
        public = current_public_tool_call()
        wire = (
            public[1]
            if public is not None
            else ({"clientRequestId": str(clientRequestId)} if clientRequestId is not None else {})
        )
        return await _host(
            "topic.state.set",
            {
                "topicRef": topicRef,
                "actorRef": actorRef,
                "state": state,
                "expectedState": expectedState,
                "expectedHighSequence": expectedHighSequence,
                **(
                    {"clientRequestId": wire["clientRequestId"]}
                    if "clientRequestId" in wire
                    else {}
                ),
            },
        )

    @server.tool(name="topic.list")
    async def topic_list(
        spaceRef: str,
        afterTopicRef: str | None = None,
        limit: HostPageLimit = 100,
        maxBytes: HostCollectionBytes = 262_144,
        includeArchived: bool = False,
    ) -> dict[str, Any]:
        return await _host(
            "topic.list",
            {
                "spaceRef": spaceRef,
                "afterTopicRef": afterTopicRef,
                "limit": limit,
                "maxBytes": maxBytes,
                "includeArchived": includeArchived,
            },
        )

    @server.tool(name="topic.cursor.get")
    async def topic_cursor_get(actorRef: str, topicRef: str) -> dict[str, Any]:
        return await _host("topic.cursor.get", {"actorRef": actorRef, "topicRef": topicRef})

    @server.tool(name="topic.cursor.ack")
    async def topic_cursor_ack(
        actorRef: str, topicRef: str, cursor: HostNonnegativeInteger
    ) -> dict[str, Any]:
        return await _host(
            "topic.cursor.ack", {"actorRef": actorRef, "topicRef": topicRef, "cursor": cursor}
        )

    @server.tool(name="topic.resume")
    async def topic_resume(
        topicRef: str,
        afterSequence: HostNonnegativeInteger | TopicContinuation = 0,
        limit: HostPageLimit = 50,
        maxBytes: HostMessageBytes = 524_288,
    ) -> dict[str, Any]:
        return await _host(
            "topic.resume",
            {
                "topicRef": topicRef,
                "afterSequence": afterSequence,
                "limit": limit,
                "maxBytes": maxBytes,
            },
        )

    @server.tool(name="message.post")
    async def message_post(
        messageRef: str,
        spaceRef: str,
        topicRef: str,
        authorActorRef: str,
        body: str,
        recordedAtMs: HostNonnegativeInteger,
        messageKind: Literal[
            "note", "question", "proposal", "warning", "finding", "handoff"
        ] = "note",
        expectedTopicChangeSequence: TopicChangeSequence | None = None,
    ) -> dict[str, Any]:
        # Preserve omission for legacy owners and explicit null for a bound public call.
        public = current_public_tool_call()
        guarded = expectedTopicChangeSequence is not None or (
            public is not None and "expectedTopicChangeSequence" in public[1]
        )
        return await _host(
            "message.post",
            {
                "messageRef": messageRef,
                "spaceRef": spaceRef,
                "topicRef": topicRef,
                "authorActorRef": authorActorRef,
                "body": body,
                "recordedAtMs": recordedAtMs,
                "messageKind": messageKind,
                **({"expectedTopicChangeSequence": expectedTopicChangeSequence} if guarded else {}),
            },
        )

    @server.tool(name="message.get")
    async def message_get(
        messageRef: str, expectedDigest: str | None = None
    ) -> MessageReadResponse:
        # Exact Host-owned message/digest readback for downstream evidence
        # consumers; Gateway does not reinterpret authorship or provenance.
        return await _host(
            "message.get",
            {"messageRef": messageRef, "expectedDigest": expectedDigest},
        )

    @server.tool(name="message.search")
    async def message_search(
        query: str,
        spaceRef: str | None = None,
        topicRef: str | None = None,
        beforeSequence: HostReadBigint | None = None,
        limit: HostSmallPageLimit = 50,
        maxBytes: HostMessageBytes = 524_288,
    ) -> dict[str, Any]:
        return await _host(
            "message.search",
            {
                "query": query,
                "spaceRef": spaceRef,
                "topicRef": topicRef,
                "beforeSequence": beforeSequence,
                "limit": limit,
                "maxBytes": maxBytes,
            },
        )

    @server.tool(name="message.relation.add")
    async def message_relation_add(
        sourceMessageRef: str,
        relation: Literal[
            "reply_to", "mentions", "references", "acknowledges", "supersedes", "about"
        ],
        targetRef: str,
        actorRef: str,
    ) -> dict[str, Any]:
        return await _host(
            "message.relation.add",
            {
                "sourceMessageRef": sourceMessageRef,
                "relation": relation,
                "targetRef": targetRef,
                "actorRef": actorRef,
            },
        )

    @server.tool(name="message.relation.list")
    async def message_relation_list(
        messageRef: str,
        direction: Literal["outgoing", "incoming", "both"] = "both",
        relation: Literal[
            "reply_to", "mentions", "references", "acknowledges", "supersedes", "about"
        ]
        | None = None,
        afterChangeSequence: HostNonnegativeInteger = 0,
        limit: HostPageLimit = 100,
        maxBytes: HostCollectionBytes = 262_144,
    ) -> dict[str, Any]:
        return await _host(
            "message.relation.list",
            {
                "messageRef": messageRef,
                "direction": direction,
                "relation": relation,
                "afterChangeSequence": afterChangeSequence,
                "limit": limit,
                "maxBytes": maxBytes,
            },
        )
