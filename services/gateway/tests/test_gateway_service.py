from __future__ import annotations

import asyncio
from typing import Any

import pytest
from jsonschema.validators import validator_for
from mcp import Client
from mcp.types import Tool

from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayError, GatewayService
from ordivon_gateway.transport.upstream import OwnerCallError


class FakeOwnerCaller:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.responses: dict[tuple[str, str], dict[str, Any] | list[dict[str, Any]]] = {}

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((owner_id, tool_name, arguments))
        key = (owner_id, tool_name)
        if key not in self.responses:
            raise AssertionError(f"unexpected owner call: {key}")
        response = self.responses[key]
        if isinstance(response, list):
            if not response:
                raise AssertionError(f"exhausted owner response sequence: {key}")
            return response.pop(0)
        return response


def test_retired_external_capability_is_not_discoverable_or_executable() -> None:
    service = GatewayService(FakeOwnerCaller())

    async def scenario() -> None:
        with pytest.raises(GatewayError, match="unknown capability"):
            await service.capability_describe("execution.partner")
        with pytest.raises(GatewayError, match="unknown capability"):
            await service.execution_resolve(capability="execution.partner", request_id="missing")

    asyncio.run(scenario())


def test_current_mcp_sdk_accepts_runtime_tool_outcome_union_schema() -> None:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {
            "Success": {
                "type": "object",
                "properties": {"jobId": {"type": "string"}},
                "required": ["jobId"],
            },
            "Error": {
                "type": "object",
                "properties": {"error": {"type": "object"}},
                "required": ["error"],
            },
        },
        "oneOf": [{"$ref": "#/$defs/Success"}, {"$ref": "#/$defs/Error"}],
    }
    tool = Tool.model_validate(
        {
            "name": "runtime.synthetic",
            "description": "Runtime ToolOutcome compatibility fixture",
            "inputSchema": {"type": "object"},
            "outputSchema": schema,
        }
    )
    assert tool.output_schema is not None
    assert tool.output_schema.get("type") is None
    assert len(tool.output_schema["oneOf"]) == 2


def test_gateway_server_registers_sdk_open_telemetry_middleware() -> None:
    from mcp.server._otel import OpenTelemetryMiddleware

    server = build_server(GatewayService(FakeOwnerCaller()))
    assert any(isinstance(item, OpenTelemetryMiddleware) for item in server.middleware)


def test_windows_context_is_dynamic_data_not_gateway_schema_enum() -> None:
    caller = FakeOwnerCaller()
    service = GatewayService(caller)

    async def scenario() -> None:
        async with Client(build_server(service), raise_exceptions=True) as client:
            tools = await client.list_tools()
            by_name = {tool.name: tool for tool in tools.tools}
            assert client.server_info is not None
            assert client.server_info.name == "ordivon-gateway"
            assert client.server_info.version == __import__(
                "importlib.metadata", fromlist=["version"]
            ).version("ordivon-gateway")
            assert set(by_name) == {
                "system.describe",
                "skills.call",
                "capability.describe",
                "capability.inquire",
                "capability.resolve",
                "capability.search",
                "execution.submit",
                "execution.resolve",
                "execution.get",
                "execution.inspect",
                "execution.cancel",
                "runtime.release.apply",
                "runtime.release.get",
                "artifact.read",
                "host.status",
                "actor.declare",
                "work.create",
                "work.get",
                "work.list",
                "work.snapshot.commit",
                "space.create",
                "space.get",
                "space.list",
                "space.participation.set",
                "space.participation.list",
                "space.subject.list",
                "topic.create",
                "topic.cursor.ack",
                "topic.cursor.get",
                "topic.list",
                "topic.resume",
                "topic.state.set",
                "message.get",
                "message.post",
                "message.search",
                "message.relation.add",
                "message.relation.list",
                "subscription.follow",
                "subscription.list",
                "subscription.unfollow",
                "attention.get",
                "attention.delta",
                "attention.ack",
                "attention.reentry",
            }
            assert tools.ttl_ms == 0
            assert tools.cache_scope == "private"
            assert "capability.list" not in by_name
            assert "capability.describe" in by_name
            submit = by_name["execution.submit"].input_schema
            context_schema = submit["properties"]["context"]
            assert "enum" not in context_schema
            validator = validator_for(submit)(submit).evolve(schema=context_schema)
            for value in (None, "", "arbitrary-context", {}, {"arbitrary": [1, None]}):
                assert validator.is_valid(value)
            for value in (False, 0, 1.25, [], ["arbitrary-context"]):
                assert not validator.is_valid(value)
            assert "enum" not in submit["properties"]["capability"]
            assert "stdoutLimitBytes" in submit["properties"]
            assert "stderrLimitBytes" in submit["properties"]

    asyncio.run(scenario())


def test_host_pagination_bounds_are_discoverable_before_owner_call() -> None:
    """Gateway advertises the Host's admissible bounds, not merely an int."""
    caller = FakeOwnerCaller()

    async def scenario() -> None:
        async with Client(build_server(GatewayService(caller)), raise_exceptions=True) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            for tool, minimum in (("space.get", 1_048_576), ("topic.resume", 131_072)):
                bound = tools[tool].input_schema["properties"]["maxBytes"]
                assert bound["minimum"] == minimum, (tool, bound)
                assert bound["maximum"] == 4_194_304, (tool, bound)
            assert caller.calls == []

    asyncio.run(scenario())


