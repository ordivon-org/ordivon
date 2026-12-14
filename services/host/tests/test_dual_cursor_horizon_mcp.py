"""MCP negative control: a Topic cursor from another sequence domain is not an empty page."""

from __future__ import annotations

import asyncio
import json

from jsonschema import Draft202012Validator
from mcp import Client

from ordivon_host_v2.attention_reentry import project_reentry
from ordivon_host_v2.mcp_domain_errors import _domain_error_payload
from ordivon_host_v2.mcp_server import build_server
from ordivon_host_v2.social_errors import TopicResumeCursorAhead
from ordivon_host_v2.social_store import SocialStore


def test_invalid_topic_resume_cursor_has_actionable_host_proof() -> None:
    exc = TopicResumeCursorAhead("topic:source", 123, 7)
    payload = _domain_error_payload(exc)
    assert payload == {
        "schemaVersion": 1,
        "kind": "ordivon.host-domain-error",
        "retryable": False,
        "code": "CONFLICT",
        "detail": "topic resume cursor 123 exceeds topic message high 7",
        "reason": "topic_resume_cursor_ahead",
        "resourceKind": "topic",
        "resourceRef": "topic:source",
        "requestedAfterSequence": 123,
        "observedTopicHighSequence": 7,
        "evidenceBoundary": "same-transaction-topic-message-horizon",
        "suggestedAction": "reread-topic-horizon-and-check-cursor-domain",
        "nextAction": {
            "action": "topic.resume",
            "effect": "read",
            "purpose": "navigation_readback",
            "advancesConsumption": False,
            "arguments": {
                "topicRef": "topic:source",
                "afterSequence": {"topicRef": "topic:source", "afterSequence": 0},
                "limit": 1,
                "maxBytes": 131_072,
            },
        },
    }


def test_native_mcp_preserves_conflict_class_and_never_claims_no_messages(monkeypatch) -> None:
    def wrong(self, topic_ref, *, after_sequence=0, **kwargs):
        _ = self, kwargs
        raise TopicResumeCursorAhead(topic_ref, after_sequence, 7)

    monkeypatch.setattr(SocialStore, "resume_topic", wrong)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/host"), raise_exceptions=False
        ) as client:
            result = await client.call_tool(
                "topic.resume", {"topicRef": "topic:source", "afterSequence": 123}
            )
            assert result.is_error is True
            wire = "".join(getattr(item, "text", "") for item in result.content)
            assert wire.startswith("Error executing tool topic.resume: ")
            payload = json.loads(wire.split(": ", 1)[1])
            assert payload["code"] == "CONFLICT"
            assert payload["reason"] == "topic_resume_cursor_ahead"
            assert payload["requestedAfterSequence"] == 123
            assert payload["observedTopicHighSequence"] == 7
            assert payload["retryable"] is False
            assert result.structured_content is not None
            assert result.structured_content["error"] == payload
            tool = next(t for t in (await client.list_tools()).tools if t.name == "topic.resume")
            Draft202012Validator(tool.input_schema).validate(payload["nextAction"]["arguments"])
            assert payload["nextAction"]["effect"] == "read"

    asyncio.run(scenario())


