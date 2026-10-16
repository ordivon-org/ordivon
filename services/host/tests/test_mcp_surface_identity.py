from __future__ import annotations

import asyncio
from importlib.metadata import version

from mcp import Client

from ordivon_host_v2.mcp_server import build_server

EXPECTED = {
    "host.status",
    "actor.declare",
    "work.create",
    "work.get",
    "work.list",
    "work.snapshot.commit",
    "space.create",
    "space.get",
    "space.list",
    "space.participation.set",
    "space.participation.list",
    "space.subject.list",
    "topic.create",
    "topic.cursor.ack",
    "topic.cursor.get",
    "topic.list",
    "topic.resume",
    "message.get",
    "message.post",
    "message.search",
    "message.relation.add",
    "message.relation.list",
    "subscription.follow",
    "subscription.list",
    "subscription.unfollow",
    "attention.get",
    "attention.delta",
    "attention.ack",
    "attention.reentry",
}


def test_host_server_identity_and_exact_social_work_surface() -> None:
    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=True
        ) as client:
            listed = await client.list_tools()
            assert client.server_info is not None
            assert client.server_info.name == "ordivon-host-v2"
            assert client.server_info.version == version("ordivon-host-v2")
            assert listed.ttl_ms == 0
            assert listed.cache_scope == "private"
            by_name = {tool.name: tool for tool in listed.tools}
            assert set(by_name) == EXPECTED
            assert not any(name.startswith("task.") for name in by_name)
            assert not any(name.startswith("board.") for name in by_name)

            message_post = by_name["message.post"]
            assert message_post.description is not None
            assert "existing Ordivon Host Topic" in message_post.description
            assert "does not publish externally" in message_post.description
            assert message_post.annotations is not None
            assert message_post.annotations.read_only_hint is False
            assert message_post.annotations.destructive_hint is False
            assert message_post.annotations.idempotent_hint is True
            assert message_post.annotations.open_world_hint is False

            attention = by_name["attention.delta"].input_schema
            assert set(attention["required"]) == {"actorRef", "afterSequence"}
            assert "actorRef" in attention["properties"]
            for work_tool in ("work.create", "work.snapshot.commit"):
                snapshot = by_name[work_tool].input_schema["$defs"]["WorkSnapshotInput"]
                assert "nextActions" in snapshot["properties"]
                assert "referenceRefs" in snapshot["properties"]
                assert "next_actions" not in snapshot["properties"]
                assert "reference_refs" not in snapshot["properties"]
            for tool in listed.tools:
                assert tool.output_schema is not None
                assert tool.output_schema.get("additionalProperties") is not True

    asyncio.run(scenario())
