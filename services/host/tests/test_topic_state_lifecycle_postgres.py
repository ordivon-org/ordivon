from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest

from ordivon_host_v2.collaboration_inputs import MessageInput, SpaceInput, TopicInput
from ordivon_host_v2.errors import ConflictError
from ordivon_host_v2.references.actor_store import ActorReferenceStore
from ordivon_host_v2.social_store import SocialStore
from ordivon_host_v2.work_inputs import ActorKind, ActorRefInput

DSN = os.environ.get("ORDIVON_HOST_V2_TEST_DSN")
pytestmark = [
    pytest.mark.skipif(not DSN, reason="ORDIVON_HOST_V2_TEST_DSN not set"),
    pytest.mark.usefixtures("host_test_db_ready"),
]


def setup_topic() -> tuple[SocialStore, str, str, str]:
    assert DSN is not None
    token = uuid4().hex
    actor = f"actor:agent:topic-state:{token}"
    space = f"space:topic-state:{token}"
    topic = f"topic:state:{token}"
    ActorReferenceStore(DSN).declare_actor(
        ActorRefInput(actor_ref=actor, actor_kind=ActorKind.AGENT),
        client_request_id=f"actor:topic-state:{token}",
    )
    social = SocialStore(DSN)
    social.create_space(
        SpaceInput(space_ref=space, purpose="topic lifecycle contract test", actor_ref=actor),
        client_request_id=f"space:topic-state:{token}",
    )
    social.create_topic(
        TopicInput(topic_ref=topic, space_ref=space, title="Lifecycle test", actor_ref=actor),
        client_request_id=f"topic:topic-state:{token}",
    )
    return social, actor, space, topic


def test_close_reopen_preserves_messages_and_idempotency() -> None:
    social, actor, space, topic = setup_topic()
    message = MessageInput(
        message_ref=f"message:topic-state:{uuid4().hex}",
        client_request_id=f"post:topic-state:{uuid4().hex}",
        space_ref=space,
        topic_ref=topic,
        author_actor_ref=actor,
        body="immutable historical evidence",
        recorded_at_ms=1,
    )
    posted = social.post_message(message)
    seq = posted["sequence"]
    request = f"topic-close:{uuid4().hex}"
    result = social.set_topic_state(
        topic_ref=topic,
        actor_ref=actor,
        state="closed",
        expected_state="open",
        expected_high_sequence=seq,
        client_request_id=request,
    )
    assert (result["admission"], result["state"]) == ("committed", "closed")
    replay = social.set_topic_state(
        topic_ref=topic,
        actor_ref=actor,
        state="closed",
        expected_state="open",
        expected_high_sequence=seq,
        client_request_id=request,
    )
    assert (replay["admission"], replay["state"]) == ("existing", "closed")
    with pytest.raises(ConflictError, match="closed topic"):
        social.post_message(
            MessageInput(
                message_ref=f"message:topic-state:{uuid4().hex}",
                client_request_id=f"post:topic-state:{uuid4().hex}",
                space_ref=space,
                topic_ref=topic,
                author_actor_ref=actor,
                body="must be rejected while closed",
                recorded_at_ms=2,
            )
        )
    restored = social.resume_topic(topic, after_sequence=0)
    assert any(row["messageRef"] == message.message_ref for row in restored["messages"])
    reopened = social.set_topic_state(
        topic_ref=topic,
        actor_ref=actor,
        state="open",
        expected_state="closed",
        expected_high_sequence=seq,
        client_request_id=f"topic-reopen:{uuid4().hex}",
    )
    assert reopened["state"] == "open"
    new_msg = social.post_message(
        MessageInput(
            message_ref=f"message:topic-state:{uuid4().hex}",
            client_request_id=f"post:topic-state:{uuid4().hex}",
            space_ref=space,
            topic_ref=topic,
            author_actor_ref=actor,
            body="reopen permits new content",
            recorded_at_ms=3,
        )
    )
    assert new_msg["sequence"] > seq
    with pytest.raises(ConflictError, match="messages changed"):
        social.set_topic_state(
            topic_ref=topic,
            actor_ref=actor,
            state="closed",
            expected_state="open",
            expected_high_sequence=seq,
            client_request_id=f"stale-close:{uuid4().hex}",
        )


