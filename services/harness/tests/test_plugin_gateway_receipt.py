from __future__ import annotations
import pytest
from ordivon_harness.agent_plugin import AgentPluginMcpComponent
from ordivon_harness.agent_run import HarnessAgentRun
from tests.pg_test_support import FakeNativeWorkspaceClaimRegistry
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
    GatewayTextArtifacts,
    _adapter,
    _contract,
    _factory,
)


@pytest.mark.parametrize(
    ("mutation", "label"),
    (
        (lambda payload: payload.pop("delivery_disposition"), "delivery"),
        (lambda payload: payload.update(delivery_disposition="definitely"), "delivery"),
        (
            lambda payload: payload.update(operation_ref="ordivon-exec:v1:runtime.linux:other"),
            "operation",
        ),
        (lambda payload: payload.pop("artifact_projection_complete"), "artifact"),
        (lambda payload: payload.update(artifact_count=1), "artifact"),
    ),
)
def test_gateway_adapter_rejects_unproven_committed_terminal(mutation, label) -> None:
    """CEGAR: physical terminal cannot launder missing Gateway delivery/artifact proof."""

    class ForgedTerminal(GatewayExecutionFixture):
        def call_tool(self, name, arguments):
            is_error, payload = super().call_tool(name, arguments)
            if name == "execution.get":
                payload["artifact_projection_complete"] = True
                payload["artifact_count"] = 0
                mutation(payload)
            return is_error, payload

    client = ForgedTerminal()
    adapter = GatewayMcpRuntimeAdapter(
        AgentPluginMcpComponent(
            name="ordivon-gateway",
            transport="streamable-http",
            url="https://gateway-mcp.ordivon.com/mcp",
        ),
        client,
        _factory(client).execution_grant,
    )
    # This focused terminal verifier is invoked directly, bypassing the normal
    # Gateway submission/recovery step. Supply its otherwise durable request key
    # explicitly instead of weakening the new fail-closed consumer boundary.
    adapter._operation_requests[client.native_id] = "request:terminal-falsifier"
    with pytest.raises(HarnessRuntimeClientError, match=label):
        adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)


def test_gateway_adapter_waits_for_committed_but_incomplete_artifact_projection() -> None:
    """A durable physical result is not an exact consumer artifact inventory."""

    class PendingArtifacts(GatewayExecutionFixture):
        def call_tool(self, name, arguments):
            is_error, payload = super().call_tool(name, arguments)
            if name == "execution.get":
                payload.update(
                    artifact_projection_complete=False,
                    artifact_count=2,
                    artifact_ids=[],
                )
            return is_error, payload

    client = PendingArtifacts()
    adapter = GatewayMcpRuntimeAdapter(
        AgentPluginMcpComponent(
            name="ordivon-gateway",
            transport="streamable-http",
            url="https://gateway-mcp.ordivon.com/mcp",
        ),
        client,
        _factory(client).execution_grant,
    )
    adapter._operation_requests[client.native_id] = "request:artifact-falsifier"
    observed = adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)
    assert observed["deliveryDisposition"] == "reconciliation_required"
    assert observed["recoveryRequired"] is True
    assert observed["resultAvailable"] is False


def test_gateway_native_stop_unknown_lost_does_not_invent_runner_result() -> None:
    """Gateway artifact projection != native execution result availability."""

    class NativeStopOnly(GatewayExecutionFixture):
        def call_tool(self, name, arguments):
            is_error, record = super().call_tool(name, arguments)
            if name == "execution.get":
                record.update(
                    state="lost",
                    execution_disposition="lost",
                    delivery_disposition="unknown",
                    terminal=True,
                    exit_code=None,
                    recovery_required=False,
                    artifact_ids=["artifact-attempt-native-stop"],
                    artifact_count=1,
                    artifact_projection_complete=True,
                )
            return is_error, record

    client = NativeStopOnly()
    adapter = GatewayMcpRuntimeAdapter(
        AgentPluginMcpComponent(
            name="ordivon-gateway",
            transport="streamable-http",
            url="https://gateway-mcp.ordivon.com/mcp",
        ),
        client,
        _factory(client).execution_grant,
    )
    adapter._operation_requests[client.native_id] = "request:native-stop-recovery"
    observed = adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)
    assert observed["executionTerminal"] is True
    assert observed["executionDisposition"] == "lost"
    assert observed["deliveryDisposition"] == "unknown"
    assert observed["resultAvailable"] is False
    assert observed["semanticCompletionEvaluated"] is False


