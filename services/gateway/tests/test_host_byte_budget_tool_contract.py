from __future__ import annotations

import asyncio
from itertools import product

from mcp import Client

from ordivon_gateway.logic.host_tool_contracts import HOST_READ_TOOLS
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService


def _page_fields(name):
    # Independent Host V1 intervals and omission defaults. Never derive the
    # expected value from the Gateway schema or its forwarding implementation.
    if name == "space.get":
        return {
            "maxBytes": (1_048_576, 4_194_304, 2_097_152),
            "participantLimit": (1, 200, 200),
            "topicLimit": (1, 200, 200),
        }
    messages = name in {"topic.resume", "message.search"}
    small = name in {"space.list", "message.search", "work.list"}
    default = 50 if small or messages else 200 if name == "subscription.list" else 100
    return {
        "maxBytes": (131_072, 4_194_304, 524_288) if messages else (16_384, 4_194_304, 262_144),
        "limit": (1, 200 if small else 500, default),
    }


def test_public_sdk_host_pagination_matches_owner_intervals_defaults_and_forwarding(host_reads):
    calls = []

    class RecordingOwner:
        def is_configured(self, owner_id):
            return True

        async def call_tool(self, owner_id, tool_name, arguments):
            calls.append((owner_id, tool_name, arguments))
            if tool_name == "work.list":
                return host_reads["work.list"]
            return {"forwarded": tool_name}

    async def scenario():
        selectors = {
            "work.list": {},
            "space.get": {"spaceRef": "space:fixture"},
            "space.list": {},
            "space.subject.list": {"spaceRef": "space:fixture"},
            "space.participation.list": {"spaceRef": "space:fixture"},
            "topic.list": {"spaceRef": "space:fixture"},
            "topic.resume": {"topicRef": "topic:fixture"},
            "message.search": {"query": "fixture"},
            "message.relation.list": {"messageRef": "message:fixture"},
            "subscription.list": {"actorRef": "actor:fixture"},
            "attention.get": {"actorRef": "actor:fixture"},
            "attention.delta": {"actorRef": "actor:fixture", "afterSequence": 0},
            "attention.reentry": {"actorRef": "actor:fixture"},
        }
        server = build_server(GatewayService(RecordingOwner()))
        async with Client(server, raise_exceptions=False) as client:
            schemas = {t.name: t.input_schema for t in (await client.list_tools()).tools}
            pages = {n for n in HOST_READ_TOOLS if "maxBytes" in schemas[n]["properties"]}
            assert pages == selectors.keys()
            for name, args in selectors.items():
                schema = schemas[name]
                assert set(schema.get("required", ())) == args.keys(), name
                fields = _page_fields(name)
                for field, (low, high, default) in fields.items():
                    spec = schema["properties"][field]
                    assert spec["type"] == "integer"
                    assert (spec["minimum"], spec["maximum"], spec["default"]) == (
                        low,
                        high,
                        default,
                    ), (name, field)
                    # Reject another page family's smaller byte budget too.
                    smaller = (n for n in (1, 16_384, 262_144) if n < low)
                    wrong_types = (True, False, float(low), str(low), None)
                    for bad in (low - 1, high + 1, *wrong_types, *smaller):
                        result = await client.call_tool(name, {**args, field: bad})
                        assert result.is_error and not calls, (name, field, bad, calls)

                # Omission is distinct from explicit null. Vary limits and bytes
                # together so defaults and cross-field substitutions are observable.
                choices = [(None, lo, (lo + hi) // 2, hi) for lo, hi, _ in fields.values()]
                for values in product(*choices):
                    overrides = {k: v for k, v in zip(fields, values, strict=True) if v is not None}
                    result = await client.call_tool(name, {**args, **overrides})
                    assert not result.is_error and len(calls) == 1, (name, overrides, result)
                    owner, tool, forwarded = calls.pop()
                    assert (owner, tool) == ("host", name)
                    assert args.items() <= forwarded.items(), (name, forwarded)
                    for key, (_, _, default) in fields.items():
                        assert type(forwarded[key]) is int
                        assert forwarded[key] == overrides.get(key, default), (name, overrides, key)

    asyncio.run(scenario())


def test_gateway_topic_archive_forwarding_uses_existing_owner_tool() -> None:
    from mcp.server import MCPServer

    from ordivon_gateway.capabilities.host.social import register_host_social_tools

    async def scenario() -> None:
        calls: list[tuple[str, dict]] = []

        async def owner(tool: str, args: dict) -> dict:
            calls.append((tool, args))
            return {"acceptedByFixture": True}

        server = MCPServer("host-topic-archive-source-fixture", version="1.0")
        register_host_social_tools(server, owner)
        async with Client(server, raise_exceptions=True) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            state = tools["topic.state.set"].input_schema["properties"]
            assert "archived" in state["state"]["enum"]
            assert "archived" in state["expectedState"]["enum"]
            topic_list = tools["topic.list"].input_schema["properties"]
            assert topic_list["includeArchived"]["default"] is False
            await client.call_tool(
                "topic.state.set",
                {
                    "topicRef": "topic:fixture",
                    "actorRef": "actor:fixture",
                    "state": "archived",
                    "expectedState": "closed",
                    "expectedHighSequence": 5,
                },
            )
            assert calls[-1] == (
                "topic.state.set",
                {
                    "topicRef": "topic:fixture",
                    "actorRef": "actor:fixture",
                    "state": "archived",
                    "expectedState": "closed",
                    "expectedHighSequence": 5,
                },
            )
            # Omitting an operation ID preserves the original payload. A caller
            # can also distinguish a fresh identical intent from its retry.
            keyed = {**calls[-1][1], "clientRequestId": "ed93cdca-70a6-48a7-8575-56bdd85d1a72"}
            result = await client.call_tool("topic.state.set", keyed)
            assert not result.is_error
            assert calls[-1] == ("topic.state.set", keyed)
            await client.call_tool(
                "topic.list",
                {"spaceRef": "space:fixture", "includeArchived": True},
            )
            assert calls[-1][0] == "topic.list"
            assert calls[-1][1]["includeArchived"] is True

    asyncio.run(scenario())
