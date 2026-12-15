from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .execution_refs import GatewayError, parse_execution_ref


@dataclass(frozen=True)
class CapabilityRoute:
    capability: str
    owner_id: str
    category: str
    owner_tool: str | None
    context_mode: str
    truth_boundary: str
    description: str
    tags: tuple[str, ...] = ()
    execution_target: str | None = None
    default_context: str | None = None


type Routes = Mapping[str, CapabilityRoute]


def route_snapshot(routes: Routes | None) -> Routes:
    """Freeze a single source for discovery, dispatch and recovery."""
    selected = default_routes() if routes is None else dict(routes)
    if any(
        not isinstance(route, CapabilityRoute) or key != route.capability
        for key, route in selected.items()
    ):
        raise GatewayError("route identity must match its capability")
    return MappingProxyType(selected)


def _executable(route: CapabilityRoute) -> bool:
    return route.category == "execution" and route.owner_tool == "workspace.exec"


def execution_route(routes: Routes, capability: str) -> CapabilityRoute:
    route = routes.get(capability)
    if route is None:
        raise GatewayError(f"unknown capability: {capability}")
    if not _executable(route):
        raise GatewayError(f"capability is not executable: {capability}")
    return route


def bind_operation(
    routes: Routes, operation_ref: str, capability: str | None
) -> tuple[CapabilityRoute, str]:
    """V1 encodes a transport and job ID. Only recover a unique execution route.

    This binds routing identity only. Principal and request qualification stay
    at ingress and the Runtime retains its independent admission checks.
    """
    endpoint, native_id = parse_execution_ref(operation_ref)
    if capability is not None:
        route = execution_route(routes, capability)
        if route.owner_id != endpoint:
            raise GatewayError("operationRef does not match execution route")
        return route, native_id

    matches = [
        route for route in routes.values() if route.owner_id == endpoint and _executable(route)
    ]
    if not matches:
        raise GatewayError("operationRef has no configured execution route")
    if len(matches) != 1:
        raise GatewayError(
            "multiple execution routes match operationRef; supply original capability"
        )
    return matches[0], native_id


def default_routes() -> dict[str, CapabilityRoute]:
    routes = [
        CapabilityRoute(
            capability="execution.linux",
            owner_id="runtime.linux",
            category="execution",
            owner_tool="workspace.exec",
            context_mode="provider-defined-string",
            truth_boundary="Runtime owns Workspace/Job/Attempt/process/artifact physical truth.",
            description="Execute bounded physical work through the Linux Runtime owner.",
            tags=("execution", "job", "linux", "runtime", "workspace"),
            execution_target="local_linux",
            default_context="trusted_local",
        ),
        # A distinct authenticated PostgreSQL Runtime principal/endpoint for
        # Harness-issuer-bound effects. The physical owner remains Runtime;
        # it shares PG/Runner with execution.linux, not an independent Registry.
        # When not configured, capability discovery reports unavailable.
        CapabilityRoute(
            capability="execution.harness",
            owner_id="runtime.harness",
            category="execution",
            owner_tool="workspace.exec",
            context_mode="provider-defined-string",
            truth_boundary=(
                "Same PostgreSQL Runtime and native Runner; dedicated authenticated "
                "Harness principal requires current issuer before NEW Job admission."
            ),
            description="Execute issuer-authorized Harness Tool effects through Runtime.",
            tags=("execution", "harness", "issuer", "runtime"),
            execution_target="local_linux",
            default_context="trusted_local",
        ),
        CapabilityRoute(
            capability="execution.windows",
            owner_id="runtime.windows",
            category="execution",
            owner_tool="workspace.exec",
            context_mode="provider-defined-json",
            truth_boundary="Windows Runtime owns Workspace/Job/Attempt/process/artifact physical truth.",
            description="Execute bounded physical work through the Windows Runtime owner.",
            tags=("execution", "job", "runtime", "windows", "workspace"),
            execution_target="windows_native",
            default_context="limited",
        ),
        # Discover the native Linux ReleaseEffect without confusing it with
        # execution.linux.  Observation is NOT a Security grant, and the MCP
        # tool/installed service remains separately discoverable.
        CapabilityRoute(
            capability="runtime.release.linux",
            owner_id="runtime.linux",
            category="release",
            owner_tool="release.apply",
            context_mode="none",
            truth_boundary=(
                "Runtime owns qualified PG ReleaseEffect, operator install, "
                "receipt and the original clientRequestId. Security owns "
                "release authorization; Gateway only forwards native MCP."
            ),
            description=(
                "Find the Linux Runtime structured release route; actual "
                "runtime.release.apply/get requires an installed Gateway Tool, "
                "authenticated operator AuthZEN grant and qualified Runtime candidate."
            ),
            tags=("release", "runtime", "linux", "deploy", "operator", "effect"),
            execution_target="local_linux",
        ),
        CapabilityRoute(
            capability="continuity.external",
            owner_id="host",
            category="continuity",
            owner_tool=None,
            context_mode="none",
            truth_boundary="Host owns external semantic continuity and collaboration state only.",
            description="Project Host-owned semantic Work, Social, and Attention continuity.",
            tags=("attention", "continuity", "host", "social", "work"),
        ),
        CapabilityRoute(
            capability="artifact.runtime",
            owner_id="runtime.dynamic",
            category="artifact",
            owner_tool="artifact.read",
            context_mode="none",
            truth_boundary="Artifact bytes and physical production evidence remain Runtime-owned.",
            description="Read Runtime-owned artifacts by stable execution operation reference.",
            tags=("artifact", "evidence", "read", "runtime"),
        ),
    ]
    indexed = {route.capability: route for route in routes}
    if len(indexed) != len(routes):
        raise ValueError("duplicate default capability route")
    return indexed