def test_system_description_uses_package_release_identity() -> None:
    service = GatewayService(FakeOwnerCaller())
    assert service.system_describe().gateway_version == __import__(
        "importlib.metadata", fromlist=["version"]
    ).version("ordivon-gateway")


def test_execution_submit_lowers_linux_without_leaking_owner_schema() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "workspace.exec")] = {
        "jobId": "job-linux-1",
        "status": "working",
        "executionTerminal": False,
        "deliveryDisposition": "in_progress",
        "someFutureRuntimeField": {"must": "not leak"},
    }
    service = GatewayService(caller)

    receipt = asyncio.run(
        service.execution_submit(
            capability="execution.linux",
            request_id="req-1",
            workspace_id="ws-1",
            executable="/usr/bin/python3",
            args=["-V"],
            cwd_relative=".",
            context="contained_local",
            timeout_ms=30_000,
            stdout_limit_bytes=262_144,
            stderr_limit_bytes=131_072,
            authority_references=[
                {
                    "namespace": "ordivon.harness",
                    "type": "dispatch_fence",
                    "id": "fence:1",
                    "digest": "sha256:fence",
                }
            ],
        )
    )

    assert receipt.operation_ref == "ordivon-exec:v1:runtime.linux:job-linux-1"
    assert receipt.native_id == "job-linux-1"
    assert receipt.state == "working"
    assert receipt.terminal is False
    assert not hasattr(receipt, "someFutureRuntimeField")
    owner, tool, payload = caller.calls[-1]
    assert (owner, tool) == ("runtime.linux", "workspace.exec")
    assert payload["clientRequestId"] == "req-1"
    execution = payload["execution"]
    assert execution["executionTarget"] == "local_linux"
    assert execution["executionProfile"] == "contained_local"
    assert execution["stdoutLimitBytes"] == 262_144
    assert execution["stderrLimitBytes"] == 131_072
    assert "windowsAuthority" not in execution
    assert execution["foreignReferences"] == [
        {
            "namespace": "ordivon.harness",
            "type": "dispatch_fence",
            "id": "fence:1",
            "digest": "sha256:fence",
        }
    ]


@pytest.mark.parametrize("field", ("stdout_limit_bytes", "stderr_limit_bytes"))
@pytest.mark.parametrize("invalid", (0, -1, True, 1.0, "1048576", 2**65))
def test_execution_output_limit_invalid_must_fail_before_owner_call(
    field: str, invalid: object
) -> None:
    """Caller-selected physical byte ceilings are not approximate values."""
    caller = FakeOwnerCaller()
    with pytest.raises(GatewayError, match="positive JSON integer"):
        asyncio.run(
            GatewayService(caller).execution_submit(
                capability="execution.linux",
                request_id="req:source-bound",
                workspace_id="ws-source-bound",
                executable="/usr/bin/printf",
                args=["hello"],
                **{field: invalid},
            )
        )
    assert caller.calls == []


def test_execution_submit_windows_context_routes_legacy_or_structured_without_interpretation() -> (
    None
):
    caller = FakeOwnerCaller()
    caller.responses[("runtime.windows", "workspace.exec")] = {
        "jobId": "job-win-1",
        "status": "accepted",
        "executionTerminal": False,
        "deliveryDisposition": "committed",
    }
    service = GatewayService(caller)

    asyncio.run(
        service.execution_submit(
            capability="execution.windows",
            request_id="req-win",
            workspace_id="ws-win",
            executable=r"C:\Windows\System32\whoami.exe",
            args=[],
            context="active_user",
        )
    )
    _, _, payload = caller.calls[-1]
    assert payload["execution"]["executionTarget"] == "windows_native"
    assert payload["execution"]["executionProfile"] == "trusted_local"
    assert payload["execution"]["windowsAuthority"] == "active_user"

    caller.responses[("runtime.windows", "workspace.exec")]["jobId"] = "job-win-2"
    asyncio.run(
        service.execution_submit(
            capability="execution.windows",
            request_id="req-future",
            workspace_id="ws-win",
            executable=r"C:\Windows\System32\whoami.exe",
            args=[],
            context="future_provider_context",
        )
    )
    assert caller.calls[-1][2]["execution"]["windowsAuthority"] == "future_provider_context"

    caller.responses[("runtime.windows", "workspace.exec")]["jobId"] = "job-win-structured"
    structured_context = {"identity": "active_user", "privilege": "elevated"}
    asyncio.run(
        service.execution_submit(
            capability="execution.windows",
            request_id="req-structured",
            workspace_id="ws-win",
            executable=r"C:\Windows\System32\whoami.exe",
            args=[],
            context=structured_context,
        )
    )
    structured_execution = caller.calls[-1][2]["execution"]
    assert structured_execution["windowsContext"] == structured_context
    assert "windowsAuthority" not in structured_execution

    caller.responses[("runtime.windows", "workspace.exec")]["jobId"] = "job-win-3"
    asyncio.run(
        service.execution_submit(
            capability="execution.windows",
            request_id="req-env",
            workspace_id="ws-win",
            executable=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            args=["-NoProfile"],
            context="active_user",
            env={
                "ORDIVON_JEV_TYPESAFE_DPAPI_FILE": r"C:\Users\u\secret.dpapi",
                "PYTHONUTF8": "1",
            },
        )
    )
    assert caller.calls[-1][2]["execution"]["env"] == {
        "ORDIVON_JEV_TYPESAFE_DPAPI_FILE": r"C:\Users\u\secret.dpapi",
        "PYTHONUTF8": "1",
    }


