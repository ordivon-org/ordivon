"""The V1 operation reference names a transport, not an implicit capability."""

import asyncio
from dataclasses import replace

import pytest
from mcp import Client
from test_execution_explicit_composition import RecordedOwner

from ordivon_gateway.logic.routing import default_routes
from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayError, GatewayService

REF = "ordivon-exec:v1:runtime.linux:job-composed"
CUSTOM = "execution.study"
LINUX = default_routes()["execution.linux"]
STUDY = replace(LINUX, capability=CUSTOM)


@pytest.mark.parametrize(
    "method", ["execution_get", "execution_cancel", "execution_inspect", "artifact_read"]
)
@pytest.mark.parametrize("key", [None, "runtime.release.linux", "execution.windows"])
def test_no_execution_reader_or_effect_by_endpoint_name_alone(method, key):
    caller = RecordedOwner()
    routes = {key: default_routes()[key]} if key else {}
    gateway = GatewayService(caller, routes)
    args = (REF, "attempt-composed.stdout") if method == "artifact_read" else (REF,)
    with pytest.raises(GatewayError):
        asyncio.run(getattr(gateway, method)(*args))
    assert caller.calls == []


def test_renamed_capability_keeps_identity_through_submission_and_recovery():
    caller = RecordedOwner()
    routes = {CUSTOM: STUDY}
    gateway = GatewayService(caller, routes)
    routes.clear()

    async def run():
        submitted = await gateway.execution_submit(
            capability=CUSTOM, request_id="rid", workspace_id="ws", executable="printf", args=[]
        )
        assert submitted.operation_ref == REF
        recovered = await gateway.execution_resolve(capability=CUSTOM, request_id="rid")
        assert recovered.operation_ref == REF
        assert (await gateway.execution_get(REF)).capability == CUSTOM
        assert (await gateway.execution_cancel(REF)).capability == CUSTOM

    asyncio.run(run())
    assert [row[1] for row in caller.calls].count("workspace.exec") == 1


@pytest.mark.parametrize("method", ["execution_get", "execution_cancel"])
def test_ambiguous_alias_requires_explicit_capability_and_mcp_preserves_it(method):
    caller = RecordedOwner()
    gateway = GatewayService(caller, {CUSTOM: STUDY, LINUX.capability: LINUX})
    with pytest.raises(GatewayError):
        asyncio.run(getattr(gateway, method)(REF))
    assert not caller.calls

    async def run():
        async with Client(build_server(gateway), raise_exceptions=True) as client:
            for capability in (CUSTOM, LINUX.capability):
                result = await client.call_tool(
                    method.replace("_", "."), {"operationRef": REF, "capability": capability}
                )
                assert result.structured_content["capability"] == capability

    asyncio.run(run())


@pytest.mark.parametrize(
    "context,expected", [("", ""), (None, "trusted_local"), ("contained_local", "contained_local")]
)
def test_only_absent_context_selects_the_route_default(context, expected):
    caller = RecordedOwner()
    gateway = GatewayService(caller)
    asyncio.run(
        gateway.execution_submit(
            capability=LINUX.capability,
            request_id="rid",
            workspace_id="ws",
            executable="printf",
            args=[],
            context=context,
        )
    )
    assert len(caller.calls) == 1
    assert caller.calls[0][2]["execution"]["executionProfile"] == expected


def test_discovery_and_dispatch_share_an_immutable_route_snapshot():
    service = GatewayService(RecordedOwner(), {CUSTOM: STUDY})
    with pytest.raises(TypeError):
        service._routes[CUSTOM] = LINUX
    assert service._routes is service._catalog._routes
    assert service.system_describe().capabilities == [CUSTOM]


@pytest.mark.parametrize("observation", [None, 1, "true", "false", {}, object()])
def test_no_truthy_or_missing_configuration_can_claim_transport_ready(observation):
    caller = RecordedOwner()
    if observation is not None:
        caller.is_configured = lambda endpoint: observation
    service = GatewayService(caller)
    assert not any(target.configured for target in service.system_describe().owners)
    capabilities = asyncio.run(service.capability_describe()).capabilities
    assert not any(cap.configured or cap.available for cap in capabilities)
    assert all(cap.readiness_state == "unknown" for cap in capabilities)
    for capability in ("execution.linux", "continuity.external"):
        inquiry = asyncio.run(service.capability_inquire(capability=capability))
        evidence = [
            fact.state
            for fact in inquiry.inquiry.facts
            if fact.predicate == "gateway.owner_endpoint_qualified"
        ]
        assert evidence == ["unobserved"]
    assert not caller.calls


def test_inquiry_uses_one_transport_snapshot_and_refreshes_on_next_request():
    class Changing:
        reads = 0
        calls = 0

        def is_configured(self, endpoint):
            assert endpoint == LINUX.owner_id
            self.reads += 1
            return self.reads == 1

        async def call_tool(self, endpoint, tool, args):
            assert (endpoint, tool) == (LINUX.owner_id, "runtime.describe")
            self.calls += 1
            return {
                "schemaVersion": 1,
                "node": {"nodeId": "native-linux"},
                "targets": [{"target": "local_linux", "configured": True, "available": True}],
            }

    async def run():
        caller = Changing()
        gateway = GatewayService(caller, {CUSTOM: STUDY})
        first = await gateway.capability_inquire(capability=CUSTOM)
        assert first.readiness_state == "ready"
        assert not any(step.operation for step in first.inquiry.next_checks)
        assert (caller.reads, caller.calls) == (1, 1)
        second = await gateway.capability_inquire(capability=CUSTOM)
        assert second.readiness_state != "ready"
        assert (caller.reads, caller.calls) == (2, 1)

    asyncio.run(run())


def test_agent_tools_list_exposes_routing_without_an_implicit_grant():
    async def run():
        async with Client(
            build_server(GatewayService(RecordedOwner())), raise_exceptions=True
        ) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            tool = tools["system.describe"]
            assert tool.annotations.read_only_hint is True
            operation = tool.meta["org.ordivon/operation"]
            assert operation["effects"] == ["read"]
            assert operation["grantsAuthorization"] is False
            assert operation["ownerIdMeaning"] == "routing_target"
            assert operation["verifiedHttpReattachment"] == [
                "operationRef",
                "requestId",
                "capability",
            ]
            assert operation["localReattachment"] == "original_capability_or_unique_route"
            response = (await client.call_tool("system.describe", {})).structured_content
            roles = {row["owner_id"]: row["role"] for row in response["owners"]}
            assert roles["runtime.linux"] != roles["runtime.harness"]
            assert all("owner" not in role.lower() for role in roles.values())
            assert response["truth_role"] == "non-authoritative-routing-projection"

    asyncio.run(run())
