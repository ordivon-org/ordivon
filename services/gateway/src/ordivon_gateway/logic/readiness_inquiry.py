"""Readiness inquiry: retain evidence facets and falsifiable next checks.

Gateway never decides that an Owner actually executed a Job, that an Access
principal has a Security grant, or that a real Host mutation is complete.
The pure inquiry describes what was observed and which further *read-only*
or separately authorized checks would distinguish competing explanations.
No additional Owner RPC or automatic effect retry occurs in this module.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from ..contracts import (
    EXECUTION_READS,
    CapabilityDescriptor,
    CapabilityRoute,
    ReadinessCheck,
    ReadinessFact,
    ReadinessInquiry,
    ReadinessOwnerStatusWitness,
    status_arguments,
)
from .runtime_status import (
    valid_runtime_execution_context_inventory,
    valid_runtime_status_envelope,
    valid_runtime_target_inventory,
)

OwnerObservation = tuple[dict[str, Any] | None, str | None]
OwnerConfiguration = tuple[bool, str | None]


def status_witness(
    owner_id: str,
    tool_name: str,
    *,
    configured: bool,
    observation: OwnerObservation,
    server: str | None = None,
) -> ReadinessOwnerStatusWitness:
    """Bind native result bytes without returning unchecked/sensitive Owner JSON."""
    binding = dict(owner_id=owner_id, tool_name=tool_name, server=server or owner_id)
    if not configured:
        return ReadinessOwnerStatusWitness(**binding, disposition="skipped_unconfigured")
    response, _error = observation
    if response is not None:
        try:
            payload = json.dumps(
                response,
                sort_keys=True,
                allow_nan=False,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except TypeError, ValueError, OverflowError:
            pass
        else:
            return ReadinessOwnerStatusWitness(
                **binding,
                disposition="response_received",
                payload_digest="sha256:" + hashlib.sha256(payload).hexdigest(),
                payload_bytes=len(payload),
            )
    return ReadinessOwnerStatusWitness(**binding, disposition="no_result")


def _fact(owner_id: str, predicate: str, state: str, source: str) -> ReadinessFact:
    return ReadinessFact(
        owner_id=owner_id,
        predicate=predicate,
        state=state,  # type: ignore[arg-type]
        source=source,
    )


def _check(
    direction: str,
    owner_id: str,
    action: str,
    expected_evidence: str,
    *,
    predicate: str | None = None,
    server: str | None = None,
) -> ReadinessCheck:
    fields: dict[str, Any] = {}
    if predicate is not None:
        arguments = status_arguments(action)
        fields = dict(
            predicate=predicate,
            request=arguments,
            probe={
                "server": server or owner_id,
                "method": "tools/call",
                "params": {"name": action, "arguments": arguments},
            },
        )
    return ReadinessCheck(
        direction=direction,
        owner_id=owner_id,
        action=action,
        expected_evidence=expected_evidence,
        operation=EXECUTION_READS.get(action),
        **fields,
    )


def _runtime_facts(
    owner_id: str,
    target_name: str | None,
    configured: OwnerConfiguration,
    observed: OwnerObservation,
    facts: list[ReadinessFact],
    unresolved: list[str],
    checks: list[ReadinessCheck],
    candidates: list[str],
) -> None:
    """Inspect each raw observation as separate predicates, never Python truthiness."""
    gateway_configured, config_error = configured
    facts.append(
        _fact(
            owner_id,
            "gateway.owner_endpoint_qualified",
            "supported" if gateway_configured else "refuted",
            "gateway.configuration",
        )
    )
    response, error = observed
    if not gateway_configured:
        facts.append(_fact(owner_id, "owner.status_observed", "unobserved", "runtime.describe"))
        unresolved.append(f"{owner_id}: natural Owner readiness not observed")
        if config_error:
            unresolved.append(f"{owner_id}: {config_error}")
        candidates.append(f"{owner_id}: route or Owner credential is not configured at Gateway")
        checks.append(
            _check(
                "forward",
                owner_id,
                "inspect_owner_configuration",
                config_error or "Gateway endpoint and machine identity exist",
            )
        )
        return

    if response is None:
        facts.append(_fact(owner_id, "owner.status_observed", "unobserved", "runtime.describe"))
        unresolved.append(f"{owner_id}: Runtime status unavailable; physical readiness unverified")
        if error and error.startswith("TimeoutError:"):
            candidates.extend(
                (
                    f"{owner_id}: status exceeded observation deadline",
                    f"{owner_id}: MCP connection or negotiation stalled",
                )
            )
        elif error:
            candidates.append(f"{owner_id}: owner transport or protocol may have failed")
        else:
            candidates.append(f"{owner_id}: no Runtime status result was obtained")
        checks.append(
            _check(
                "reverse",
                owner_id,
                "runtime.describe",
                "Independent owner status response with target inventory",
                predicate="owner.status_observed",
            )
        )
        return

    facts.append(_fact(owner_id, "owner.status_observed", "supported", "runtime.describe"))
    if not valid_runtime_status_envelope(response):
        facts.append(_fact(owner_id, "owner.status_envelope_valid", "invalid", "runtime.describe"))
        unresolved.append(f"{owner_id}: Runtime status envelope is missing/invalid version 1")
        checks.append(
            _check(
                "reverse",
                owner_id,
                "runtime.describe",
                "Native Runtime schemaVersion=1 status contract",
                predicate="owner.status_envelope_valid",
            )
        )
        return
    facts.append(_fact(owner_id, "owner.status_envelope_valid", "supported", "runtime.describe"))
    targets = response.get("targets")
    facts.append(_fact(owner_id, "owner.target_inventory_is_list", "supported", "runtime.describe"))
    if not valid_runtime_target_inventory(targets):
        facts.append(
            _fact(owner_id, "owner.target_inventory_consistent", "invalid", "runtime.describe")
        )
        unresolved.append(f"{owner_id}: strict target inventory is invalid")

    all_rows = targets
    # Inventory identity uniqueness is a *global* Owner contract, even if
    # this capability uses only one selected target. A duplicate sibling
    # target must not be hidden by an otherwise healthy selected target.
    unique_names = {row.get("target") for row in all_rows if isinstance(row.get("target"), str)}
    duplicates = len(unique_names) < len(all_rows)
    if target_name is None:
        # Artifact is dynamic; preserve all rows while never selecting an
        # arbitrary duplicated target as the preferred evidence witness.
        matches = all_rows
    else:
        matches = [row for row in all_rows if row.get("target") == target_name]
        facts.append(
            _fact(
                owner_id,
                f"owner.target_advertised:{target_name}",
                "supported" if matches else "refuted",
                "runtime.describe",
            )
        )
    if duplicates:
        facts.append(
            _fact(owner_id, "owner.target_identity_unique", "contradictory", "runtime.describe")
        )
        unresolved.append(f"{owner_id}: duplicate target identities; select no preferred duplicate")
        candidates.append(f"{owner_id}: Owner target inventory may violate uniqueness")
    elif target_name is not None and not matches:
        unresolved.append(f"{owner_id}: intended target absent from advertised inventory")
        candidates.append(f"{owner_id}: route target and Owner inventory may disagree")

    for index, target in enumerate(matches[:16]):
        label = target_name or str(target.get("target", f"index-{index}"))[:64]
        if target_name is None and not isinstance(target.get("target"), str):
            facts.append(
                _fact(owner_id, f"owner.target_identity:{label}", "invalid", "runtime.describe")
            )
        for field in ("configured", "available"):
            value = target.get(field)
            facts.append(
                _fact(
                    owner_id,
                    f"owner.target_{field}:{label}",
                    ("supported" if value else "refuted") if type(value) is bool else "invalid",
                    "runtime.describe",
                )
            )
        if target.get("available") is True and target.get("configured") is False:
            facts.append(
                _fact(
                    owner_id,
                    f"owner.target_consistent:{label}",
                    "contradictory",
                    "runtime.describe",
                )
            )
            unresolved.append(f"{owner_id}: reported available=True with configured=False")
        if not valid_runtime_execution_context_inventory(target, label):
            facts.append(
                _fact(owner_id, f"owner.context_inventory:{label}", "invalid", "runtime.describe")
            )
            unresolved.append(f"{owner_id}: invalid context inventory {label}")

    if len(matches) > 16:
        unresolved.append(f"{owner_id}: additional target rows omitted from bounded inquiry")
    for fact in facts:
        if fact.owner_id == owner_id and (
            fact.state in {"invalid", "contradictory"}
            or (
                fact.state == "refuted"
                and fact.predicate == f"owner.target_advertised:{target_name}"
            )
        ):
            checks.append(
                _check(
                    "reverse",
                    owner_id,
                    "runtime.describe",
                    "Confirm target identity and strict boolean/status contract",
                    predicate=fact.predicate,
                )
            )
            break


def _record_invalid_payload_witness(
    observations: list[ReadinessOwnerStatusWitness],
    owner_observations: Mapping[str, OwnerObservation],
    facts: list[ReadinessFact],
    checks: list[ReadinessCheck],
) -> None:
    for witness in observations:
        response, _error = owner_observations.get(witness.owner_id, (None, None))
        if witness.disposition != "no_result" or response is None:
            continue
        predicate = "owner.status_payload_canonicalizable"
        facts.append(_fact(witness.owner_id, predicate, "invalid", witness.tool_name))
        checks.append(
            _check(
                "reverse",
                witness.owner_id,
                witness.tool_name,
                "Canonicalizable native status JSON",
                predicate=predicate,
                server=witness.server,
            )
        )


def project_readiness_inquiry(
    descriptor: CapabilityDescriptor,
    route: CapabilityRoute,
    *,
    owner_configurations: Mapping[str, OwnerConfiguration],
    owner_observations: Mapping[str, OwnerObservation],
    host_transport: str = "host",
) -> ReadinessInquiry:
    """Produce a bounded evidence trail, not a second readiness classifier."""
    observations: list[ReadinessOwnerStatusWitness] = []
    facts: list[ReadinessFact] = []
    unresolved: list[str] = []
    candidates: list[str] = []
    checks: list[ReadinessCheck] = []
    scope = "owner_status"

    if route.category in {"execution", "release"}:
        owner_id = route.owner_id
        _runtime_facts(
            owner_id,
            route.execution_target,
            owner_configurations.get(owner_id, (False, "owner unconfigured")),
            owner_observations.get(owner_id, (None, None)),
            facts,
            unresolved,
            checks,
            candidates,
        )
        observations.append(
            status_witness(
                owner_id,
                "runtime.describe",
                configured=owner_configurations.get(owner_id, (False, None))[0],
                observation=owner_observations.get(owner_id, (None, None)),
            )
        )
        if route.category == "release":
            response, _error = owner_observations.get(owner_id, (None, None))
            configured = response.get("structuredReleaseConfigured") if response else None
            facts.append(
                _fact(
                    owner_id,
                    "owner.structured_release_configured",
                    ("supported" if configured else "refuted")
                    if type(configured) is bool
                    else "unobserved",
                    "runtime.describe",
                )
            )
            for predicate, action in (
                ("installed_gateway_release_tool", "inspect_installed_tools_list"),
                ("verified_principal_effect_permission", "inspect_current_security_decision"),
                ("runtime_release_admission_and_receipt", "runtime.release.get"),
            ):
                facts.append(_fact(owner_id, predicate, "unobserved", "not_inspected"))
                checks.append(
                    _check(
                        "reverse",
                        owner_id,
                        action,
                        predicate,
                    )
                )
        else:
            # A new Job and a read of an existing Job have different preconditions.
            facts.append(
                _fact(
                    owner_id,
                    "owner.job_snapshot_observed",
                    "unobserved",
                    "status_read_is_not_inspection",
                )
            )
            facts.append(
                _fact(
                    owner_id,
                    "owner.original_operation_resolved",
                    "unobserved",
                    "status_read_is_not_resolution",
                )
            )
            if owner_configurations.get(owner_id, (False, None))[0]:
                checks.append(
                    _check(
                        "reverse", owner_id, "execution.resolve", "Exact original request binding"
                    )
                )
                checks.append(
                    _check("reverse", owner_id, "execution.inspect", "Existing operation snapshot")
                )
            if descriptor.readiness_state == "ready":
                facts.append(
                    _fact(
                        owner_id,
                        "owner.physical_job_spawned",
                        "unobserved",
                        "status_read_is_not_execution",
                    )
                )
                checks.append(
                    _check(
                        "forward",
                        owner_id,
                        "workspace.exec",
                        "A particular authorized Job is accepted and physically observed",
                    )
                )
                checks.append(
                    _check(
                        "reverse",
                        owner_id,
                        "execution.get",
                        "Existing OperationRef resolves to native Job/Attempt and process evidence",
                    )
                )

    elif route.category == "artifact":
        scope = "multi_owner_status"
        ready_owners = 0
        for owner_id in ("runtime.linux", "runtime.windows"):
            observations.append(
                status_witness(
                    owner_id,
                    "runtime.describe",
                    configured=owner_configurations.get(owner_id, (False, None))[0],
                    observation=owner_observations.get(owner_id, (None, None)),
                )
            )
            _runtime_facts(
                owner_id,
                None,
                owner_configurations.get(owner_id, (False, "owner unconfigured")),
                owner_observations.get(owner_id, (None, None)),
                facts,
                unresolved,
                checks,
                candidates,
            )
            response, error = owner_observations.get(owner_id, (None, None))
            if response is not None and error is None:
                targets = response.get("targets")
                if (
                    valid_runtime_target_inventory(targets)
                    and targets
                    and any(t["available"] and t["configured"] for t in targets)
                ):
                    ready_owners += 1
        facts.append(
            _fact(
                "runtime.dynamic",
                "owner.any_runtime_target_ready",
                "supported" if ready_owners else "unobserved",
                "runtime.describe",
            )
        )
        facts.append(
            _fact(
                "runtime.dynamic",
                "artifact.bytes_retrievable",
                "unobserved",
                "status_read_is_not_artifact_receipt",
            )
        )
        unresolved.append("Artifact bytes require an existing OperationRef and actual owner read")
        checks.append(
            _check(
                "reverse",
                "runtime.dynamic",
                "artifact.read",
                "Bytes returned by the producing Runtime for an existing operation",
            )
        )

    elif route.category == "continuity":
        observations.append(
            status_witness(
                "host",
                "host.status",
                server=host_transport,
                configured=owner_configurations.get("host", (False, None))[0],
                observation=owner_observations.get("host", (None, None)),
            )
        )
        configured, config_error = owner_configurations.get("host", (False, "owner unconfigured"))
        write_configured, write_error = owner_configurations.get(
            "host.write", (False, "write endpoint unconfigured")
        )
        facts.append(
            _fact(
                "host",
                "gateway.host_write_endpoint_qualified",
                "supported" if write_configured else "refuted",
                "gateway.configuration",
            )
        )
        if not write_configured:
            unresolved.append(
                "Host write route is not qualified; a successful status read proves no write capability"
            )
            checks.append(
                _check(
                    "forward",
                    "host",
                    "inspect_owner_write_configuration",
                    write_error or "A separately authenticated Host write endpoint is available",
                )
            )
        facts.append(
            _fact(
                "host",
                "gateway.owner_endpoint_qualified",
                "supported" if configured else "refuted",
                "gateway.configuration",
            )
        )
        response, error = owner_observations.get("host", (None, None))
        valid = (
            isinstance(response, dict)
            and type(response.get("schemaVersion")) is int
            and response["schemaVersion"] == 3
            and response.get("kind") == "ordivon.host-status"
        )
        facts.append(
            _fact(
                "host",
                "host.status_envelope_valid",
                "supported" if valid else ("invalid" if response is not None else "unobserved"),
                "host.status",
            )
        )
        if not configured:
            if config_error:
                unresolved.append(f"host: {config_error}")
            checks.append(
                _check(
                    "forward",
                    "host",
                    "inspect_owner_configuration",
                    config_error or "Gateway Host endpoint is qualified",
                )
            )
        elif not valid:
            unresolved.append("Host status and Work/Message continuity require direct confirmation")
            if error:
                candidates.append("Host status read may have timed out or failed at transport")
            checks.append(
                _check(
                    "reverse",
                    "host",
                    "host.status",
                    "Valid versioned Host response",
                    predicate="host.status_envelope_valid",
                    server=host_transport,
                )
            )
        facts.append(
            _fact(
                "host",
                "host.specific_work_read_authorized",
                "unobserved",
                "status_does_not_prove_access",
            )
        )
        checks.append(
            _check(
                "forward",
                "host",
                "work.get",
                "A caller-authorized exact Work read",
            )
        )

    elif route.category == "research":
        scope = "route_metadata"
        facts.append(
            _fact(
                "research.composition",
                "gateway.recipe_metadata_defined",
                "supported",
                "research.routes",
            )
        )
        facts.append(
            _fact(
                "research.composition",
                "research.provider_effect_ready",
                "unobserved",
                "route_metadata",
            )
        )
        facts.append(_fact("skills", "research.skill_binding", "unobserved", "route_metadata"))
        facts.append(
            _fact(
                "research.composition", "research.domain_accepted", "unobserved", "route_metadata"
            )
        )
        unresolved.append("Research provider/tool and scientific completion are not observed")
        checks.append(
            _check(
                "forward",
                "skills",
                "capability.resolve",
                "Advisory exact Skill/recipe binding, not research completion",
            )
        )
        checks.append(
            _check(
                "reverse",
                "research.composition",
                "verify_domain_evidence",
                "Research Owner verifies method, data and output",
            )
        )
    else:
        scope = "route_metadata"
        facts.append(
            _fact(route.owner_id, "owner.readiness", "unobserved", "route_without_adapter")
        )
        unresolved.append("No Owner-specific readiness observer is implemented")

    _record_invalid_payload_witness(observations, owner_observations, facts, checks)

    # A status-only "ready" must not silently drop an unsatisfied proof
    # obligation. Do not create a second classifier: enumerate each existing
    # missing predicate in the same Owner/source evidence representation.
    seen: set[tuple[str, str, str, str]] = set()
    for fact in facts:
        key = fact.owner_id, fact.predicate, fact.source, fact.state
        if fact.state not in {"unobserved", "invalid", "contradictory"} or key in seen:
            continue
        seen.add(key)
        if fact.predicate == "owner.status_payload_canonicalizable":
            unresolved.append(
                f"{fact.owner_id}: {fact.predicate} failed; a response was received "
                "but cannot be bound to a JSON digest"
            )
        elif fact.source == "not_inspected":
            unresolved.append(
                f"{fact.owner_id}: {fact.predicate} not established by runtime.describe"
            )
        else:
            unresolved.append(
                f"{fact.owner_id}: {fact.predicate} remains {fact.state}"
                f" (source: {fact.source}); investigate with natural Owner evidence"
            )

    return ReadinessInquiry(
        scope=scope,
        observations=observations,
        facts=facts,
        unresolved_questions=unresolved,
        possible_explanations=candidates,
        next_checks=checks,
    )
