"""Native execution, contained-profile and cancellation contracts."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from unittest.mock import patch

import pytest
from mcp import Client

from ordivon_gateway.contracts import CapabilityProjection, ExecutionReceipt
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.upstream import McpOwnerCaller, OwnerCallError


async def verify_contained_profile(
    gateway: GatewayService, discovered: CapabilityProjection, psql: Callable[..., str]
) -> None:
    assert discovered.capabilities[0].contexts == ["contained_local"]
    request_id = "r61-gateway-profile-cutover-" + secrets.token_hex(6)
    original_output = "R61_GATEWAY_REAL_CONTAINED_" + request_id

    async def submit(context: str | None = None) -> ExecutionReceipt:
        return await gateway.execution_submit(
            capability="execution.linux",
            request_id=request_id,
            workspace_id="ws-gateway-native",
            executable="/usr/bin/printf",
            args=[original_output],
            context=context,
        )

    with pytest.raises(OwnerCallError) as refused:
        await submit()
    assert refused.value.error and refused.value.error["code"] == "AUTHORIZATION_DENIED"
    assert psql("SELECT count(*) FROM fresh.jobs").strip() == "0"
    original = await submit("contained_local")
    assert original.owner_id == "runtime.linux"
    assert original.native_id.startswith("job-")
    with pytest.raises(OwnerCallError) as conflict:
        await submit()
    assert conflict.value.error and conflict.value.error["code"] == "IDEMPOTENCY_CONFLICT"
    found = await gateway.execution_resolve(capability="execution.linux", request_id=request_id)
    assert found.resolution == "found"
    assert found.operation_ref == original.operation_ref
    again = await submit("contained_local")
    assert again.native_id == original.native_id
    assert psql("SELECT count(*) FROM fresh.jobs").strip() == "1"
    for _ in range(30):
        observed = await gateway.execution_get(original.operation_ref, wait_ms=1500)
        if observed.terminal:
            break
    assert observed.terminal
    assert observed.exit_code == 0
    assert observed.execution_disposition == "succeeded"
    assert observed.artifact_ids
    chunks = [
        await gateway.artifact_read(original.operation_ref, artifact_id, max_bytes=1024)
        for artifact_id in observed.artifact_ids
    ]
    assert any(original_output in chunk.content for chunk in chunks)
    with pytest.raises(OwnerCallError) as denied:
        await gateway.execution_submit(
            capability="execution.linux",
            request_id=request_id + "-manual-trusted",
            workspace_id="ws-gateway-native",
            executable="/usr/bin/printf",
            args=["SHOULD_NOT_RUN_AS_ROOT"],
            context="trusted_local",
        )
    assert denied.value.error is not None
    assert denied.value.error["code"] == "AUTHORIZATION_DENIED"
    assert denied.value.error["commitState"] == "not_committed"
    assert psql("SELECT count(*) FROM fresh.jobs").strip() == "1"

    async with Client(build_server(gateway), raise_exceptions=True) as agent:
        north_request = request_id + "-agent"
        north_output = "R61_NORTHBOUND_AGENT_CONTAINED_" + north_request
        params = {
            "capability": "execution.linux",
            "requestId": north_request,
            "workspaceId": "ws-gateway-native",
            "executable": "/usr/bin/printf",
            "args": [north_output],
        }
        denied_result = await agent.call_tool("execution.submit", params)
        assert denied_result.is_error
        recovery = denied_result.structured_content["gatewayRecovery"]
        assert recovery == {
            "tool": "capability.describe",
            "effect": "read",
            "contextSource": "route_default",
            "originalInputs": ["capability"],
        }
        inventory = await agent.call_tool(
            recovery["tool"], {k: params[k] for k in recovery["originalInputs"]}
        )
        assert inventory.structured_content["capabilities"][0]["contexts"] == ["contained_local"]
        assert psql("SELECT count(*) FROM fresh.jobs").strip() == "1"
        explicit = {**params, "context": "contained_local"}
        north = await agent.call_tool("execution.submit", explicit)
        assert not north.is_error, north.structured_content
        mismatch = await agent.call_tool("execution.submit", params)
        assert mismatch.is_error
        recovery = mismatch.structured_content["gatewayRecovery"]
        assert recovery == {
            "tool": "execution.resolve",
            "effect": "read",
            "contextSource": "route_default",
            "originalInputs": ["capability", "requestId"],
        }
        resolved = await agent.call_tool(
            recovery["tool"], {k: params[k] for k in recovery["originalInputs"]}
        )
        assert (
            resolved.structured_content["operation_ref"]
            == north.structured_content["operation_ref"]
        )
        north_again = await agent.call_tool("execution.submit", explicit)
        assert not north_again.is_error, north_again.structured_content
        assert (
            north_again.structured_content["operation_ref"]
            == (north.structured_content["operation_ref"])
        )
    assert psql("SELECT count(*) FROM fresh.jobs").strip() == "2"
    print("R61_REAL_NATIVE_PG_GATEWAY_CONTAINED_NEW_AND_REPLAY_PASS")


async def verify_direct_execution(
    gateway: GatewayService, caller: McpOwnerCaller
) -> tuple[str, ExecutionReceipt]:
    request_id = "gateway-native-" + secrets.token_hex(6)
    output = "GATEWAY_NATIVE_PG_" + request_id
    budget = {"scheduling": {"workspaceAccess": {"readOnly": True}}}
    receipt = await gateway.execution_submit(
        capability="execution.linux",
        request_id=request_id,
        workspace_id="ws-gateway-native",
        executable="/usr/bin/printf",
        args=[output],
        budget=budget,
    )
    assert receipt.native_id.startswith("job-")
    assert receipt.owner_id == "runtime.linux"
    again = await gateway.execution_submit(
        capability="execution.linux",
        request_id=request_id,
        workspace_id="ws-gateway-native",
        executable="/usr/bin/printf",
        args=[output],
        budget=budget,
    )
    assert again.native_id == receipt.native_id
    # Choose from this principal's live route. No prose or tools/list metadata.
    known = {"jobId": receipt.native_id}
    discovery = await caller.call_tool(
        receipt.owner_id,
        "runtime.describe",
        {
            "effectBudget": ["read"],
            "availableInputKeys": list(known),
            "requiredSuccessKeys": ["job", "attempts", "artifacts", "scheduling"],
        },
    )
    selection = discovery["inputKeySelection"]
    assert selection == {"kind": "unique_key_match", "tool": "job.get"}
    native = await caller.call_tool(receipt.owner_id, selection["tool"], known)
    assert native["job"]["jobId"] == receipt.native_id
    assert native["job"]["workspaceId"] == "ws-gateway-native"
    assert native["scheduling"]["request"]["workspaceAccess"]["readOnly"] is True
    print("NATIVE_PG_GATEWAY_SCOPE_EXACT_REPLAY_PASS")
    resolution = await gateway.execution_resolve(
        capability="execution.linux",
        request_id=request_id,
    )
    assert resolution.resolution == "found"
    assert resolution.native_id == receipt.native_id
    assert resolution.workspace_id == "ws-gateway-native"

    with patch.object(caller, "call_tool", wraps=caller.call_tool) as calls:
        for _ in range(20):
            observed = await gateway.execution_get(receipt.operation_ref, wait_ms=1500)
            if observed.terminal:
                break
    assert calls.await_count >= 1
    assert all(call.args[1] == "job.observe" for call in calls.await_args_list)
    print(f"NATIVE_PG_SINGLE_SNAPSHOT_OBSERVE_RPC={calls.await_count}")
    assert observed.terminal
    # Pair both consumer paths against the SAME committed native Job, with no
    # new admission. The comparison strips only the new witness at the adapter
    # boundary to model an existing provider that has not yet published it.
    actual_call = caller.call_tool

    async def without_snapshot_count(owner_id, tool_name, arguments):
        response = await actual_call(owner_id, tool_name, arguments)
        if tool_name == "job.observe":
            assert "artifactInventoryCount" in response
            response = dict(response)
            response.pop("artifactInventoryCount")
        return response

    with patch.object(caller, "call_tool", side_effect=without_snapshot_count) as old_calls:
        prior = await gateway.execution_get(receipt.operation_ref, wait_ms=0)
    assert [call.args[1] for call in old_calls.await_args_list] == ["job.observe", "job.get"]
    assert prior == observed
    print("NATIVE_PG_SAME_JOB_OBSERVATION_EQUIVALENT_RPC=2_TO_1")
    assert observed.native_id == receipt.native_id
    assert observed.exit_code == 0
    assert observed.execution_disposition == "succeeded"
    assert observed.artifacts_available is True
    assert observed.artifact_projection_complete is True
    assert observed.artifact_ids
    chunks = [
        await gateway.artifact_read(
            receipt.operation_ref,
            artifact_id,
            max_bytes=1024,
        )
        for artifact_id in observed.artifact_ids
    ]
    assert any(output in chunk.content for chunk in chunks)
    assert all(chunk.native_id == receipt.native_id for chunk in chunks)
    return request_id, receipt


async def verify_cancellation(
    gateway: GatewayService, caller: McpOwnerCaller, request_id: str
) -> None:
    cancel_receipt = await gateway.execution_submit(
        capability="execution.linux",
        request_id=request_id + "-cancel",
        workspace_id="ws-gateway-native",
        executable="/usr/bin/sleep",
        args=["30"],
        timeout_ms=40_000,
    )
    cancellation = await gateway.execution_cancel(cancel_receipt.operation_ref)
    assert cancellation.native_id == cancel_receipt.native_id
    assert not cancellation.terminal or cancellation.state in (
        "cancelled",
        "canceled",
        "terminated",
        "failed",
        # A vanished native unit after stop intent is mechanical
        # LOST, not proved CANCELLED. Do not manufacture success.
        "lost",
    )
    cancelled = await gateway.execution_get(cancel_receipt.operation_ref, wait_ms=1500)
    assert cancelled.native_id == cancel_receipt.native_id
    owner_intent = await caller.call_tool(
        "runtime.linux",
        "job.observe",
        {
            "schemaVersion": 1,
            "jobId": cancel_receipt.native_id,
            "waitMs": 0,
            "waitUntil": "change_or_terminal",
            "stdoutTailBytes": 0,
            "stderrTailBytes": 0,
        },
    )
    assert owner_intent["terminationIntent"] == "stop_requested"
    if cancellation.state == "lost":
        assert owner_intent["attemptState"] == "lost"
        assert owner_intent["executionTerminal"] is True
    if not cancelled.terminal:
        assert owner_intent["attemptState"] == "stopping"
        assert owner_intent["resultAvailable"] is False
