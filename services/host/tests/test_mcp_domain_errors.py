from __future__ import annotations

import asyncio
import json

import pytest
from mcp import Client
from psycopg_pool import PoolClosed, PoolTimeout, TooManyRequests

from ordivon_host_v2.errors import (
    ActorRefNotFound,
    ConflictError,
    InvalidArgumentError,
    WorkNotFound,
)
from ordivon_host_v2.mcp_server import build_server
from ordivon_host_v2.social_errors import MessageNotFound, SpaceNotFound, TopicNotFound
from ordivon_host_v2.work_store import WorkStore


def _error_text(result) -> str:
    return "".join(getattr(item, "text", "") for item in result.content)


def _domain_payload(result) -> dict[str, object]:
    text = _error_text(result)
    prefix = "Error executing tool "
    assert text.startswith(prefix), text
    marker = text.find(": ")
    assert marker > 0, text
    return json.loads(text[marker + 2 :])


@pytest.mark.parametrize("bad_limit", [True, False, 1.0, 2.0, "1", 0, -1, 201])
def test_mcp_work_list_limit_must_not_coerce_numeric_aliases(
    monkeypatch, bad_limit
) -> None:
    """Preserve the Host input type before FastMCP can normalize it to int."""
    called = []

    def forbidden(*args, **kwargs):
        called.append((args, kwargs))
        raise AssertionError("invalid MCP limit must not enter Host WorkStore")

    monkeypatch.setattr(WorkStore, "list_works", forbidden)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/host"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.list", {"limit": bad_limit})
            assert result.is_error is True
            assert not called, "MCP accepted or coerced an invalid numeric alias"

    asyncio.run(scenario())


def test_mcp_work_list_legal_integer_preserves_native_owner_input(monkeypatch) -> None:
    observed = []

    def witness(self, **kwargs):
        observed.append(kwargs["limit"])
        return {
            "schemaVersion": 1,
            "kind": "ordivon.host-work-list",
            "works": [],
            "hasMore": False,
            "nextCursor": None,
            "rankingApplied": False,
            "truthBoundary": "Host point-in-time Work inventory only",
        }

    monkeypatch.setattr(WorkStore, "list_works", witness)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/host"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.list", {"limit": 200})
            assert result.is_error is False
            assert observed == [200]

    asyncio.run(scenario())


def test_work_not_found_is_expected_typed_tool_error(monkeypatch) -> None:
    def missing(self, work_ref, revision=None):
        _ = self, revision
        raise WorkNotFound(work_ref)

    monkeypatch.setattr(WorkStore, "get_work", missing)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:missing"})
            assert result.is_error is True
            payload = _domain_payload(result)
            assert payload == {
                "code": "NOT_FOUND",
                "kind": "ordivon.host-domain-error",
                "resourceKind": "work",
                "resourceRef": "work:missing",
                "retryable": False,
                "schemaVersion": 1,
                "suggestedAction": "discover-before-create",
            }

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("error", "kind", "lookup"),
    [
        (ActorRefNotFound, "actor", None),
        (SpaceNotFound, "space", "space.list"),
        (TopicNotFound, "topic", "topic.list"),
        (MessageNotFound, "message", "message.search"),
    ],
)
def test_missing_reference_discovery_matches_mcp_catalog(monkeypatch, error, kind, lookup):
    ref = f"{kind}:missing"

    def missing(*args, **kwargs):
        raise error(ref)

    monkeypatch.setattr(WorkStore, "get_work", missing)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:missing"})
            assert result.is_error
            payload = _domain_payload(result)
            assert payload["code"] == "NOT_FOUND" and payload["retryable"] is False
            assert (payload["resourceKind"], payload["resourceRef"]) == (kind, ref)
            assert "nextAction" not in payload
            if lookup is None:
                assert payload["suggestedAction"] == "verify-actor-reference"
                assert "discovery" not in payload
                return
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert payload["suggestedAction"] == "discover-reference"
            assert payload["discovery"] == {
                "tool": lookup,
                "effect": "read",
                "requiredInputs": tools[lookup].input_schema.get("required", []),
            }

    asyncio.run(scenario())


