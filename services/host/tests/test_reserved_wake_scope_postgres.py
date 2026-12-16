"""Reserved wake records are owner metadata, never general Host MCP data."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx2
import psycopg
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from psycopg.rows import dict_row

from ordivon_host_v2 import http_transport
from ordivon_host_v2.canonical_json import canonical_digest
from ordivon_host_v2.mcp_server import build_server
from ordivon_host_v2.reserved_wake_scope import (
    WAKE_MESSAGE_PREFIX,
    WAKE_SPACE,
    WAKE_SUBJECT,
    WAKE_TOPIC,
    read_owner_wake_metadata,
)
from ordivon_host_v2.social_message_records import message_content

DSN = os.environ.get("ORDIVON_HOST_V2_TEST_DSN")
OWNER_UNIX_DSN = os.environ.get("ORDIVON_HOST_V2_OWNER_UNIX_TEST_DSN") or DSN

pytestmark = [
    pytest.mark.skipif(not DSN, reason="ORDIVON_HOST_V2_TEST_DSN not set"),
    pytest.mark.usefixtures("host_test_db_ready"),
]


@asynccontextmanager
async def running(app):
    # Exercise both real route factories and SDK stacks without opening sockets.
    events: asyncio.Queue = asyncio.Queue()
    replies: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        app(
            {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}},
            events.get,
            replies.put,
        )
    )
    try:
        await events.put({"type": "lifespan.startup"})
        assert (await asyncio.wait_for(replies.get(), 5))["type"] == "lifespan.startup.complete"
        yield
    finally:
        await events.put({"type": "lifespan.shutdown"})
        await asyncio.wait_for(task, 5)


def seed_private_rows(conn, marker):
    # This named DBA-owned fixture intentionally pre-exists the stock surface.
    # It is not a public creation path or production provisioning operation.
    token = uuid4().hex
    actors = (f"actor:agent:scope-visitor:{token}", f"actor:agent:scope-owner:{token}")
    public = (f"space:visible:{token}", f"topic:visible:{token}", f"message:visible:{token}")
    hidden = (WAKE_SPACE, WAKE_TOPIC, f"{WAKE_MESSAGE_PREFIX}unlisted:{token}")
    older = f"space:older-visible:{token}"
    subject = f"subject:visible-page:{token}"
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("singleton-reserved-wake-fixture",))
    assert (
        conn.execute("SELECT 1 FROM spaces WHERE space_ref=%s", (WAKE_SPACE,)).fetchone() is None
    ), "disposable fixture required; do not touch an existing reserved Space"
    for actor in actors:
        conn.execute("INSERT INTO actor_refs(actor_ref,actor_kind) VALUES (%s,'agent')", (actor,))
    conn.execute(
        "INSERT INTO spaces(space_ref,purpose,created_by_actor_ref,created_at) VALUES (%s,'older visible fixture',%s,'2020-01-01T00:00:00Z')",
        (older, actors[1]),
    )
    for space, topic, message in (public, hidden):
        body = f"{marker} {'unlisted' if space == WAKE_SPACE else 'visible'}"
        content = message_content(
            message_ref=message,
            space_ref=space,
            topic_ref=topic,
            author_actor_ref=actors[1],
            message_kind="note",
            body=body,
            recorded_at_ms=1,
        )
        conn.execute(
            "INSERT INTO spaces(space_ref,purpose,created_by_actor_ref,created_at) VALUES (%s,%s,%s,%s)",
            (
                space,
                "fixture",
                actors[1],
                "2020-01-03T00:00:00Z" if space == WAKE_SPACE else "2020-01-02T00:00:00Z",
            ),
        )
        conn.execute(
            "INSERT INTO topics(topic_ref,space_ref,title,state,created_by_actor_ref) "
            "VALUES (%s,%s,'fixture','open',%s)",
            (topic, space, actors[1]),
        )
        conn.execute(
            "INSERT INTO participations(space_ref,actor_ref,standing) VALUES (%s,%s,'joined')",
            (space, actors[0]),
        )
        conn.execute(
            "INSERT INTO subscriptions(actor_ref,target_kind,target_ref) VALUES (%s,'topic',%s)",
            (actors[0], topic),
        )
        conn.execute(
            "INSERT INTO messages(message_ref,client_request_id,space_ref,topic_ref,author_actor_ref,"
            "message_kind,body,message_digest,recorded_at_ms) VALUES (%s,%s,%s,%s,%s,'note',%s,%s,1)",
            (message, message, space, topic, actors[1], body, canonical_digest(content)),
        )
    conn.execute(
        "INSERT INTO space_subjects(space_ref,subject_ref) VALUES (%s,%s)",
        (WAKE_SPACE, WAKE_SUBJECT),
    )
    for scope in (older, public[0], WAKE_SPACE):
        conn.execute(
            "INSERT INTO space_subjects(space_ref,subject_ref) VALUES (%s,%s)", (scope, subject)
        )
    # Even a historical link from a public Space must not expose the hidden subject.
    conn.execute(
        "INSERT INTO space_subjects(space_ref,subject_ref) VALUES (%s,%s)",
        (public[0], WAKE_SUBJECT),
    )
    # An old noncanonical row is filtered by scope, independently of its ref.
    legacy = f"message:old-private-fixture:{token}"
    old_content = message_content(
        message_ref=legacy,
        space_ref=WAKE_SPACE,
        topic_ref=WAKE_TOPIC,
        author_actor_ref=actors[1],
        message_kind="note",
        body=f"{marker} unlisted old fixture",
        recorded_at_ms=1,
    )
    conn.execute(
        "INSERT INTO messages(message_ref,client_request_id,space_ref,topic_ref,author_actor_ref,"
        "message_kind,body,message_digest,recorded_at_ms) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1)",
        (
            legacy,
            legacy,
            WAKE_SPACE,
            WAKE_TOPIC,
            actors[1],
            "note",
            f"{marker} unlisted old fixture",
            canonical_digest(old_content),
        ),
    )
    # An older graph relation can link a visible message to a hidden message.
    conn.execute(
        "INSERT INTO message_relations(source_message_ref,relation,target_ref,created_by_actor_ref) "
        "VALUES (%s,'references',%s,%s)",
        (public[2], hidden[2], actors[1]),
    )
    return actors, public, hidden, older, subject, legacy


def cleanup_private_rows(conn, actors, public, hidden, older):
    spaces = [public[0], hidden[0], older]
    topics = [public[1], hidden[1]]
    messages = [public[2], hidden[2]]
    conn.execute(
        "DELETE FROM message_relations WHERE source_message_ref=ANY(%s) OR target_ref=ANY(%s)",
        (messages, messages),
    )
    conn.execute("DELETE FROM subscriptions WHERE target_ref=ANY(%s)", (topics,))
    conn.execute("DELETE FROM topic_consumption_cursors WHERE topic_ref=ANY(%s)", (topics,))
    conn.execute("DELETE FROM messages WHERE topic_ref=ANY(%s)", (topics,))
    conn.execute("DELETE FROM topics WHERE topic_ref=ANY(%s)", (topics,))
    conn.execute("DELETE FROM participations WHERE space_ref=ANY(%s)", (spaces,))
    conn.execute("DELETE FROM space_subjects WHERE space_ref=ANY(%s)", (spaces,))
    conn.execute("DELETE FROM spaces WHERE space_ref=ANY(%s)", (spaces,))
    conn.execute("DELETE FROM actor_refs WHERE actor_ref=ANY(%s)", (list(actors),))


def test_reserved_native_owner_read_is_not_a_general_mcp_audience(monkeypatch, tmp_path):
    assert DSN
    marker = "privacyfixture" + uuid4().hex
    credential: Path = tmp_path / "synthetic-workload"
    credential.write_text("fixturecredential" * 4)
    credential.chmod(0o600)
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        actors, public, hidden, older, subject, legacy = seed_private_rows(conn, marker)
    try:
        with psycopg.connect(DSN, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            genrow = conn.execute(
                "SELECT change_sequence,inet_client_addr() IS NULL AS unix "
                "FROM topics WHERE topic_ref=%s",
                (WAKE_TOPIC,),
            ).fetchone()
            assert genrow is not None
            generation = genrow["change_sequence"]
            proof = read_owner_wake_metadata(
                conn,
                space=WAKE_SPACE,
                subject=WAKE_SUBJECT,
                topic=WAKE_TOPIC,
                generation=generation,
            )
            # Rich projection fixture has seeded synthetic private receipt and
            # cross-scope references. It must never qualify as a standing source.
            assert proof is None
            assert (
                read_owner_wake_metadata(
                    conn,
                    space=WAKE_SPACE,
                    subject=WAKE_SUBJECT,
                    topic=WAKE_TOPIC,
                    generation=generation + 1,
                )
                is None
            )
            assert (
                read_owner_wake_metadata(
                    conn,
                    space=WAKE_SPACE,
                    subject="subject:wrong",
                    topic=WAKE_TOPIC,
                    generation=generation,
                )
                is None
            )

        async def check(protected):
            apps = []
            with monkeypatch.context() as m:
                m.setattr(http_transport.uvicorn, "run", lambda app, **_: apps.append(app))
                m.setenv("ORDIVON_HOST_V2_HOST", "127.0.0.1")
                m.setenv("ORDIVON_HOST_V2_PORT", "8898")
                m.setenv("ORDIVON_HOST_V2_PATH", "/mcp")
                m.delenv("ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE", raising=False)
                m.delenv("ORDIVON_HOST_V2_LEGACY_DIRECT_HTTP", raising=False)
                m.delenv("ORDIVON_HOST_V2_PUBLIC_ORIGIN", raising=False)
                if protected:
                    m.setenv("ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE", str(credential))
                else:
                    m.setenv("ORDIVON_HOST_V2_LEGACY_DIRECT_HTTP", "true")
                    m.setenv("ORDIVON_HOST_V2_PUBLIC_ORIGIN", "https://fixture.invalid")
                http_transport.serve_host_http(build_server(DSN))
            assert len(apps) == 1
            actor = actors[int(protected)]
            post_ref = f"message:must-not-commit:{marker}:{int(protected)}"
            url = "http://127.0.0.1:8898"
            headers = {"Authorization": "Bearer " + credential.read_text()} if protected else {}
            async with (
                running(apps[0]),
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=apps[0]), base_url=url, headers=headers
                ) as http,
                Client(
                    streamable_http_client(url + "/mcp", http_client=http), raise_exceptions=False
                ) as client,
            ):
                expected_public = await client.call_tool("topic.resume", {"topicRef": public[1]})
                assert (
                    not expected_public.is_error and public[2] in expected_public.model_dump_json()
                )
                for name, args in (
                    ("space.get", {"spaceRef": WAKE_SPACE}),
                    ("topic.resume", {"topicRef": WAKE_TOPIC}),
                    ("topic.list", {"spaceRef": WAKE_SPACE}),
                    ("topic.cursor.get", {"actorRef": actor, "topicRef": WAKE_TOPIC}),
                    ("message.get", {"messageRef": hidden[2]}),
                    ("message.get", {"messageRef": legacy}),
                    (
                        "subscription.follow",
                        {"actorRef": actor, "targetKind": "space", "targetRef": WAKE_SPACE},
                    ),
                    ("topic.cursor.ack", {"actorRef": actor, "topicRef": WAKE_TOPIC, "cursor": 0}),
                    (
                        "message.post",
                        {
                            "messageRef": post_ref,
                            "spaceRef": WAKE_SPACE,
                            "topicRef": WAKE_TOPIC,
                            "authorActorRef": actor,
                            "body": "blocked",
                            "recordedAtMs": 1,
                        },
                    ),
                ):
                    assert (await client.call_tool(name, args)).is_error, name
                reserved_refusals = []
                for target in (hidden[2], f"{WAKE_MESSAGE_PREFIX}unminted:{marker}"):
                    rejected = await client.call_tool(
                        "message.relation.add",
                        {
                            "sourceMessageRef": public[2],
                            "relation": "references",
                            "targetRef": target,
                            "actorRef": actor,
                        },
                    )
                    assert rejected.is_error
                    reserved_refusals.append(rejected.model_dump())
                assert reserved_refusals[0] == reserved_refusals[1]
                ordinary_reserved = await client.call_tool(
                    "message.post",
                    {
                        "messageRef": f"{WAKE_MESSAGE_PREFIX}ordinary-scope:{marker}",
                        "spaceRef": public[0],
                        "topicRef": public[1],
                        "authorActorRef": actor,
                        "body": "not a trusted Owner fixture",
                        "recordedAtMs": 1,
                    },
                )
                assert ordinary_reserved.is_error
                opaque = await client.call_tool(
                    "message.relation.add",
                    {
                        "sourceMessageRef": public[2],
                        "relation": "references",
                        "targetRef": "resource:missing-public-fixture",
                        "actorRef": actor,
                    },
                )
                assert not opaque.is_error
                for name, args in (
                    ("space.list", {"subjectRef": WAKE_SUBJECT, "limit": 1}),
                    ("message.search", {"query": marker, "limit": 1}),
                    ("message.relation.list", {"messageRef": public[2], "limit": 1}),
                    ("subscription.list", {"actorRef": actor}),
                    ("attention.get", {"actorRef": actor}),
                    ("attention.delta", {"actorRef": actor, "afterSequence": 0}),
                    ("attention.reentry", {"actorRef": actor, "afterSequence": 0}),
                ):
                    out = await client.call_tool(name, args)
                    payload = out.model_dump_json()
                    assert not out.is_error, name
                    hidden_refs = (WAKE_SPACE, WAKE_TOPIC, hidden[2], legacy, "unlisted")
                    assert not any(ref in payload for ref in hidden_refs), name
                    if name == "message.search":
                        assert public[2] in payload
                first = await client.call_tool("space.list", {"subjectRef": subject, "limit": 1})
                page = first.structured_content
                assert not first.is_error and isinstance(page, dict)
                assert [x["spaceRef"] for x in page["spaces"]] == [public[0]]
                assert page["spaces"][0]["openTopicCount"] == 1
                assert page["hasMore"] and page["nextCursor"]["beforeSpaceRef"] == public[0]
                second = await client.call_tool(
                    "space.list", {"subjectRef": subject, "limit": 1, **page["nextCursor"]}
                )
                rest = second.structured_content
                assert not second.is_error and isinstance(rest, dict)
                assert [x["spaceRef"] for x in rest["spaces"]] == [older]
                assert not rest["hasMore"] and rest["nextCursor"] is None
                public_subjects = await client.call_tool(
                    "space.subject.list", {"spaceRef": public[0]}
                )
                assert not public_subjects.is_error
                assert (
                    subject in public_subjects.model_dump_json()
                    and WAKE_SUBJECT not in public_subjects.model_dump_json()
                )
                if protected:
                    denied = await http.post(
                        "/mcp",
                        headers={"Authorization": "Bearer wrong-workload"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    )
                    assert denied.status_code == 401
            with psycopg.connect(DSN) as conn:
                assert (
                    conn.execute(
                        "SELECT 1 FROM messages WHERE message_ref=ANY(%s)",
                        ([post_ref, f"{WAKE_MESSAGE_PREFIX}ordinary-scope:{marker}"],),
                    ).fetchone()
                    is None
                )

        asyncio.run(check(False))
        asyncio.run(check(True))
    finally:
        with psycopg.connect(DSN) as conn:
            cleanup_private_rows(conn, actors, public, hidden, older)


def owner_connection_identity(conn):
    return conn.execute(
        "SELECT inet_client_addr() IS NULL AS native_unix,"
        "system_identifier, current_user AS authorized_test_role,"
        "(SELECT oid FROM pg_database WHERE datname=current_database()) AS database_oid "
        "FROM pg_control_system()"
    ).fetchone()


@pytest.mark.parametrize(
    "foreign_rows", ("none", "private-noncanonical", "public-reserved", "private-extra-topic")
)
def test_native_owner_cannot_admit_nonmetadata_data(foreign_rows):
    """Validate trusted restore/admission, not a public query or write."""
    assert DSN and OWNER_UNIX_DSN
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        original = owner_connection_identity(conn)
        token = uuid4().hex
        owner = f"actor:agent:metadata-admission-fixture:{token}"
        pub_space = f"space:metadata-admission-public:{token}"
        pub_topic = f"topic:metadata-admission-public:{token}"
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", ("singleton-reserved-wake-fixture",)
        )
        assert (
            conn.execute("SELECT 1 FROM spaces WHERE space_ref=%s", (WAKE_SPACE,)).fetchone()
            is None
        )
        conn.execute("INSERT INTO actor_refs(actor_ref,actor_kind) VALUES (%s,'agent')", (owner,))
        for space, topic in ((WAKE_SPACE, WAKE_TOPIC), (pub_space, pub_topic)):
            conn.execute(
                "INSERT INTO spaces(space_ref,purpose,created_by_actor_ref) VALUES (%s,'synthetic metadata fixture',%s)",
                (space, owner),
            )
            conn.execute(
                "INSERT INTO topics(topic_ref,space_ref,title,state,created_by_actor_ref) VALUES (%s,%s,'synthetic metadata fixture','open',%s)",
                (topic, space, owner),
            )
        conn.execute(
            "INSERT INTO space_subjects(space_ref,subject_ref) VALUES (%s,%s)",
            (WAKE_SPACE, WAKE_SUBJECT),
        )
        if foreign_rows == "private-extra-topic":
            conn.execute(
                "INSERT INTO topics(topic_ref,space_ref,title,state,created_by_actor_ref) VALUES (%s,%s,'unqualified restore synthetic','open',%s)",
                (f"topic:metadata-admission-extra:{token}", WAKE_SPACE, owner),
            )
        if foreign_rows in {"private-noncanonical", "public-reserved"}:
            private = foreign_rows == "private-noncanonical"
            scope = (WAKE_SPACE, WAKE_TOPIC) if private else (pub_space, pub_topic)
            key = (
                f"message:metadata-admission:{token}"
                if private
                else f"{WAKE_MESSAGE_PREFIX}unqualified:{token}"
            )
            content = message_content(
                message_ref=key,
                space_ref=scope[0],
                topic_ref=scope[1],
                author_actor_ref=owner,
                message_kind="note",
                body="synthetic restore admission",
                recorded_at_ms=1,
            )
            conn.execute(
                "INSERT INTO messages(message_ref,client_request_id,space_ref,topic_ref,author_actor_ref,message_kind,body,message_digest,recorded_at_ms) VALUES (%s,%s,%s,%s,%s,'note','synthetic restore admission',%s,1)",
                (key, key, *scope, owner, canonical_digest(content)),
            )
        generation = conn.execute(
            "SELECT change_sequence FROM topics WHERE topic_ref=%s", (WAKE_TOPIC,)
        ).fetchone()["change_sequence"]
    try:
        if not original["native_unix"]:
            # A clean source is also refused on the real TCP transport.
            with psycopg.connect(DSN, row_factory=dict_row) as tcp:
                tcp.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                assert owner_connection_identity(tcp) == original
                assert (
                    read_owner_wake_metadata(
                        tcp,
                        space=WAKE_SPACE,
                        subject=WAKE_SUBJECT,
                        topic=WAKE_TOPIC,
                        generation=generation,
                    )
                    is None
                )
        with psycopg.connect(OWNER_UNIX_DSN, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            assert owner_connection_identity(conn) == dict(original, native_unix=True), (
                "provide a native Owner Unix socket for the same isolated database and role"
            )
            actual = read_owner_wake_metadata(
                conn,
                space=WAKE_SPACE,
                subject=WAKE_SUBJECT,
                topic=WAKE_TOPIC,
                generation=generation,
            )
            if foreign_rows == "none":
                assert (
                    read_owner_wake_metadata(
                        conn,
                        space=WAKE_SPACE,
                        subject=WAKE_SUBJECT,
                        topic=WAKE_TOPIC,
                        generation=generation + 1,
                    )
                    is None
                )
                assert (
                    read_owner_wake_metadata(
                        conn,
                        space=WAKE_SPACE,
                        subject="subject:nonmatching-owner-metadata",
                        topic=WAKE_TOPIC,
                        generation=generation,
                    )
                    is None
                )
        expected = (
            None
            if foreign_rows != "none"
            else {
                "spaceRef": WAKE_SPACE,
                "subjectRef": WAKE_SUBJECT,
                "topicRef": WAKE_TOPIC,
                "state": "open",
                "generation": generation,
            }
        )
        assert actual == expected, "only one correctly scoped, message-free source is qualified"
    finally:
        with psycopg.connect(DSN) as conn:
            scope_refs = [WAKE_SPACE, pub_space]
            conn.execute("DELETE FROM messages WHERE space_ref=ANY(%s)", (scope_refs,))
            conn.execute("DELETE FROM space_subjects WHERE space_ref=ANY(%s)", (scope_refs,))
            conn.execute("DELETE FROM topics WHERE space_ref=ANY(%s)", (scope_refs,))
            conn.execute("DELETE FROM spaces WHERE space_ref=ANY(%s)", (scope_refs,))
            conn.execute("DELETE FROM actor_refs WHERE actor_ref=%s", (owner,))
