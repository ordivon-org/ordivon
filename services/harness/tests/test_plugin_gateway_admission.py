from __future__ import annotations
import tempfile
import pytest
from ordivon_harness.agent_run import HarnessAgentRun
from tests.pg_test_support import FakeNativeWorkspaceClaimRegistry
from ordivon_harness.ordivon.model import (
    AgentToolCall,
)
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from ordivon_harness.plugin_gateway_effect import (
    GatewayMcpRuntimeAdapter,
)
from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.runtime_port import (
    HarnessRuntimeClientError,
)

from tests.plugin_gateway_fixtures import (
    FixedClock,
    GatewayExecutionFixture,
    _adapter,
    _contract,
    _factory,
)


def test_effect_gateway_factory_rejects_duplicate_required_tool_names() -> None:
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    class DuplicateRequired(GatewayExecutionFixture):
        def list_tools(self):
            tools = super().list_tools()
            duplicate = dict(tools[0])
            duplicate["inputSchema"] = {"type": "object", "maxProperties": 0}
            return (*tools, duplicate)

    with pytest.raises(ToolBridgeError, match="duplicate"):
        _factory(DuplicateRequired())


def test_effect_gateway_runtime_validation_rejects_duplicate_required_tool_names(
    pg_schema,
) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    class DuplicateAfterAdmission(GatewayExecutionFixture):
        def __init__(self):
            super().__init__()
            self.duplicated = False

        def list_tools(self):
            tools = super().list_tools()
            if self.duplicated:
                return (*tools, dict(tools[-1]))
            return tools

    client = DuplicateAfterAdmission()
    factory = _factory(client)
    contract = _contract(factory)
    clock = FixedClock()
    HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        contract,
        lambda _: _adapter(),
        tool_bridge_factory=factory,
        clock_ms=clock,
        monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        bridge = factory.build(contract, continuity)
        bridge.validate_runtime_catalog()
        client.duplicated = True
        with pytest.raises(ToolBridgeError, match="duplicate"):
            bridge.validate_runtime_catalog()


def test_effect_gateway_rejects_tool_schema_drift_after_run_preflight_before_intent(
    pg_schema,
) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    class MutatedAfterLoopCheck(GatewayExecutionFixture):
        def __init__(self):
            super().__init__()
            self.list_calls = 0

        def list_tools(self):
            self.list_calls += 1
            tools = list(super().list_tools())
            if self.list_calls >= 3:
                tools[0]["inputSchema"] = {"type": "object", "maxProperties": 0}
            return tuple(tools)

    client = MutatedAfterLoopCheck()
    factory = _factory(client)
    clock = FixedClock()
    run = HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        _contract(factory),
        lambda _: _adapter(),
        tool_bridge_factory=factory,
        clock_ms=clock,
        monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    result = run.run(())
    assert result.loop_result.stop_code.value == "invalid_tool_call", (
        result.loop_result.stop_code.value,
        [e.payload for e in result.loop_result.trace.events if e.kind == "run_stopped"],
    )
    assert client.list_calls >= 3
    assert client.calls == []
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
        # A stale MCP schema is rejected before any prepared durable effect.
        with pytest.raises(KeyError, match="no current Tool Step"):
            continuity.load_current_tool_step()


def test_effect_gateway_catalog_transport_loss_before_intent_is_typed_and_non_dispatching(
    pg_schema,
) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    class ListTransportLoss(GatewayExecutionFixture):
        def __init__(self):
            super().__init__()
            self.catalog_reads = 0

        def list_tools(self):
            self.catalog_reads += 1
            if self.catalog_reads >= 3:
                raise ConnectionError("MCP catalog session lost before ToolStep intent")
            return super().list_tools()

    client = ListTransportLoss()
    factory = _factory(client)
    clock = FixedClock()
    run = HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        _contract(factory),
        lambda _: _adapter(),
        tool_bridge_factory=factory,
        clock_ms=clock,
        monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    result = run.run(())
    assert result.loop_result.stop_code.value == "invalid_tool_call", (
        result.loop_result.stop_code.value,
        client.catalog_reads,
        [e.payload for e in result.loop_result.trace.events if e.kind == "run_stopped"],
    )
    assert client.catalog_reads >= 3
    assert client.calls == []
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
        with pytest.raises(KeyError, match="no current Tool Step"):
            continuity.load_current_tool_step()