def test_conflict_is_expected_typed_tool_error(monkeypatch) -> None:
    def conflict(self, work_ref, **kwargs):
        _ = self, work_ref, kwargs
        raise ConflictError("expected revision 6, current revision is 7")

    monkeypatch.setattr(WorkStore, "commit_snapshot", conflict)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool(
                "work.snapshot.commit",
                {
                    "workRef": "work:conflict",
                    "expectedRevision": 6,
                    "snapshot": {
                        "objective": "preserve semantic continuity",
                        "frontier": "r6",
                        "established": [],
                        "unresolved": [],
                        "rejected": [],
                        "constraints": [],
                        "nextActions": [],
                        "referenceRefs": [],
                    },
                    "actorRef": "actor:agent:test",
                },
            )
            assert result.is_error is True
            payload = _domain_payload(result)
            assert payload["code"] == "CONFLICT"
            assert payload["detail"] == "expected revision 6, current revision is 7"
            assert payload["suggestedAction"] == "reread-current-state-and-reconcile"

    asyncio.run(scenario())


def test_model_validation_is_expected_invalid_argument_without_store_call(monkeypatch) -> None:
    called = False

    def forbidden(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("store must not be called for invalid model input")

    from ordivon_host_v2.social_store import SocialStore

    monkeypatch.setattr(SocialStore, "create_space", forbidden)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool(
                "space.create",
                {
                    "spaceRef": "space:valid",
                    "purpose": "test validation",
                    "actorRef": "x",
                },
            )
            assert result.is_error is True
            payload = _domain_payload(result)
            assert payload["code"] == "INVALID_ARGUMENT"
            assert payload["suggestedAction"] == "correct-request"
            assert called is False

    asyncio.run(scenario())


def test_explicit_invalid_argument_is_typed_and_actionable(monkeypatch) -> None:
    def invalid(self, work_ref, revision=None):
        _ = self, work_ref, revision
        raise InvalidArgumentError("caller-owned field is invalid")

    monkeypatch.setattr(WorkStore, "get_work", invalid)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:invalid"})
            assert result.is_error is True
            assert _domain_payload(result) == {
                "code": "INVALID_ARGUMENT",
                "detail": "caller-owned field is invalid",
                "kind": "ordivon.host-domain-error",
                "retryable": False,
                "schemaVersion": 1,
                "suggestedAction": "correct-request",
            }

    asyncio.run(scenario())


def test_unexpected_value_error_remains_generic_crash(monkeypatch) -> None:
    secret = "INTERNAL_SENTINEL private-invariant-detail"

    def crash(self, work_ref, revision=None):
        _ = self, work_ref, revision
        raise ValueError(secret)

    monkeypatch.setattr(WorkStore, "get_work", crash)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:value-error"})
            assert result.is_error is True
            text = _error_text(result)
            assert text == "Error executing tool work.get"
            assert secret not in text

    asyncio.run(scenario())


def test_unexpected_internal_failure_remains_generic_crash(monkeypatch) -> None:
    def crash(self, work_ref, revision=None):
        _ = self, work_ref, revision
        raise RuntimeError("sensitive internal detail")

    monkeypatch.setattr(WorkStore, "get_work", crash)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:boom"})
            assert result.is_error is True
            text = _error_text(result)
            assert text == "Error executing tool work.get"
            assert "sensitive internal detail" not in text

    asyncio.run(scenario())

@pytest.mark.parametrize(
    ("exception_type", "code"),
    [(PoolTimeout, "DEADLINE_EXCEEDED"), (TooManyRequests, "RESOURCE_EXHAUSTED")],
)
def test_pool_checkout_rejection_is_retryable_without_leaking_infrastructure(
    monkeypatch, exception_type, code
) -> None:
    secret = "postgresql://internal_user:do-not-disclose@private.internal/host"

    def not_admitted(self, work_ref, revision=None):
        _ = self, work_ref, revision
        raise exception_type("private upstream: " + secret)

    monkeypatch.setattr(WorkStore, "get_work", not_admitted)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:checkout"})
            assert result.is_error is True
            payload = _domain_payload(result)
            assert payload == {
                "code": code,
                "kind": "ordivon.host-domain-error",
                "retryable": True,
                "schemaVersion": 1,
                "suggestedAction": "retry-with-bounded-backoff",
            }
            assert secret not in _error_text(result)

    asyncio.run(scenario())


def test_closed_pool_is_not_misclassified_as_retryable_capacity_rejection(
    monkeypatch,
) -> None:
    def closed(self, work_ref, revision=None):
        _ = self, work_ref, revision
        raise PoolClosed("internal pool shutdown")

    monkeypatch.setattr(WorkStore, "get_work", closed)

    async def scenario() -> None:
        async with Client(
            build_server("postgresql://unused.invalid/unused"), raise_exceptions=False
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:closed"})
            assert result.is_error is True
            assert _error_text(result) == "Error executing tool work.get"

    asyncio.run(scenario())
