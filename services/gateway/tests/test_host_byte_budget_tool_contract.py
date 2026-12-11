from __future__ import annotations

import asyncio

from mcp import Client

from ordivon_gateway.mcp_server import build_server

# Consumer-driven contract: reflect the Host owner's byte envelope in
# MCP tools/list, so agents can choose a legal response budget first try.
_HOST_COLLECTION_TOOLS = (
    "work.list",
    "space.list",
    "space.subject.list",
    "space.participation.list",
    "topic.list",
    "message.relation.list",
    "subscription.list",
    "attention.get",
    "attention.delta",
    "attention.reentry",
)
_HOST_MESSAGE_TOOLS = ("topic.resume", "message.search")


def test_host_forwarded_byte_budgets_are_advertised_by_the_real_sdk() -> None:
    async def scenario() -> None:
        async with Client(build_server(), raise_exceptions=True) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            expected = {
                **dict.fromkeys(_HOST_COLLECTION_TOOLS, 16_384),
                **dict.fromkeys(_HOST_MESSAGE_TOOLS, 131_072),
                "space.get": 1_048_576,
            }
            for name, minimum in expected.items():
                assert name in tools
                field = tools[name].input_schema["properties"]["maxBytes"]
                assert field["minimum"] == minimum, name
                assert field["maximum"] == 4_194_304, name

    asyncio.run(scenario())


def test_sdk_rejects_illegal_owner_budgets_before_any_host_call() -> None:
    from ordivon_gateway.service import GatewayService

    class OwnerSpy:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def is_configured(self, owner_id: str) -> bool:
            return True

        async def call_tool(self, owner_id: str, tool_name: str, arguments: dict):
            self.calls.append((owner_id, tool_name))
            raise AssertionError("invalid input must never reach an owner")

    async def scenario() -> None:
        caller = OwnerSpy()
        async with Client(build_server(GatewayService(caller)), raise_exceptions=True) as client:
            for name, payload in (
                ("topic.resume", {"topicRef": "topic:fixture", "maxBytes": 16_384}),
                ("message.search", {"query": "fixture", "maxBytes": 4_194_305}),
                ("space.get", {"spaceRef": "space:fixture", "maxBytes": 262_144}),
                ("work.list", {"maxBytes": 1}),
            ):
                result = await client.call_tool(name, payload)
                assert result.is_error is True, (name, result)
            assert caller.calls == []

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


def test_gateway_pagination_projection_rejects_non_exact_budgets_and_limits():
    from mcp.server import MCPServer
    from mcp_types import CallToolResult, TextContent

    from ordivon_gateway.capabilities.host.attention import register_host_attention_tools
    from ordivon_gateway.capabilities.host.social import register_host_social_tools
    from ordivon_gateway.capabilities.host.work import register_host_work_tools
    from ordivon_gateway.logic.owner_protocol import OwnerCallError

    async def scenario():
        calls = []

        async def owner(tool, args):
            calls.append((tool, args))
            return {"acceptedByFixture": True}

        def project_error(error: OwnerCallError):
            return CallToolResult(
                is_error=True, content=[TextContent(type="text", text=str(error))]
            )

        server = MCPServer("pagination-projection-fixture", version="1.0")
        register_host_social_tools(server, owner)
        register_host_attention_tools(server, owner)
        register_host_work_tools(server, owner, project_error)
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
        async with Client(server, raise_exceptions=False) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            for name, args in selectors.items():
                minimum = (
                    1_048_576
                    if name == "space.get"
                    else 131_072
                    if name in _HOST_MESSAGE_TOOLS
                    else 16_384
                )
                fields = [("maxBytes", minimum, 4_194_304)]
                if name == "space.get":
                    fields.extend([("participantLimit", 1, 200), ("topicLimit", 1, 200)])
                elif name != "work.list":
                    fields.append(
                        ("limit", 1, 200 if name in {"space.list", "message.search"} else 500)
                    )
                for field, low, high in fields:
                    spec = tools[name].input_schema["properties"][field]
                    assert (spec["minimum"], spec["maximum"]) == (low, high), (name, field)
                    for invalid in (low - 1, high + 1, True, float(low), str(low)):
                        result = await client.call_tool(name, {**args, field: invalid})
                        assert result.is_error and not calls, (name, field, invalid, calls)
                    for valid in (low, high, None):
                        payload = args if valid is None else {**args, field: valid}
                        result = await client.call_tool(name, payload)
                        assert not result.is_error and len(calls) == 1
                        tool, forwarded = calls.pop()
                        assert tool == name and type(forwarded[field]) is int
                        assert forwarded[field] == (spec["default"] if valid is None else valid)
            # Existing Work-specific typed error envelope remains a tested consumer
            # contract; its adapter uses the same 200-item bound without an Owner RPC.
            assert "maximum" not in tools["work.list"].input_schema["properties"]["limit"]

    asyncio.run(scenario())
