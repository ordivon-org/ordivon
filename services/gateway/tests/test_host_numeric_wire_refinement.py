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
        (
            "message.post",
            "expectedTopicChangeSequence",
            {
                "messageRef": "message:fixture",
                "spaceRef": "space:fixture",
                "topicRef": "topic:fixture",
                "authorActorRef": "actor:fixture",
                "body": "test",
                "recordedAtMs": 0,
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
            maximum = (
                (1 << 63) - 1
                if name == "message.search"
                else SAFE - 1
                if name == "work.snapshot.commit"
                else SAFE
            )
            minimum = (
                1
                if name.startswith("work.")
                or name == "message.search"
                or field == "expectedTopicChangeSequence"
                else 0
            )
            for value in (True, False, 1.0, 1.5, "1", minimum - 1, maximum + 1):
                result = await client.call_tool(name, {**base, field: value})
                assert result.is_error, (name, value, result)
                assert not owner.calls, (name, value, owner.calls)
            assert spec.get("type") == "integer"
            assert (spec.get("minimum"), spec.get("maximum")) == (minimum, maximum)
            valid = {minimum, minimum + 1, maximum - 1, maximum}
            if name == "message.search":
                valid.update((SAFE + 1, SAFE + 2))
            for value in sorted(valid):
                result = await client.call_tool(name, {**base, field: value})
                assert not result.is_error, (name, value, result)
                owner_id, forwarded_name, args = owner.calls.pop()
                assert owner_id == "host" and forwarded_name == name
                assert type(args[field]) is int and args[field] == value
            assert not owner.calls

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "name,field,other",
    [
        ("attention.delta", "actorRef", "topicRef"),
        ("attention.reentry", "actorRef", "topicRef"),
        ("topic.resume", "topicRef", "actorRef"),
    ],
)
def test_native_sdk_scoped_cursor_preserves_owner_binding(name, field, other):
    from jsonschema import Draft202012Validator

    async def scenario():
        owner = WitnessOwner()
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            schema = tools[name].input_schema
            validator = Draft202012Validator(schema)
            base = {field: f"{field.removesuffix('Ref')}:fixture"}
            cursor = {**base, "afterSequence": 1}
            for position in (0, 1, SAFE // 2, SAFE - 1, SAFE):
                for value in (position, {**base, "afterSequence": position}):
                    payload = {**base, "afterSequence": value}
                    assert validator.is_valid(payload)
                    result = await client.call_tool(name, payload)
                    assert not result.is_error and len(owner.calls) == 1, (name, value)
                    owner_id, forwarded, arguments = owner.calls.pop()
                    assert (owner_id, forwarded) == ("host", name)
                    assert arguments[field] == base[field]
                    actual = arguments["afterSequence"]
                    assert actual == value and type(actual) is type(value)
                    assert type(actual if type(actual) is int else actual["afterSequence"]) is int
            invalid = [
                {other: "foreign:fixture", "afterSequence": 1},
                {**cursor, "extra": 1},
                base,
                {"afterSequence": 1},
                *(
                    {**base, "afterSequence": bad}
                    for bad in (True, False, -1, SAFE + 1, "1", 1.5, None)
                ),
            ]
            for bad in invalid:
                payload = {**base, "afterSequence": bad}
                assert not validator.is_valid(payload)
                assert (await client.call_tool(name, payload)).is_error
            # JSON Schema treats 1.0 as integral; Host wire requires an exact int.
            integral_float = {**base, "afterSequence": {**cursor, "afterSequence": 1.0}}
            assert (await client.call_tool(name, integral_float)).is_error
            assert not owner.calls
            # A structurally valid but differently scoped cursor is not
            # normalized or used as a new resource selector by the Gateway.
            owner.rejection = {
                "schemaVersion": 1,
                "kind": "ordivon.host-domain-error",
                "code": "INVALID_ARGUMENT",
                "reason": "cursor_scope_mismatch",
                "field": field,
                "retryable": False,
            }
            mismatched = {**cursor, field: "other:fixture"}
            result = await client.call_tool(name, {**base, "afterSequence": mismatched})
            assert result.is_error
            assert result.structured_content["error"] == owner.rejection
            _, forwarded, arguments = owner.calls.pop()
            assert forwarded == name
            assert arguments[field] == base[field]
            assert arguments["afterSequence"] == mismatched
            assert not owner.calls

    asyncio.run(scenario())
