"""Native SDK contract: valid byte budgets cross unchanged; invalid budgets never reach the owner."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from mcp import Client
from pydantic import TypeAdapter, ValidationError

from ordivon_host_v2.attention_store import AttentionStore
from ordivon_host_v2.mcp_server import build_server
from ordivon_host_v2.social_store import SocialStore
from ordivon_host_v2.work_store import WorkStore

CASES = (
    ("work.list", WorkStore, "list_works", {}, 16_384, 262_144),
    ("space.get", SocialStore, "get_space", {"spaceRef": "space:fixture"}, 1_048_576, 2_097_152),
    ("space.list", SocialStore, "list_spaces", {}, 16_384, 262_144),
    (
        "space.subject.list",
        SocialStore,
        "list_space_subjects",
        {"spaceRef": "space:fixture"},
        16_384,
        262_144,
    ),
    (
        "space.participation.list",
        SocialStore,
        "list_participations",
        {"spaceRef": "space:fixture"},
        16_384,
        262_144,
    ),
    ("topic.list", SocialStore, "list_topics", {"spaceRef": "space:fixture"}, 16_384, 262_144),
    ("topic.resume", SocialStore, "resume_topic", {"topicRef": "topic:fixture"}, 131_072, 524_288),
    ("message.search", SocialStore, "search_messages", {"query": "fixture"}, 131_072, 524_288),
    (
        "message.relation.list",
        SocialStore,
        "list_message_relations",
        {"messageRef": "message:fixture"},
        16_384,
        262_144,
    ),
    (
        "subscription.list",
        AttentionStore,
        "list_subscriptions",
        {"actorRef": "actor:fixture"},
        16_384,
        262_144,
    ),
    ("attention.get", AttentionStore, "get", {"actorRef": "actor:fixture"}, 16_384, 262_144),
    (
        "attention.delta",
        AttentionStore,
        "delta",
        {"actorRef": "actor:fixture", "afterSequence": 0},
        16_384,
        262_144,
    ),
    (
        "attention.reentry",
        AttentionStore,
        "reentry",
        {"actorRef": "actor:fixture"},
        16_384,
        262_144,
    ),
)


def test_native_sdk_exposes_and_enforces_all_pagination_budgets():
    async def scenario():
        async with Client(
            build_server("postgresql://unused.invalid"), raise_exceptions=False
        ) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert {
                name
                for name, t in tools.items()
                if "maxBytes" in t.input_schema.get("properties", {})
            } == {case[0] for case in CASES}
            for name, owner, method, args, minimum, default in CASES:
                field = tools[name].input_schema["properties"]["maxBytes"]
                assert (field["minimum"], field["maximum"], field["default"]) == (
                    minimum,
                    4_194_304,
                    default,
                ), name
                calls = []

                def witness(*_args, **kwargs):
                    calls.append(kwargs["max_bytes"])
                    raise RuntimeError("owner reached; DB deliberately not opened")

                with patch.object(owner, method, witness):
                    for invalid in (minimum - 1, 4_194_305, True, False, float(minimum), str(minimum), None):
                        result = await client.call_tool(name, {**args, "maxBytes": invalid})
                        assert result.is_error and not calls, (name, invalid, calls)
                    for valid in (minimum, minimum + 1, 4_194_303, 4_194_304, None):
                        payload = args if valid is None else {**args, "maxBytes": valid}
                        await client.call_tool(name, payload)
                        assert calls == [default if valid is None else valid], (name, calls)
                        assert type(calls.pop()) is int

    asyncio.run(scenario())


def test_native_sdk_exposes_and_enforces_all_pagination_item_limits():
    small = {"work.list", "space.list", "message.search"}

    async def scenario():
        async with Client(
            build_server("postgresql://unused.invalid"), raise_exceptions=False
        ) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            count = 0
            for name, owner, method, args, _minimum, _default in CASES:
                fields = (
                    (
                        ("participantLimit", "participant_limit", 200),
                        ("topicLimit", "topic_limit", 200),
                    )
                    if name == "space.get"
                    else (("limit", "limit", 200 if name in small else 500),)
                )
                for field, key, maximum in fields:
                    count += 1
                    spec = tools[name].input_schema["properties"][field]
                    assert (spec["minimum"], spec["maximum"]) == (1, maximum), name
                    calls = []

                    def witness(*_args, **kwargs):
                        calls.append(kwargs[key])
                        raise RuntimeError("owner reached; DB deliberately not opened")

                    with patch.object(owner, method, witness):
                        for invalid in (0, maximum + 1, True, 1.0, "1"):
                            result = await client.call_tool(name, {**args, field: invalid})
                            assert result.is_error and not calls, (name, invalid, calls)
                        for valid in (1, maximum, None):
                            payload = args if valid is None else {**args, field: valid}
                            await client.call_tool(name, payload)
                            assert calls == [spec["default"] if valid is None else valid]
                            assert type(calls.pop()) is int
            assert count == 14

    asyncio.run(scenario())


@given(value=st.one_of(
    st.integers(min_value=-4_194_304, max_value=8_388_608),
    st.floats(),
    st.text(max_size=16),
    st.booleans(),
    st.none(),
))
@settings(max_examples=128, derandomize=True, deadline=None)
def test_collection_budget_wire_refines_owner_domain(value):
    from ordivon_host_v2.collection_pagination import validate_max_bytes
    from ordivon_host_v2.wire_common import (
        HostCollectionBytes,
        HostMessageCollectionBytes,
        HostSpaceBytes,
    )

    for annotation, minimum in (
        (HostCollectionBytes, 16_384),
        (HostMessageCollectionBytes, 131_072),
        (HostSpaceBytes, 1_048_576),
    ):
        adapter = TypeAdapter(annotation)
        try:
            validate_max_bytes(value, minimum=minimum)
        except ValueError:
            with pytest.raises(ValidationError):
                adapter.validate_python(value)
        else:
            actual = adapter.validate_python(value)
            assert type(actual) is int and actual == value
