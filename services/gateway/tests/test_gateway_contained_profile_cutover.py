"""Original Gateway consumer: restricted Native Runtime cutover without replay drift.

These tests model only the HTTP Owner contract and preserve the real Runtime
permission boundary. The separate Native PostgreSQL integration test qualifies
the actual Runtime denial/replay/contained systemd effects.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.owner_error_decode import extract_owner_tool_error
from ordivon_gateway.transport.owner_error_projection import owner_error_result
from ordivon_gateway.transport.upstream import OwnerCallError


class ProfileCutoverOwner:
    def __init__(self, *, contained_only: bool = False) -> None:
        self.contained_only = contained_only
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.committed: dict[str, tuple[dict[str, Any], str]] = {}
        self.description: dict[str, Any] = {
            "schemaVersion": 1,
            "node": {"nodeId": "linux-pg", "platform": "linux", "native": True},
            "targets": [
                {
                    "target": "local_linux",
                    "configured": True,
                    "available": True,
                    "executionProfiles": ["contained_local"],
                }
            ],
        }
        self.denial_override: dict[str, Any] | None = None

    def is_configured(self, owner_id: str) -> bool:
        return owner_id == "runtime.linux"

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((owner_id, tool_name, arguments))
        assert owner_id == "runtime.linux"
        if tool_name == "runtime.describe":
            return self.description
        assert tool_name == "workspace.exec"
        request_id = arguments["clientRequestId"]
        existing = self.committed.get(request_id)
        if existing is not None:
            request, job_id = existing
            if request != arguments:
                raise OwnerCallError(
                    "original committed proposal identity differs",
                    owner_id=owner_id,
                    tool_name=tool_name,
                    error={
                        "origin": "runtime_core",
                        "code": "IDEMPOTENCY_CONFLICT",
                        # The existing native PG IdempotencyConflict mapping
                        # intentionally omits 'field'; it is an exact-key
                        # durable identity conflict, not a new admission.
                        "commitState": "not_committed",
                        "retryClass": "never",
                        "retryable": False,
                        "message": "original content differs",
                    },
                )
            return {"jobId": job_id, "status": "succeeded", "executionTerminal": True}
        if self.contained_only and arguments["execution"]["executionProfile"] != "contained_local":
            raise OwnerCallError(
                "original native profile admission denied",
                owner_id=owner_id,
                tool_name=tool_name,
                error=self.denial_override
                or {
                    "origin": "runtime_core",
                    "code": "AUTHORIZATION_DENIED",
                    "field": "execution.executionProfile",
                    "commitState": "not_committed",
                    "retryClass": "never",
                    "retryable": False,
                    "message": "authenticated ingress does not authorize this executionProfile",
                },
            )
        job_id = f"job-original-{len(self.committed) + 1}"
        self.committed[request_id] = (arguments, job_id)
        return {"jobId": job_id, "status": "succeeded", "executionTerminal": True}


def _submit(service: GatewayService, request_id: str, **kwargs: Any):
    return service.execution_submit(
        capability="execution.linux",
        request_id=request_id,
        workspace_id="ws-original",
        executable="/usr/bin/printf",
        args=["original"],
        **kwargs,
    )


def test_legacy_default_is_exactly_one_trusted_owner_call() -> None:
    owner = ProfileCutoverOwner()
    receipt = asyncio.run(_submit(GatewayService(owner), "original-key"))
    assert receipt.native_id == "job-original-1"
    assert [tool for _, tool, _ in owner.calls] == ["workspace.exec"]
    assert owner.calls[0][2]["execution"]["executionProfile"] == "trusted_local"


def test_old_committed_trusted_job_recovered_before_new_policy_change() -> None:
    owner = ProfileCutoverOwner()
    service = GatewayService(owner)
    old = asyncio.run(_submit(service, "original-key"))
    original_request = owner.calls[-1][2]
    owner.contained_only = True
    after = asyncio.run(_submit(service, "original-key"))
    assert old.native_id == after.native_id
    assert len(owner.committed) == 1
    assert [tool for _, tool, _ in owner.calls] == ["workspace.exec", "workspace.exec"]
    assert owner.calls[-1][2] == original_request


def test_denial_requires_caller_to_select_an_explicit_context() -> None:
    owner = ProfileCutoverOwner(contained_only=True)
    service = GatewayService(owner)
    options = dict(
        env={"ARTIFACT_SOURCE": "original"},
        timeout_ms=15000,
        stdout_limit_bytes=2048,
        stderr_limit_bytes=1024,
    )
    with pytest.raises(OwnerCallError) as denied:
        asyncio.run(_submit(service, "new-key", **options))
    assert [tool for _, tool, _ in owner.calls] == ["workspace.exec"]
    assert not owner.committed
    result = owner_error_result(denied.value)
    assert result.structured_content["error"] == denied.value.error
    assert result.structured_content["gatewayRecovery"] == {
        "tool": "capability.describe",
        "contextSource": "route_default",
        "originalInputs": ["capability"],
        "effect": "read",
    }
    inventory = asyncio.run(service.capability_describe("execution.linux"))
    assert inventory.capabilities[0].contexts == ["contained_local"]
    receipt = asyncio.run(_submit(service, "new-key", context="contained_local", **options))
    assert receipt.native_id == "job-original-1"
    assert [tool for _, tool, _ in owner.calls] == [
        "workspace.exec",
        "runtime.describe",
        "workspace.exec",
    ]
    first = owner.calls[0][2]
    second = owner.calls[-1][2]
    assert first["clientRequestId"] == second["clientRequestId"] == "new-key"
    assert first["execution"]["executionProfile"] == "trusted_local"
    assert second["execution"]["executionProfile"] == "contained_local"
    assert {k: v for k, v in first["execution"].items() if k != "executionProfile"} == {
        k: v for k, v in second["execution"].items() if k != "executionProfile"
    }
    assert first["stdoutTailBytes"] == second["stdoutTailBytes"]
    assert first["stderrTailBytes"] == second["stderrTailBytes"]
    assert len(owner.committed) == 1


def test_new_contained_job_replays_same_original_key_after_gateway_restart() -> None:
    owner = ProfileCutoverOwner(contained_only=True)
    key = "new-contained-original-key"
    first = asyncio.run(_submit(GatewayService(owner), key, context="contained_local"))
    assert first.native_id == "job-original-1"
    first_committed = owner.committed["new-contained-original-key"][0]
    assert first_committed["execution"]["executionProfile"] == "contained_local"
    # No Gateway cache or shadow Job Registry survives this new façade.
    with pytest.raises(OwnerCallError) as conflict:
        asyncio.run(_submit(GatewayService(owner), key))
    result = owner_error_result(conflict.value)
    assert result.structured_content["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert result.structured_content["gatewayRecovery"] == {
        "tool": "execution.resolve",
        "contextSource": "route_default",
        "originalInputs": ["capability", "requestId"],
        "effect": "read",
    }
    assert key not in result.content[0].text
    assert key not in json.dumps(result.structured_content["gatewayRecovery"])
    again = asyncio.run(_submit(GatewayService(owner), key, context="contained_local"))
    assert again.native_id == first.native_id
    assert len(owner.committed) == 1
    assert [tool for _, tool, _ in owner.calls] == ["workspace.exec"] * 3
    assert owner.calls[-1][2] == first_committed


def test_explicit_privileged_context_is_not_automatically_downgraded() -> None:
    owner = ProfileCutoverOwner(contained_only=True)
    with pytest.raises(OwnerCallError) as exc:
        asyncio.run(_submit(GatewayService(owner), "new-privileged", context="trusted_local"))
    assert exc.value.error is not None
    assert exc.value.error["code"] == "AUTHORIZATION_DENIED"
    result = owner_error_result(exc.value)
    assert result.structured_content["gatewayRecovery"]["contextSource"] == "explicit"
    assert len(owner.calls) == 1
    assert owner.committed == {}


@pytest.mark.parametrize(
    "override",
    [
        {"commitState": "unknown"},
        {"commitState": "committed"},
        {"retryClass": "reconcile_first"},
        {"retryable": True},
        {"field": "execution.workspaceId"},
        {"origin": "gateway_adapter"},
        {"code": "REGISTRY_BUSY"},
        {"code": "IDEMPOTENCY_CONFLICT", "field": "clientRequestId"},
    ],
)
def test_ambiguous_or_other_denial_never_dispatches_second_physical_effect(
    override: dict[str, Any],
) -> None:
    owner = ProfileCutoverOwner(contained_only=True)
    owner.denial_override = {
        "origin": "runtime_core",
        "code": "AUTHORIZATION_DENIED",
        "field": "execution.executionProfile",
        "commitState": "not_committed",
        "retryClass": "never",
        "retryable": False,
        "message": "denied",
        **override,
    }
    with pytest.raises(OwnerCallError) as denied:
        asyncio.run(_submit(GatewayService(owner), "no-safe-mutation"))
    assert "gatewayRecovery" not in owner_error_result(denied.value).structured_content
    assert [tool for _, tool, _ in owner.calls] == ["workspace.exec"]
    assert owner.committed == {}


@pytest.mark.parametrize(
    "targets",
    [
        [
            {
                "target": "local_linux",
                "configured": True,
                "available": True,
                "executionProfiles": ["trusted_local", "contained_local"],
            }
        ],
        [
            {
                "target": "local_linux",
                "configured": True,
                "available": False,
                "executionProfiles": ["contained_local"],
            }
        ],
        [
            {
                "target": "local_linux",
                "configured": True,
                "available": True,
                "executionProfiles": "contained_local",
            }
        ],
        [
            {
                "target": "local_linux",
                "configured": True,
                "available": True,
                "executionProfiles": ["contained_local", 7],
            }
        ],
        [
            {
                "target": "local_linux",
                "configured": True,
                "available": True,
                "executionProfiles": ["contained_local", "contained_local"],
            }
        ],
        [
            {
                "target": "local_linux",
                "configured": True,
                "available": True,
                "executionProfiles": ["contained_local"],
            },
            {
                "target": "local_linux",
                "configured": True,
                "available": True,
                "executionProfiles": ["contained_local"],
            },
        ],
    ],
)
def test_bad_or_ambiguous_runtime_description_preserves_denial(targets: list[Any]) -> None:
    owner = ProfileCutoverOwner(contained_only=True)
    owner.description["targets"] = targets
    with pytest.raises(OwnerCallError) as exc:
        asyncio.run(_submit(GatewayService(owner), "unqualified-describe"))
    assert exc.value.error is not None
    assert exc.value.error["code"] == "AUTHORIZATION_DENIED"
    assert [tool for _, tool, _ in owner.calls] == ["workspace.exec"]
    assert owner.committed == {}


def test_old_request_with_different_bytes_must_not_be_reinterpreted() -> None:
    owner = ProfileCutoverOwner()
    service = GatewayService(owner)
    asyncio.run(_submit(service, "original-key"))
    owner.contained_only = True
    with pytest.raises(OwnerCallError) as exc:
        asyncio.run(
            service.execution_submit(
                capability="execution.linux",
                request_id="original-key",
                workspace_id="ws-original",
                executable="/usr/bin/printf",
                args=["CHANGED"],
            )
        )
    assert exc.value.error is not None
    assert exc.value.error["code"] == "IDEMPOTENCY_CONFLICT"
    assert [tool for _, tool, _ in owner.calls] == [
        "workspace.exec",
        "workspace.exec",
    ]
    assert len(owner.committed) == 1


class DeploymentFenceOwner(ProfileCutoverOwner):
    def __init__(self, remaining: int, override: dict[str, Any] | None = None):
        super().__init__()
        self.remaining = remaining
        self.override = override or {}

    async def call_tool(self, owner_id, tool_name, arguments):
        if self.remaining:
            self.remaining -= 1
            self.calls.append((owner_id, tool_name, arguments))
            raise OwnerCallError(
                "deployment fence",
                owner_id=owner_id,
                tool_name=tool_name,
                error={
                    "origin": "runtime_core",
                    "code": "DEPLOYMENT_IN_PROGRESS",
                    "commitState": "not_started",
                    "retryClass": "safe_same_request",
                    "retryable": True,
                    "retryAfterMs": 1,
                    **self.override,
                },
            )
        return await super().call_tool(owner_id, tool_name, arguments)


def test_typed_deployment_fence_replays_exact_original_request():
    owner = DeploymentFenceOwner(2)
    receipt = asyncio.run(_submit(GatewayService(owner), "fenced-key"))
    assert receipt.native_id == "job-original-1"
    assert len(owner.calls) == 3
    assert all(call == owner.calls[0] for call in owner.calls)
    assert len(owner.committed) == 1


@pytest.mark.parametrize(
    "override",
    [
        {"commitState": "unknown"},
        {"commitState": "committed"},
        {"commitState": "not_committed"},
        {"retryClass": "reconcile_first"},
        {"retryable": False},
        {"origin": "gateway_adapter"},
        {"code": "AUTHORIZATION_DENIED"},
        {"retryAfterMs": True},
        {"retryAfterMs": 0},
        {"retryAfterMs": 1001},
        {"retryAfterMs": None},
    ],
)
def test_unqualified_fence_never_retries(override):
    owner = DeploymentFenceOwner(1, override)
    with pytest.raises(OwnerCallError):
        asyncio.run(_submit(GatewayService(owner), "no-retry"))
    assert len(owner.calls) == 1
    assert not owner.committed


def test_persistent_deployment_fence_has_bounded_retry():
    owner = DeploymentFenceOwner(100)
    with pytest.raises(OwnerCallError):
        asyncio.run(_submit(GatewayService(owner), "bounded-key"))
    assert len(owner.calls) == 4
    assert not owner.committed


def test_cancellation_during_fence_delay_does_not_submit():
    async def scenario():
        owner = DeploymentFenceOwner(1, {"retryAfterMs": 1000})
        task = asyncio.create_task(_submit(GatewayService(owner), "cancel-key"))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(owner.calls) == 1
        assert not owner.committed

    asyncio.run(scenario())


@pytest.mark.parametrize("structured", [True, False])
def test_native_deployment_fence_wire_roundtrip(structured):
    wire = {
        "origin": "runtime_core",
        "code": "DEPLOYMENT_IN_PROGRESS",
        "message": "A committed Runtime Release is pending",
        "commitState": "not_started",
        "retryClass": "safe_same_request",
        "retryable": True,
        "retryAfterMs": 1,
    }
    result = SimpleNamespace(
        structured_content={"error": wire} if structured else None,
        content=[]
        if structured
        else [
            SimpleNamespace(
                text="Error executing tool workspace.exec: " + json.dumps({"error": wire})
            )
        ],
    )
    assert (
        extract_owner_tool_error(result, owner_id="runtime.linux", tool_name="workspace.exec")
        == wire
    )
    assert extract_owner_tool_error(result, owner_id="host", tool_name="workspace.exec") is None
    for invalid in [True, -1, 1.5, "1", None, 2**64]:
        bad = {**wire, "retryAfterMs": invalid}
        result.structured_content = {"error": bad}
        result.content = []
        assert (
            extract_owner_tool_error(result, owner_id="runtime.linux", tool_name="workspace.exec")
            is None
        )

    class WireOwner(DeploymentFenceOwner):
        async def call_tool(self, owner_id, tool_name, arguments):
            if self.remaining:
                self.remaining -= 1
                self.calls.append((owner_id, tool_name, arguments))
                envelope = SimpleNamespace(
                    structured_content={"error": wire} if structured else None,
                    content=[]
                    if structured
                    else [SimpleNamespace(text=json.dumps({"error": wire}))],
                )
                raise OwnerCallError(
                    "owner error",
                    owner_id=owner_id,
                    tool_name=tool_name,
                    error=extract_owner_tool_error(
                        envelope, owner_id=owner_id, tool_name=tool_name
                    ),
                )
            return await super().call_tool(owner_id, tool_name, arguments)

    owner = WireOwner(2)
    receipt = asyncio.run(_submit(GatewayService(owner), "wire-fenced-key"))
    assert receipt.native_id == "job-original-1"
    assert len(owner.calls) == 3
    assert all(call == owner.calls[0] for call in owner.calls)
    assert len(owner.committed) == 1


def test_native_budget_and_lease_survive_qualified_retry_through_mcp() -> None:
    from mcp import Client

    from ordivon_gateway.mcp_server import build_server

    owner = DeploymentFenceOwner(2)
    budget = {
        "scheduling": {
            "resources": {
                "cpuMillis": 400,
                "memoryBytes": 268435456,
                "pids": 16,
                "ioIntensive": False,
            },
            "workspaceAccess": {"readOnly": True, "readPaths": ["services"], "writePaths": []},
        },
    }

    async def scenario():
        async with Client(build_server(GatewayService(owner)), raise_exceptions=True) as client:
            result = await client.call_tool(
                "execution.submit",
                {
                    "capability": "execution.linux",
                    "requestId": "bounded-reader-retry",
                    "workspaceId": "ws-original",
                    "executable": "/usr/bin/printf",
                    "args": ["original"],
                    "budget": budget,
                },
            )
            assert not result.is_error

    asyncio.run(scenario())
    assert len(owner.calls) == 3
    assert len(owner.committed) == 1
    assert all(call == owner.calls[0] for call in owner.calls)
    assert all(call[2]["execution"]["budget"] == budget for call in owner.calls)


def test_caller_budget_mutation_does_not_change_frozen_retry_payload() -> None:
    budget = {
        "scheduling": {
            "resources": {"memoryBytes": 268435456},
            "workspaceAccess": {"readOnly": True, "readPaths": ["services"], "writePaths": []},
        }
    }
    expected = json.loads(json.dumps(budget))

    class MutatingCaller(DeploymentFenceOwner):
        async def call_tool(self, owner_id, tool_name, arguments):
            if self.remaining:
                budget["scheduling"]["resources"]["memoryBytes"] = 134217728
                budget["scheduling"]["workspaceAccess"]["readPaths"].append("other")
            return await super().call_tool(owner_id, tool_name, arguments)

    owner = MutatingCaller(1)
    receipt = asyncio.run(_submit(GatewayService(owner), "frozen-budget", budget=budget))
    assert receipt.native_id == "job-original-1"
    assert budget != expected
    assert len(owner.calls) == 2
    assert all(call[2]["execution"]["budget"] == expected for call in owner.calls)


@pytest.mark.parametrize("delay", [0, 1001, 2**64 - 1])
def test_native_backoff_evidence_is_preserved_but_does_not_authorize_wait(delay):
    wire = {
        "origin": "runtime_core",
        "code": "DEPLOYMENT_IN_PROGRESS",
        "message": "A committed Runtime Release is pending",
        "commitState": "not_started",
        "retryClass": "safe_same_request",
        "retryable": True,
        "retryAfterMs": delay,
    }
    envelope = SimpleNamespace(structured_content={"error": wire}, content=[])
    decoded = extract_owner_tool_error(
        envelope, owner_id="runtime.linux", tool_name="workspace.exec"
    )
    assert decoded == wire

    class NativeEvidenceOwner(DeploymentFenceOwner):
        async def call_tool(self, owner_id, tool_name, arguments):
            self.calls.append((owner_id, tool_name, arguments))
            raise OwnerCallError(
                "native fence", owner_id=owner_id, tool_name=tool_name, error=decoded
            )

    owner = NativeEvidenceOwner(1)
    with pytest.raises(OwnerCallError):
        asyncio.run(_submit(GatewayService(owner), "evidence-not-authorization"))
    assert len(owner.calls) == 1
    assert not owner.committed


def test_fence_replay_is_independent_of_adapter_and_caller_mutation():
    references = [{"ref": {"id": "fixed"}}]

    class MutatingAdapter(DeploymentFenceOwner):
        async def call_tool(self, owner_id, tool_name, arguments):
            if self.remaining:
                arguments["execution"]["executionProfile"] = "changed"
                arguments["execution"]["foreignReferences"][0]["ref"]["id"] = "adapter"
                assert references[0]["ref"]["id"] == "fixed"
                references[0]["ref"]["id"] = "caller"
            return await super().call_tool(owner_id, tool_name, arguments)

    adapter = MutatingAdapter(1)
    asyncio.run(_submit(GatewayService(adapter), "fixed-key", authority_references=references))
    assert len(adapter.calls) == 2
    committed = adapter.committed["fixed-key"][0]["execution"]
    assert committed["executionProfile"] == "trusted_local"
    assert committed["foreignReferences"] == [{"ref": {"id": "fixed"}}]


def test_fence_then_terminal_denial_stops_without_discovery():
    owner = DeploymentFenceOwner(1)
    owner.contained_only = True
    with pytest.raises(OwnerCallError) as denied:
        asyncio.run(_submit(GatewayService(owner), "stopped"))
    assert denied.value.error["code"] == "AUTHORIZATION_DENIED"
    assert len(owner.calls) == 2 and owner.calls[0] == owner.calls[1]
    assert not owner.committed
