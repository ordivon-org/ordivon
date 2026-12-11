from __future__ import annotations
import pytest
from ordivon_harness.agent_run import HarnessAgentRun
from tests.pg_test_support import FakeNativeWorkspaceClaimRegistry
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from ordivon_harness.plugin_gateway_effect import (
    GatewayMcpRuntimeAdapter,
    PluginGatewayExecutionBridgeFactory,
)
from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.runtime_port import (
    HarnessRuntimeClientError,
    HarnessWorkspaceAdmissionUnavailable,
)

from tests.plugin_gateway_fixtures import (
    FixedClock,
    GatewayExecutionFixture,
    _SourceOnlyWorkspaceAdmission,
    _adapter,
    _contract,
    _effect_request_for_claim_contract,
    _factory,
)


def test_two_real_pg_harness_runs_share_workspace_without_cross_run_release(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from dataclasses import replace

    # Native Runtime's Workspace grant is not an exclusive long-lived consumer
    # claim. Independent PG Run histories can refer to the same Workspace.
    # Completing A MUST NOT be treated as authority to close it for B.
    client = GatewayExecutionFixture()
    factory = _factory(client)
    original = _contract(factory)
    overlapping = replace(
        original,
        harness_run_id="harness-run:plugin-h2-second-consumer",
        caller_run_ref="trial:plugin-h2-second-consumer",
    )
    clock = FixedClock()
    first = HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        original,
        lambda _contract: _adapter(),
        tool_bridge_factory=factory,
        clock_ms=clock,
        monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    second = HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        overlapping,
        lambda _contract: _adapter(),
        tool_bridge_factory=factory,
        clock_ms=clock,
        monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    assert first.harness_run_id != second.harness_run_id
    assert factory.execution_grant.workspace_id == "ws-plugin-h2"

    result_a = first.run(())
    assert result_a.loop_result.stop_code.value == "candidate_completed"
    assert first.inspect_terminal().receipt.harness_run_id == original.harness_run_id
    with pytest.raises(KeyError, match="no independent terminal result"):
        second.inspect_terminal()
    # B's lack of a terminal record is durable PG readback, not authorization
    # for a cross-Run consumerReleased=true.
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        projection = store.load_run(second.harness_run_id)
        assert projection.status.terminal is False


def test_r8_strict_gateway_submission_refuses_missing_native_claim_port() -> None:
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        run_ref="harness-run:plugin-h2",
        grant_digest=factory.grant_digest,
        require_workspace_admission=True,
    )
    with pytest.raises(HarnessWorkspaceAdmissionUnavailable, match="certified"):
        adapter.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert client.calls == []


def test_r8_gateway_owner_call_not_dispatched_when_qualified_port_denies() -> None:
    client = GatewayExecutionFixture()
    factory = _factory(client)
    admission = _SourceOnlyWorkspaceAdmission(deny_effect=True)
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        run_ref="harness-run:plugin-h2",
        grant_digest=factory.grant_digest,
        workspace_admission=admission,
        require_workspace_admission=True,
    )
    with pytest.raises(HarnessWorkspaceAdmissionUnavailable, match="revoked"):
        adapter.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert client.calls == []
    assert admission.effects == [
        {
            "run_ref": "harness-run:plugin-h2",
            "workspace_id": "ws-plugin-h2",
            "tool_grant_digest": factory.grant_digest,
            "runtime_operation": "workspace.exec",
            "client_request_id": "request:harness-r8-b-source-only",
        }
    ]