@pytest.mark.parametrize(
    ("path", "mutation"),
    [
        ("submit", "unhashable_list"),
        ("submit", "unhashable_dict"),
        ("submit", "wrong_owner"),
        ("submit", "wrong_capability"),
        ("submit", "wrong_operation_job"),
        ("observe", "unhashable_list"),
        ("observe", "unhashable_dict"),
        ("observe", "wrong_owner"),
        ("observe", "wrong_capability"),
        ("observe", "wrong_operation_job"),
        ("resolve", "wrong_owner"),
        ("resolve", "wrong_operation_job"),
        ("cancel", "wrong_owner"),
        ("cancel", "wrong_operation_job"),
    ],
)
def test_gateway_owner_receipt_identity_and_type_boundary_fails_closed(
    path: str, mutation: str
) -> None:
    """A Gateway payload's fields must describe ONE owner Job before attachment.

    This test replays the production adapter with a malicious/buggy source
    response. The effect is already handled by the Owner; none of these
    negative cases permits a new physical dispatch or attaches foreign
    Job evidence to the saved Harness request.
    """
    client = GatewayExecutionFixture()
    original = client.call_tool

    def tamper(name, arguments):
        is_error, payload = original(name, arguments)
        expected_tool = {
            "submit": "execution.submit",
            "observe": "execution.get",
            "resolve": "execution.resolve",
            "cancel": "execution.cancel",
        }[path]
        if name == expected_tool:
            payload = dict(payload)
            if mutation == "unhashable_list":
                payload["delivery_disposition"] = ["committed"]
            elif mutation == "unhashable_dict":
                payload["delivery_disposition"] = {"state": "committed"}
            elif mutation == "wrong_owner":
                payload["owner_id"] = "runtime.windows"
            elif mutation == "wrong_capability":
                payload["capability"] = "execution.windows"
            elif mutation == "wrong_operation_job":
                payload["operation_ref"] = "ordivon-exec:v1:runtime.linux:job:foreign"
        return is_error, payload

    client.call_tool = tamper  # type: ignore[method-assign]
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    request_id = "request:owner-evidence"
    submission = {
        "clientRequestId": request_id,
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "foreignReferences": [],
            "executable": "/usr/bin/rg",
            "args": ["needle", "."],
        },
    }
    if path == "submit":
        with pytest.raises(HarnessRuntimeClientError):
            adapter.call_tool("workspace.exec", submission)
        assert adapter._operation_refs == {}
        assert adapter._operation_requests == {}
    elif path == "resolve":
        with pytest.raises(HarnessRuntimeClientError):
            adapter.call_tool(
                "task.list",
                {"workspaceId": "ws-plugin-h2", "clientRequestId": request_id},
            )
        assert adapter._operation_refs == {}
        assert adapter._operation_requests == {}
    else:
        # A trusted earlier request was observed, so only the later
        # untrusted Owner observation/cancel result is changed.
        adapter._operation_refs[client.native_id] = client.operation_ref
        adapter._operation_requests[client.native_id] = request_id
        if path == "observe":
            with pytest.raises(HarnessRuntimeClientError):
                adapter.call_tool("task.observe", {"jobId": client.native_id, "waitMs": 0})
        else:
            with pytest.raises(HarnessRuntimeClientError):
                adapter.cancel_job(client.native_id)
        assert adapter._operation_refs == {client.native_id: client.operation_ref}
        assert adapter._operation_requests == {client.native_id: request_id}