def test_execution_resolve_projects_request_identity_without_redispatch() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "job.list")] = {
        "jobs": [
            {
                "jobId": "job-resolved",
                "clientRequestId": "req-resolved",
                "workspaceId": "ws-resolved",
            }
        ],
        "nextCursor": None,
    }
    service = GatewayService(caller)

    resolved = asyncio.run(
        service.execution_resolve(
            capability="execution.linux",
            request_id="req-resolved",
        )
    )
    assert resolved.resolution == "found"
    assert resolved.operation_ref == "ordivon-exec:v1:runtime.linux:job-resolved"
    assert resolved.native_id == "job-resolved"
    assert resolved.workspace_id == "ws-resolved"
    assert caller.calls == [
        (
            "runtime.linux",
            "job.list",
            {"limit": 2, "clientRequestId": "req-resolved"},
        )
    ]

    caller.responses[("runtime.linux", "job.list")] = {
        "jobs": [],
        "nextCursor": None,
    }
    absent = asyncio.run(
        service.execution_resolve(
            capability="execution.linux",
            request_id="req-absent",
        )
    )
    assert absent.resolution == "absent"
    assert absent.operation_ref is None

    caller.responses[("runtime.linux", "job.list")] = {
        "jobs": [
            {"jobId": "job-a", "clientRequestId": "req-many"},
            {"jobId": "job-b", "clientRequestId": "req-many"},
        ],
        "nextCursor": None,
    }
    ambiguous = asyncio.run(
        service.execution_resolve(
            capability="execution.linux",
            request_id="req-many",
        )
    )
    assert ambiguous.resolution == "ambiguous"
    assert ambiguous.operation_ref is None


@pytest.mark.parametrize("workspace", [None, "", 19])
def test_execution_resolve_rejects_unqualified_runtime_workspace(workspace: object) -> None:
    caller = FakeOwnerCaller()
    job = {"jobId": "job-known", "clientRequestId": "req-known"}
    if workspace is not None:
        job["workspaceId"] = workspace
    caller.responses[("runtime.linux", "job.list")] = {
        "jobs": [job],
        "nextCursor": None,
    }
    with pytest.raises(GatewayError):
        asyncio.run(
            GatewayService(caller).execution_resolve(
                capability="execution.linux",
                request_id="req-known",
            )
        )


def test_execution_get_and_cancel_route_by_operation_reference() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.windows", "job.observe")] = {
        "jobId": "job-9",
        "status": "succeeded",
        "attemptState": "succeeded",
        "executionTerminal": True,
        "deliveryDisposition": "committed",
        "executionDisposition": "succeeded",
        "exitCode": 0,
        "recoveryRequired": False,
        "artifactsAvailable": True,
        "artifacts": [
            {
                "artifactId": "artifact-stdout",
                "kind": "stdout",
                "digest": "sha256:stdout",
            },
            {
                "artifactId": "artifact-terminal",
                "kind": "terminal_evidence",
                "digest": "sha256:terminal",
            },
        ],
    }
    caller.responses[("runtime.windows", "job.get")] = {
        "job": {"jobId": "job-9"},
        "artifacts": {
            "count": 2,
            "bytes": 123,
            "truncated": 0,
            "byKind": {"stdout": 1, "terminal_evidence": 1},
        },
    }
    caller.responses[("runtime.windows", "job.cancel")] = {
        "jobId": "job-9",
        "status": "cancelled",
        "executionTerminal": True,
        "deliveryDisposition": "committed",
    }
    service = GatewayService(caller)
    ref = "ordivon-exec:v1:runtime.windows:job-9"

    observed = asyncio.run(service.execution_get(ref, wait_ms=1_234))
    assert observed.native_id == "job-9"
    assert observed.exit_code == 0
    assert observed.artifacts_available is True
    assert observed.artifact_count == 2
    assert observed.artifact_ids == ["artifact-stdout", "artifact-terminal"]
    assert observed.artifact_projection_complete is True
    assert observed.recovery_required is False
    assert caller.calls[-2] == (
        "runtime.windows",
        "job.observe",
        {
            "schemaVersion": 1,
            "jobId": "job-9",
            "waitMs": 1_234,
            "waitUntil": "change_or_terminal",
            "stdoutTailBytes": 0,
            "stderrTailBytes": 0,
        },
    )
    assert caller.calls[-1] == (
        "runtime.windows",
        "job.get",
        {"schemaVersion": 1, "jobId": "job-9", "eventLimit": 1},
    )

    cancelled = asyncio.run(service.execution_cancel(ref))
    assert cancelled.state == "cancelled"
    assert caller.calls[-1] == (
        "runtime.windows",
        "job.cancel",
        {"schemaVersion": 1, "jobId": "job-9"},
    )