def test_effect_gateway_real_mcp_http_schema_drift_before_pg_intent_never_dispatches(
    pg_schema,
) -> None:
    """SDK-native Streamable HTTP tool catalog changes between two real Run stages."""
    native_claims = FakeNativeWorkspaceClaimRegistry()
    import asyncio
    import socket
    import threading
    import time

    import uvicorn
    from mcp import types
    from mcp.server import MCPServer

    from ordivon_harness.mcp_http_client import LoopbackMcpEndpoint, OfficialMcpClient

    owner = MCPServer("h2-native-gateway-mcp-catalog-drift")
    tool_names = ("execution.submit", "execution.get", "execution.resolve", "execution.cancel")

    for tool_name in tool_names:

        @owner.tool(name=tool_name)
        def owner_execution_tool(arguments: dict | None = None) -> dict[str, str]:
            return {"owner": "simulation", "requested": str(arguments)}

    listing_count = [0]
    dispatched = []

    async def list_current_tools(context, params: types.PaginatedRequestParams):
        listing_count[0] += 1
        all_tools = list(await owner.list_tools())
        assert {tool.name for tool in all_tools} == set(tool_names)
        if listing_count[0] >= 3:
            all_tools = [
                tool.model_copy(update={"input_schema": {"type": "object", "maxProperties": 0}})
                if tool.name == "execution.submit"
                else tool
                for tool in all_tools
            ]
        return types.ListToolsResult(tools=all_tools)

    async def call_never_expected(context, params: types.CallToolRequestParams):
        dispatched.append(params.name)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text="unexpected owner call")],
            structured_content={"unexpected": True},
        )

    owner._lowlevel_server.add_request_handler(
        "tools/list", types.PaginatedRequestParams, list_current_tools
    )
    owner._lowlevel_server.add_request_handler(
        "tools/call", types.CallToolRequestParams, call_never_expected
    )
    app = owner.streamable_http_app(stateless_http=True, json_response=True)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", log_level="error"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    port = sock.getsockname()[1]
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        # Real local transport is distinct from the canonical Plugin's
        # externally declared HTTPS endpoint. This fixture does not authorize
        # Runtime physical execution or use a production Gateway.
        client = OfficialMcpClient(LoopbackMcpEndpoint(f"http://127.0.0.1:{port}/mcp"))
        factory = _factory(client)
        clock = FixedClock()
        run = HarnessAgentRun.create(
            pg_schema[0],
            pg_schema[1],
            _contract(factory),
            lambda _: _adapter(),
            tool_bridge_factory=factory,
            clock_ms=clock,
            monotonic_ms=clock,
            workspace_claim_client=native_claims,
        )
        result = run.run(())
        assert listing_count[0] >= 3
        assert result.loop_result.stop_code.value == "invalid_tool_call", (
            result.loop_result.stop_code.value,
            [e.payload for e in result.loop_result.trace.events if e.kind == "run_stopped"],
        )
        assert dispatched == []
        with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
            continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
            with pytest.raises(KeyError, match="no current Tool Step"):
                continuity.load_current_tool_step()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        assert not thread.is_alive()


