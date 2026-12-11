"""Selector and receipt boundaries; never dispatch or pass account material."""

import asyncio
import copy
import hashlib
import json
from types import SimpleNamespace

import pytest

from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.security.authzen_authorizer import AuthZenPrincipalAuthorizer
from ordivon_gateway.security.finance_observer_issuer import ACTION, _prior, _qualifies, result


def test_pointer_is_not_a_dispatch():
    a = {"jobId": "job-test", "operationDigest": "sha256:original"}
    cfg = {"workspaceId": "ws-reserved"}
    bind = SimpleNamespace(client_request_id="request:original")
    v = {
        "job": dict(
            a,
            clientRequestId=bind.client_request_id,
            workspaceId=cfg["workspaceId"],
            desiredState="run",
        ),
        "eventsTruncated": False,
        "attemptsTruncated": False,
        "episodes": {"dispatches": 1, "duplicateDispatches": 0, "stopRequests": 0},
        "attempts": [
            dict(
                attemptId="attempt-winner",
                attemptNumber=1,
                state="running",
                terminationIntent="natural",
                reservationState="active",
            )
        ],
        "timeline": [
            dict(
                attemptId="attempt-winner",
                eventType="DISPATCH_ISSUED",
                reasonCode="AT_MOST_ONCE_BOUNDARY_COMMITTED",
            )
        ],
    }

    def ok(view):
        return _qualifies(view, a, bind, cfg, "attempt-winner")

    assert ok(v)
    for path, changed in [
        (("job", "jobId"), "other"),
        (("job", "clientRequestId"), "other"),
        (("job", "operationDigest"), "other"),
        (("job", "workspaceId"), "other"),
        (("job", "desiredState"), "cancelled"),
        (("attempts", 0, "attemptNumber"), 2),
        (("attempts", 0, "state"), "accepted"),
        (("attempts", 0, "terminationIntent"), "stop_requested"),
        (("attempts", 0, "reservationState"), "released"),
        (("episodes", "dispatches"), 2),
        (("episodes", "duplicateDispatches"), 1),
        (("episodes", "stopRequests"), 1),
        (("timeline", 0, "reasonCode"), "REQUEST_ACCEPTED"),
        (("eventsTruncated",), True),
    ]:
        x = copy.deepcopy(v)
        at = x
        for part in path[:-1]:
            at = at[part]
        at[path[-1]] = changed
        assert not ok(x), path
    wire = json.dumps(result("SIGNED_READ_CONFIRMED")).encode() + b"\n"
    f = dict(
        kind="stdout",
        attemptId="attempt-winner",
        artifactId="native.stdout",
        truncated=False,
        retainedBytes=len(wire),
        digest="sha256:" + hashlib.sha256(wire).hexdigest(),
    )
    raw = dict(
        content=wire.decode(),
        jobId=a["jobId"],
        artifactId=f["artifactId"],
        eof=True,
        digest=f["digest"],
    )

    class Owner:
        async def call_tool(self, name, method, request):
            assert name == "runtime.linux" and method in {"job.get", "artifact.read"}
            return v if method == "job.get" else raw

    owner = Owner()

    def prior():
        return asyncio.run(_prior(owner, a | {"artifacts": [f]}, bind, cfg))["standing"]

    assert prior() == "PRIOR_SIGNED_READ_CONFIRMED_NO_NEW_READ"
    raw["content"] += " "
    assert prior() == "REQUEST_ALREADY_SETTLED_NO_NEW_READ"


def test_no_implicit_frontdoor(monkeypatch):
    def names(s):
        tools = asyncio.run(s.list_tools())
        return [t.name for t in (tools.tools if hasattr(tools, "tools") else tools)]

    monkeypatch.delenv("ORDIVON_GATEWAY_FINANCE_OBSERVER", raising=False)
    assert ACTION not in names(build_server())
    monkeypatch.setenv("ORDIVON_GATEWAY_FINANCE_OBSERVER", "1")
    with pytest.raises(RuntimeError, match="verified HTTP"):
        build_server()
    pep = AuthZenPrincipalAuthorizer(
        "https://unused.invalid/evaluate", bearer_token_provider=lambda: "never-accessed"
    )
    s = build_server(require_http_execution_identity=True, capability_authorizer=pep)
    assert ACTION in names(s)
    tools = asyncio.run(s.list_tools())
    t = next(t for t in (tools.tools if hasattr(tools, "tools") else tools) if t.name == ACTION)
    assert not t.input_schema.get("properties", {})


@pytest.mark.parametrize(
    ("observed", "decisions", "expected", "checks"),
    [
        ([100.3, 100.45], [True], 100, 1),
        ([100.95, 101.02, 101.10], [True, True], 101, 2),
        ([100.95, 101.02], [True, False], "denied", 2),
        ([100.95, 101.02, 102.02], [True, True], None, 2),
        ([100.95, 99.99], [True], None, 1),
    ],
)
def test_current_purpose_read_is_bounded_and_never_extends_old_time(
    monkeypatch, observed, decisions, expected, checks
):
    from ordivon_gateway.security import finance_observer_issuer as module
    from ordivon_gateway.security.authzen_authorizer import FinanceReadDenied

    calls = []
    clock = iter(observed)
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: next(clock)))

    class Binding:
        async def require_current(self, policy, ctx):
            assert policy is pep and ctx is original
            calls.append(1)
            if not decisions[len(calls) - 1]:
                raise FinanceReadDenied("revoked or expired")

    pep, original = object(), object()
    try:
        actual = asyncio.run(module._current_purpose_second(Binding(), pep, original))
    except FinanceReadDenied:
        actual = "denied"
    assert (actual, len(calls)) == (expected, checks)