@pytest.mark.parametrize("owner_id", ["runtime.linux", "runtime.windows", "runtime.harness"])
def test_execution_get_preserves_native_reconciliation_required_to_agent(owner_id: str) -> None:
    """Gateway must carry an uncertain Runtime delivery without normalizing it.

    Downstream Composition maps this exact wire token to reconciliation of the
    original Job, not dispatch/retry. This owner-native test checks the actual
    Gateway method, owner routing and emitted Pydantic observation fields.
    """
    caller = FakeOwnerCaller()
    caller.responses[(owner_id, "job.observe")] = {
        "jobId": "job-reconcile-native",
        "status": "starting",
        "attemptState": "starting",
        "executionTerminal": False,
        "deliveryDisposition": "reconciliation_required",
        "executionDisposition": None,
        "recoveryRequired": True,
        "artifactsAvailable": False,
        "resultAvailable": False,
    }
    ref = f"ordivon-exec:v1:{owner_id}:job-reconcile-native"
    observed = asyncio.run(GatewayService(caller).execution_get(ref))
    record = observed.model_dump(mode="json")
    assert record["kind"] == "ordivon.gateway-execution-observation"
    assert record["schema_version"] == 1
    assert record["owner_id"] == owner_id
    assert record["native_id"] == "job-reconcile-native"
    assert record["operation_ref"] == ref
    assert record["delivery_disposition"] == "reconciliation_required"
    assert record["recovery_required"] is True
    assert record["terminal"] is False
    assert caller.calls == [
        (
            owner_id,
            "job.observe",
            {
                "schemaVersion": 1,
                "jobId": "job-reconcile-native",
                "waitMs": 0,
                "waitUntil": "change_or_terminal",
                "stdoutTailBytes": 0,
                "stderrTailBytes": 0,
            },
        )
    ]


def test_execution_get_reobserves_when_terminal_artifacts_lag_summary() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.windows", "job.observe")] = [
        {
            "jobId": "job-lag",
            "status": "succeeded",
            "executionTerminal": True,
            "executionDisposition": "succeeded",
            "deliveryDisposition": "committed",
            "exitCode": 0,
            "recoveryRequired": False,
            "artifactsAvailable": True,
            "artifacts": [],
        },
        {
            "jobId": "job-lag",
            "status": "succeeded",
            "executionTerminal": True,
            "executionDisposition": "succeeded",
            "deliveryDisposition": "committed",
            "exitCode": 0,
            "recoveryRequired": False,
            "artifactsAvailable": True,
            "artifacts": [
                {"artifactId": "a.stdout", "kind": "stdout", "digest": "sha256:a"},
                {"artifactId": "a.result", "kind": "execution_result", "digest": "sha256:b"},
            ],
        },
    ]
    caller.responses[("runtime.windows", "job.get")] = {
        "job": {"jobId": "job-lag"},
        "artifacts": {"count": 2, "bytes": 10, "truncated": 0, "byKind": {}},
    }
    service = GatewayService(caller)
    observed = asyncio.run(service.execution_get("ordivon-exec:v1:runtime.windows:job-lag"))
    assert observed.artifact_count == 2
    assert observed.artifact_ids == ["a.stdout", "a.result"]
    assert observed.artifact_projection_complete is True
    assert [call[1] for call in caller.calls] == ["job.observe", "job.get", "job.observe"]


@pytest.mark.parametrize(
    ("refresh", "count", "complete"),
    [
        ({}, 2, True),
        ({"artifactsAvailable": None}, 2, True),
        ({"artifactInventoryCount": 3}, 3, False),
        ({"artifactInventoryCount": True}, 2, None),
        ({"attemptId": "attempt-B"}, 2, None),
        ({"attemptId": "attempt-B", "artifactInventoryCount": 2}, 2, True),
    ],
)
def test_refresh_projects_one_observation_and_bounds_legacy_count(refresh, count, complete):
    caller = FakeOwnerCaller()
    first = {
        "jobId": "job-lag",
        "attemptId": "attempt-A",
        "status": "working",
        "attemptState": "running",
        "executionTerminal": False,
        "deliveryDisposition": "in_progress",
        "artifactsAvailable": True,
        "artifacts": [{"artifactId": "x"}],
    }
    latest = {
        **first,
        "status": "succeeded",
        "attemptState": "succeeded",
        "executionTerminal": True,
        "deliveryDisposition": "committed",
        "executionDisposition": "succeeded",
        "recoveryRequired": False,
        "exitCode": 0,
        "artifacts": [{"artifactId": "x"}, {"artifactId": "y"}],
        **refresh,
    }
    caller.responses[("runtime.linux", "job.observe")] = [first, latest]
    caller.responses[("runtime.linux", "job.get")] = {
        "job": {"jobId": "job-lag"},
        "artifacts": {"count": 2},
    }
    result = asyncio.run(
        GatewayService(caller).execution_get("ordivon-exec:v1:runtime.linux:job-lag", wait_ms=7)
    )
    assert result.terminal and result.exit_code == 0
    assert result.state == result.attempt_state == result.execution_disposition == "succeeded"
    assert result.delivery_disposition == "committed" and result.recovery_required is False
    assert result.attempt_id == latest["attemptId"]
    assert result.artifact_ids == ["x", "y"]
    assert result.artifacts_available is latest["artifactsAvailable"]
    assert result.artifact_count == count and result.artifact_projection_complete is complete
    assert [(name, args.get("waitMs")) for _, name, args in caller.calls] == [
        ("job.observe", 7),
        ("job.get", None),
        ("job.observe", 0),
    ]


