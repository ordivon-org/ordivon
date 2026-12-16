from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import psycopg

from .canonical_json import canonical_digest
from .collaboration_inputs import (
    MessageInput,
    MessageRelationInput,
    MessageRelationKind,
)
from .command_receipts import claim_command_receipt, record_command_receipt
from .errors import ConflictError
from .references.actor_refs import ActorReferenceLookup
from .references.record_refs import RecordReferenceLookup
from .reserved_wake_scope import reject_reserved, visible_scope
from .social_errors import MessageNotFound as MessageNotFound
from .social_errors import SpaceNotFound as SpaceNotFound
from .social_errors import TopicNotFound as TopicNotFound
from .social_message_records import message_content, require_message, verified_message_wire

# Internal receipt only: the immutable Message row owns the large response body.
# This marker is never returned over MCP.
_MESSAGE_POST_RECEIPT_REF = "ordivon.host-message-post-receipt-ref"


def _reply_target_precedes_source(source_sequence: int, target_sequence: int) -> bool:
    """Strictly earlier reply target, using exact PostgreSQL signed bigint order.

    pre: -(2**63) <= source_sequence <= 2**63 - 1
    pre: -(2**63) <= target_sequence <= 2**63 - 1
    post: __return__ == (target_sequence < source_sequence)
    post: __return__ == (not (target_sequence >= source_sequence))
    """
    return not (target_sequence >= source_sequence)