@pytest.mark.parametrize(
    ("path", "shadow_field", "shadow_value"),
    (
        ("submit", "ownerId", "runtime.windows"),
        ("submit", "operationRef", "ordivon-exec:v1:runtime.linux:job-unrelated"),
        ("submit", "nativeId", "job-unrelated"),
        ("submit", "deliveryDisposition", "unknown"),
        ("resolve", "ownerId", "runtime.windows"),
        ("resolve", "operationRef", "ordivon-exec:v1:runtime.linux:job-unrelated"),
        ("resolve", "nativeId", "job-unrelated"),
        ("resolve", "workspaceId", "ws-unrelated"),
        ("observe", "ownerId", "runtime.windows"),
        ("observe", "operationRef", "ordivon-exec:v1:runtime.linux:job-unrelated"),
        ("observe", "nativeId", "job-unrelated"),
        ("observe", "deliveryDisposition", "unknown"),
        # Python considers 0 == False; JSON does not. Both aliases present
        # with unequal token TYPES are a source contradiction, not equality.
        ("observe", "artifactCount", False),
        ("observe", "recoveryRequired", 0),
        ("cancel", "ownerId", "runtime.windows"),
        ("cancel", "operationRef", "ordivon-exec:v1:runtime.linux:job-unrelated"),
        ("cancel", "nativeId", "job-unrelated"),
        ("cancel", "deliveryDisposition", "unknown"),
    ),
)
def test_gateway_owner_shadow_alias_conflict_must_not_bind_foreign_job(
    path: str, shadow_field: str, shadow_value: str
) -> None:
    """Both valid wire aliases with conflicting values cannot express one Owner fact.

    This falsifies the shared source decoder, not just one endpoint's
    validation. Exact existing snake_case Gateway receipts stay admissible.
    """
    client = GatewayExecutionFixture()
    original = client.call_tool
    operation_name = {
        "submit": "execution.submit",
        "resolve": "execution.resolve",
        "observe": "execution.get",
        "cancel": "execution.cancel",
    }[path]

    def shadow(name, arguments):
        is_error, payload = original(name, arguments)
        if name == operation_name:
            payload = {**payload, shadow_field: shadow_value}
        return is_error, payload

    client.call_tool = shadow  # type: ignore[method-assign]
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    request_id = "request:shadow-owner"
    submission = {
        "clientRequestId": request_id,
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "foreignReferences": [],
            "executable": "/usr/bin/rg",
            "args": ["needle", "."],
        },
    }
    if path == "submit":
        with pytest.raises(HarnessRuntimeClientError, match="conflicting"):
            adapter.call_tool("workspace.exec", submission)
        assert adapter._operation_refs == {}
        assert adapter._operation_requests == {}
    elif path == "resolve":
        with pytest.raises(HarnessRuntimeClientError, match="conflicting"):
            adapter.call_tool(
                "task.list",
                {"workspaceId": "ws-plugin-h2", "clientRequestId": request_id},
            )
        assert adapter._operation_refs == {}
        assert adapter._operation_requests == {}
    else:
        adapter._operation_refs[client.native_id] = client.operation_ref
        adapter._operation_requests[client.native_id] = request_id
        with pytest.raises(HarnessRuntimeClientError, match="conflicting"):
            if path == "observe":
                adapter.call_tool("task.observe", {"jobId": client.native_id, "waitMs": 0})
            else:
                adapter.cancel_job(client.native_id)
        assert adapter._operation_refs == {client.native_id: client.operation_ref}
        assert adapter._operation_requests == {client.native_id: request_id}