def test_r8_workspace_bound_bridge_turn_hook_has_exact_frozen_grant(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    client = GatewayExecutionFixture()
    factory = _factory(client)
    contract = _contract(factory)
    clock = FixedClock()
    HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        legacy_bridge = factory.build(contract, continuity)
        with pytest.raises(HarnessWorkspaceAdmissionUnavailable, match="not installed"):
            legacy_bridge.require_workspace_turn_ready(turn_id="turn:r8-b-first")
    admission = _SourceOnlyWorkspaceAdmission()
    strict_factory = PluginGatewayExecutionBridgeFactory(
        factory.component, client, factory.execution_grant,
        workspace_admission=admission, require_workspace_admission=True,
    )
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        strict_bridge = strict_factory.build(contract, continuity)
        strict_bridge.require_workspace_turn_ready(turn_id="turn:r8-b-first")
        strict_bridge.require_workspace_turn_ready()  # A Loop PreTurn needs no fabricated TurnId.
    assert admission.turns == [
        {
            "run_ref": contract.harness_run_id,
            "workspace_id": factory.execution_grant.workspace_id,
            "tool_grant_digest": contract.tool_grant_digest,
            "turn_id": turn_id,
        }
        for turn_id in ("turn:r8-b-first", None)
    ]
    assert client.calls == []


def test_r8_pg_tool_intent_is_rejected_without_remote_dispatch_on_claim_loss(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    client = GatewayExecutionFixture()
    original = _factory(client)
    admission = _SourceOnlyWorkspaceAdmission(deny_effect=True)
    strict_factory = PluginGatewayExecutionBridgeFactory(
        original.component, client, original.execution_grant,
        workspace_admission=admission, require_workspace_admission=True,
    )
    contract = _contract(strict_factory)
    clock = FixedClock()
    run = HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=strict_factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    run.run(())
    assert not any(name == "execution.submit" for name, _ in client.calls)
    assert len(admission.effects) == 1
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        current = EventSourcedRunContinuity.open(
            store, contract.harness_run_id
        ).load_current_tool_step()
        assert current.receipt is not None
        assert current.receipt.status.value == "rejected"
        assert current.observation["structuredContent"]["physicalDispatch"] is False


def test_r8_port_transport_loss_before_gateway_send_is_not_runtime_response_loss() -> None:
    client = GatewayExecutionFixture()
    factory = _factory(client)
    admission = _SourceOnlyWorkspaceAdmission()

    def lost_owner_readback(**_kwargs) -> None:
        raise HarnessRuntimeClientError("MCP claim.get response unknown")

    admission.require_effect_ready = lost_owner_readback
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        workspace_admission=admission,
        require_workspace_admission=True,
        run_ref="harness-run:plugin-h2",
        grant_digest=factory.grant_digest,
    )
    with pytest.raises(
        HarnessWorkspaceAdmissionUnavailable, match="qualification unavailable"
    ):
        adapter.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert client.calls == []


def test_r8_pg_owner_readback_error_refuses_effect_without_job_reconciliation(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    client = GatewayExecutionFixture()
    original = _factory(client)
    admission = _SourceOnlyWorkspaceAdmission()

    def lost_owner_readback(**_kwargs) -> None:
        raise HarnessRuntimeClientError("native PG claim.get timed out")

    admission.require_effect_ready = lost_owner_readback
    strict_factory = PluginGatewayExecutionBridgeFactory(
        original.component,
        client,
        original.execution_grant,
        workspace_admission=admission,
        require_workspace_admission=True,
    )
    contract = _contract(strict_factory)
    clock = FixedClock()
    run = HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=strict_factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    run.run(())
    # The trusted Claim Port did not send physical execution. Looking up a Job
    # here would conflate a pre-submit auth uncertainty with a post-submit
    # ambiguous effect and could attach unrelated Owner effects.
    assert client.calls == []
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        step = EventSourcedRunContinuity.open(
            store, contract.harness_run_id
        ).load_current_tool_step()
        assert step.receipt is not None
        assert step.receipt.status.value == "rejected"
        assert step.observation["structuredContent"]["physicalDispatch"] is False


def test_r8_qualified_gateway_timeout_projection_remains_exact_before_submit() -> None:
    """The same frozen timeout must reach Gateway after a claim readback.

    This Source TestDouble is NOT a native issuer. The existing formal AST
    observer currently rejects the post-projection claim guard; Formal Owner
    must refine the exact guarded-effect source frame independently.
    """
    client = GatewayExecutionFixture()
    factory = _factory(client)
    admission = _SourceOnlyWorkspaceAdmission()
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        workspace_admission=admission,
        require_workspace_admission=True,
        run_ref="harness-run:plugin-h2",
        grant_digest=factory.grant_digest,
    )
    request = _effect_request_for_claim_contract()
    request["execution"]["timeoutMs"] = 1_234
    result = adapter.call_tool("workspace.exec", request)
    assert isinstance(result, dict)
    assert len(admission.effects) == 1
    assert len(client.calls) == 1
    operation, args = client.calls[0]
    assert operation == "execution.submit"
    assert args["timeoutMs"] == 1_234
    assert args["requestId"] == request["clientRequestId"]
    assert args["workspaceId"] == factory.execution_grant.workspace_id
    assert request["execution"]["timeoutMs"] == 1_234


def test_r8_bogus_bool_workspace_admission_is_not_native_qualification() -> None:
    """An externally injected TestDouble returning False cannot mint HELD."""
    client = GatewayExecutionFixture()
    factory = _factory(client)
    admission = _SourceOnlyWorkspaceAdmission()
    admission.require_effect_ready = lambda **_kwargs: False
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        workspace_admission=admission,
        require_workspace_admission=True,
        run_ref="harness-run:plugin-h2",
        grant_digest=factory.grant_digest,
    )
    with pytest.raises(HarnessWorkspaceAdmissionUnavailable, match="unauthenticated"):
        adapter.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert client.calls == []