def test_execution_get_preserves_incomplete_artifact_projection_without_inventing_ids() -> None:
    caller = FakeOwnerCaller()
    empty = {
        "jobId": "job-lag",
        "status": "succeeded",
        "executionTerminal": True,
        "executionDisposition": "succeeded",
        "deliveryDisposition": "committed",
        "exitCode": 0,
        "recoveryRequired": False,
        "artifactsAvailable": True,
        "artifacts": [],
    }
    caller.responses[("runtime.windows", "job.observe")] = [dict(empty), dict(empty)]
    caller.responses[("runtime.windows", "job.get")] = {
        "job": {"jobId": "job-lag"},
        "artifacts": {"count": 2, "bytes": 10, "truncated": 0, "byKind": {}},
    }
    service = GatewayService(caller)
    observed = asyncio.run(service.execution_get("ordivon-exec:v1:runtime.windows:job-lag"))
    assert observed.artifacts_available is True
    assert observed.artifact_count == 2
    assert observed.artifact_ids == []
    assert observed.artifact_projection_complete is False


def test_artifact_read_is_bound_to_execution_owner() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "artifact.read")] = {
        "jobId": "job-1",
        "artifactId": "artifact-1",
        "offset": 0,
        "nextOffset": 3,
        "eof": True,
        "digest": "sha256:abc",
        "content": "abc",
    }
    service = GatewayService(caller)
    chunk = asyncio.run(
        service.artifact_read(
            "ordivon-exec:v1:runtime.linux:job-1",
            "artifact-1",
            offset=0,
            max_bytes=1024,
        )
    )
    assert chunk.content == "abc"
    assert chunk.digest == "sha256:abc"
    assert caller.calls[-1][0:2] == ("runtime.linux", "artifact.read")


def test_social_work_surface_routes_exact_owner_semantics_without_gateway_reinterpretation() -> (
    None
):
    caller = FakeOwnerCaller()
    owner = {
        "schemaVersion": 1,
        "kind": "ordivon.host-work",
        "workRef": "work:x",
        "revision": 3,
        "state": "open",
        "snapshot": {"frontier": "x"},
        "truthBoundary": "host owner",
    }
    caller.responses[("host", "work.get")] = owner
    service = GatewayService(caller)

    async def scenario() -> None:
        result = await service.social_work_call("work.get", {"workRef": "work:x", "revision": None})
        assert result == owner
        assert caller.calls[-1] == ("host", "work.get", {"workRef": "work:x", "revision": None})
        with pytest.raises(GatewayError):
            await service.social_work_call("task.resume", {"taskId": "legacy"})

    asyncio.run(scenario())


def test_continuity_capability_probes_host_status_not_legacy_task_surface() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("host", "host.status")] = {"schemaVersion": 3, "kind": "ordivon.host-status"}
    projection = asyncio.run(GatewayService(caller).capability_describe("continuity.external"))
    assert projection.capabilities[0].available is True
    assert caller.calls[-1] == ("host", "host.status", {"detail": "summary"})


class StructuredFailureCaller:
    def is_configured(self, owner_id: str) -> bool:
        return True

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        raise OwnerCallError(
            f"owner tool returned error: {owner_id}/{tool_name}",
            owner_id=owner_id,
            tool_name=tool_name,
            error={
                "code": "REGISTRY_COMMIT_UNKNOWN",
                "origin": "runtime_core",
                "retryClass": "reconcile_first",
                "commitState": "unknown",
                "retryable": True,
                "traceId": "runtime-trace-1",
                "operationId": "job-uncertain-1",
            },
        )


def test_gateway_mcp_preserves_runtime_recovery_error_as_structured_tool_error() -> None:
    async def scenario() -> None:
        async with Client(
            build_server(GatewayService(StructuredFailureCaller())),
            raise_exceptions=False,
        ) as client:
            tools = await client.list_tools()
            submit = {tool.name: tool for tool in tools.tools}["execution.submit"]
            assert submit.output_schema is not None
            assert "operation_ref" in str(submit.output_schema)

            result = await client.call_tool(
                "execution.submit",
                {
                    "capability": "execution.linux",
                    "requestId": "req-uncertain",
                    "workspaceId": "ws-uncertain",
                    "executable": "/usr/bin/true",
                    "args": [],
                },
            )
            assert result.is_error is True
            assert result.structured_content is not None
            assert result.structured_content["error"] == {
                "code": "REGISTRY_COMMIT_UNKNOWN",
                "origin": "runtime_core",
                "retryClass": "reconcile_first",
                "commitState": "unknown",
                "retryable": True,
                "traceId": "runtime-trace-1",
                "operationId": "job-uncertain-1",
            }
            assert result.structured_content["gatewayOwnerId"] == "runtime.linux"
            assert result.structured_content["gatewayOwnerTool"] == "workspace.exec"

    asyncio.run(scenario())


