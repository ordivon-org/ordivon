from __future__ import annotations

import asyncio

from mcp import Client

from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService


class SkillsOwner:
    def __init__(self):
        self.calls = []
        self.schema_revision = 1

    async def list_tools(self, owner_id):
        assert owner_id == "skills"
        return [
            {
                "name": "skills.search",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "newParameter": {"type": "integer", "default": self.schema_revision}
                    },
                },
            },
            {"name": "unrelated.write", "inputSchema": {}},
        ]

    async def call_tool(self, owner_id, name, arguments):
        self.calls.append((owner_id, name, arguments))
        return {"snapshotRevision": "sha256:owner", "echo": arguments}


def test_stable_abi_observes_live_owner_schema_and_forwards_new_parameters():
    owner = SkillsOwner()

    async def scenario():
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            original = next(t for t in (await client.list_tools()).tools if t.name == "skills.call")
            assert set(original.input_schema["properties"]["operation"].get("enum", ())) == {
                "describe",
                "list",
                "search",
                "resolve",
                "read",
            }
            first = await client.call_tool(
                "skills.call", {"operation": "describe", "arguments": {}}
            )
            assert not first.is_error
            assert [t["name"] for t in first.structured_content["tools"]] == ["skills.search"]
            owner.schema_revision = 2
            second = await client.call_tool(
                "skills.call", {"operation": "describe", "arguments": {}}
            )
            assert (
                second.structured_content["tools"][0]["inputSchema"]["properties"]["newParameter"][
                    "default"
                ]
                == 2
            )
            for operation in ("list", "search", "resolve", "read"):
                args = {"newParameter": 2, "invocationMode": "explicit"}
                result = await client.call_tool(
                    "skills.call", {"operation": operation, "arguments": args}
                )
                assert not result.is_error
                assert result.structured_content["echo"] == args
                assert owner.calls[-1] == ("skills", f"skills.{operation}", args)
            for operation in ("execution.submit", "skills.read", "install", "unknown"):
                result = await client.call_tool(
                    "skills.call", {"operation": operation, "arguments": {}}
                )
                assert result.is_error
            assert len(owner.calls) == 4
            current = next(t for t in (await client.list_tools()).tools if t.name == "skills.call")
            assert original.input_schema == current.input_schema
            assert original.output_schema == current.output_schema

    asyncio.run(scenario())
