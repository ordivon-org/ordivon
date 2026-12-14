"""Bounded conformance of Gateway's Runtime status observation boundary.

Specification:
  - Only literal JSON booleans are admissible Owner availability flags.
  - available=True implies configured=True.
  - Malformed/contradictory flags are UNKNOWN, never positive availability.
  - Source Owner target inventory must be a list with exactly one matching
    identity; explicitly supplied context inventories must be lists.
  - Present canonical Windows inventory is authoritative. Ready requires a
    nonempty valid canonical inventory when that representation is supplied.
  - Gateway does not create physical Owner truth.

This enumerates a finite adversarial input domain. It is not a universal
Python-to-model refinement proof or a live Runtime/Host observation.
Run under the exact Gateway environment:
  uv run python formal/check_owner_status_contract.py
"""

from __future__ import annotations

import asyncio
from itertools import combinations, product
from typing import Any, get_args

from ordivon_gateway.contracts import EXECUTION_READS, ReadEffect, ReadReceiptQuery
from ordivon_gateway.logic.capability_projection import project_execution_capability
from ordivon_gateway.logic.routing import default_routes
from ordivon_gateway.mcp_server import _bound_tools
from ordivon_gateway.service import GatewayService

VALUES: tuple[Any, ...] = (
    True,
    False,
    0,
    1,
    "true",
    "false",
    "",
    None,
    [],
    {},
)


class SyntheticRuntime:
    """Read-only synthetic Owner, never a physical execution or RPC."""

    def __init__(self, response: dict[str, Any], *, owner_id: str = "runtime.windows") -> None:
        self.owner_id = owner_id
        self.response = response

    def is_configured(self, owner_id: str) -> bool:
        return owner_id == self.owner_id

    def configuration_error(self, owner_id: str) -> str | None:
        if self.is_configured(owner_id):
            return None
        return "unconfigured"

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        assert owner_id == self.owner_id
        assert tool_name == "runtime.describe"
        assert arguments == {"schemaVersion": 1}
        return self.response


def _subsets(names: tuple[str, ...]) -> list[tuple[str, ...]]:
    return [choice for n in range(len(names) + 1) for choice in combinations(names, n)]