class SocialMessageCommands:
    """PostgreSQL commands through the sole Host SocialStore authority."""

    def __init__(
        self, connect: Callable[[], AbstractContextManager[psycopg.Connection[dict[str, Any]]]]
    ) -> None:
        self._connect = connect

    def post_message(self, value: MessageInput) -> dict[str, Any]:
        reject_reserved(space=value.space_ref, topic=value.topic_ref, subject=value.message_ref)
        # Omission preserves both pre-guard request IDs and durable request digests.
        request = {"operation": "message.post", **value.model_dump(mode="json", exclude_none=True)}
        request_digest = canonical_digest(request)
        message_digest = canonical_digest(
            message_content(
                message_ref=value.message_ref,
                space_ref=value.space_ref,
                topic_ref=value.topic_ref,
                author_actor_ref=value.author_actor_ref,
                message_kind=value.message_kind.value,
                body=value.body,
                recorded_at_ms=value.recorded_at_ms,
            )
        )
        with self._connect() as conn, conn.transaction():
            replay = claim_command_receipt(
                conn, value.client_request_id, "message.post", request_digest
            )
            if replay is not None:
                if replay.get("kind") == _MESSAGE_POST_RECEIPT_REF:
                    if (
                        replay.get("messageRef") != value.message_ref
                        or replay.get("messageDigest") != message_digest
                    ):
                        raise RuntimeError(
                            "message receipt reference differs from committed request"
                        )
                    row = conn.execute(
                        "SELECT sequence,message_ref,space_ref,topic_ref,author_actor_ref,"
                        "message_kind,body,message_digest,recorded_at_ms,created_at "
                        f"FROM messages WHERE message_ref=%s AND {visible_scope()}",
                        (value.message_ref,),
                    ).fetchone()
                    if row is None or row["message_digest"] != message_digest:
                        raise RuntimeError("committed message receipt target is missing or changed")
                    return self._post_message_response(row, admission="existing")
                return replay
            ActorReferenceLookup._require_actor(conn, value.author_actor_ref)
            RecordReferenceLookup._require_space(conn, value.space_ref)
            # The same-topic row fence precedes the IDENTITY default so a
            # later visible sequence cannot overtake a pending older one.
            # NO KEY UPDATE remains compatible with FK KEY SHARE on topics.
            topic = RecordReferenceLookup._require_topic(
                conn, value.topic_ref, for_no_key_update=True
            )
            if topic["space_ref"] != value.space_ref:
                raise ConflictError("topic does not belong to the supplied space")
            # Check the locked lifecycle row, not an earlier read or the message high.
            expected = value.expected_topic_change_sequence
            if expected is not None and (
                type(expected) is not int or topic["change_sequence"] != expected
            ):
                raise ConflictError("topic change sequence differs from expected version")
            if topic["state"] != "open":
                raise ConflictError(f"{topic['state']} topic does not accept new messages")
            row = conn.execute(
                "INSERT INTO messages(message_ref,client_request_id,space_ref,topic_ref,author_actor_ref,"
                "message_kind,body,message_digest,recorded_at_ms) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (message_ref) DO NOTHING RETURNING sequence,message_ref,space_ref,topic_ref,"
                "author_actor_ref,message_kind,body,message_digest,recorded_at_ms,created_at",
                (
                    value.message_ref,
                    value.client_request_id,
                    value.space_ref,
                    value.topic_ref,
                    value.author_actor_ref,
                    value.message_kind.value,
                    value.body,
                    message_digest,
                    value.recorded_at_ms,
                ),
            ).fetchone()
            admission = "committed"
            if row is None:
                row = conn.execute(
                    "SELECT sequence,message_ref,client_request_id,space_ref,topic_ref,author_actor_ref,"
                    "message_kind,body,message_digest,recorded_at_ms,created_at FROM messages "
                    f"WHERE message_ref=%s AND {visible_scope()}",
                    (value.message_ref,),
                ).fetchone()
                if row is None:
                    raise MessageNotFound(value.message_ref)
                if row["message_digest"] != message_digest:
                    raise ConflictError("message_ref already exists with different content")
                # Do not promote an unguarded or prior-epoch row into a guarded receipt.
                if expected is not None and row["client_request_id"] != value.client_request_id:
                    raise ConflictError("message_ref was committed by another request")
                admission = "existing"
            result = self._post_message_response(row, admission=admission)
            # Do not store a second copy of the (potentially large) Message
            # body in command_receipts. The immutable Message row plus its
            # digest is the canonical replay materialization authority.
            record_command_receipt(
                conn,
                value.client_request_id,
                "message.post",
                request_digest,
                {
                    "schemaVersion": 1,
                    "kind": _MESSAGE_POST_RECEIPT_REF,
                    "messageRef": value.message_ref,
                    "messageDigest": message_digest,
                },
            )
            return result

    @staticmethod
    def _post_message_response(row: dict[str, Any], *, admission: str) -> dict[str, Any]:
        return {
            "schemaVersion": 1,
            "kind": "ordivon.host-message",
            "admission": admission,
            **verified_message_wire(row),
            "truthBoundary": "durable collaboration message only; participation is not authorization and message content is not Work/domain truth",
        }

    def add_message_relation(
        self, value: MessageRelationInput, *, client_request_id: str
    ) -> dict[str, Any]:
        request = {"operation": "message.relation.add", **value.model_dump(mode="json")}
        request_digest = canonical_digest(request)
        with self._connect() as conn, conn.transaction():
            ActorReferenceLookup._require_actor(conn, value.actor_ref)
            source = require_message(conn, value.source_message_ref)
            self._validate_relation_target(conn, source, value)
            replay = claim_command_receipt(
                conn, client_request_id, "message.relation.add", request_digest
            )
            if replay is not None:
                return replay
            row = conn.execute(
                "INSERT INTO message_relations(source_message_ref,relation,target_ref,created_by_actor_ref) "
                "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING "
                "source_message_ref,relation,target_ref,created_by_actor_ref,created_at",
                (
                    value.source_message_ref,
                    value.relation.value,
                    value.target_ref,
                    value.actor_ref,
                ),
            ).fetchone()
            admission = "committed" if row is not None else "existing"
            existing = row
            if existing is None:
                existing = conn.execute(
                    "SELECT source_message_ref,relation,target_ref,created_by_actor_ref,created_at "
                    "FROM message_relations WHERE source_message_ref=%s AND relation=%s AND target_ref=%s",
                    (value.source_message_ref, value.relation.value, value.target_ref),
                ).fetchone()
            if existing is None:
                raise RuntimeError("message relation disappeared")
            result = {
                "schemaVersion": 1,
                "kind": "ordivon.host-message-relation",
                "admission": admission,
                "sourceMessageRef": existing["source_message_ref"],
                "relation": existing["relation"],
                "targetRef": existing["target_ref"],
                "createdByActorRef": existing["created_by_actor_ref"],
                "createdAt": existing["created_at"].isoformat(),
                "truthBoundary": "collaboration relation only; acknowledgement is not vote/acceptance and mention is not assignment",
            }
            record_command_receipt(
                conn, client_request_id, "message.relation.add", request_digest, result
            )
            return result

    def _validate_relation_target(
        self,
        conn: psycopg.Connection[dict[str, Any]],
        source: dict[str, Any],
        value: MessageRelationInput,
    ) -> None:
        if value.relation in {
            MessageRelationKind.REPLY_TO,
            MessageRelationKind.ACKNOWLEDGES,
            MessageRelationKind.SUPERSEDES,
        }:
            target = require_message(conn, value.target_ref)
            if target["space_ref"] != source["space_ref"]:
                raise ConflictError(f"{value.relation.value} cannot cross spaces")
            if (
                value.relation == MessageRelationKind.REPLY_TO
                and target["topic_ref"] != source["topic_ref"]
            ):
                raise ConflictError("reply_to cannot cross topics")
            if value.relation == MessageRelationKind.REPLY_TO and not _reply_target_precedes_source(
                source["sequence"], target["sequence"]
            ):
                # Immutable identity ordinals form a strict descending rank
                # for every reply edge, so its transitive closure is acyclic.
                # Lean: OrdivonR21.CausalReply.qualified_reply_graph_acyclic.
                raise ConflictError("reply_to must target an earlier message")
            if (
                value.relation == MessageRelationKind.SUPERSEDES
                and value.target_ref == value.source_message_ref
            ):
                raise ConflictError("message cannot supersede itself")
        elif value.relation == MessageRelationKind.MENTIONS:
            ActorReferenceLookup._require_actor(conn, value.target_ref)
        else:
            # An opaque target stays opaque. A private ID is rejected by its
            # reserved namespace whether or not a corresponding row exists.
            reject_reserved(subject=value.target_ref)
