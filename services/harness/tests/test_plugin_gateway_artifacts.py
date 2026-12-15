from __future__ import annotations
import pytest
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
    GatewayTextArtifacts,
    _adapter,
    _contract,
    _factory,
)


def test_gateway_observes_real_text_artifacts_for_next_model_turn() -> None:
    """Do not erase the content of the Owner Tool; text is UTF-8 byte-bounded."""
    client = GatewayTextArtifacts()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        artifact_read_enabled=True,
    )
    adapter._operation_requests[client.native_id] = "request:text-artifact"
    observed = adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)
    assert observed["resultAvailable"] is True
    assert observed["outputPreviews"]["stdout"]["text"] == client.stdout
    assert observed["artifactMetadataStatus"] == "unqualified_ids_only"
    assert observed["outputPreviews"]["stdout"]["eof"] is True
    assert observed["outputPreviews"]["stderr"]["text"] == ""
    assert [name for name, _ in client.calls] == [
        "execution.get",
        "execution.resolve",
        "artifact.read",
        "artifact.read",
    ]


@pytest.mark.parametrize("tamper", ("wrong_job", "wrong_operation", "wrong_owner", "wrong_route", "zero_progress"))
def test_gateway_rejects_artifact_window_not_owned_by_job(tamper: str) -> None:
    client = GatewayTextArtifacts(tamper=tamper)
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        artifact_read_enabled=True,
    )
    adapter._operation_requests[client.native_id] = "request:tampered-artifact"
    with pytest.raises(HarnessRuntimeClientError, match="Artifact read"):
        adapter._observe_operation(client.operation_ref, client.native_id, wait_ms=0)


def test_gateway_artifact_text_reaches_next_model_turn_and_original_pg(pg_schema) -> None:
    """Real PostgreSQL ToolStep/Run persists one bounded Owner output observation."""
    native_claims = FakeNativeWorkspaceClaimRegistry()
    client = GatewayTextArtifacts()
    factory = _factory(client)
    model = _adapter()
    clock = FixedClock()
    contract = _contract(factory)
    run = HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        contract,
        lambda _: model,
        tool_bridge_factory=factory,
        clock_ms=clock,
        monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    result = run.run(())
    assert result.loop_result.stop_code.value == "candidate_completed"
    model_messages = [
        msg for msg in model.requests[1].messages if msg.get("role") == "tool"
    ]
    assert len(model_messages) == 1
    model_content = model_messages[0]["observation"]["content"]
    assert model_content["outputPreviews"]["stdout"]["text"] == client.stdout
    assert model_content["artifactMetadataStatus"] == "unqualified_ids_only"
    assert model_content["outputPreviews"]["stderr"]["text"] == ""
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        step = EventSourcedRunContinuity.open(
            store, contract.harness_run_id
        ).load_current_tool_step()
        assert step.receipt is not None
        assert step.receipt.status.value == "observed"
        assert step.observation["structuredContent"]["outputPreviews"]["stdout"]["text"] == client.stdout
