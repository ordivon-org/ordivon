from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import asdict
from importlib.metadata import version as package_version

from ..contracts import (
    CapabilityDescriptor,
    CapabilityInquiryProjection,
    CapabilityProjection,
    CapabilityRoute,
    CapabilitySearchProjection,
    OwnerDescriptor,
    SystemDescription,
    status_arguments,
)
from ..logic.capability_projection import (
    SearchTerms,
    project_capability_search,
    project_execution_capability,
    project_native_release_capability,
    rank_capabilities,
)
from ..logic.execution_refs import GatewayError
from ..logic.host_tool_contracts import host_read_transport_route
from ..logic.owner_protocol import OwnerToolCaller, transport_configuration
from ..logic.readiness_confirmation import (
    annotate_unclassified_payload_drift,
    compare_readiness_observations,
    status_probe_owners,
)
from ..logic.readiness_inquiry import project_readiness_inquiry
from ..logic.routing import Routes
from ..logic.runtime_status import valid_runtime_status_envelope, valid_runtime_target_inventory
from .owner_observation import OwnerStatusObserver, OwnerStatusResult

# Wire key "owners" is retained for V1 clients. These roles describe
# transports, including a second identity on the same physical Runtime.
_TRANSPORT_ROLES = (
    ("runtime.linux", "Linux Runtime execution endpoint"),
    ("runtime.windows", "Windows Runtime execution endpoint"),
    ("runtime.harness", "Harness issuer profile on the Linux Runtime endpoint"),
    ("host", "Host continuity endpoint"),
    ("skills", "Skills discovery endpoint (advisory)"),
)


