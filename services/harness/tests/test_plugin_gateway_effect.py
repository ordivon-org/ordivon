from __future__ import annotations
import tempfile
import pytest
from anc_canonical import canonical_digest
from ordivon_harness.agent_run import HarnessAgentRun
from tests.pg_test_support import FakeNativeWorkspaceClaimRegistry
from ordivon_harness.ordivon.control import CancellationToken
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from ordivon_harness.plugin_gateway_effect import (
    GatewayMcpRuntimeAdapter,
)
from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.runtime_port import (
    HarnessRuntimeClientError,
    HarnessWorkspaceAdmissionUnavailable,
)

from tests.plugin_gateway_fixtures import (
    FixedClock,
    GatewayExecutionFixture,
    _adapter,
    _contract,
    _digest,
    _factory,
)


def test_omitted_timeout_is_bounded_by_actual_harness_grant(pg_schema) -> None:
    """A valid optional tool input must not acquire Runtime's wider default."""
    native_claims = FakeNativeWorkspaceClaimRegistry()
    with tempfile.TemporaryDirectory():
        client = GatewayExecutionFixture()
        factory = _factory(client)  # exact caller grant: 10,000ms
        clock = FixedClock()
        run = HarnessAgentRun.create(
            pg_schema[0],
            pg_schema[1],
            _contract(factory),
            lambda _contract: _adapter(timeout_ms=None),
            tool_bridge_factory=factory,
            clock_ms=clock,
            monotonic_ms=clock,
            workspace_claim_client=native_claims,
        )
        result = run.run(())
        assert result.loop_result.stop_code.value == "candidate_completed"
        calls = [(name, args) for name, args in client.calls if name == "execution.submit"]
        assert len(calls) == 1
        # Gateway's public typed execution.submit MUST carry an explicit
        # limit, otherwise Runtime's own default can exceed the caller grant.
        assert calls[0][1]["timeoutMs"] == 10_000