def test_gateway_public_mcp_preserves_host_domain_failure_as_typed_error() -> None:
    """A Host rejection must stay a failure through the exposed Gateway MCP tool."""

    host_error = {
        "code": "NOT_FOUND",
        "kind": "ordivon.host-domain-error",
        "resourceKind": "work",
        "resourceRef": "work:absent",
        "retryable": False,
        "schemaVersion": 1,
    }

    class HostFailureCaller(StructuredFailureCaller):
        async def call_tool(
            self, owner_id: str, tool_name: str, arguments: dict[str, Any]
        ) -> dict[str, Any]:
            assert (owner_id, tool_name) == ("host", "work.get")
            assert arguments == {"workRef": "work:absent", "revision": None}
            raise OwnerCallError(
                "owner tool returned error: host/work.get",
                owner_id=owner_id,
                tool_name=tool_name,
                error=host_error,
            )

    async def scenario() -> None:
        async with Client(
            build_server(GatewayService(HostFailureCaller())),
            raise_exceptions=False,
        ) as client:
            result = await client.call_tool("work.get", {"workRef": "work:absent"})
            assert result.is_error is True
            assert result.structured_content is not None
            assert result.structured_content["error"] == host_error
            assert result.structured_content["gatewayOwnerId"] == "host"
            assert result.structured_content["gatewayOwnerTool"] == "work.get"

    asyncio.run(scenario())


# FORMAL/LEGO GatewayRuntimeTerminalBit: Runtime is sole physical terminality
# authority; false-like JSON text/numbers and a missing bit cannot become True.
@pytest.mark.parametrize("invalid_bit", ["false", 1, None])
def test_execution_submit_refuses_nonboolean_owner_terminality(invalid_bit: object) -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "workspace.exec")] = {
        "jobId": "job-typed",
        "status": "working",
        "executionTerminal": invalid_bit,
    }
    with pytest.raises(GatewayError, match="boolean executionTerminal"):
        asyncio.run(
            GatewayService(caller).execution_submit(
                capability="execution.linux",
                request_id="typed-term",
                workspace_id="ws-typed",
                executable="/usr/bin/true",
                args=[],
            )
        )


@pytest.mark.parametrize("invalid_bit", ["false", 1, None])
def test_execution_get_refuses_nonboolean_owner_terminality(invalid_bit: object) -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "job.observe")] = {
        "jobId": "job-typed",
        "status": "working",
        "executionTerminal": invalid_bit,
        "artifactsAvailable": False,
        "artifacts": [],
    }
    with pytest.raises(GatewayError, match="boolean executionTerminal"):
        asyncio.run(GatewayService(caller).execution_get("ordivon-exec:v1:runtime.linux:job-typed"))
    assert [tool for _, tool, _ in caller.calls] == ["job.observe"]


@pytest.mark.parametrize("invalid_bit", ["false", 1, None])
def test_execution_cancel_refuses_nonboolean_owner_terminality(invalid_bit: object) -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "job.cancel")] = {
        "jobId": "job-typed",
        "status": "unknown",
        "executionTerminal": invalid_bit,
    }
    with pytest.raises(GatewayError, match="boolean executionTerminal"):
        asyncio.run(
            GatewayService(caller).execution_cancel("ordivon-exec:v1:runtime.linux:job-typed")
        )


@pytest.mark.parametrize("owner_id", ["runtime.linux", "runtime.windows"])
def test_execution_cancel_rejects_mismatched_runtime_job_identity(owner_id: str) -> None:
    """Owner cancellation must not silently substitute a different Job's identity."""
    caller = FakeOwnerCaller()
    caller.responses[(owner_id, "job.cancel")] = {
        "jobId": "job-unrelated",
        "status": "cancel_requested",
        "executionTerminal": False,
    }
    ref = f"ordivon-exec:v1:{owner_id}:job-expected"
    with pytest.raises(GatewayError, match="mismatched job identity"):
        asyncio.run(GatewayService(caller).execution_cancel(ref))
    assert caller.calls == [(owner_id, "job.cancel", {"schemaVersion": 1, "jobId": "job-expected"})]


def test_explicit_empty_routes_do_not_expand_gateway_capabilities() -> None:
    """An explicit deny-all projection must not silently become default authority."""
    service = GatewayService(FakeOwnerCaller(), routes={})
    assert service.system_describe().capabilities == []


def test_gateway_rejects_mismatched_route_and_capability_identity() -> None:
    """A route's advertised capability must match its dictionary key."""
    from ordivon_gateway.logic.routing import default_routes

    route = default_routes()["execution.linux"]
    with pytest.raises(GatewayError, match="route identity"):
        GatewayService(FakeOwnerCaller(), routes={"execution.windows": route})


# B04: An Agent must never confuse an opaque/malformed Owner artifact response
# with "EOF reached" or a qualified chunk from its requested range.
@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("eof", "false"),
        ("eof", 1),
        ("offset", "0"),
        ("offset", True),
        ("offset", 1),
        ("nextOffset", "3"),
        ("nextOffset", False),
        ("nextOffset", -1),
        ("nextOffset", 40),
        ("content", {"text": "abc"}),
    ],
)
def test_artifact_chunk_rejects_malformed_owner_evidence(field: str, bad_value: object) -> None:
    caller = FakeOwnerCaller()
    payload = {
        "jobId": "job-typed",
        "artifactId": "artifact-typed",
        "offset": 0,
        "nextOffset": 3,
        "eof": True,
        "digest": "sha256:abc",
        "content": "abc",
    }
    payload[field] = bad_value
    caller.responses[("runtime.linux", "artifact.read")] = payload
    with pytest.raises(GatewayError, match="artifact|eof"):
        asyncio.run(
            GatewayService(caller).artifact_read(
                "ordivon-exec:v1:runtime.linux:job-typed",
                "artifact-typed",
                offset=0,
                max_bytes=10,
            )
        )