class CapabilityCatalog:
    """Read-only capability discovery over natural owners.

    This catalog observes owners but never owns their execution, state or completion.
    The GatewayService API is a compatibility façade over this boundary.
    """

    def __init__(
        self,
        caller: OwnerToolCaller,
        routes: Routes,
        projection_timeout_seconds: float,
    ) -> None:
        self._caller = caller
        self._routes = routes
        self._search_terms = tuple(SearchTerms.from_route(r) for r in routes.values())
        self._projection_timeout_seconds = projection_timeout_seconds
        # Hash only the immutable route contract, not transient observation errors,
        # identity-bearing endpoint configuration, or Owner status.
        route_payload = [asdict(routes[key]) for key in sorted(routes)]
        self._route_digest = (
            "sha256:"
            + hashlib.sha256(
                json.dumps(
                    route_payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
        )

    def system_describe(self) -> SystemDescription:
        owners = [
            OwnerDescriptor(
                owner_id=owner_id,
                role=role,
                configured=(
                    transport_configuration(self._caller, "host").configured
                    or (
                        host_read_transport_route(self._caller) == "host.read"
                        and transport_configuration(self._caller, "host.read").configured
                    )
                    if owner_id == "host"
                    else transport_configuration(self._caller, owner_id).configured
                ),
            )
            for owner_id, role in _TRANSPORT_ROLES
        ]
        capabilities = set(self._routes)
        return SystemDescription(
            gateway_version=package_version("ordivon-gateway"),
            route_digest=self._route_digest,
            owners=owners,
            capabilities=sorted(capabilities),
        )

    async def capability_describe(self, capability: str | None = None) -> CapabilityProjection:
        # Discovery and dispatch share the same natural-owner route table.
        if capability is not None:
            route = self._routes.get(capability)
            if route is None:
                raise GatewayError(f"unknown capability: {capability}")
            selected = [route]
        else:
            selected = list(self._routes.values())
        projection, _, _ = await self._observe_routes(selected)
        return projection

    async def _observe_routes(
        self, selected: list[CapabilityRoute], *, observer: OwnerStatusObserver | None = None
    ) -> tuple[CapabilityProjection, dict[str, OwnerStatusResult], str]:
        # A search can restrict observations to matching routes before any I/O.
        # Normalize order independently from search ranking for stable digests.
        selected = sorted(selected, key=lambda route: route.capability)
        # One observation context per describe request: no global status cache.
        if observer is None:
            observer = OwnerStatusObserver(self._caller, self._projection_timeout_seconds)
        runtime_description = observer.runtime_description

        async def execution_descriptor(route: CapabilityRoute) -> CapabilityDescriptor:
            configured = observer.configuration(route.owner_id).configured
            if not configured:
                return project_execution_capability(
                    route,
                    configured_at_gateway=False,
                    owner_response=None,
                    configuration_error=observer.configuration(route.owner_id).error,
                )
            response, error = await runtime_description(route.owner_id)
            return project_execution_capability(
                route,
                configured_at_gateway=True,
                owner_response=response,
                observation_error=error,
            )

        # Only independent read-only observations fan out. TaskGroup keeps child
        # lifetimes inside this request; no cross-request cache or effect retry.
        runtime_owners = {
            route.owner_id for route in selected if route.category in {"execution", "release"}
        }
        if any(route.capability == "artifact.runtime" for route in selected):
            runtime_owners.update(("runtime.linux", "runtime.windows"))
        host_probe = None
        needs_host = any(route.capability == "continuity.external" for route in selected)
        host_status_route = host_read_transport_route(self._caller) if needs_host else "host"
        async with asyncio.TaskGroup() as probes:
            for owner_id in sorted(runtime_owners):
                probes.create_task(runtime_description(owner_id))
            if needs_host and observer.configuration(host_status_route).configured:
                host_probe = probes.create_task(
                    observer.observe(
                        host_status_route, "host.status", status_arguments("host.status")
                    )
                )

        values: list[CapabilityDescriptor] = []
        for route in selected:
            if route.category == "execution":
                values.append(await execution_descriptor(route))
                continue

            if route.category == "release":
                owner_configured = observer.configuration(route.owner_id).configured
                response, error = (
                    await runtime_description(route.owner_id) if owner_configured else (None, None)
                )
                values.append(
                    project_native_release_capability(
                        route,
                        configured_at_gateway=owner_configured,
                        owner_response=response,
                        observation_error=error,
                        configuration_error=observer.configuration(route.owner_id).error
                        if not owner_configured
                        else None,
                    )
                )
                continue

            if route.capability == "continuity.external":
                transport = observer.configuration(host_status_route)
                configured = transport.configured
                available = False
                error = transport.error if transport.observed is None else None
                if host_probe is not None:
                    result, error = host_probe.result()
                    if result is not None:
                        # Host is the status contract owner: arbitrary JSON is not
                        # evidence of a live, qualified Host status response.
                        available = (
                            isinstance(result, dict)
                            and type(result.get("schemaVersion")) is int
                            and result["schemaVersion"] == 3
                            and result.get("kind") == "ordivon.host-status"
                        )
                        if not available:
                            error = "invalid Host status projection"
                values.append(
                    CapabilityDescriptor(
                        capability=route.capability,
                        owner_id=route.owner_id,
                        category=route.category,
                        configured=configured,
                        available=available,
                        context_mode=route.context_mode,  # type: ignore[arg-type]
                        observation_error=error,
                        truth_boundary=route.truth_boundary,
                    )
                )
                continue

            if route.capability == "artifact.runtime":
                nodes: list[str] = []
                available = False
                any_configured = False
                errors: list[str] = []
                for owner_id in ("runtime.linux", "runtime.windows"):
                    if not observer.configuration(owner_id).configured:
                        configuration_error = observer.configuration(owner_id).error
                        if configuration_error is not None:
                            errors.append(f"{owner_id}: {configuration_error}")
                        continue
                    any_configured = True
                    result, error = await runtime_description(owner_id)
                    if error is not None:
                        errors.append(f"{owner_id}: {error}")
                        continue
                    if result is None:
                        continue
                    node = result.get("node")
                    node_id = (
                        str(node["nodeId"])
                        if isinstance(node, dict) and isinstance(node.get("nodeId"), str)
                        else None
                    )
                    targets = result.get("targets")
                    if not valid_runtime_status_envelope(result):
                        errors.append(f"{owner_id}: invalid versioned Runtime status envelope")
                        continue
                    # An ill-typed or contradictory Owner projection is UNKNOWN.
                    # Never promote truthy strings or integers into Runtime truth.
                    if not valid_runtime_target_inventory(targets):
                        errors.append(f"{owner_id}: invalid Runtime target status projection")
                        continue
                    owner_available = any(
                        item["configured"] is True and item["available"] is True for item in targets
                    )
                    if owner_available:
                        available = True
                        if node_id is not None:
                            nodes.append(node_id)
                values.append(
                    CapabilityDescriptor(
                        capability=route.capability,
                        owner_id=route.owner_id,
                        category=route.category,
                        configured=any_configured,
                        available=available,
                        context_mode=route.context_mode,  # type: ignore[arg-type]
                        owner_node_ids=sorted(set(nodes)),
                        observation_error="; ".join(errors) if errors else None,
                        truth_boundary=route.truth_boundary,
                    )
                )
                continue

            values.append(
                CapabilityDescriptor(
                    capability=route.capability,
                    owner_id=route.owner_id,
                    category=route.category,
                    configured=False,
                    available=False,
                    context_mode=route.context_mode,  # type: ignore[arg-type]
                    observation_error="no projection adapter for capability",
                    truth_boundary=route.truth_boundary,
                )
            )

        observations = dict(observer.runtime_cache)
        if host_probe is not None:
            observations["host"] = host_probe.result()
        for descriptor, route in zip(values, selected, strict=True):
            descriptor.description = route.description
            descriptor.tags = list(route.tags)

        payload = [value.model_dump(mode="json") for value in values]
        digest = (
            "sha256:"
            + hashlib.sha256(
                json.dumps(
                    payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
        )
        projection = CapabilityProjection(
            projection_digest=digest,
            route_digest=self._route_digest,
            capabilities=values,
        )
        return projection, observations, host_status_route

    async def capability_inquire(
        self, *, capability: str, verify_read_only: bool = False
    ) -> CapabilityInquiryProjection:
        """Explicit one-extra-observation option, no effect calls or background retries."""
        if type(verify_read_only) is not bool:
            raise GatewayError("verifyReadOnly must be a JSON boolean")
        route = self._routes.get(capability)
        if route is None:
            raise GatewayError(f"unknown capability: {capability}")

        async def once() -> CapabilityInquiryProjection:
            observer = OwnerStatusObserver(self._caller, self._projection_timeout_seconds)
            projection, observations, host_transport = await self._observe_routes(
                [route], observer=observer
            )
            descriptor = projection.capabilities[0]
            # Only explicit inquiries need witnesses and suggested follow-up checks.
            configs = {
                owner: observer.configuration(owner)
                for owner in status_probe_owners(route.category, route.owner_id)
            }
            if "host" in configs:
                configs["host.write"] = configs["host"]
                if host_transport == "host.read":
                    configs["host"] = observer.configuration(host_transport)
            inquiry = project_readiness_inquiry(
                descriptor,
                route,
                owner_configurations=configs,
                owner_observations=observations,
                host_transport=host_transport,
            )
            return CapabilityInquiryProjection(
                capability=descriptor.capability,
                owner_id=descriptor.owner_id,
                readiness_state=descriptor.readiness_state,
                route_digest=projection.route_digest,
                projection_digest=projection.projection_digest,
                inquiry=inquiry,
            )

        initial = await once()
        if not verify_read_only:
            return initial
        # Research is pure static route metadata. A second look at that same
        # object is NOT an independent Owner observation or an information gain.
        if not status_probe_owners(route.category, route.owner_id):
            return initial.model_copy(
                update={
                    "verification": compare_readiness_observations(
                        category=route.category,
                        owner_id=route.owner_id,
                        initial=initial,
                        latest=initial,
                    )
                }
            )
        # Never retry a submission, receipt, Artifact read, Host write or
        # policy grant: only the existing read-only describe/status observation.
        latest = await once()
        verification = compare_readiness_observations(
            category=route.category,
            owner_id=route.owner_id,
            initial=initial,
            latest=latest,
        )
        return latest.model_copy(
            update={
                "verification": verification,
                "inquiry": annotate_unclassified_payload_drift(latest.inquiry, verification),
            }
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
        if not isinstance(query, str) or query != query.strip() or not query:
            raise GatewayError("query must be non-empty trimmed text")
        if len(query) > 512:
            raise GatewayError("query exceeds 512 characters")
        if category is not None and (
            not isinstance(category, str) or category != category.strip() or not category
        ):
            raise GatewayError("category must be non-empty trimmed text when provided")
        if owner_id is not None and (
            not isinstance(owner_id, str) or owner_id != owner_id.strip() or not owner_id
        ):
            raise GatewayError("ownerId must be non-empty trimmed text when provided")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise GatewayError("limit must be an integer between 1 and 50")
        if type(include_unavailable) is not bool:
            raise GatewayError("includeUnavailable must be boolean")

        # Find candidates from immutable routing metadata before any Owner RPC.
        # A miss (or a Research-only match) cannot be delayed by unrelated
        # Windows/Host observations. Filtering on real availability still occurs
        # AFTER observing every matching route, so UNKNOWN is never guessed FALSE.
        ranking = rank_capabilities(
            self._search_terms, query=query, category=category, owner_id=owner_id
        )
        projection, _, _ = await self._observe_routes([self._routes[name] for name in ranking])
        return project_capability_search(
            projection,
            query=query,
            ranking=ranking,
            limit=limit,
            include_unavailable=include_unavailable,
        )
