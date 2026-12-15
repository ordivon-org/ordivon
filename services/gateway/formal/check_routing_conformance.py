"""Bounded implementation-conformance check for Gateway B01 route admission.

This is executable finite exploration of *Python source behavior*, not a
mathematical proof of all Python executions, the TLA+ model, installed service
identity, owner liveness, Security authorization or physical side effects.

Run: python services/gateway/formal/check_routing_conformance.py
"""

from __future__ import annotations

import sys
from dataclasses import replace
from itertools import product
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ordivon_gateway.logic import routing as routing_module  # noqa: E402
from ordivon_gateway.logic.execution_refs import (  # noqa: E402
    GatewayError,
    format_execution_ref,
    parse_execution_ref,
)
from ordivon_gateway.logic.owner_protocol import OwnerCallError, SubmissionRead  # noqa: E402
from ordivon_gateway.logic.routing import CapabilityRoute, default_routes  # noqa: E402
from ordivon_gateway.logic.submission import SameRequestRetry, submission_outcome  # noqa: E402
from ordivon_gateway.service import GatewayService  # noqa: E402


class NoOwner:
    """No Owner is ever contacted by this local, constructor-only check."""

    async def call_tool(self, *_args: object, **_kw: object) -> None:
        raise AssertionError("Gateway attempted a physical Owner effect")


def explore() -> dict[str, int]:
    default = default_routes()
    assert default["execution.linux"].owner_id == "runtime.linux"
    assert default["execution.windows"].owner_id == "runtime.windows"
    assert all(
        isinstance(value, CapabilityRoute) and key == value.capability
        for key, value in default.items()
    )

    # The remaining natural-owner route list must still reject duplicates.
    def collide(**kwargs):
        if kwargs["capability"] == "artifact.runtime":
            return default["execution.linux"]
        return CapabilityRoute(**kwargs)

    with patch.object(routing_module, "CapabilityRoute", side_effect=collide):
        try:
            routing_module.default_routes()
        except ValueError:
            pass
        else:
            raise AssertionError("duplicate default capability silently replaced natural Owner")

    caller = NoOwner()
    # None means default; {} must never silently fall back to the default.
    assert set(GatewayService(caller)._routes) == set(default)
    explicit_empty = GatewayService(caller, routes={})
    assert explicit_empty._routes == {}
    assert explicit_empty._catalog._routes == {}

    keys = ("execution.linux", "execution.windows")
    linux = default[keys[0]]
    windows = default[keys[1]]
    # Include exact routes, wrong-key routes and invalid record types.
    choices = (linux, windows, replace(linux, capability="wrong.name"), None)
    explored = 0
    rejected = 0
    admitted = 0
    for left, right in product(choices, repeat=2):
        proposals = ({keys[0]: left, keys[1]: right}, {keys[0]: left}, {keys[1]: right})
        for proposal in proposals:
            expected = all(
                isinstance(value, CapabilityRoute) and key == value.capability
                for key, value in proposal.items()
            )
            explored += 1
            try:
                service = GatewayService(caller, routes=proposal)
            except GatewayError:
                assert not expected, "valid route rejected"
                rejected += 1
            else:
                assert expected, "mismatched route admitted"
                assert service._routes == proposal
                assert service._catalog._routes == proposal
                admitted += 1

    for value in (False, True, 0.0, -1.0, float("nan"), float("inf")):
        try:
            GatewayService(caller, routes={}, projection_timeout_seconds=value)
        except ValueError:
            pass
        else:
            raise AssertionError("nonpositive/nonfinite/bool budget admitted")

    references = 0
    for owner, native in product(
        ("runtime.linux", "runtime.windows"),
        ("job-1", "job-abc", "ws-9", "a"),
    ):
        assert parse_execution_ref(format_execution_ref(owner, native)) == (owner, native)
        references += 1
    for malformed in (
        "",
        "ordivon-exec:v0:runtime.linux:job-1",
        "ordivon-exec:v1:runtime.linux:",
        "ordivon-exec:v1:invalid:job-1",
        "ordivon-exec:v1:runtime.linux:x:y",
    ):
        try:
            parse_execution_ref(malformed)
        except GatewayError:
            pass
        else:
            raise AssertionError(f"malformed reference admitted: {malformed!r}")

    # Each executable capability is present or absent, with an optional
    # second name for Linux. Release shares that endpoint but never counts
    # as an execution route. Test every original capability and omission.
    public = ("execution.linux", "execution.windows", "execution.harness")
    endpoints = ("runtime.linux", "runtime.windows", "runtime.harness")
    alias = replace(linux, capability="execution.study")
    choices_by_name = [
        (default[name], endpoint) for name, endpoint in zip(public, endpoints, strict=True)
    ]
    choices_by_name.append((alias, "runtime.linux"))
    recovered = refused = 0
    for bits in product((False, True), repeat=len(choices_by_name)):
        proposal = {"runtime.release.linux": default["runtime.release.linux"]}
        expected_endpoints = {}
        for enabled, (route, endpoint) in zip(bits, choices_by_name, strict=True):
            if enabled:
                proposal[route.capability] = route
                expected_endpoints[route.capability] = endpoint
        selected = GatewayService(caller, routes=proposal)._routes
        for endpoint, original in product(
            endpoints, (*public, alias.capability, "runtime.release.linux", None)
        ):
            match = [
                name
                for name, target in expected_endpoints.items()
                if target == endpoint and original in (None, name)
            ]
            ref = format_execution_ref(endpoint, "job-1")
            try:
                chosen, job = routing_module.bind_operation(selected, ref, original)
            except GatewayError:
                assert len(match) != 1, "unambiguous original route refused"
                refused += 1
            else:
                assert (
                    match == [chosen.capability] and chosen.owner_id == endpoint and job == "job-1"
                )
                recovered += 1

    assert rejected > 0 and admitted > 0 and recovered > 0 and refused > 0
    return {
        "route_maps": explored,
        "admitted": admitted,
        "rejected": rejected,
        "roundtrips": references,
        "operation_matches": recovered,
        "operation_rejections": refused,
    }