def test_gateway_effect_bridge_commits_intent_and_fence_before_physical_dispatch(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    with tempfile.TemporaryDirectory():
        observed_pre_dispatch = {"checked": False}

        def probe(arguments) -> None:
            with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
                continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
                step = continuity.load_current_tool_step()
                assert step.receipt is None
                assert step.fence is not None
                assert step.intent.runtime_operation == "workspace.exec"
                refs = arguments["authorityReferences"]
                assert any(
                    ref.get("type") == "dispatch_fence" and ref.get("digest") == step.fence.digest
                    for ref in refs
                )
                observed_pre_dispatch["checked"] = True

        client = GatewayExecutionFixture(pre_dispatch_probe=probe)
        factory = _factory(client)
        contract = _contract(factory)
        clock = FixedClock()
        run = HarnessAgentRun.create(
            pg_schema[0],
            pg_schema[1],
            contract,
            lambda _contract: _adapter(),
            tool_bridge_factory=factory,
            clock_ms=clock,
            monotonic_ms=clock,
            workspace_claim_client=native_claims,
        )
        result = run.run(())

        assert result.loop_result.stop_code.value == "candidate_completed"
        assert observed_pre_dispatch["checked"] is True
        names = [name for name, _ in client.calls]
        assert names == ["execution.submit", "execution.get", "execution.resolve"]
        assert client.calls[1][1]["requestId"] == client.calls[0][1]["requestId"]
        assert client.calls[2][1]["requestId"] == client.calls[0][1]["requestId"]
        assert client.calls[2][1]["capability"] == "execution.linux"
        assert names.count("execution.submit") == 1
        assert client.calls[1][1]["capability"] == "execution.linux"
        submit = client.calls[0][1]
        assert submit["capability"] == "execution.linux"
        assert submit["workspaceId"] == "ws-plugin-h2"
        assert submit["executable"] == "/usr/bin/rg"
        assert submit["timeoutMs"] == 5_000  # explicitly admitted value is unchanged
        assert submit["stdoutLimitBytes"] == 262_144
        assert submit["stderrLimitBytes"] == 262_144
        assert submit["requestId"].startswith("request:harness-gateway:")


@pytest.mark.parametrize("tamper", ("request_id", "capability"))
def test_gateway_resolution_mismatched_identity_never_attaches_job(tamper: str, pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    with tempfile.TemporaryDirectory():
        client = GatewayExecutionFixture(response_loss=True)
        original = client.call_tool

        def mismatched_owner_result(name, arguments):
            error, payload = original(name, arguments)
            if name == "execution.resolve":
                payload = dict(payload)
                payload[tamper] = "unrelated-owner-result"
            return error, payload

        client.call_tool = mismatched_owner_result
        factory = _factory(client)
        clock = FixedClock()
        run = HarnessAgentRun.create(
            pg_schema[0],
            pg_schema[1],
            _contract(factory),
            lambda _contract: _adapter(),
            tool_bridge_factory=factory,
            clock_ms=clock,
            monotonic_ms=clock,
            workspace_claim_client=native_claims,
        )
        result = run.run(())
        assert result.loop_result.stop_code.value == "runtime_unknown"
        names = [name for name, _ in client.calls]
        assert names == ["execution.submit", "execution.resolve"]


@pytest.mark.parametrize(
    "tamper",
    (
        "executable",
        "arguments",
        "client_request_id",
        "omit_run_contract_grant",
        "wrong_fence_digest",
        "duplicate_fence",
    ),
)
def test_durable_effect_handoff_rejects_post_intent_mutation_before_owner_call(
    tamper: str, pg_schema, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real PG18 Intent/Fence must bind exact physical request, not merely its ID.

    This is a malicious/buggy gateway adapter's handoff mutation, not a model
    permission test: the frozen physical request has already been journaled.
    No execution.submit may occur if its bytes or the bound fence drift.
    """
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from ordivon_harness.plugin_gateway_effect import PluginGatewayExecutionBridge
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    original = PluginGatewayExecutionBridge._with_dispatch_fence

    def mutate_after_preparation(request, fence):
        result = original(request, fence)
        execution = dict(result["execution"])
        refs = [dict(value) for value in execution["foreignReferences"]]
        if tamper == "executable":
            execution["executable"] = "/usr/bin/false"
        elif tamper == "arguments":
            execution["args"] = ["forged", "."]
        elif tamper == "client_request_id":
            result["clientRequestId"] = "request:forged-after-prepare"
        elif tamper == "omit_run_contract_grant":
            refs = [value for value in refs if value.get("type") != "tool_grant"]
        elif tamper == "wrong_fence_digest":
            refs[-1]["digest"] = canonical_digest({"forged": "fence"})
        elif tamper == "duplicate_fence":
            refs.append(dict(refs[-1]))
        execution["foreignReferences"] = refs
        result["execution"] = execution
        return result

    monkeypatch.setattr(
        PluginGatewayExecutionBridge, "_with_dispatch_fence", staticmethod(mutate_after_preparation)
    )
    client = GatewayExecutionFixture()
    factory = _factory(client)
    clock = FixedClock()
    run = HarnessAgentRun.create(
        pg_schema[0],
        pg_schema[1],
        _contract(factory),
        lambda _contract: _adapter(),
        tool_bridge_factory=factory,
        clock_ms=clock,
        monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    try:
        run.run(())
    except ToolBridgeError:
        pass
    assert not [name for name, _ in client.calls if name == "execution.submit"], (
        f"{tamper}: a request different from committed Tool Intent reached its Owner"
    )


def test_gateway_effect_bridge_reconciles_response_loss_without_redispatch(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    with tempfile.TemporaryDirectory():
        client = GatewayExecutionFixture(response_loss=True)
        factory = _factory(client)
        contract = _contract(factory)
        clock = FixedClock()
        adapter = _adapter()
        run = HarnessAgentRun.create(
            pg_schema[0],
            pg_schema[1],
            contract,
            lambda _contract: adapter,
            tool_bridge_factory=factory,
            clock_ms=clock,
            monotonic_ms=clock,
            workspace_claim_client=native_claims,
        )
        result = run.run(())

        assert result.loop_result.stop_code.value == "candidate_completed"
        names = [name for name, _ in client.calls]
        assert names == [
            "execution.submit",
            "execution.resolve",
            "execution.get",
            "execution.resolve",
        ]
        for index in (1, 2, 3):
            assert client.calls[index][1]["requestId"] == client.calls[0][1]["requestId"]
            assert client.calls[index][1]["capability"] == "execution.linux"
        assert names.count("execution.submit") == 1

        with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
            continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
            step = continuity.load_current_tool_step()
            assert step.receipt is not None
            assert step.receipt.reconciled is True
            assert step.receipt.runtime_job_ref == "job-h2"

        tool_messages = [
            message for message in adapter.requests[1].messages if message.get("role") == "tool"
        ]
        assert len(tool_messages) == 1
        assert tool_messages[0]["observation"]["status"] == "observed"


@pytest.mark.parametrize("mutation", ("missing_workspace", "wrong_workspace"))
def test_gateway_recovery_requires_owner_observed_workspace(mutation: str, pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    with tempfile.TemporaryDirectory():
        client = GatewayExecutionFixture(response_loss=True)
        original_call_tool = client.call_tool

        def forged_resolution(name, arguments):
            failed, payload = original_call_tool(name, arguments)
            if name == "execution.resolve":
                payload = dict(payload)
                if mutation == "missing_workspace":
                    payload.pop("workspace_id")
                else:
                    payload["workspace_id"] = "ws-different-job"
            return failed, payload

        client.call_tool = forged_resolution  # type: ignore[method-assign]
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
        assert names == ["execution.submit", "execution.resolve"]


def test_gateway_native_job_identity_cannot_rebind_to_another_request() -> None:
    # The same native job must not be attached to a different durable request
    # after a late submit receipt or a recovered resolution.
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)

    def submit(request_id: str) -> dict:
        return {
            "clientRequestId": request_id,
            "execution": {
                "workspaceId": "ws-plugin-h2",
                "foreignReferences": [],
                "executable": "/usr/bin/rg",
                "args": ["needle"],
                "cwdRelative": ".",
            },
        }

    first = adapter.call_tool("workspace.exec", submit("request:one"))
    assert first["jobId"] == client.native_id
    with pytest.raises(HarnessRuntimeClientError, match="binding|identity|request"):
        adapter.call_tool("workspace.exec", submit("request:other"))
    assert adapter._operation_requests[client.native_id] == "request:one"
    with pytest.raises(HarnessRuntimeClientError, match="binding|identity|request"):
        adapter.call_tool(
            "task.list",
            {"workspaceId": "ws-plugin-h2", "clientRequestId": "request:other"},
        )
    assert adapter._operation_requests[client.native_id] == "request:one"
    # Exact idempotent replay is still accepted.
    second = adapter.call_tool("workspace.exec", submit("request:one"))
    assert second["jobId"] == first["jobId"]


def test_gateway_same_request_cannot_rebind_to_different_native_operation() -> None:
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    args = {
        "clientRequestId": "request:one",
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "foreignReferences": [],
            "executable": "/usr/bin/rg",
        },
    }
    original_native = client.native_id
    original_ref = client.operation_ref
    adapter.call_tool("workspace.exec", args)
    client.native_id = "job-other"
    client.operation_ref = "ordivon-exec:v1:runtime.linux:job-other"
    with pytest.raises(HarnessRuntimeClientError, match="binding|identity|request"):
        adapter.call_tool("workspace.exec", args)
    assert adapter._operation_requests == {original_native: "request:one"}
    assert adapter._operation_refs == {original_native: original_ref}


def test_gateway_operation_ref_cannot_attach_to_a_different_job() -> None:
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)

    def submit(request_id: str) -> dict:
        return {
            "clientRequestId": request_id,
            "execution": {
                "workspaceId": "ws-plugin-h2",
                "foreignReferences": [],
                "executable": "/usr/bin/rg",
            },
        }

    original_job = client.native_id
    adapter.call_tool("workspace.exec", submit("request:one"))
    client.native_id = "job-alias"
    with pytest.raises(HarnessRuntimeClientError, match="binding"):
        adapter.call_tool("workspace.exec", submit("request:other"))
    assert adapter._operation_requests == {original_job: "request:one"}
    assert adapter._operation_refs == {original_job: client.operation_ref}


@pytest.mark.parametrize("invalid", ("terminal", "state"))
def test_gateway_rejected_submit_receipt_does_not_poison_operation_map(invalid: str) -> None:
    client = GatewayExecutionFixture()
    original = client.call_tool

    def forged(name, arguments):
        is_error, receipt = original(name, arguments)
        if name == "execution.submit":
            receipt = dict(receipt)
            if invalid == "terminal":
                receipt["terminal"] = None
            else:
                receipt.pop("state")
        return is_error, receipt

    client.call_tool = forged
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    with pytest.raises(HarnessRuntimeClientError):
        adapter.call_tool(
            "workspace.exec",
            {
                "clientRequestId": "request:untrusted",
                "execution": {
                    "workspaceId": "ws-plugin-h2",
                    "foreignReferences": [],
                    "executable": "/usr/bin/rg",
                },
            },
        )
    assert adapter._operation_refs == {}
    assert adapter._operation_requests == {}


def test_gateway_effect_bridge_propagates_cooperative_control_cancellation(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    with tempfile.TemporaryDirectory():
        clock = FixedClock()
        cancellation = CancellationToken(monotonic_ms=clock)
        client = GatewayExecutionFixture(cancellation=cancellation)
        factory = _factory(client)
        contract = _contract(factory)
        adapter = _adapter()
        run = HarnessAgentRun.create(
            pg_schema[0],
            pg_schema[1],
            contract,
            lambda _contract: adapter,
            tool_bridge_factory=factory,
            clock_ms=clock,
            monotonic_ms=clock,
            workspace_claim_client=native_claims,
        )
        result = run.run((), cancellation=cancellation)

        names = [name for name, _ in client.calls]
        assert names == ["execution.submit", "execution.cancel"]
        assert client.calls[1][1]["requestId"] == client.calls[0][1]["requestId"]
        assert client.calls[1][1]["capability"] == "execution.linux"
        assert result.loop_result.stop_code.value == "cancel_unknown"

        with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
            continuity = EventSourcedRunContinuity.open(store, "harness-run:plugin-h2")
            step = continuity.load_current_tool_step()
            assert step.receipt is not None
            assert step.receipt.status.value == "cancel-requested"
            assert step.receipt.runtime_job_ref == "job-h2"
            assert step.observation is not None
            assert step.observation["status"] == "cancel-requested"
            assert step.observation["structuredContent"]["cancellationAcknowledged"] is True


def test_gateway_bound_request_replay_never_resubmits_before_existing_owner_readback() -> None:
    """A known ToolIntent/Job binding must not produce a second physical submit.

    Different authenticated Gateway principals intentionally namespace the
    *same public requestId* into distinct native request keys. The local
    binding is not an across-process proof, but it must prevent a second
    submit before discovering that the original Owner identity changed.
    """
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    execution = {
        "clientRequestId": "request:bound-principal-original",
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "foreignReferences": [],
            "executable": "/usr/bin/rg",
            "args": ["needle"],
            "cwdRelative": ".",
        },
    }
    first = adapter.call_tool("workspace.exec", execution)
    assert first["jobId"] == client.native_id
    replay = adapter.call_tool("workspace.exec", execution)
    assert replay["jobId"] == first["jobId"]
    assert [name for name, _ in client.calls].count("execution.submit") == 1
    assert [name for name, _ in client.calls].count("execution.resolve") >= 1


def test_gateway_bound_request_missing_under_current_principal_is_unknown_without_second_submit() -> None:
    """A changed auth scope can hide the previous Native Job without deleting it.

    No new Gateway submit is permitted when the old local physical Job is
    known but the current verified principal resolves the public key absent.
    """

    class PrincipalChangedGateway(GatewayExecutionFixture):
        hidden_under_new_principal = False

        def call_tool(self, name, arguments):
            if name == "execution.resolve" and self.hidden_under_new_principal:
                self.calls.append((name, dict(arguments)))
                return False, {
                    "schema_version": 1,
                    "kind": "ordivon.gateway-execution-resolution",
                    "request_id": arguments["requestId"],
                    "capability": "execution.linux",
                    "owner_id": "runtime.linux",
                    "resolution": "absent",
                }
            return super().call_tool(name, arguments)

    client = PrincipalChangedGateway()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    execution = {
        "clientRequestId": "request:bound-before-auth-scope-change",
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "foreignReferences": [],
            "executable": "/usr/bin/rg",
            "args": ["needle"],
        },
    }
    first = adapter.call_tool("workspace.exec", execution)
    assert first["jobId"] == client.native_id
    client.hidden_under_new_principal = True
    with pytest.raises(HarnessRuntimeClientError, match="bound|existing|original|absent"):
        adapter.call_tool("workspace.exec", execution)
    assert [name for name, _ in client.calls].count("execution.submit") == 1
    assert adapter._operation_requests == {client.native_id: execution["clientRequestId"]}


@pytest.mark.parametrize("strict_guard", ("missing_port", "revoked_port"))
def test_bound_replay_cannot_observe_legacy_job_before_required_workspace_admission(
    strict_guard: str,
) -> None:
    """Gateway GET may reconcile or dispatch in some Legacy Runtime owners.

    No locally bound replay may bypass the required Native effect admission
    just because it avoids a second execution.submit. Unlike the Fresh PG
    observe path, the historical Runtime observe can dispatch an Accepted
    Job. This test is a source-side negative, not an installed OS guarantee.
    """

    class RevokedPort:
        def require_effect_ready(self, **_kwargs):
            raise HarnessWorkspaceAdmissionUnavailable("revoked Native claim")

    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(
        factory.component,
        client,
        factory.execution_grant,
        workspace_admission=(None if strict_guard == "missing_port" else RevokedPort()),
        require_workspace_admission=True,
        run_ref="run:original-claim" if strict_guard == "revoked_port" else None,
        grant_digest=_digest("original-native-grant") if strict_guard == "revoked_port" else None,
    )
    request_id = "request:strict-bound-original-native-job"
    adapter._operation_requests[client.native_id] = request_id
    adapter._operation_refs[client.native_id] = client.operation_ref
    with pytest.raises(HarnessWorkspaceAdmissionUnavailable):
        adapter.call_tool(
            "workspace.exec",
            {
                "clientRequestId": request_id,
                "execution": {
                    "workspaceId": "ws-plugin-h2",
                    "foreignReferences": [],
                    "executable": "/usr/bin/rg",
                    "args": ["needle"],
                },
            },
        )
    assert client.calls == []


@pytest.mark.parametrize(
    "replay_mutation",
    ("args", "executable", "timeout", "foreignReferences"),
)
def test_gateway_bound_original_job_rejects_same_request_id_but_changed_physical_bytes(
    replay_mutation: str,
) -> None:
    """A local replay must preserve the Owner's exact operation identity.

    The original Runtime would reject idempotency-key reuse with different
    physical request bytes. Replacing submit with resolve/get must not
    silently skip that predicate and return the old Job as if it ran the
    mutated command. This remains an ephemeral source guard; original PG
    durable ToolIntent is the cross-process authority.
    """
    client = GatewayExecutionFixture()
    factory = _factory(client)
    adapter = GatewayMcpRuntimeAdapter(factory.component, client, factory.execution_grant)
    original = {
        "clientRequestId": "request:bound-exact-original-physical-command",
        "execution": {
            "workspaceId": "ws-plugin-h2",
            "foreignReferences": [],
            "executable": "/usr/bin/rg",
            "args": ["needle"],
            "cwdRelative": ".",
            "timeoutMs": 1000,
        },
    }
    first = adapter.call_tool("workspace.exec", original)
    assert first["jobId"] == client.native_id
    replay = {
        "clientRequestId": original["clientRequestId"],
        "execution": dict(original["execution"]),
    }
    changed = replay["execution"]
    if replay_mutation == "args":
        changed["args"] = ["different-search"]
    elif replay_mutation == "executable":
        changed["executable"] = "/usr/bin/false"
    elif replay_mutation == "timeout":
        changed["timeoutMs"] = 900
    else:
        changed["foreignReferences"] = [{
            "namespace": "ordivon.fake",
            "type": "source",
            "id": "unrelated",
            "generation": "1",
            "digest": _digest("foreign"),
        }]
    with pytest.raises(HarnessRuntimeClientError, match="original|bytes|request|digest"):
        adapter.call_tool("workspace.exec", replay)
    assert [name for name, _ in client.calls].count("execution.submit") == 1
    assert [name for name, _ in client.calls].count("execution.get") == 0
