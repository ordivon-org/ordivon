"""Shared native Host Attention/Topic fixture; no test collection side effects."""
from __future__ import annotations

import os
from uuid import uuid4

from ordivon_host_v2.attention_store import AttentionStore
from ordivon_host_v2.collaboration_inputs import MessageInput, MessageKind, SpaceInput, TopicInput
from ordivon_host_v2.references.actor_store import ActorReferenceStore
from ordivon_host_v2.social_store import SocialStore
from ordivon_host_v2.work_inputs import ActorKind, ActorRefInput

DSN = os.environ.get("ORDIVON_HOST_V2_TEST_DSN")


def make_attention_topic() -> tuple[str, str, str, SocialStore]:
    assert DSN is not None
    token = uuid4().hex
    actor, author = (f"actor:agent:mvcc:{part}:{token}" for part in ("reader", "writer"))
    space, topic = f"space:mvcc:{token}", f"topic:mvcc:{token}"
    social = SocialStore(DSN)
    for ref in (actor, author):
        ActorReferenceStore(DSN).declare_actor(
            ActorRefInput(actor_ref=ref, actor_kind=ActorKind.AGENT),
            client_request_id=f"declare:{ref}",
        )
    social.create_space(
        SpaceInput(space_ref=space, purpose="snapshot refinement", actor_ref=actor),
        client_request_id=f"space:{space}",
    )
    social.create_topic(
        TopicInput(topic_ref=topic, space_ref=space, title="mvcc", actor_ref=actor),
        client_request_id=f"topic:{topic}",
    )
    AttentionStore(DSN).follow(
        actor_ref=actor, target_kind="topic", target_ref=topic,
        client_request_id=f"follow:{token}",
    )
    posted = social.post_message(
        MessageInput(
            message_ref=f"message:mvcc:{token}", client_request_id=f"post:{token}",
            space_ref=space, topic_ref=topic, author_actor_ref=author,
            message_kind=MessageKind.FINDING, body="MVCC fence",
            recorded_at_ms=1,
        )
    )
    return actor, topic, int(posted["sequence"]), social
