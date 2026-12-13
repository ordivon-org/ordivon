from __future__ import annotations

import math
from typing import Any

from .capabilities.discovery import CapabilityCatalog
from .capabilities.execution.commands import ExecutionCommandMethods
from .capabilities.execution.observations import ExecutionObservationMethods
from .capabilities.execution.release import RuntimeReleaseProxy
from .capabilities.host.dispatch import HostContinuityAdapter
from .contracts import (
    ArtifactChunk,
    CapabilityInquiryProjection,
    CapabilityProjection,
    CapabilityResolution,
    CapabilityRoute,
    CapabilitySearchProjection,
    ExecutionInspection,
    ExecutionObservation,
    ExecutionReceipt,
    ExecutionResolution,
    RuntimeReleaseAdmission,
    RuntimeReleaseProjection,
    SystemDescription,
)
from .logic.execution_refs import GatewayError
from .logic.execution_refs import parse_execution_ref as parse_execution_ref
from .logic.owner_protocol import OwnerToolCaller
from .logic.routing import default_routes


class GatewayService:
    def __init__(
        self,
        caller: OwnerToolCaller,
        routes: dict[str, CapabilityRoute] | None = None,
        *,
        projection_timeout_seconds: float = 5.0,
    ) -> None:
        if (
            isinstance(projection_timeout_seconds, bool)
            or not math.isfinite(projection_timeout_seconds)
            or projection_timeout_seconds <= 0
        ):
            raise ValueError("projection_timeout_seconds must be positive finite")
        self._caller = caller
        self._routes = default_routes() if routes is None else dict(routes)
        if any(
            not isinstance(route, CapabilityRoute) or name != route.capability
            for name, route in self._routes.items()
        ):
            raise GatewayError("route identity must match its capability")
        self._catalog = CapabilityCatalog(caller, self._routes, projection_timeout_seconds)
        self._execution_commands = ExecutionCommandMethods(caller, self._routes)
        self._execution_observations = ExecutionObservationMethods(caller, self._routes)
        self._runtime_release = RuntimeReleaseProxy(caller)
        self._host_continuity = HostContinuityAdapter(caller)

    def execution_owner(self, capability: str) -> str:
        route = self._routes.get(capability)
        if route is None or route.category != "execution" or route.owner_tool != "workspace.exec":
            raise GatewayError("unknown execution capability")
        return route.owner_id

    async def aclose(self) -> None:
        """Close only process-owned upstream transports, never Owner Jobs."""
        close = getattr(self._caller, "aclose", None)
        if callable(close):
            await close()

    def system_describe(self) -> SystemDescription:
        return self._catalog.system_describe()

    async def capability_describe(self, capability: str | None = None) -> CapabilityProjection:
        return await self._catalog.capability_describe(capability)

    async def capability_inquire(
        self, *, capability: str, verify_read_only: bool = False
    ) -> CapabilityInquiryProjection:
        return await self._catalog.capability_inquire(
            capability=capability, verify_read_only=verify_read_only
        )

    async def capability_search(
        self,
        *,
        query: str,
        category: str | None = None,
        owner_id: str | None = None,
        limit: int = 10,
        include_unavailable: bool = True,
    ) -> CapabilitySearchProjection:
        return await self._catalog.capability_search(
            query=query,
            category=category,
            owner_id=owner_id,
            limit=limit,
            include_unavailable=include_unavailable,
        )

    async def capability_resolve(
        self,
        *,
        capability: str,
        workspace_id: str | None = None,
        agent_id: str | None = None,
    ) -> CapabilityResolution:
        return await self._catalog.capability_resolve(
            capability=capability,
            workspace_id=workspace_id,
            agent_id=agent_id,
        )

    async def skills_call(self, operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Stable read-only ABI; Skills owns live argument and result contracts."""
        allowed = {"list", "search", "resolve", "read"}
        if operation == "describe":
            if arguments:
                raise ValueError("skills describe accepts no arguments")
            tools = await self._caller.list_tools("skills")
            return {
                "owner": "skills",
                "tools": [
                    tool
                    for tool in tools
                    if tool.get("name") in {f"skills.{action}" for action in allowed}
                ],
                "instructionAuthority": "ADVISORY",
            }
        if operation not in allowed:
            raise ValueError("unsupported Skills operation")
        return await self._caller.call_tool("skills", f"skills.{operation}", arguments)

    async def runtime_release_apply(
        self,
        *,
        request_id: str,
        workspace_id: str,
        commit: str,
        candidate_manifest_digest: str,
        expected_tool_count: int,
    ) -> RuntimeReleaseAdmission:
        return await self._runtime_release.apply(
            request_id=request_id,
            workspace_id=workspace_id,
            commit=commit,
            candidate_manifest_digest=candidate_manifest_digest,
            expected_tool_count=expected_tool_count,
        )

    async def runtime_release_get(self, *, request_id: str) -> RuntimeReleaseProjection:
        return await self._runtime_release.get(request_id=request_id)

    async def execution_submit(
        self,
        *,
        capability: str,
        request_id: str,
        workspace_id: str,
        executable: str,
        args: list[str],
        cwd_relative: str = ".",
        context: str | dict[str, Any] | None = None,
        env: dict[str, str] | None = None,
        timeout_ms: int | None = None,
        stdout_limit_bytes: int | None = None,
        stderr_limit_bytes: int | None = None,
        authority_references: list[dict[str, Any]] | None = None,
        budget: dict[str, Any] | None = None,
    ) -> ExecutionReceipt:
        return await self._execution_commands.execution_submit(
            capability=capability,
            request_id=request_id,
            workspace_id=workspace_id,
            executable=executable,
            args=args,
            cwd_relative=cwd_relative,
            context=context,
            env=env,
            timeout_ms=timeout_ms,
            stdout_limit_bytes=stdout_limit_bytes,
            stderr_limit_bytes=stderr_limit_bytes,
            authority_references=authority_references,
            budget=budget,
        )

    async def execution_resolve(self, *, capability: str, request_id: str) -> ExecutionResolution:
        return await self._execution_observations.execution_resolve(
            capability=capability, request_id=request_id
        )

    async def execution_inspect(
        self,
        operation_ref: str,
        *,
        capability: str | None = None,
        request_id: str | None = None,
        workspace_id: str | None = None,
    ) -> ExecutionInspection:
        return await self._execution_observations.execution_inspect(
            operation_ref, capability=capability, request_id=request_id, workspace_id=workspace_id
        )

    async def execution_get(
        self, operation_ref: str, *, event_limit: int = 10, wait_ms: int = 0
    ) -> ExecutionObservation:
        return await self._execution_observations.execution_get(
            operation_ref, event_limit=event_limit, wait_ms=wait_ms
        )

    async def execution_cancel(self, operation_ref: str) -> ExecutionReceipt:
        return await self._execution_commands.execution_cancel(operation_ref)

    async def artifact_read(
        self,
        operation_ref: str,
        artifact_id: str,
        *,
        offset: int = 0,
        max_bytes: int = 1_048_576,
    ) -> ArtifactChunk:
        return await self._execution_observations.artifact_read(
            operation_ref, artifact_id, offset=offset, max_bytes=max_bytes
        )

    async def social_work_call(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Expose the Host adapter through the existing stable Gateway façade."""
        return await self._host_continuity.call(tool_name, arguments)