def test_closed_topic_archive_hides_inventory_preserves_messages_and_restores() -> None:
    social, actor, space, topic = setup_topic()
    message = MessageInput(
        message_ref=f"message:archive:{uuid4().hex}",
        client_request_id=f"post:archive:{uuid4().hex}",
        space_ref=space,
        topic_ref=topic,
        author_actor_ref=actor,
        body="retained original message and durable topic",
        recorded_at_ms=1,
    )
    posted = social.post_message(message)
    seq = posted["sequence"]

    with pytest.raises(ConflictError, match="must be closed"):
        social.set_topic_state(
            topic_ref=topic,
            actor_ref=actor,
            state="archived",
            expected_state="open",
            expected_high_sequence=seq,
            client_request_id=f"bad-archive:{uuid4().hex}",
        )

    social.set_topic_state(
        topic_ref=topic,
        actor_ref=actor,
        state="closed",
        expected_state="open",
        expected_high_sequence=seq,
        client_request_id=f"close:archive:{uuid4().hex}",
    )
    archived = social.set_topic_state(
        topic_ref=topic,
        actor_ref=actor,
        state="archived",
        expected_state="closed",
        expected_high_sequence=seq,
        client_request_id=f"archive:{uuid4().hex}",
    )
    assert archived["state"] == "archived"
    assert all(item["topicRef"] != topic for item in social.list_topics(space)["topics"])
    active_space_view = social.get_space(space)
    assert active_space_view["topics"] == []
    assert active_space_view["topicCount"] == 0
    archived_page = social.list_topics(space, include_archived=True)
    assert any(
        item["topicRef"] == topic and item["state"] == "archived"
        for item in archived_page["topics"]
    )
    retained = social.resume_topic(topic, after_sequence=0)
    assert any(item["messageRef"] == message.message_ref for item in retained["messages"])
    exact_message = social.get_message(message.message_ref, expected_digest=posted["messageDigest"])
    assert exact_message["body"] == message.body
    with pytest.raises(ConflictError, match="archived topic"):
        social.post_message(
            MessageInput(
                message_ref=f"message:archive:{uuid4().hex}",
                client_request_id=f"post:archive:{uuid4().hex}",
                space_ref=space,
                topic_ref=topic,
                author_actor_ref=actor,
                body="must never be appended to cold archive",
                recorded_at_ms=2,
            )
        )
    with pytest.raises(ConflictError, match="restore archived topic to closed"):
        social.set_topic_state(
            topic_ref=topic,
            actor_ref=actor,
            state="open",
            expected_state="archived",
            expected_high_sequence=seq,
            client_request_id=f"bad-restore:{uuid4().hex}",
        )
    restored = social.set_topic_state(
        topic_ref=topic,
        actor_ref=actor,
        state="closed",
        expected_state="archived",
        expected_high_sequence=seq,
        client_request_id=f"restore:archive:{uuid4().hex}",
    )
    assert restored["state"] == "closed"
    assert any(item["topicRef"] == topic for item in social.list_topics(space)["topics"])


def test_topic_state_compare_and_set_is_strict_and_reversible() -> None:
    social, actor, _, topic = setup_topic()
    with pytest.raises(ValueError):
        social.set_topic_state(
            topic_ref=topic,
            actor_ref=actor,
            state="closed",
            expected_state="open",
            expected_high_sequence=True,
            client_request_id=f"bool:{uuid4().hex}",
        )
    with pytest.raises(ConflictError, match="state changed"):
        social.set_topic_state(
            topic_ref=topic,
            actor_ref=actor,
            state="open",
            expected_state="closed",
            expected_high_sequence=0,
            client_request_id=f"stale:{uuid4().hex}",
        )
    unchanged = social.set_topic_state(
        topic_ref=topic,
        actor_ref=actor,
        state="open",
        expected_state="open",
        expected_high_sequence=0,
        client_request_id=f"no-op:{uuid4().hex}",
    )
    assert unchanged["admission"] == "existing"


@pytest.mark.parametrize("guarded", [False, True])
def test_concurrent_message_and_close_have_one_serialized_winner(guarded: bool) -> None:
    social, actor, space, topic = setup_topic()
    version = social.resume_topic(topic)["topic"]["topicChangeSequence"] if guarded else None
    barrier = Barrier(2)

    def close() -> str:
        barrier.wait(timeout=15)
        try:
            social.set_topic_state(
                topic_ref=topic,
                actor_ref=actor,
                state="closed",
                expected_state="open",
                expected_high_sequence=0,
                client_request_id=f"close-race:{uuid4().hex}",
            )
            return "close"
        except ConflictError:
            return "conflict"

    def post() -> str:
        barrier.wait(timeout=15)
        try:
            social.post_message(
                MessageInput(
                    message_ref=f"message:race:{uuid4().hex}",
                    client_request_id=f"post-race:{uuid4().hex}",
                    space_ref=space,
                    topic_ref=topic,
                    author_actor_ref=actor,
                    expected_topic_change_sequence=version,
                    body="concurrent contender",
                    recorded_at_ms=4,
                )
            )
            return "post"
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(close)
        second = executor.submit(post)
        outcomes = sorted([first.result(timeout=30), second.result(timeout=30)])
    assert outcomes in (["close", "conflict"], ["conflict", "post"])
    state = social.list_topics(space)["topics"][0]["state"]
    assert state == ("closed" if "close" in outcomes else "open")


