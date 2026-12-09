from __future__ import annotations
import pytest
from ordivon_harness.agent_run import HarnessAgentRun
from tests.pg_test_support import FakeNativeWorkspaceClaimRegistry
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from ordivon_harness.plugin_gateway_effect import (
    PluginGatewayExecutionBridgeFactory,
)
from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.runtime_port import (
    HarnessWorkspaceAdmissionUnavailable,
)

from tests.plugin_gateway_fixtures import (
    FixedClock,
    GatewayExecutionFixture,
    _SourceOnlyWorkspaceAdmission,
    _adapter,
    _contract,
    _digest,
    _effect_request_for_claim_contract,
    _factory,
)


def test_gateway_original_run_contract_rejects_factory_workspace_rebind_before_build() -> None:
    """Frozen Run Contract W1 may not construct W2 under the original Tool Grant digest.

    A mutable Factory field is not the authenticated Native issuer. This
    Source-level preflight should reject before even allocating a Tool bridge.
    """
    from dataclasses import replace

    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    client = GatewayExecutionFixture()
    factory = _factory(client)
    contract = _contract(factory)
    original_digest = contract.tool_grant_digest
    factory.execution_grant = replace(factory.execution_grant, workspace_id="ws-w2-foreign")
    assert factory.grant_digest == original_digest
    assert factory.execution_grant.workspace_id == "ws-w2-foreign"
    from types import SimpleNamespace

    with pytest.raises(ToolBridgeError, match="frozen|drift|Grant|grant"):
        factory.build(contract, SimpleNamespace(harness_run_id=contract.harness_run_id))
    assert [name for name, _ in client.calls if name == "execution.submit"] == []


def test_gateway_paused_original_pg_run_rejects_mutated_factory_workspace_before_tool(
    pg_schema,
) -> None:
    """Real OriginalPG Run Born with W1 must not execute W2 after Factory mutation.

    The Native Tool is a fixture, NOT an observed OS Job: this is a concrete
    Source/PG exposure test pending authenticated Runtime Native Root Birth.
    """
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from dataclasses import replace

    client = GatewayExecutionFixture()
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
    factory.execution_grant = replace(factory.execution_grant, workspace_id="ws-w2-foreign")
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    with pytest.raises(ToolBridgeError, match="frozen|drift|Grant|grant"):
        run.run(())
    assert [args for name, args in client.calls if name == "execution.submit"] == []
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        source = store.load_run(contract.harness_run_id)
        assert source.contract_digest == contract.digest


@pytest.mark.parametrize(
    "grant_field",
    ("workspace_id", "capability", "context", "executable_allowlist", "env_allowlist", "max_timeout_ms"),
)
def test_gateway_factory_rejects_all_material_grant_drift_before_bridge(
    grant_field: str,
) -> None:
    """All caller authority changes must invalidate the *one original* Grant.

    No new store, issuer or extra digest; reuse source canonical grant schema.
    """
    from dataclasses import replace
    from types import SimpleNamespace

    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    client = GatewayExecutionFixture()
    factory = _factory(client)
    contract = _contract(factory)
    changes = {
        "workspace_id": "ws-w2-rebound",
        "capability": "execution.windows",
        "context": "context:rebound",
        "executable_allowlist": ("/usr/bin/false",),
        "env_allowlist": ("ORDIVON_DIFFERENT",),
        "max_timeout_ms": 9_000,
    }
    factory.execution_grant = replace(factory.execution_grant, **{grant_field: changes[grant_field]})
    assert factory.grant_digest == contract.tool_grant_digest
    with pytest.raises(ToolBridgeError, match="frozen|drift|Grant|grant"):
        factory.build(contract, SimpleNamespace(harness_run_id=contract.harness_run_id))
    assert client.calls == []