async def check_receipt_selection() -> dict[str, int]:
    checks = unique = edges = 0
    visibility = _subsets(tuple(EXECUTION_READS))
    budgets = _subsets(get_args(ReadEffect))
    for domain in ("linux", "windows", "harness"):
        cap = "execution." + domain
        owner = "runtime." + domain
        service = GatewayService(SyntheticRuntime({}, owner_id=owner))
        tools = {t.name: t for t in _bound_tools(service, False)}
        choose = tools["capability.inquire"].fn
        digest = service.system_describe().route_digest
        ref = f"ordivon-exec:v1:{owner}:job-a"
        args = dict(requestId="req-a", operationRef=ref, capability=cap)
        base = dict(
            schema_version=1,
            request_id="req-a",
            capability=cap,
            owner_id=owner,
            native_id="job-a",
            operation_ref=ref,
        )
        submit = dict(
            base, kind="ordivon.gateway-execution-receipt", state="working", terminal=False
        )
        resolved = dict(
            base, kind="ordivon.gateway-execution-resolution", resolution="found", workspace_id="ws"
        )
        observed = dict(
            submit,
            kind="ordivon.gateway-execution-observation",
            terminal=True,
            state="succeeded",
            artifact_projection_complete=True,
            artifacts_available=True,
            artifact_count=1,
            artifact_ids=["log"],
        )
        many = observed | dict(artifact_count=2, artifact_ids=["log", "capture"])
        samples = [
            (submit, False, None, True),
            (resolved, False, None, True),
            (submit | dict(request_id=None), False, None, False),
            (submit | dict(native_id="job-b"), False, None, False),
            (resolved | dict(resolution="ambiguous"), False, None, False),
            (resolved | dict(resolution="absent"), False, None, False),
            (observed, True, None, True),
            (many, True, None, False),
            (many, True, "log", True),
            (many, True, "other", False),
            (observed | dict(artifact_projection_complete=False), True, None, False),
            (observed | dict(artifact_count=2), True, None, False),
            (many | dict(artifact_ids=["log", "log"]), True, "log", False),
            (many | dict(artifact_ids=["log", "a\nb"]), True, "log", False),
            (observed | dict(request_id=""), True, None, False),
        ]
        for source, artifact, pick, feasible in samples:
            api = "artifact.runtime" if artifact else cap
            goal = "artifact.bytes_retrievable" if artifact else "owner.job_snapshot_observed"
            target = "artifact.read" if artifact else "execution.inspect"
            for fresh in (False, True):
                grid = {}
                for visible, budget in product(visibility, budgets):
                    q = ReadReceiptQuery(
                        predicate=goal,
                        receipt=source,
                        artifactId=pick,
                        visibleActions=visible,
                        effectBudget=budget,
                        expectedRouteDigest=digest if fresh else "sha256:" + "0" * 64,
                    )
                    r = (await choose(capability=api, readQuery=q)).readSelection
                    proposal = r.proposal
                    possible = fresh and feasible and target in visible and "read" in budget
                    assert r.scope == "receipt_arguments_only"
                    assert r.standing == (
                        "unique" if possible else "blocked" if fresh else "route_changed"
                    )
                    assert bool(proposal) == possible
                    if possible:
                        assert proposal is not None
                        assert proposal.name == target
                        assert proposal.arguments.model_dump() == (
                            args | ({"artifactId": "log"} if artifact else {})
                        )
                        tools[proposal.name].fn_metadata.validate_arguments(
                            proposal.arguments.model_dump()
                        )
                    grid[visible, budget] = proposal
                    checks += 1
                    unique += int(possible)
                    # Each immediate restriction must either preserve the same call or withhold it.
                    for i in range(len(visible)):
                        prior = grid[visible[:i] + visible[i + 1 :], budget]
                        assert prior is None or prior == proposal
                        edges += 1
                    for i in range(len(budget)):
                        prior = grid[visible, budget[:i] + budget[i + 1 :]]
                        assert prior is None or prior == proposal
                        edges += 1
    return dict(
        receipt_selections=checks,
        unique_proposals=unique,
        withheld=checks - unique,
        budget_visibility_edges=edges,
    )