@pytest.mark.parametrize("field", ("stdoutLimitBytes", "stderrLimitBytes"))
@pytest.mark.parametrize("invalid", (True, 0, -1, 1.0, "262144"))
def test_gateway_adapter_refuses_non_integer_native_output_caps_before_owner_call(
    field: str, invalid: object
) -> None:
    """An invalid caller output bound must not be silently defaulted."""
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    execution = {
        "workspaceId": "ws-plugin-h2",
        "foreignReferences": [],
        "executable": "/usr/bin/rg",
        "args": ["needle"],
        "cwdRelative": ".",
        field: invalid,
    }
    with pytest.raises(HarnessRuntimeClientError, match="invalid"):
        adapter.call_tool(
            "workspace.exec",
            {"clientRequestId": "request:output-bound", "execution": execution},
        )
    assert client.calls == []


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("budget", {"memoryBytes": 500_000_000}),
        ("hostDependencies", []),
        ("steps", [{"id": "first"}]),
        ("executionTarget", "windows_native"),
        ("executionProfile", "contained_local"),
        ("windowsAuthority", "active_user"),
        ("stdin", "uncommitted"),
    ),
)
def test_gateway_refuses_frozen_physical_fields_it_cannot_represent(
    field: str, value: object
) -> None:
    """Fail before Owner call; no silent request corruption at the adapter."""
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    with pytest.raises(HarnessRuntimeClientError, match="cannot faithfully lower"):
        adapter.call_tool(
            "workspace.exec",
            {
                "clientRequestId": "request:physical-unsupported",
                "execution": {
                    "workspaceId": "ws-plugin-h2",
                    "executable": "/usr/bin/rg",
                    "foreignReferences": [],
                    field: value,
                },
            },
        )
    assert client.calls == []


def test_gateway_refuses_frozen_native_output_bound_outside_u64() -> None:
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    with pytest.raises(HarnessRuntimeClientError, match="invalid stdoutLimitBytes"):
        adapter.call_tool(
            "workspace.exec",
            {
                "clientRequestId": "request:physical-overflow",
                "execution": {
                    "workspaceId": "ws-plugin-h2",
                    "executable": "/usr/bin/rg",
                    "foreignReferences": [],
                    "stdoutLimitBytes": 2**65,
                },
            },
        )
    assert client.calls == []


def test_gateway_effect_grant_rejects_ambient_execution_authority() -> None:
    client = GatewayExecutionFixture()
    factory = _factory(client)
    definition = factory._definition
    schema = definition.input_schema
    assert set(schema["properties"]) == {
        "executable",
        "args",
        "cwdRelative",
        "env",
        "timeoutMs",
    }
    assert "capability" not in schema["properties"]
    assert "workspaceId" not in schema["properties"]
    assert "requestId" not in schema["properties"]
    assert "context" not in schema["properties"]


@pytest.mark.parametrize("invalid", [None, True, False, 0, -1, 10_001, "10"])
def test_schema_invalid_timeout_is_rejected_on_real_agent_run(invalid: object, pg_schema) -> None:
    """An invalid canonical JSON value must not reach Gateway execution.submit."""
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from dataclasses import replace

    from jsonschema import Draft202012Validator

    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = _adapter(timeout_ms=None)
    first, second = adapter._results
    call = first.tool_calls[0]
    invalid_arguments = {**call.arguments, "timeoutMs": invalid}
    assert list(
        Draft202012Validator(factory._definition.input_schema).iter_errors(invalid_arguments)
    )
    adapter._results = (
        replace(first, tool_calls=(replace(call, arguments=invalid_arguments),)),
        second,
    )

    with tempfile.TemporaryDirectory():
        clock = FixedClock()
        run = HarnessAgentRun.create(
            pg_schema[0],
            pg_schema[1],
            _contract(factory),
            lambda _contract: adapter,
            tool_bridge_factory=factory,
            clock_ms=clock,
            monotonic_ms=clock,
            workspace_claim_client=native_claims,
        )
        run.run(())
        assert not [arguments for name, arguments in client.calls if name == "execution.submit"], (
            "schema-illegal timeout reached actual Gateway submission"
        )


def test_canonical_json_timeout_input_is_narrower_than_json_schema_numeric_integer() -> None:
    """A source-observed representation gap must not be mistaken for wire equivalence."""
    from jsonschema import Draft202012Validator

    factory = _factory(GatewayExecutionFixture())
    schema = factory._definition.input_schema
    raw = {
        "executable": "/usr/bin/rg",
        "args": ["needle", "."],
        "timeoutMs": 1000.0,
    }
    assert Draft202012Validator(schema).is_valid(raw)
    assert "canonical JSON integer token" in schema["properties"]["timeoutMs"]["description"]
    with pytest.raises(ValueError, match="floating-point values are forbidden"):
        AgentToolCall(
            tool_call_id="tool-call:noncanonical-timeout",
            name="execution.submit",
            arguments=raw,
        )