def test_mcp_topic_cycle_distinguishes_new_intent_from_historical_replay() -> None:
    import asyncio
    import json

    from mcp import Client

    from ordivon_host_v2.mcp_server import build_server

    _, actor, space, topic = setup_topic()
    assert DSN is not None

    async def scenario() -> None:
        async with Client(build_server(DSN), raise_exceptions=False) as client:
            close = {"topicRef": topic, "actorRef": actor, "expectedState": "open",
                     "state": "closed", "expectedHighSequence": 0}
            reopen = {**close, "expectedState": "closed", "state": "open"}
            old_id, new_id = "ed93cdca-70a6-48a7-8575-56bdd85d1a72", str(uuid4())

            async def state(args):
                result = await client.call_tool("topic.state.set", args)
                assert not result.is_error, result.content
                return result.structured_content

            async def current():
                result = await client.call_tool("topic.resume", {"topicRef": topic})
                assert not result.is_error, result.content
                return result.structured_content["topic"]["state"]

            first = await state({**close, "clientRequestId": old_id})
            assert first["admission"] == "committed" and await current() == "closed"
            assert (await state(reopen))["admission"] == "committed"  # existing unkeyed API
            assert await current() == "open"
            for spelling in (
                old_id, old_id.upper(), old_id.replace("-", ""), "{" + old_id + "}",
                "urn:uuid:" + old_id,
            ):
                replay = await state({**close, "clientRequestId": spelling})
                assert replay == {**first, "admission": "existing"}
                assert await current() == "open"  # old receipt is not a new effect
            # An open→open no-op has valid preconditions. Only reuse of the ID
            # with different content distinguishes this rejection.
            noop = {**close, "state": "open"}
            assert (await state({**noop, "clientRequestId": str(uuid4())}))["state"] == "open"
            conflict = await client.call_tool("topic.state.set", {**noop, "clientRequestId": old_id})
            assert conflict.is_error
            assert json.loads(conflict.content[0].text.split(": ", 1)[1])["code"] == "CONFLICT"
            assert await current() == "open"
            second = await state({**close, "clientRequestId": new_id})
            assert second["admission"] == "committed" and await current() == "closed"
            rejected = await client.call_tool("message.post", {
                "messageRef": f"message:topic-state:{uuid4().hex}",
                "authorActorRef": actor, "spaceRef": space, "topicRef": topic,
                "body": "not admitted after a fresh close", "recordedAtMs": 1,
            })
            assert rejected.is_error
            assert json.loads(rejected.content[0].text.split(": ", 1)[1])["code"] == "CONFLICT"
            assert (await state({**close, "clientRequestId": new_id})) == {
                **second, "admission": "existing",
            }

    asyncio.run(scenario())


def test_mcp_topic_guard_fences_reopen_but_preserves_exact_retries() -> None:
    import asyncio

    from mcp import Client

    from ordivon_host_v2.canonical_json import canonical_digest
    from ordivon_host_v2.mcp_server import build_server

    _, actor, space, topic = setup_topic()
    assert DSN

    async def scenario() -> None:
        async with Client(build_server(DSN), raise_exceptions=False) as client:
            async def call(name, **kwargs):
                reply = await client.call_tool(name, kwargs)
                assert not reply.is_error, reply.content
                return reply.structured_content

            async def page():
                return await call("topic.resume", topicRef=topic)

            initial = (await page())["topic"]["topicChangeSequence"]
            data = dict(
                messageRef=f"message:epoch:{uuid4().hex}", topicRef=topic, spaceRef=space,
                authorActorRef=actor, body="durable fact", recordedAtMs=1, messageKind="finding",
            )
            for invalid in [True, float(initial), str(initial), 0, -1, 2**53]:
                rejected = await client.call_tool(
                    "message.post", {**data, "expectedTopicChangeSequence": invalid}
                )
                assert rejected.is_error
            original = {**data, "expectedTopicChangeSequence": initial}
            committed = await call("message.post", **original)
            assert committed["admission"] == "committed"
            assert committed["messageDigest"] == canonical_digest(data)
            assert (await page())["topic"]["topicChangeSequence"] == initial
            for before, after in [("open", "closed"), ("closed", "open")]:
                await call(
                    "topic.state.set", topicRef=topic, actorRef=actor, expectedState=before,
                    state=after, expectedHighSequence=committed["sequence"],
                    clientRequestId=str(uuid4()),
                )
                assert await call("message.post", **original) == {
                    **committed, "admission": "existing"
                }
            current = (await page())["topic"]["topicChangeSequence"]
            assert current > initial
            new = {**original, "messageRef": f"message:epoch:{uuid4().hex}"}
            assert (await client.call_tool("message.post", new)).is_error
            # An old receipt cannot be relabelled as an admission in the next epoch.
            rebound = {**original, "expectedTopicChangeSequence": current}
            assert (await client.call_tool("message.post", rebound)).is_error
            assert len((await page())["messages"]) == 1
            fresh = await call("message.post", **{**new, "expectedTopicChangeSequence": current})
            assert fresh["admission"] == "committed"
            assert len((await page())["messages"]) == 2

    asyncio.run(scenario())