async def check() -> dict[str, int]:
    route = default_routes()["execution.windows"]
    examined = invalid = available = 0

    for configured, offered in product(VALUES, repeat=2):
        admissible = (
            type(configured) is bool
            and type(offered) is bool
            and not (configured is False and offered is True)
        )
        target = {
            "target": "windows_native",
            "configured": configured,
            "available": offered,
            "windowsAuthorities": ["limited"],
        }
        observed = {"schemaVersion": 1, "node": {"nodeId": "windows-native"}, "targets": [target]}
        projected = project_execution_capability(
            route, configured_at_gateway=True, owner_response=observed
        )
        expected_available = admissible and configured is True and offered is True
        assert projected.available is expected_available
        if admissible:
            assert projected.observation_error is None
            assert projected.configured is configured
        else:
            assert projected.observation_error is not None
            assert projected.configured is False
            invalid += 1
        available += int(projected.available)

        service = GatewayService(SyntheticRuntime(observed))
        artifact_projection = await service.capability_describe("artifact.runtime")
        artifact = artifact_projection.capabilities[0]
        assert artifact.available is expected_available
        malformed_reported = "invalid Runtime target status" in (artifact.observation_error or "")
        assert malformed_reported is (not admissible)
        if expected_available:
            assert artifact.owner_node_ids == ["windows-native"]
        else:
            assert artifact.owner_node_ids == []
        inquiry = (await service.capability_inquire(capability="artifact.runtime")).inquiry
        erased = inquiry.model_dump(
            mode="json",
            exclude={
                "unresolved_questions": True,
                "possible_explanations": True,
                "next_checks": {"__all__": {"expected_evidence"}},
            },
        )
        choices = [row["probe"] for row in erased["next_checks"] if row["probe"] is not None]
        expected = (
            []
            if admissible
            else [
                {
                    "server": "runtime.windows",
                    "method": "tools/call",
                    "params": {"name": "runtime.describe", "arguments": {"schemaVersion": 1}},
                }
            ]
        )
        assert choices == expected
        # A second read-only action is advice to inspect the missing Linux endpoint.
        naive = sum(c["effect"] == "read_only" for c in erased["next_checks"])
        assert naive == len(expected) + 1
        assert (
            type(inquiry)
            .model_validate(erased)
            .model_dump(
                mode="json",
                exclude={
                    "unresolved_questions": True,
                    "possible_explanations": True,
                    "next_checks": {"__all__": {"expected_evidence"}},
                },
            )
            == erased
        )
        examined += 1

    assert examined == len(VALUES) ** 2
    assert available == 1

    # Source-refinement witnesses for the extended B03 TLA inventory/context
    # abstraction. These are actual projection calls, not duplicated truth.
    qualified: dict[str, Any] = {
        "target": "windows_native",
        "configured": True,
        "available": True,
        "windowsAuthorities": ["limited"],
    }
    envelope: dict[str, Any] = {
        "schemaVersion": 1,
        "node": {"nodeId": "windows-native"},
    }
    inventory_cases: list[tuple[dict[str, Any], bool]] = [
        ({"node": envelope["node"], "targets": [qualified]}, False),  # No Runtime protocol version.
        ({**envelope, "schemaVersion": True, "targets": [qualified]}, False),  # bool is not int.
        ({**envelope, "schemaVersion": 2, "targets": [qualified]}, False),  # Unknown version.
        ({**envelope}, False),  # Missing targets container.
        ({**envelope, "targets": None}, False),
        ({**envelope, "targets": {"target": qualified}}, False),
        ({**envelope, "node": {"nodeId": " \t "}, "targets": [qualified]}, False),
        ({**envelope, "targets": []}, False),  # No matching route.
        ({**envelope, "targets": [qualified, qualified]}, False),  # Ambiguous match.
        ({**envelope, "targets": [{**qualified, "windowsAuthorities": None}]}, False),
        ({**envelope, "targets": [{**qualified, "windowsContexts": None}]}, False),
        (
            {
                **envelope,
                "targets": [{"target": "windows_native", "configured": True, "available": True}],
            },
            True,
        ),
        ({**envelope, "targets": [{**qualified, "windowsContexts": []}]}, False),
        (
            {**envelope, "targets": [{**qualified, "windowsContexts": [{}]}]},
            False,
        ),
        (
            {**envelope, "targets": [{**qualified, "windowsContexts": ["invalid"]}]},
            False,
        ),
        (
            {
                **envelope,
                "targets": [
                    {
                        **qualified,
                        "windowsContexts": [{"identity": "service", "privilege": "limited"}],
                    }
                ],
            },
            True,
        ),
    ]
    malformed_inventories = 0
    for response, should_be_available in inventory_cases:
        projected = project_execution_capability(
            route, configured_at_gateway=True, owner_response=response
        )
        assert projected.available is should_be_available
        assert projected.readiness_state == ("ready" if should_be_available else "unknown")
        assert (projected.observation_error is None) is should_be_available
        malformed_inventories += int(not should_be_available)
        service = GatewayService(SyntheticRuntime(response))
        described = await service.capability_describe("execution.windows")
        actual = described.capabilities[0]
        assert actual.available is should_be_available
        assert actual.readiness_state == projected.readiness_state

    return {
        **await check_receipt_selection(),
        "status_pairs": examined,
        "erased_multi_owner_choices": examined,
        "status_probes": invalid,
        "read_only_false_candidates": examined,
        "invalid_or_contradictory": invalid,
        "positively_available": available,
        "inventory_cases": len(inventory_cases),
        "invalid_or_ambiguous_inventories": malformed_inventories,
    }


if __name__ == "__main__":
    print("GATEWAY_OWNER_STATUS_BOUND_CONFORMANCE", asyncio.run(check()))