def test_reentry_sdk_rejects_unbound_or_cross_domain_navigation() -> None:
    async def schemas():
        async with Client(build_server("postgresql://unused.invalid/host")) as client:
            return {t.name: t.output_schema for t in (await client.list_tools()).tools}

    tools = asyncio.run(schemas())
    reentry = tools["attention.reentry"]
    resume = tools["topic.resume"]
    # The SDK must preserve two coordinate types without descriptions or examples.
    change = reentry["properties"]["nextAfterSequence"]["$ref"]
    message = resume["properties"]["nextAfterSequence"]["$ref"]
    assert change != message
    group = reentry["$defs"]["TopicNavigation"]["properties"]
    assert group["resumeAfterSequence"]["$ref"] == message
    assert group["latestChangeSequence"]["$ref"] == change
    assert reentry["$defs"][message.split("/")[-1]] == resume["$defs"][message.split("/")[-1]]
    validate = Draft202012Validator(reentry).is_valid
    events = [
        dict(navigationKind=k, navigationRef=f"{k}:r", eventKind="created",
             changeSequence=i, reasons=["direct"])
        for i, k in enumerate(("topic", "work", "space", "subject"), 1)
    ]
    page = project_reentry(
        dict(actorRef="actor:reader", afterSequence=0, events=events, snapshotHighSequence=7,
             hasMore=False, nextAfterSequence=7),
        cursors={"topic:r": 1}, max_bytes=65536,
    )
    assert validate(page)
    topic, *others = page["items"]
    # A legal number for one branch does not create a Topic continuation on another.
    for other in others:
        assert not validate({**page, "items": [topic, {**other, "resumeAfterSequence": 1}]})
    for key in ("resumeAfterSequence", "navigationRef"):
        assert not validate({**page, "items": [{k: v for k, v in topic.items() if k != key}]})
    for mutation in (
        {"resumeAfterSequence": True}, {"resumeAfterSequence": 2**53},
        {"latestChangeSequence": -1}, {"navigationKind": "unknown"},
    ):
        assert not validate({**page, "items": [{**topic, **mutation}]})


def test_continuations_are_exact_read_inputs_after_natural_language_erasure() -> None:
    def erase(schema):
        if isinstance(schema, list):
            return [erase(value) for value in schema]
        if isinstance(schema, dict):
            return {k: erase(v) for k, v in schema.items()
                    if k not in {"description", "title", "examples"}}
        return schema

    async def schemas():
        async with Client(build_server("postgresql://unused.invalid/host")) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    tools = asyncio.run(schemas())
    actor = {"actorRef": "actor:a", "afterSequence": 1}
    topic = {"topicRef": "topic:t", "afterSequence": 1}
    for action, cursor, wrong in (("attention.delta", actor, topic),
                                  ("attention.reentry", actor, topic),
                                  ("topic.resume", topic, actor)):
        source = erase(tools[action].output_schema)
        target = erase(tools[action].input_schema)
        check = Draft202012Validator(target).is_valid
        assert check(cursor)
        assert check({**cursor, "afterSequence": cursor})
        assert not check({**cursor, "afterSequence": wrong})
        assert not check({**cursor, "afterSequence": {**cursor, "payload": "not a page"}})
        for invalid in (True, -1, 2**53, "1"):
            assert not check({**cursor, "afterSequence": invalid})
            assert not check({**cursor, "afterSequence": {**cursor, "afterSequence": invalid}})
        assert "nextCursor" in source["required"]
        key = source["properties"]["nextCursor"]["$ref"].split("/")[-1]
        assert source["$defs"][key] == target["$defs"][key]


def test_scope_conflicts_rejected_before_store_and_ack_never_accepts_a_page():
    actor = {"actorRef": "actor:a", "afterSequence": 1}
    topic = {"topicRef": "topic:t", "afterSequence": 1}

    async def scenario():
        async with Client(
            build_server("postgresql://unused.invalid/host"), raise_exceptions=False
        ) as client:
            for tool, ref, cursor in (
                ("topic.resume", "topicRef", topic),
                ("attention.delta", "actorRef", actor),
                ("attention.reentry", "actorRef", actor),
            ):
                wrong = await client.call_tool(tool, {ref: "other", "afterSequence": cursor})
                assert wrong.is_error
                assert wrong.structured_content["error"]["reason"] == "cursor_scope_mismatch"
                assert wrong.structured_content["error"]["field"] == ref
                for bad in (True, "1", 1.0, -1, 2**53):
                    result = await client.call_tool(tool, {
                        ref: cursor[ref], "afterSequence": {**cursor, "afterSequence": bad}
                    })
                    assert result.is_error
            for tool, args in (
                ("attention.ack", {"actorRef": "actor:a", "cursor": actor}),
                ("topic.cursor.ack", {"actorRef": "actor:a", "topicRef": "topic:t", "cursor": topic}),
            ):
                assert (await client.call_tool(tool, args)).is_error

    asyncio.run(scenario())