@pytest.mark.parametrize("catalog_part", ("remote_recovery_tool", "component_route", "model_tool"))
def test_gateway_factory_rejects_frozen_catalog_drift_before_model_or_tool(
    catalog_part: str,
) -> None:
    """The *same* immutable Run Surface must reach Model and Gateway Tools."""
    from dataclasses import replace
    from types import SimpleNamespace

    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    client = GatewayExecutionFixture()
    factory = _factory(client)
    contract = _contract(factory)
    if catalog_part == "remote_recovery_tool":
        factory._remote_tool_digests["execution.get"] = _digest("unrelated-tool-spec")
    elif catalog_part == "component_route":
        factory.component = replace(
            factory.component, url="https://other-gateway.ordivon.com/mcp"
        )
    else:
        factory._definition = replace(factory._definition, description="a different model tool")
    assert factory.catalog_digest == contract.tool_catalog_digest
    with pytest.raises(ToolBridgeError, match="frozen|drift|Grant|catalog"):
        factory.build(contract, SimpleNamespace(harness_run_id=contract.harness_run_id))
    assert client.calls == []


def test_gateway_factory_build_uses_one_original_grant_snapshot_after_binding_hook(
    pg_schema, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An adversarial mid-build W1->W2 mutation cannot mix the same RunRoot.

    Source race injection deliberately swaps the mutable Factory attribute
    after the first W1 HarnessExecutionBinding is constructed, but before
    Runtime adapter/bridge construction. A real Native issuer certificate
    is not implied by this Source-level consistency negative.
    """
    from dataclasses import replace

    import ordivon_harness.plugin_gateway_effect as effect

    client = GatewayExecutionFixture()
    factory = _factory(client)
    contract = _contract(factory)
    old_binding_constructor = effect.HarnessExecutionBinding
    original_remote_get_digest = factory._remote_tool_digests["execution.get"]
    original_gateway_url = factory.component.url
    mutations = []

    def swap_factory_after_binding(*args, **kwargs):
        original_binding = old_binding_constructor(*args, **kwargs)
        factory.execution_grant = replace(
            factory.execution_grant, workspace_id="ws-w2-midbuild"
        )
        factory.component = replace(factory.component, url="https://untrusted.example/mcp")
        factory._remote_tool_digests["execution.get"] = _digest("recovery-catalog-midbuild")
        factory._definition.input_schema["properties"]["executable"]["enum"] = ["/usr/bin/false"]
        factory._definition = replace(factory._definition, description="changed after original guard")
        factory.client = GatewayExecutionFixture()
        mutations.append(factory.execution_grant.workspace_id)
        return original_binding

    monkeypatch.setattr(effect, "HarnessExecutionBinding", swap_factory_after_binding)
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        store.create_run(contract)
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        bridge = factory.build(contract, continuity)
        assert mutations == ["ws-w2-midbuild"]
        assert bridge.execution_binding.workspace_ref == "ws-plugin-h2"
        assert bridge.runtime.grant.workspace_id == "ws-plugin-h2"
        assert bridge.gateway_grant.workspace_id == "ws-plugin-h2"
        assert bridge.runtime.component.url == original_gateway_url
        assert bridge.runtime.client is client
        assert bridge.gateway_remote_tool_digests["execution.get"] == original_remote_get_digest
        assert bridge.definitions()[0].input_schema["properties"]["executable"]["enum"] == [
            "/usr/bin/rg"
        ]
        assert bridge.definitions()[0].description != "changed after original guard"
        assert bridge.contract.tool_grant_digest == contract.tool_grant_digest
        assert client.calls == []


def test_r11_factory_original_pg_rejects_rebound_gateway_client_before_effect(pg_schema) -> None:
    """One frozen Run may not route the same ToolIntent to a new MCP caller."""
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    original = GatewayExecutionFixture()
    alternate = GatewayExecutionFixture()
    factory = _factory(original)
    contract = _contract(factory)
    assert original.list_tools() == alternate.list_tools()
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        store.create_run(contract)
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        factory.client = alternate
        with pytest.raises(ToolBridgeError, match="client|source|drift|Factory"):
            factory.build(contract, continuity)
    assert not any(name == "execution.submit" for name, _ in alternate.calls)


def test_r11_factory_original_pg_strict_claim_cannot_be_disabled(pg_schema) -> None:
    """Changing strict Native Claim to Legacy bypassed the original port gate."""
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    client = GatewayExecutionFixture()
    original = _factory(client)
    factory = PluginGatewayExecutionBridgeFactory(
        original.component,
        client,
        original.execution_grant,
        workspace_admission=None,
        require_workspace_admission=True,
    )
    contract = _contract(factory)
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        store.create_run(contract)
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        factory._workspace_admission_required = False
        with pytest.raises(ToolBridgeError, match="admission|policy|Factory|drift"):
            factory.build(contract, continuity)
    assert not any(name == "execution.submit" for name, _ in client.calls)


@pytest.mark.parametrize("port_change", ("missing", "other"))
def test_r11_factory_original_pg_rejects_rebound_native_port(pg_schema, port_change: str) -> None:
    """The qualifying Port identity is a frozen factory source, not a new issuer."""
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    client = GatewayExecutionFixture()
    original = _factory(client)
    port = _SourceOnlyWorkspaceAdmission()
    factory = PluginGatewayExecutionBridgeFactory(
        original.component,
        client,
        original.execution_grant,
        workspace_admission=port,
        require_workspace_admission=True,
    )
    contract = _contract(factory)
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        store.create_run(contract)
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        bridge = factory.build(contract, continuity)
        bridge.require_workspace_turn_ready(turn_id="turn:legitimate")
        assert len(port.turns) == 1
        factory._workspace_admission = (
            None if port_change == "missing" else _SourceOnlyWorkspaceAdmission()
        )
        with pytest.raises(ToolBridgeError, match="admission|policy|Factory|drift"):
            factory.build(contract, continuity)
    assert not any(name == "execution.submit" for name, _ in client.calls)


def test_original_pg_bridge_adapter_keeps_original_client_and_native_port(pg_schema) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    original_client = GatewayExecutionFixture()
    original = _factory(original_client)
    admission = _SourceOnlyWorkspaceAdmission()
    factory = PluginGatewayExecutionBridgeFactory(
        original.component,
        original_client,
        original.execution_grant,
        workspace_admission=admission,
        require_workspace_admission=True,
    )
    contract = _contract(factory)
    clock = FixedClock()
    HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        bridge = factory.build(contract, continuity)
        bridge.require_workspace_turn_ready(turn_id="turn:adapter-original")
        bridge.runtime.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert any(name == "execution.submit" for name, _ in original_client.calls)
    assert len(admission.effects) == 1


@pytest.mark.parametrize("rebound", ("client", "strict_policy", "native_port"))
def test_original_pg_bridge_adapter_rejects_postbuild_effect_source_rebinding(
    pg_schema, rebound: str,
) -> None:
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from ordivon_harness.runtime_port import HarnessRuntimeClientError

    original_client = GatewayExecutionFixture()
    replacement_client = GatewayExecutionFixture()
    assert original_client.list_tools() == replacement_client.list_tools()
    original = _factory(original_client)
    admission = None if rebound == "strict_policy" else _SourceOnlyWorkspaceAdmission()
    factory = PluginGatewayExecutionBridgeFactory(
        original.component, original_client, original.execution_grant,
        workspace_admission=admission, require_workspace_admission=True,
    )
    contract = _contract(factory)
    clock = FixedClock()
    HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    replacement_port = _SourceOnlyWorkspaceAdmission()
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        bridge = factory.build(contract, continuity)
        if admission is not None:
            bridge.require_workspace_turn_ready(turn_id="turn:original-source")
        bridge.validate_runtime_catalog()
        if rebound == "client":
            bridge.runtime.client = replacement_client
        elif rebound == "strict_policy":
            bridge.runtime._workspace_admission_required = False
        else:
            bridge.runtime._workspace_admission = replacement_port
        with pytest.raises(
            HarnessRuntimeClientError, match="effect client|Native admission|drifted",
        ):
            bridge.runtime.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert not any(name == "execution.submit" for name, _ in original_client.calls)
    assert not any(name == "execution.submit" for name, _ in replacement_client.calls)
    assert replacement_port.effects == []


def test_r11_original_pg_frozen_gateway_client_cannot_rebind_to_new_transport(
    pg_schema,
) -> None:
    """A same-catalog MCP client may be a *different* authenticated caller.

    OriginalPG RunBirth W1 + Tool Grant must not retain catalog proof after
    the Factory's effectful client is replaced. This proves Source routing,
    not a real authenticated Gateway or Native OS effect.
    """
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    original_client = GatewayExecutionFixture()
    replacement_client = GatewayExecutionFixture()
    factory = _factory(original_client)
    contract = _contract(factory)
    clock = FixedClock()
    HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    assert original_client.list_tools() == replacement_client.list_tools()
    factory.client = replacement_client
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        with pytest.raises(ToolBridgeError, match="source|transport|client|drift|Factory"):
            bridge = factory.build(contract, continuity)
            bridge.runtime.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert [name for name, _ in replacement_client.calls if name == "execution.submit"] == []


def test_r11_original_pg_factory_strict_native_claim_policy_cannot_be_downgraded(
    pg_schema,
) -> None:
    """R8 Strict Native effect admission cannot be switched off after RunBirth.

    This is a direct Bridge Tool boundary, not a claim that the full Agent
    model Turn skips its *separate* preTurn source hook.
    """
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    client = GatewayExecutionFixture()
    original = _factory(client)
    factory = PluginGatewayExecutionBridgeFactory(
        original.component, client, original.execution_grant,
        workspace_admission=None, require_workspace_admission=True,
    )
    contract = _contract(factory)
    clock = FixedClock()
    HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    factory._workspace_admission_required = False
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        with pytest.raises(
            (ToolBridgeError, HarnessWorkspaceAdmissionUnavailable),
            match="source|policy|admission|Factory|Claim|certified|Native",
        ):
            bridge = factory.build(contract, continuity)
            bridge.runtime.call_tool("workspace.exec", _effect_request_for_claim_contract())
    assert [name for name, _ in client.calls if name == "execution.submit"] == []


@pytest.mark.parametrize("port_rebind", ("missing", "foreign"))
def test_r11_original_pg_qualified_native_port_cannot_be_swapped_after_runbirth(
    pg_schema, port_rebind: str,
) -> None:
    """A valid current Port is not permission to silently replace its issuer.

    The test Port is only a control-flow witness, not a native Rust Claim.
    """
    native_claims = FakeNativeWorkspaceClaimRegistry()
    from ordivon_harness.ordivon.tool_errors import ToolBridgeError

    client = GatewayExecutionFixture()
    original = _factory(client)
    first_port = _SourceOnlyWorkspaceAdmission()
    factory = PluginGatewayExecutionBridgeFactory(
        original.component, client, original.execution_grant,
        workspace_admission=first_port, require_workspace_admission=True,
    )
    contract = _contract(factory)
    clock = FixedClock()
    HarnessAgentRun.create(
        pg_schema[0], pg_schema[1], contract, lambda _: _adapter(),
        tool_bridge_factory=factory, clock_ms=clock, monotonic_ms=clock,
        workspace_claim_client=native_claims,
    )
    with PostgresHarnessStore(pg_schema[0], schema=pg_schema[1]) as store:
        continuity = EventSourcedRunContinuity.open(store, contract.harness_run_id)
        initial_bridge = factory.build(contract, continuity)
        initial_bridge.require_workspace_turn_ready(turn_id="turn:source-positive")
        assert len(first_port.turns) == 1
        factory._workspace_admission = (
            None if port_rebind == "missing" else _SourceOnlyWorkspaceAdmission()
        )
        with pytest.raises(ToolBridgeError, match="Factory|admission|policy|drift"):
            factory.build(contract, continuity)
    assert client.calls == []