@pytest.mark.parametrize("path", ("submit", "resolve", "observe", "cancel"))
def test_gateway_equal_wire_aliases_preserve_one_source_fact(path: str) -> None:
    """A redundant alias with an identical JSON value is not schema drift."""
    client = GatewayExecutionFixture()
    base = client.call_tool
    endpoint = {
        "submit": "execution.submit",
        "resolve": "execution.resolve",
        "observe": "execution.get",
        "cancel": "execution.cancel",
    }[path]

    def equal_wire_aliases(name, arguments):
        is_error, payload = base(name, arguments)
        if name == endpoint:
            payload = {
                **payload,
                "ownerId": payload["owner_id"],
                "nativeId": payload["native_id"],
                "operationRef": payload["operation_ref"],
            }
        return is_error, payload

    client.call_tool = equal_wire_aliases  # type: ignore[method-assign]
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    request_id = "request:equal-owner-source"
    if path == "submit":
        reply = adapter.call_tool(
            "workspace.exec",
            {
                "clientRequestId": request_id,
                "execution": {
                    "workspaceId": "ws-plugin-h2",
                    "foreignReferences": [],
                    "executable": "/usr/bin/rg",
                },
            },
        )
        assert reply["jobId"] == client.native_id
    elif path == "resolve":
        reply = adapter.call_tool(
            "task.list",
            {"workspaceId": "ws-plugin-h2", "clientRequestId": request_id},
        )
        assert reply["jobs"][0]["jobId"] == client.native_id
    else:
        adapter._operation_refs[client.native_id] = client.operation_ref
        adapter._operation_requests[client.native_id] = request_id
        if path == "observe":
            reply = adapter.call_tool("task.observe", {"jobId": client.native_id, "waitMs": 0})
            assert reply["jobId"] == client.native_id
        else:
            _, reply = adapter.cancel_job(client.native_id)
            assert reply["jobId"] == client.native_id


@pytest.mark.parametrize("path", ("submit_nonterminal", "submit_terminal", "cancel"))
def test_gateway_owner_optional_delivery_is_still_source_compatible(path: str) -> None:
    """The Gateway DTO permits None; a present malformed value must not pass."""
    client = GatewayExecutionFixture()
    original = client.call_tool

    def source_optional(name, arguments):
        is_error, payload = original(name, arguments)
        payload = dict(payload)
        if name == "execution.submit":
            payload["delivery_disposition"] = None
            if path == "submit_terminal":
                payload["terminal"] = True
                payload["state"] = "succeeded"
        if name == "execution.cancel":
            payload["delivery_disposition"] = None
        return is_error, payload

    client.call_tool = source_optional  # type: ignore[method-assign]
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    source_request = {
        "clientRequestId": "request:source-optional",
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "foreignReferences": [],
            "executable": "/usr/bin/rg",
        },
    }
    first = adapter.call_tool("workspace.exec", source_request)
    if path == "submit_nonterminal":
        assert first["deliveryDisposition"] == "in_progress"
    elif path == "submit_terminal":
        assert first["deliveryDisposition"] == "committed"
        assert first["resultAvailable"] is True
    else:
        result, payload = adapter.cancel_job(client.native_id)
        assert result == "cancel-requested"
        assert payload["jobId"] == client.native_id


@pytest.mark.parametrize(
    "tamper",
    ("wrong_owner", "wrong_capability", "wrong_operation_job", "unhashable_delivery"),
)
def test_real_pg_harness_stays_unknown_when_gateway_owner_identity_cannot_be_proven(
    tamper: str, pg_schema
) -> None:
    """Actual Python Harness Postgres source never attaches a foreign Job receipt.

    This test deliberately does NOT execute a physical Owner effect. A real
    Gateway with Runtime Owner credential is a separate authorization
    boundary. The source PG Run/Intent and UNKNOWN recovery are real.
    """
    native_claims = FakeNativeWorkspaceClaimRegistry()
    client = GatewayExecutionFixture()
    original = client.call_tool

    def forge(name, arguments):
        is_error, payload = original(name, arguments)
        if name in {"execution.submit", "execution.resolve"}:
            payload = dict(payload)
            if tamper == "wrong_owner":
                payload["owner_id"] = "runtime.windows"
            elif tamper == "wrong_capability":
                payload["capability"] = "execution.windows"
            elif tamper == "wrong_operation_job":
                payload["operation_ref"] = "ordivon-exec:v1:runtime.linux:job:other"
            elif name == "execution.submit":
                payload["delivery_disposition"] = ["committed"]
            else:
                payload["owner_id"] = "runtime.windows"
        return is_error, payload

    client.call_tool = forge  # type: ignore[method-assign]
    factory = _factory(client)
    run = HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        _contract(factory),
        lambda _contract: _adapter(),
        tool_bridge_factory=factory,
        clock_ms=FixedClock(),
        monotonic_ms=FixedClock(),
        workspace_claim_client=native_claims,
    )
    result = run.run(())
    assert result.loop_result.stop_code.value == "runtime_unknown"
    names = [name for name, _ in client.calls]
    assert names.count("execution.submit") == 1
    assert names.count("execution.resolve") == 1
    assert "execution.get" not in names
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
        step = continuity.load_current_tool_step()
        assert step.fence is not None
        assert step.receipt is None or step.receipt.status.value != "observed"


