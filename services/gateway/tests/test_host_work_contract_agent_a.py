"""Agent A: source-only Host Work MCP contract falsifiers.

The Gateway rejects malformed wire input before forwarding; read semantics
belong to Host.
No Host database, Security grant, installed Gateway, or effect is exercised.
"""

from __future__ import annotations

import asyncio

from mcp import Client
from mcp.server import MCPServer

from ordivon_gateway.capabilities.host.work import register_host_work_tools


def test_native_sdk_rejects_invalid_host_work_arguments_before_forward() -> None:
    async def scenario() -> None:
        forwarded: list[tuple[str, dict]] = []

        async def fake_host(name: str, args: dict) -> dict:
            forwarded.append((name, args))
            return {"forwarded": name}

        server = MCPServer("gateway-agent-a-host-work-contract")
        register_host_work_tools(server, fake_host)

        invalid = (
            (
                "work.create",
                {
                    "workRef": "work:fixture",
                    "workKind": "task",
                    "actorRef": "actor:fixture",
                    "initialSnapshot": {"frontier": "open"},
                },
            ),
            (
                "work.create",
                {
                    "workRef": "work:fixture",
                    "workKind": "task",
                    "actorRef": "actor:fixture",
                    "initialSnapshot": {
                        "objective": "x",
                        "frontier": "open",
                        "unexpected": "must-not-pass",
                    },
                },
            ),
            (
                "work.create",
                {
                    "workRef": "work:fixture",
                    "workKind": "task",
                    "actorRef": "actor:fixture",
                    "initialSnapshot": {
                        "objective": "x",
                        "frontier": "open",
                        "established": ["x"] * 129,
                    },
                },
            ),
            (
                "work.snapshot.commit",
                {
                    "workRef": "work:fixture",
                    "expectedRevision": 1,
                    "actorRef": "actor:fixture",
                    "snapshot": {"objective": "x", "frontier": "open", "established": ["  "]},
                },
            ),
            ("work.get", {"workRef": "work:fixture", "revision": False}),
            ("work.get", {"workRef": "work:fixture", "revision": 2**63}),
            ("work.list", {"limit": 0}),
            ("work.list", {"limit": 201}),
            ("work.list", {"limit": True}),
            (
                "work.snapshot.commit",
                {
                    "workRef": "work:fixture",
                    "expectedRevision": 0,
                    "actorRef": "actor:fixture",
                    "snapshot": {"objective": "x", "frontier": "open"},
                },
            ),
            (
                "work.snapshot.commit",
                {
                    "workRef": "work:fixture",
                    "expectedRevision": 2**63 - 1,
                    "actorRef": "actor:fixture",
                    "snapshot": {"objective": "x", "frontier": "open"},
                },
            ),
            (
                "work.snapshot.commit",
                {
                    "workRef": "work:fixture",
                    "expectedRevision": 1,
                    "actorRef": "actor:fixture",
                    "snapshot": {"frontier": "open"},
                },
            ),
        )
        invalid += (
            (
                "work.create",
                {
                    "workRef": "work:fixture",
                    "workKind": "task",
                    "actorRef": "actor:fixture",
                    "initialSnapshot": {"objective": "bad\x00", "frontier": "open"},
                },
            ),
            (
                "work.snapshot.commit",
                {
                    "workRef": "work:fixture",
                    "expectedRevision": 1,
                    "actorRef": "actor:fixture",
                    "snapshot": {"objective": "x", "frontier": "open", "nextActions": ["bad\x00"]},
                },
            ),
        )
        async with Client(server, raise_exceptions=True) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert len(tools) == 6
            work_create = tools["work.create"].input_schema
            work_commit = tools["work.snapshot.commit"].input_schema
            # The same native Owner model must define both snapshot fields.
            initial = work_create["properties"]["initialSnapshot"]
            committed = work_commit["properties"]["snapshot"]
            assert initial["$ref"] == committed["$ref"] == "#/$defs/WorkSnapshotInput"
            definition = work_create["$defs"]["WorkSnapshotInput"]
            assert definition == work_commit["$defs"]["WorkSnapshotInput"]
            assert definition["additionalProperties"] is False
            assert set(definition["required"]) == {"objective", "frontier"}
            assert tools["work.get"].input_schema["properties"]["revision"]["anyOf"][0] == {
                "type": "integer",
                "minimum": 1,
                "maximum": (1 << 53) - 1,
            }
            assert tools["work.list"].input_schema["properties"]["limit"] == {
                "default": 50,
                "title": "Limit",
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
            }
            assert work_commit["properties"]["expectedRevision"]["type"] == "integer"
            for name, args in invalid:
                result = await client.call_tool(name, args)
                assert result.is_error is True, (name, args, result)
                assert result.structured_content is None
            assert forwarded == []

            valid_snapshot = {
                "objective": "Build exact source witness",
                "frontier": "qualify input",
                "nextActions": ["check Host source"],
            }
            valid = (
                (
                    "work.create",
                    {
                        "workRef": "work:fixture",
                        "workKind": "task",
                        "actorRef": "actor:fixture",
                        "initialSnapshot": valid_snapshot,
                    },
                ),
                ("work.get", {"workRef": "work:fixture", "revision": 1}),
                ("work.list", {"limit": 200}),
                (
                    "work.snapshot.commit",
                    {
                        "workRef": "work:fixture",
                        "expectedRevision": 1,
                        "snapshot": valid_snapshot,
                        "actorRef": "actor:fixture",
                    },
                ),
            )
            for name, args in valid:
                result = await client.call_tool(name, args)
                assert result.is_error is False, (name, result)
            assert [item[0] for item in forwarded] == [name for name, _ in valid]
            assert forwarded[0][1]["initialSnapshot"] == valid_snapshot
            assert forwarded[-1][1]["snapshot"] == valid_snapshot

    asyncio.run(scenario())