def explore_submission() -> dict[str, int]:
    """Compare all bounded failure combinations with the three permitted outcomes."""
    routes = default_routes()
    expected = {
        ("DEPLOYMENT_IN_PROGRESS", "not_started", "safe_same_request", True, None): "retry",
        (
            "DEPLOYMENT_IN_PROGRESS",
            "not_started",
            "safe_same_request",
            True,
            "execution.executionProfile",
        ): "retry",
        (
            "AUTHORIZATION_DENIED",
            "not_committed",
            "never",
            False,
            "execution.executionProfile",
        ): "capability.describe",
        ("IDEMPOTENCY_CONFLICT", "not_committed", "never", False, None): "execution.resolve",
    }
    counts = {"retry": 0, "capability.describe": 0, "execution.resolve": 0, "stop": 0}
    for platform, source, explicit, code, state, policy, retryable, field, delay in product(
        ("linux", "windows", "harness"),
        ("exact", "other_endpoint", "other_tool", "adapter"),
        (False, True),
        ("DEPLOYMENT_IN_PROGRESS", "AUTHORIZATION_DENIED", "IDEMPOTENCY_CONFLICT", "UNKNOWN"),
        ("not_started", "not_committed", "unknown"),
        ("safe_same_request", "never", "reconcile_first"),
        (False, True),
        (None, "execution.executionProfile"),
        (0, 1, True, 1000, 1001),
    ):
        route = routes[f"execution.{platform}"]
        error = {
            "origin": "gateway_adapter" if source == "adapter" else "runtime_core",
            "code": code,
            "commitState": state,
            "retryClass": policy,
            "retryable": retryable,
            "retryAfterMs": delay,
        }
        if field is not None:
            error["field"] = field
        failure = OwnerCallError(
            "bounded failure",
            owner_id="other" if source == "other_endpoint" else route.owner_id,
            tool_name="job.list" if source == "other_tool" else "workspace.exec",
            error=error,
        )
        decision = submission_outcome(route, failure, explicit_context=explicit)
        action = expected.get((code, state, policy, retryable, field), "stop")
        if source != "exact" or platform == "windows":
            action = "stop"
        elif action == "retry":
            if type(delay) is not int or delay not in (1, 1000):
                action = "stop"
        elif platform != "linux":
            action = "stop"
        if action == "retry":
            assert decision == SameRequestRetry(delay)
        elif action == "stop":
            assert decision is None
        else:
            assert isinstance(decision, SubmissionRead)
            assert decision.tool == action and decision.explicit_context is explicit
        counts[action] += 1
    assert all(counts.values())
    return counts


if __name__ == "__main__":
    print("GATEWAY_SUBMISSION_BOUND_CONFORMANCE", explore_submission())
    print("GATEWAY_B01_BOUND_CONFORMANCE", explore())