@pytest.mark.parametrize("forged", ["ws-another-agent", "", 1, False])
def test_terminal_observation_rejects_wrong_runtime_workspace_resolution(forged: object) -> None:
    class ForeignResolution(GatewayExecutionFixture):
        def call_tool(self, name, arguments):
            error, payload = super().call_tool(name, arguments)
            if name == "execution.resolve":
                payload = dict(payload)
                payload["workspace_id"] = forged
            return error, payload

    client = ForeignResolution()
    adapter = GatewayMcpRuntimeAdapter(
        AgentPluginMcpComponent(
            name="ordivon-gateway",
            transport="streamable-http",
            url="https://gateway-mcp.ordivon.com/mcp",
        ),
        client,
        _factory(client).execution_grant,
    )
    adapter._operation_refs[client.native_id] = client.operation_ref
    adapter._operation_requests[client.native_id] = "req-owned"
    with pytest.raises(HarnessRuntimeClientError):
        adapter.call_tool("task.observe", {"jobId": client.native_id, "waitMs": 0})
    assert [x[0] for x in client.calls] == ["execution.get", "execution.resolve"]


def test_terminal_observation_absent_resolution_remains_unknown() -> None:
    class MissingResolution(GatewayExecutionFixture):
        def call_tool(self, name, arguments):
            error, payload = super().call_tool(name, arguments)
            if name == "execution.resolve":
                payload = dict(payload)
                payload["resolution"] = "absent"
            return error, payload

    client = MissingResolution()
    adapter = GatewayMcpRuntimeAdapter(
        AgentPluginMcpComponent(
            name="ordivon-gateway",
            transport="streamable-http",
            url="https://gateway-mcp.ordivon.com/mcp",
        ),
        client,
        _factory(client).execution_grant,
    )
    adapter._operation_refs[client.native_id] = client.operation_ref
    adapter._operation_requests[client.native_id] = "req-owned"
    result = adapter.call_tool("task.observe", {"jobId": client.native_id, "waitMs": 0})
    assert result["executionTerminal"] is True
    assert result["deliveryDisposition"] == "reconciliation_required"
    assert result["recoveryRequired"] is True
    assert result["resultAvailable"] is False


def test_terminal_observation_confirms_original_grant_without_new_gateway_schema() -> None:
    client = GatewayExecutionFixture()
    adapter = GatewayMcpRuntimeAdapter(
        AgentPluginMcpComponent(
            name="ordivon-gateway",
            transport="streamable-http",
            url="https://gateway-mcp.ordivon.com/mcp",
        ),
        client,
        _factory(client).execution_grant,
    )
    adapter._operation_refs[client.native_id] = client.operation_ref
    adapter._operation_requests[client.native_id] = "req-owned"
    result = adapter.call_tool("task.observe", {"jobId": client.native_id, "waitMs": 0})
    assert result["resultAvailable"] is True
    assert not result["recoveryRequired"]
    assert [x[0] for x in client.calls] == ["execution.get", "execution.resolve"]


@pytest.mark.parametrize(
    ("inventory_fault", "expected_error"),
    (
        ("missing-total", "artifactCount"),
        ("repeated-identity", "artifact"),
    ),
)
def test_gateway_committed_inventory_cannot_forge_complete_artifact_id_set(
    inventory_fault: str, expected_error: str
) -> None:
    """An upstream summary Boolean alone cannot certify a complete identity set.

    The current Gateway Owner normally checks duplicate IDs and supplies the
    count. Harden the Harness consumer against partial/mixed-version Owner
    projections without inventing any Artifact type or digest.
    """
    class IncompleteIdentityProjection(GatewayExecutionFixture):
        def call_tool(self, name, arguments):
            is_error, payload = super().call_tool(name, arguments)
            if name == "execution.get":
                payload["artifact_projection_complete"] = True
                payload["delivery_disposition"] = "committed"
                if inventory_fault == "missing-total":
                    payload.pop("artifact_count")
                else:
                    payload["artifact_ids"] = ["same-artifact", "same-artifact"]
                    payload["artifact_count"] = 2
            return is_error, payload

    client = IncompleteIdentityProjection()
    adapter = GatewayMcpRuntimeAdapter(
        _factory(client).component, client, _factory(client).execution_grant
    )
    adapter._operation_requests[client.native_id] = "request:exact-inventory-p0"
    with pytest.raises(HarnessRuntimeClientError, match=expected_error):
        adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)