def test_execution_observation_rejects_boolean_exit_code() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "job.observe")] = {
        "jobId": "job-exit-typed",
        "status": "succeeded",
        "executionTerminal": False,
        "exitCode": True,
        "artifactsAvailable": False,
        "artifacts": [],
    }
    with pytest.raises(GatewayError, match="exitCode"):
        asyncio.run(
            GatewayService(caller).execution_get("ordivon-exec:v1:runtime.linux:job-exit-typed")
        )


@pytest.mark.parametrize("invalid_count", [True, "1", -1, None])
def test_unqualified_artifact_summary_never_reports_complete(
    invalid_count: object,
) -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "job.observe")] = {
        "jobId": "job-summary",
        "status": "succeeded",
        "executionTerminal": True,
        "artifactsAvailable": True,
        "artifacts": [{"artifactId": "artifact-one"}],
    }
    caller.responses[("runtime.linux", "job.get")] = {
        "job": {"jobId": "job-summary"},
        "artifacts": {"count": invalid_count},
    }
    result = asyncio.run(
        GatewayService(caller).execution_get("ordivon-exec:v1:runtime.linux:job-summary")
    )
    assert result.artifact_ids == ["artifact-one"]
    assert result.artifact_projection_complete is None
    assert result.artifact_count == 1


def test_message_get_forwards_exact_owner_read_without_second_message_store() -> None:
    caller = FakeOwnerCaller()
    digest = "sha256:" + "a" * 64
    expected = {
        "schemaVersion": 1,
        "kind": "ordivon.host-message-read",
        "messageRef": "message:demo:one",
        "messageDigest": digest,
        "body": "Original Host message",
    }
    caller.responses[("host", "message.get")] = expected

    async def scenario() -> None:
        async with Client(build_server(GatewayService(caller)), raise_exceptions=True) as client:
            actual = await client.call_tool(
                "message.get",
                {"messageRef": "message:demo:one", "expectedDigest": digest},
            )
            assert actual.structured_content == expected

    asyncio.run(scenario())
    assert caller.calls == [
        (
            "host",
            "message.get",
            {"messageRef": "message:demo:one", "expectedDigest": digest},
        )
    ]


# Rows retain all historical inventory shapes and both refresh outcomes.
def _artifact_inventory_rows():
    def artifacts(*ids: str):
        return [{"artifactId": value} for value in ids]

    for repaired in (False, True):
        duplicate = artifacts("a.stdout", "a.stdout")
        ids = ["a.stdout", "a.result" if repaired else "a.stdout"]
        yield ("runtime.windows", "job-duplicate", duplicate, artifacts(*ids), 2, ids, repaired)
        for malformed in (
            "not-a-list",
            None,
            {"artifactId": "a.stdout"},
            artifacts(""),
            artifacts("  "),
            [{"kind": "stdout"}],
            [None],
        ):
            yield (
                "runtime.linux",
                "job-malformed-artifacts",
                malformed,
                [] if repaired else malformed,
                0,
                [],
                repaired,
            )
    blank = artifacts("a.stdout", "")
    yield ("runtime.linux", "job-blank", blank, blank, 2, ["a.stdout"], False)


@pytest.mark.parametrize(
    "owner,job,initial,refreshed,count,ids,complete", list(_artifact_inventory_rows())
)
def test_runtime_artifact_inventory_refresh_law(
    owner, job, initial, refreshed, count, ids, complete
) -> None:
    """Completeness requires qualified identity coverage, not just filtered row count."""
    caller = FakeOwnerCaller()
    observation = {
        "jobId": job,
        "status": "succeeded",
        "executionTerminal": True,
        "artifactsAvailable": True,
    }
    caller.responses[(owner, "job.observe")] = [
        {**observation, "artifacts": inventory} for inventory in (initial, refreshed)
    ]
    caller.responses[(owner, "job.get")] = {"job": {"jobId": job}, "artifacts": {"count": count}}
    result = asyncio.run(GatewayService(caller).execution_get(f"ordivon-exec:v1:{owner}:{job}"))
    assert [call[1] for call in caller.calls] == ["job.observe", "job.get", "job.observe"]
    assert result.artifact_ids == ids
    assert result.artifact_count == count
    assert result.artifact_projection_complete is complete


@pytest.mark.parametrize("eof", [False, True])
def test_artifact_read_empty_chunk_requires_owner_eof(eof: bool) -> None:
    """An empty finished range is valid; otherwise every read must progress."""
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "artifact.read")] = {
        "jobId": "job-utf8",
        "artifactId": "artifact-utf8",
        "offset": 1,
        "nextOffset": 1,
        "eof": eof,
        "digest": "sha256:abc",
        "content": "",
    }

    def read():
        return asyncio.run(
            GatewayService(caller).artifact_read(
                "ordivon-exec:v1:runtime.linux:job-utf8",
                "artifact-utf8",
                offset=1,
                max_bytes=1,
            )
        )

    if eof:
        chunk = read()
        assert chunk.eof is True
        assert chunk.next_offset == 1
    else:
        with pytest.raises(GatewayError, match="artifact.*(progress|cursor)"):
            read()
    assert [call[1] for call in caller.calls] == ["artifact.read"]


