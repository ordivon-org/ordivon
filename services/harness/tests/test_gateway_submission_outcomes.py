"""Submission boundaries. A successful historical job must never satisfy a rejected proposal."""

from __future__ import annotations

from dataclasses import replace
from itertools import product

import pytest
from mcp_types import CallToolResult, TextContent

from ordivon_harness.gateway_execution_port import (
    GatewayExecutionAmbiguous,
    GatewayExecutionError,
    GatewayExecutionPort,
    GatewayExecutionRejected,
    GatewayExecutionRequest,
)
from ordivon_harness.ordivon.tool_errors import ToolBridgeError, ToolBridgeErrorKind


REQUEST = GatewayExecutionRequest('execution.linux', 'public-key', 'ws-original', 'printf', ('changed',))


class Endpoint:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def call_tool(self, name, arguments):
        self.calls.append(name)
        if name != 'execution.submit':
            raise AssertionError('an explicit outcome must stop dispatch')
        arguments['requestId'] = 'adapter-changed-key'
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def failure(conflict, explicit):
    hint = {
        'tool': 'execution.resolve' if conflict else 'capability.describe',
        'contextSource': 'explicit' if explicit else 'route_default',
        'effect': 'read',
        'originalInputs': ['capability', 'requestId'] if conflict else ['capability'],
    }
    return {
        'gatewayOwnerId': 'runtime.linux',
        'gatewayOwnerTool': 'workspace.exec',
        'gatewayRecovery': hint,
        'error': {
            'origin': 'runtime_core', 'commitState': 'not_committed',
            'retryClass': 'never', 'retryable': False, 'message': 'private error detail',
            'code': 'IDEMPOTENCY_CONFLICT' if conflict else 'AUTHORIZATION_DENIED',
            **({} if conflict else {'field': 'execution.executionProfile'}),
        },
    }


def test_bounded_submit_error_matrix():
    counts = {'read': 0, 'rejected': 0, 'ambiguous': 0}
    for conflict, explicit, correct_endpoint, commit, retry, retryable, mutation in product(
        (True, False), (True, False), (True, False),
        ('not_started', 'not_committed', 'committed', 'unknown'),
        ('never', 'reconcile_first'), (True, False),
        ({}, {'tool': 'execution.submit'}, {'effect': 'write'}, {'arguments': {}},
         {'contextSource': 'other'}, {'originalInputs': ['args']}),
    ):
        request = replace(REQUEST, context='contained_local' if explicit else None)
        payload = failure(conflict, explicit)
        payload['gatewayRecovery'].update(mutation)
        payload['error'].update(commitState=commit, retryClass=retry, retryable=retryable)
        if not correct_endpoint:
            payload['gatewayOwnerId'] = 'runtime.harness'
        client = Endpoint((True, payload))
        rejected = correct_endpoint and commit in ('not_started', 'not_committed')
        expected = GatewayExecutionRejected if rejected else GatewayExecutionAmbiguous
        with pytest.raises(expected) as caught:
            GatewayExecutionPort(client).execute(request)
        assert client.calls == ['execution.submit']
        assert 'private error detail' not in str(caught.value)
        counts['rejected' if rejected else 'ambiguous'] += 1
        read = caught.value.recovery_read
        if correct_endpoint and commit == 'not_committed' and retry == 'never' and not retryable and not mutation:
            expected_args = {'capability': 'execution.linux'}
            if conflict:
                expected_args['requestId'] = 'public-key'
            assert read.to_dict() == {
                'tool': 'execution.resolve' if conflict else 'capability.describe',
                'arguments': expected_args, 'effect': 'read',
            }
            counts['read'] += 1
        else:
            assert read is None
    assert counts == {'read': 4, 'rejected': 192, 'ambiguous': 576}


@pytest.mark.parametrize('response', [
    (True, {'content': [{'text': 'error'}]}),
    (False, failure(True, False)),
    (0, {}), (None, {}), (False, []),
    RuntimeError('response lost after admission'),
    TimeoutError('catalog timeout'),
    ValueError('bad input'),
    ToolBridgeError('missing tool', kind=ToolBridgeErrorKind.PROTOCOL_INVALID),
])
def test_invalid_response_or_preflight_error_does_not_resolve_an_old_job(response):
    client = Endpoint(response)
    with pytest.raises(GatewayExecutionError) as caught:
        GatewayExecutionPort(client).execute(REQUEST)
    assert client.calls == ['execution.submit']
    assert caught.value.recovery_read is None


@pytest.mark.parametrize('conflict', [False, True])
def test_real_sdk_error_is_terminal_and_read_is_bound_to_original_inputs(mcp_loopback, conflict):
    from mcp.server import MCPServer

    server = MCPServer('gateway-result')
    calls = []

    @server.tool(name='execution.submit')
    def submit(capability: str, requestId: str, workspaceId: str, executable: str,
               args: list[str], cwdRelative: str) -> CallToolResult:
        calls.append(requestId)
        return CallToolResult(isError=True, structuredContent=failure(conflict, False),
                              content=[TextContent(type='text', text='fixture')])

    with mcp_loopback(server) as client:
        with pytest.raises(GatewayExecutionRejected) as caught:
            GatewayExecutionPort(client).execute(REQUEST)
    assert calls == ['public-key']
    assert caught.value.recovery_read.tool == ('execution.resolve' if conflict else 'capability.describe')


def test_sdk_timeout_only_marks_an_inflight_call(mcp_loopback, monkeypatch):
    from mcp import Client, MCPError
    from mcp.server import MCPServer
    from mcp_types import REQUEST_TIMEOUT
    from ordivon_harness.mcp_http_client import McpToolResponseLost

    server = MCPServer('gateway-timeout')

    @server.tool(name='execution.submit')
    def submit() -> dict:
        raise AssertionError('simulated timeout')

    async def timeout(*args, **kwargs):
        raise MCPError(code=REQUEST_TIMEOUT, message='test timeout')

    with mcp_loopback(server) as client:
        monkeypatch.setattr(Client, 'call_tool', timeout)
        with pytest.raises(McpToolResponseLost):
            client.call_tool('execution.submit', {})
        monkeypatch.setattr(Client, 'list_tools', timeout)
        with pytest.raises((ExceptionGroup, MCPError)) as preflight:
            client.call_tool('execution.submit', {})
        if isinstance(preflight.value, ExceptionGroup):
            assert preflight.value.subgroup(McpToolResponseLost) is None