@pytest.mark.parametrize(
    ("fault", "reason"),
    (
        ("missing-recovery", "recoveryRequired"),
        ("null-recovery", "recoveryRequired"),
        ("missing-execution", "executionDisposition"),
        ("uncertain-execution", "executionDisposition"),
        ("unknown-enum", "executionDisposition"),
    ),
)
def test_gateway_terminal_committed_needs_complete_conclusive_runtime_status_before_artifact_read(
    fault: str, reason: str
) -> None:
    """An incomplete Runtime projection must not be promoted to Tool success.

    The Gateway wire observation's two Optional fields are unknown until
    established by the physical Runtime Owner. No model preview read should
    occur under terminal/committed/complete projection alone.
    """

    class UnqualifiedTerminal(GatewayTextArtifacts):
        def call_tool(self, name, arguments):
            is_error, payload = super().call_tool(name, arguments)
            if name == "execution.get":
                payload = dict(payload)
                if fault == "missing-recovery":
                    payload.pop("recovery_required")
                elif fault == "null-recovery":
                    payload["recovery_required"] = None
                elif fault == "missing-execution":
                    payload.pop("execution_disposition")
                elif fault == "uncertain-execution":
                    payload["execution_disposition"] = "lost"
                else:
                    payload["execution_disposition"] = "fake_succeeded"
            return is_error, payload

    client = UnqualifiedTerminal()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        artifact_read_enabled=True,
    )
    adapter._operation_requests[client.native_id] = "request:strict-physical-terminal-evidence"
    with pytest.raises(HarnessRuntimeClientError, match=reason):
        adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)
    assert [name for name, _ in client.calls] == ["execution.get", "execution.resolve"]


@pytest.mark.parametrize(
    ("fault", "reason"),
    (
        ("queued-terminal", "state"),
        ("working-terminal", "state"),
        ("failed-status-success-disposition", "state"),
        ("succeeded-status-failed-disposition", "state"),
        ("nonzero-success-exit", "exitCode"),
        ("missing-success-exit", "exitCode"),
        ("boolean-success-exit", "exitCode"),
    ),
)
def test_gateway_terminal_owner_state_and_exit_evidence_cannot_launder_tool_success(
    fault: str, reason: str
) -> None:
    """The native Job Owner reports status from the same committed resolution.

    A mixed-version/stale Gateway state or missing/nonzero OS success exit
    must not become a successful Harness Tool message or trigger artifact.read.
    This consumer test does not claim the installed Gateway has emitted such
    a mixed record.
    """

    class ContradictoryOwnerTerminal(GatewayTextArtifacts):
        def call_tool(self, name, arguments):
            is_error, payload = super().call_tool(name, arguments)
            if name == "execution.get":
                payload = dict(payload)
                if fault == "queued-terminal":
                    payload["state"] = "queued"
                elif fault == "working-terminal":
                    payload["state"] = "working"
                elif fault == "failed-status-success-disposition":
                    payload["state"] = "failed"
                elif fault == "succeeded-status-failed-disposition":
                    payload["execution_disposition"] = "failed"
                elif fault == "nonzero-success-exit":
                    payload["exit_code"] = 7
                elif fault == "missing-success-exit":
                    payload.pop("exit_code")
                else:
                    payload["exit_code"] = True
            return is_error, payload

    client = ContradictoryOwnerTerminal()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        artifact_read_enabled=True,
    )
    adapter._operation_requests[client.native_id] = "request:owner-terminal-truth"
    with pytest.raises(HarnessRuntimeClientError, match=reason):
        adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)
    assert [name for name, _ in client.calls] == ["execution.get", "execution.resolve"]