@pytest.mark.parametrize("owner_id", ["runtime.linux", "runtime.windows"])
def test_agent_artifact_cursor_matches_actual_utf8_bytes(owner_id: str) -> None:
    """Check the byte/progress law at the real SDK boundary in one consumer session."""
    cases = [
        ("abc", 3, True),
        ("中🙂", 7, False),
        ("", 0, True),
        ("中", 1, True),
        ("abc", 7, False),
        ("abc", 0, True),
        ("", 3, True),
        ("", 0, False),
    ]
    caller = FakeOwnerCaller()

    async def scenario() -> None:
        async with Client(build_server(GatewayService(caller)), raise_exceptions=False) as client:
            for content, advance, eof in cases:
                caller.responses[(owner_id, "artifact.read")] = {
                    "jobId": "job-utf8-cursor",
                    "artifactId": "artifact-utf8-cursor",
                    "offset": 7,
                    "nextOffset": 7 + advance,
                    "eof": eof,
                    "digest": "sha256:abc",
                    "content": content,
                }
                accepted = advance == len(content.encode("utf-8")) and (eof or advance > 0)
                previous_calls = len(caller.calls)
                result = await client.call_tool(
                    "artifact.read",
                    {
                        "operationRef": f"ordivon-exec:v1:{owner_id}:job-utf8-cursor",
                        "artifactId": "artifact-utf8-cursor",
                        "offset": 7,
                        "maxBytes": 32,
                    },
                )
                assert result.is_error is (not accepted), (content, advance, eof)
                if accepted:
                    assert result.structured_content["content"] == content
                    assert result.structured_content["next_offset"] == 7 + advance
                assert [call[1] for call in caller.calls[previous_calls:]] == ["artifact.read"]

    asyncio.run(scenario())


def test_artifact_read_rejects_unpaired_unicode_surrogate() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "artifact.read")] = {
        "jobId": "job-utf8",
        "artifactId": "artifact-utf8",
        "offset": 0,
        "nextOffset": 3,
        "eof": True,
        "digest": "sha256:abc",
        "content": "\ud800",
    }
    with pytest.raises(GatewayError, match="artifact.*UTF-8"):
        asyncio.run(
            GatewayService(caller).artifact_read(
                "ordivon-exec:v1:runtime.linux:job-utf8", "artifact-utf8"
            )
        )


@pytest.mark.parametrize(
    ("offset", "max_bytes"),
    [(True, 10), (-1, 10), (1.5, 10), (0, False), (0, 0), (0, 1_048_577)],
)
def test_artifact_read_invalid_local_cursor_never_calls_owner(offset, max_bytes):
    caller = FakeOwnerCaller()
    with pytest.raises(GatewayError, match="range"):
        asyncio.run(
            GatewayService(caller).artifact_read(
                "ordivon-exec:v1:runtime.linux:job-invalid",
                "artifact-invalid",
                offset=offset,
                max_bytes=max_bytes,
            )
        )
    assert caller.calls == []


def test_execution_submit_preserves_native_budget_via_mcp_owner_call() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "workspace.exec")] = {
        "jobId": "job-scope",
        "status": "accepted",
        "executionTerminal": False,
        "deliveryDisposition": "in_progress",
    }
    budget = {
        "scheduling": {
            "resources": {
                "cpuMillis": 100,
                "memoryBytes": 134217728,
                "pids": 16,
                "ioIntensive": False,
            },
            "workspaceAccess": {"readOnly": True, "readPaths": ["services"], "writePaths": []},
        },
    }

    async def scenario() -> None:
        async with Client(build_server(GatewayService(caller)), raise_exceptions=True) as client:
            tools = await client.list_tools()
            submit = next(t for t in tools.tools if t.name == "execution.submit")
            assert "budget" in submit.input_schema["properties"]
            result = await client.call_tool(
                "execution.submit",
                {
                    "capability": "execution.linux",
                    "requestId": "scoped-reader",
                    "workspaceId": "ws-source",
                    "executable": "/usr/bin/rg",
                    "args": ["--fixed-strings", "needle", "services"],
                    "budget": budget,
                },
            )
            assert not result.is_error

    asyncio.run(scenario())
    assert len(caller.calls) == 1
    owner, tool, payload = caller.calls[0]
    assert (owner, tool) == ("runtime.linux", "workspace.exec")
    assert payload["execution"]["budget"] == budget
    assert payload["execution"]["budget"] is not budget


def test_execution_submit_omitted_budget_preserves_original_wire_identity() -> None:
    caller = FakeOwnerCaller()
    caller.responses[("runtime.linux", "workspace.exec")] = {
        "jobId": "job-old",
        "status": "accepted",
        "executionTerminal": False,
        "deliveryDisposition": "in_progress",
    }
    asyncio.run(
        GatewayService(caller).execution_submit(
            capability="execution.linux",
            request_id="old",
            workspace_id="ws-old",
            executable="/usr/bin/true",
            args=[],
        )
    )
    assert "budget" not in caller.calls[0][2]["execution"]
