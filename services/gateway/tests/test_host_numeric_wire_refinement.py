"""Native Gateway SDK must preserve exact Host V1 numeric coordinates."""

from __future__ import annotations

import asyncio

import pytest
from mcp import Client

from ordivon_gateway.logic.owner_protocol import OwnerCallError
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService

SAFE = (1 << 53) - 1


class WitnessOwner:
    def __init__(self):
        self.calls = []
        self.rejection = None

    def is_configured(self, owner_id):
        return True

    async def call_tool(self, owner_id, tool_name, arguments):
        self.calls.append((owner_id, tool_name, arguments))
        if self.rejection is not None:
            raise OwnerCallError(
                f"owner tool returned error: {owner_id}/{tool_name}",
                owner_id=owner_id,
                tool_name=tool_name,
                error=self.rejection,
            )
        return {"forwarded": tool_name}


@pytest.mark.parametrize(
    "name,field,base",
    [
        ("attention.ack", "cursor", {"actorRef": "actor:fixture"}),
        ("attention.delta", "afterSequence", {"actorRef": "actor:fixture"}),
        ("attention.reentry", "afterSequence", {"actorRef": "actor:fixture"}),
        ("topic.cursor.ack", "cursor", {"actorRef": "actor:fixture", "topicRef": "topic:fixture"}),
        ("topic.resume", "afterSequence", {"topicRef": "topic:fixture"}),
        (
            "topic.state.set",
            "expectedHighSequence",
            {
                "actorRef": "actor:fixture",
                "topicRef": "topic:fixture",
                "state": "closed",
                "expectedState": "open",
            },
        ),
        (
            "message.post",
            "recordedAtMs",
            {
                "messageRef": "message:fixture",
                "spaceRef": "space:fixture",
                "topicRef": "topic:fixture",
                "authorActorRef": "actor:fixture",
                "body": "test",
            },
        ),
        ("message.search", "beforeSequence", {"query": "test"}),
        ("message.relation.list", "afterChangeSequence", {"messageRef": "message:fixture"}),
        ("work.get", "revision", {"workRef": "work:fixture"}),
        (
            "work.snapshot.commit",
            "expectedRevision",
            {
                "workRef": "work:fixture",
                "actorRef": "actor:fixture",
                "snapshot": {"objective": "test", "frontier": "test"},
            },
        ),
    ],
)
def test_native_sdk_host_numeric_boundary(name, field, base):
    async def scenario():
        owner = WitnessOwner()
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            spec = tools[name].input_schema["properties"][field]
            if "anyOf" in spec:
                spec = next(x for x in spec["anyOf"] if x.get("type") == "integer")
            read = name in {
                "attention.delta",
                "attention.reentry",
                "topic.resume",
                "message.search",
                "message.relation.list",
                "work.get",
            }
            maximum = (
                (1 << 63) - 1 if read else SAFE - 1 if name == "work.snapshot.commit" else SAFE
            )
            minimum = 1 if name.startswith("work.") or name == "message.search" else 0
            invalid = [True, False, 1.0, 1.5, "1"]
            if not read:
                invalid.append(minimum - 1)
            if not read or name in {"message.search", "work.get"}:
                invalid.append(maximum + 1)
            for value in invalid:
                result = await client.call_tool(name, {**base, field: value})
                assert result.is_error, (name, value, result)
                assert not owner.calls, (name, value, owner.calls)
            assert spec.get("type") == "integer"
            assert "minimum" not in spec and "maximum" not in spec
            # Cover exact legacy read sentinels, including the first integer
            # that binary64 cannot preserve, through the same native MCP seam.
            valid = (minimum, maximum, SAFE + 1, SAFE + 2) if read else (minimum, maximum)
            for value in valid:
                result = await client.call_tool(name, {**base, field: value})
                assert not result.is_error, (name, value, result)
                owner_id, forwarded_name, args = owner.calls.pop()
                assert owner_id == "host" and forwarded_name == name
                assert type(args[field]) is int and args[field] == value
            # This double verifies transport and error projection only.
            # The native Host tests establish the actual domain rejection.
            if read:
                value = minimum - 1
                owner.rejection = {"code": "INVALID_ARGUMENT", "kind": "ordivon.host-domain-error"}
                result = await client.call_tool(name, {**base, field: value})
                assert result.is_error, (name, value, result)
                assert result.structured_content["error"] == owner.rejection
                assert result.structured_content["gatewayOwnerId"] == "host"
                assert result.structured_content["gatewayOwnerTool"] == name
                owner_id, forwarded_name, args = owner.calls.pop()
                assert owner_id == "host" and forwarded_name == name
                assert type(args[field]) is int and args[field] == value
            assert not owner.calls

    asyncio.run(scenario())
