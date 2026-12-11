from __future__ import annotations

import asyncio

import pytest
from mcp import Client

from ordivon_gateway.logic.owner_protocol import OwnerCallError
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.owner_error_decode import extract_owner_tool_error
from ordivon_gateway.transport.owner_error_projection import owner_error_result


def _host_error(**overrides):
    data = {
        "kind": "ordivon.host-domain-error",
        "schemaVersion": 1,
        "code": "CONFLICT",
        "reason": "topic_resume_cursor_ahead",
        "retryable": False,
        "resourceKind": "topic",
        "requestedAfterSequence": 100000000,
        "observedTopicHighSequence": 30362,
        "suggestedAction": "reread-topic-horizon-and-check-cursor-domain",
        "evidenceBoundary": "same-transaction-topic-message-horizon",
        "detail": "PRIVATE_OWNER_DETAIL_DO_NOT_PROJECT",
    }
    data.update(overrides)
    return data


def test_host_typed_error_visible_without_raw_detail():
    payload = _host_error()
    exc = OwnerCallError(
        "owner tool returned error: host/topic.resume",
        owner_id="host",
        tool_name="topic.resume",
        error=payload,
    )
    result = owner_error_result(exc)
    message = result.content[0].text
    assert "reason=topic_resume_cursor_ahead" in message
    assert "observedTopicHighSequence=30362" in message
    assert "requestedAfterSequence=100000000" in message
    assert "PRIVATE_OWNER_DETAIL" not in message
    assert result.structured_content["error"] == payload
    assert result.is_error is True


def test_host_domain_unknown_string_is_not_exposed():
    exc = OwnerCallError(
        "safe generic",
        owner_id="host",
        tool_name="topic.resume",
        error=_host_error(reason="SECRET Value"),
    )
    message = owner_error_result(exc).content[0].text
    assert "SECRET" not in message
    assert message == "safe generic"


def test_unvalidated_upstream_does_not_gain_public_error_authority():
    exc = OwnerCallError(
        "safe generic",
        owner_id="runtime.linux",
        error=_host_error(reason="topic_resume_cursor_ahead"),
    )
    assert owner_error_result(exc).content[0].text == "safe generic"
    exc = OwnerCallError("safe generic", owner_id="host", error=_host_error(schemaVersion=True))
    assert owner_error_result(exc).content[0].text == "safe generic"


def _runtime_admission_error(**overrides):
    return {
        "code": "DEPLOYMENT_IN_PROGRESS",
        "origin": "runtime_core",
        "message": "PRIVATE_OWNER_DETAIL_DO_NOT_PROJECT",
        "commitState": "not_started",
        "retryClass": "safe_same_request",
        "retryable": True,
        "retryAfterMs": 1000,
        **overrides,
    }


@pytest.mark.parametrize(
    "overrides, expected_calls",
    [
        ({}, 4),
        ({"commitState": "unknown"}, 1),
        ({"commitState": "committed"}, 1),
        ({"retryClass": "reconcile_first"}, 1),
        ({"code": "AUTHORIZATION_DENIED"}, 1),
    ],
)
def test_native_refusal_crosses_real_gateway_mcp_with_qualified_same_request_bound(
    overrides,
    expected_calls,
):
    # This is an isolated transport reproduction of a real native refusal,
    # not an injected production deployment or a new execution permission.
    import json
    from types import SimpleNamespace

    original = _runtime_admission_error(**overrides)
    decoded = extract_owner_tool_error(
        SimpleNamespace(
            structured_content=None, content=[SimpleNamespace(text=json.dumps({"error": original}))]
        ),
        owner_id="runtime.linux",
        tool_name="workspace.exec",
    )
    assert decoded == original

    class Owner:
        def __init__(self):
            self.calls = []

        def is_configured(self, owner_id):
            return owner_id == "runtime.linux"

        async def call_tool(self, owner_id, tool_name, arguments):
            self.calls.append((owner_id, tool_name, arguments))
            raise OwnerCallError(
                "safe generic", owner_id=owner_id, tool_name=tool_name, error=decoded
            )

    async def run():
        owner = Owner()
        async with Client(build_server(GatewayService(owner)), raise_exceptions=False) as client:
            result = await client.call_tool(
                "execution.submit",
                {
                    "capability": "execution.linux",
                    "requestId": "maze-original-request",
                    "workspaceId": "ws-fixture",
                    "executable": "/usr/bin/true",
                    "args": [],
                    "context": "trusted_local",
                },
            )
            assert result.is_error is True
            assert result.structured_content["error"] == original
            visible = result.content[0].text
            if expected_calls == 4:
                assert "code=DEPLOYMENT_IN_PROGRESS" in visible
                assert "commitState=not_started" in visible and "retryAfterMs=1000" in visible
                assert "resolve-original-request-and-observe-blocker" in visible
            else:
                assert visible == "safe generic"
            assert "PRIVATE_OWNER_DETAIL" not in visible
            assert len(owner.calls) == expected_calls
            assert owner.calls[0][2]["clientRequestId"] == "maze-original-request"
            assert all(call == owner.calls[0] for call in owner.calls)

    asyncio.run(run())


@pytest.mark.parametrize(
    "owner,tool,overrides",
    [
        ("host", "workspace.exec", {}),
        ("runtime.linux", "artifact.read", {}),
        ("runtime.linux", "workspace.exec", {"commitState": "unknown"}),
        ("runtime.linux", "workspace.exec", {"commitState": "committed"}),
        ("runtime.linux", "workspace.exec", {"retryClass": "reconcile_first"}),
        ("runtime.linux", "workspace.exec", {"retryable": 1}),
        ("runtime.linux", "workspace.exec", {"retryAfterMs": True}),
        ("runtime.linux", "workspace.exec", {"code": "AUTHORIZATION_DENIED"}),
    ],
)
def test_only_exact_native_temporary_refusal_gets_recovery_text(owner, tool, overrides):
    error = _runtime_admission_error(**overrides)
    result = owner_error_result(
        OwnerCallError("safe generic", owner_id=owner, tool_name=tool, error=error)
    )
    assert result.is_error is True
    assert result.content[0].text == "safe generic"
