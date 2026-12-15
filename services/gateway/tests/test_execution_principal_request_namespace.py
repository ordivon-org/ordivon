from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from ordivon_gateway.mcp_server import build_server
from ordivon_gateway.service import GatewayService


class PrincipalScopedOwner:
    """A fake of the existing Runtime idempotency and list surfaces."""

    def __init__(self, owner_id: str = "runtime.linux") -> None:
        self.owner_id = owner_id
        self.jobs: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((owner_id, tool_name, dict(arguments)))
        if owner_id != self.owner_id:
            raise AssertionError(owner_id)
        if tool_name == "workspace.exec":
            request_id = arguments["clientRequestId"]
            workspace = arguments["execution"]["workspaceId"]
            job = self.jobs.setdefault(
                request_id,
                {
                    "jobId": f"job-namespace-{len(self.jobs) + 1}",
                    "clientRequestId": request_id,
                    "workspaceId": workspace,
                },
            )
            return {
                "jobId": job["jobId"],
                "status": "working",
                "executionTerminal": False,
                "deliveryDisposition": "in_progress",
            }
        if tool_name == "job.list":
            job = self.jobs.get(arguments["clientRequestId"])
            return {"jobs": [job] if job else [], "nextCursor": None}
        if tool_name == "job.get":
            job = next(j for j in self.jobs.values() if j["jobId"] == arguments["jobId"])
            return {
                "schemaVersion": 2,
                "generatedAtMs": 1,
                "job": {
                    **job,
                    "desiredState": "run",
                    "mechanicallyConverged": False,
                    "semanticCompletionEvaluated": False,
                },
                "artifacts": {"count": 0},
                "attempts": [],
                "attemptsTruncated": False,
            }
        if tool_name == "job.observe":
            return {
                "jobId": arguments["jobId"],
                "status": "working",
                "executionTerminal": False,
                "deliveryDisposition": "in_progress",
                "artifacts": [],
            }
        if tool_name == "artifact.read":
            return {
                "jobId": arguments["jobId"],
                "artifactId": arguments["artifactId"],
                "offset": arguments["offset"],
                "nextOffset": arguments["offset"] + 3,
                "eof": True,
                "digest": "sha256:artifact-owner",
                "content": "abc",
            }
        if tool_name == "job.cancel":
            return {
                "jobId": arguments["jobId"],
                "status": "cancelled",
                "executionTerminal": True,
                "deliveryDisposition": "committed",
            }
        raise AssertionError(tool_name)


def _context(
    server: Any, principal: str, issuer: str = "https://team.cloudflareaccess.com"
) -> Context:
    context = SimpleNamespace(
        request=SimpleNamespace(
            scope={
                "state": {
                    "ordivon_access_principal": principal,
                    "ordivon_access_issuer": issuer,
                }
            }
        )
    )
    return Context(request_context=context, mcp_server=server)


def test_verified_principals_cannot_reattach_each_others_request_id() -> None:
    owner = PrincipalScopedOwner()
    server = build_server(GatewayService(owner))
    a = _context(server, "principal:cf-access:A")
    b = _context(server, "principal:cf-access:B")
    req = "request:shared-by-attacker"

    async def scenario() -> None:
        submission = await server.call_tool(
            "execution.submit",
            {
                "capability": "execution.linux",
                "requestId": req,
                "workspaceId": "ws-shared",
                "executable": "/usr/bin/true",
                "args": [],
            },
            a,
        )
        assert not submission.is_error
        owner_req_a = owner.calls[-1][2]["clientRequestId"]
        assert owner_req_a != req
        assert owner_req_a.startswith("request:gw-principal:")

        resolved_a = await server.call_tool(
            "execution.resolve", {"capability": "execution.linux", "requestId": req}, a
        )
        assert not resolved_a.is_error
        assert resolved_a.structured_content["resolution"] == "found"
        assert resolved_a.structured_content["request_id"] == req
        assert owner.calls[-1][2]["clientRequestId"] == owner_req_a

        resolved_b = await server.call_tool(
            "execution.resolve", {"capability": "execution.linux", "requestId": req}, b
        )
        assert not resolved_b.is_error
        assert resolved_b.structured_content["resolution"] == "absent"
        assert resolved_b.structured_content["request_id"] == req
        assert owner.calls[-1][2]["clientRequestId"] != owner_req_a

        operation_ref = "ordivon-exec:v1:runtime.linux:job-namespace-1"
        qualified = {
            "operationRef": operation_ref,
            "requestId": req,
            "capability": "execution.linux",
        }
        for operation in ("execution.inspect", "execution.get", "execution.cancel"):
            before = len(owner.calls)
            with pytest.raises(ToolError, match="cannot be qualified"):
                await server.call_tool(operation, qualified, b)
            assert all(
                name not in {"job.get", "job.observe", "job.cancel"}
                for _, name, _ in owner.calls[before:]
            )
            with pytest.raises(ToolError, match="requires original requestId"):
                await server.call_tool(operation, {"operationRef": operation_ref}, b)

        before = len(owner.calls)
        inspection = await server.call_tool("execution.inspect", qualified, a)
        assert not inspection.is_error
        assert [name for _, name, _ in owner.calls[before:]] == ["job.list", "job.get"]
        assert inspection.structured_content["workspace_id"] == "ws-shared"
        assert owner_req_a not in str(inspection.structured_content)
        own_observation = await server.call_tool("execution.get", qualified, a)
        assert not own_observation.is_error
        assert own_observation.structured_content["native_id"] == "job-namespace-1"
        own_cancellation = await server.call_tool("execution.cancel", qualified, a)
        assert not own_cancellation.is_error

        submit_b = await server.call_tool(
            "execution.submit",
            {
                "capability": "execution.linux",
                "requestId": req,
                "workspaceId": "ws-shared",
                "executable": "/usr/bin/true",
                "args": [],
            },
            b,
        )
        assert not submit_b.is_error
        assert len(owner.jobs) == 2
        assert owner.calls[-1][2]["clientRequestId"] != owner_req_a

    asyncio.run(scenario())


def test_different_capability_namespace_and_unqualified_legacy() -> None:
    from ordivon_gateway.mcp_server import _verified_execution_request_id

    server = build_server(service=object())  # type: ignore[arg-type]
    a = _context(server, "principal:cf-access:A")
    principal_input = _verified_execution_request_id("req", "execution.linux", a)
    assert principal_input == _verified_execution_request_id("req", "execution.linux", a)
    assert principal_input != _verified_execution_request_id("req", "execution.windows", a)
    assert principal_input != _verified_execution_request_id(
        "req", "execution.linux", _context(server, "principal:cf-access:B")
    )
    # No verified ingress is NOT an attested continuity claim.
    unqualified = Context(
        request_context=SimpleNamespace(request=SimpleNamespace(scope={})), mcp_server=server
    )
    assert _verified_execution_request_id("req", "execution.linux", unqualified) == "req"
    other_issuer = Context(
        request_context=SimpleNamespace(
            request=SimpleNamespace(
                scope={
                    "state": {
                        "ordivon_access_principal": "principal:cf-access:A",
                        "ordivon_access_issuer": "https://different-issuer.example",
                    }
                }
            )
        ),
        mcp_server=server,
    )
    assert _verified_execution_request_id("req", "execution.linux", other_issuer) != principal_input

    tools = asyncio.run(server.list_tools())
    for tool in tools:
        if tool.name in {"execution.submit", "execution.resolve"}:
            assert "ctx" not in tool.input_schema.get("properties", {})
            assert "ctx" not in tool.input_schema.get("required", [])


def test_verified_http_artifact_read_requires_original_owner_request_identity() -> None:
    """An operationRef alone must not reveal another verified principal's bytes."""
    owner = PrincipalScopedOwner()
    server = build_server(GatewayService(owner))
    a = _context(server, "principal:cf-access:A")
    b = _context(server, "principal:cf-access:B")
    public_request_id = "request:artifact-A"

    async def scenario() -> None:
        submitted = await server.call_tool(
            "execution.submit",
            {
                "capability": "execution.linux",
                "requestId": public_request_id,
                "workspaceId": "ws-same",
                "executable": "/usr/bin/true",
                "args": [],
            },
            a,
        )
        assert not submitted.is_error
        ref = "ordivon-exec:v1:runtime.linux:job-namespace-1"
        qualified = {
            "operationRef": ref,
            "artifactId": "stdout",
            "requestId": public_request_id,
            "capability": "execution.linux",
        }
        denied = [
            (b, qualified),
            (b, {"operationRef": ref, "artifactId": "stdout"}),
            (a, {**qualified, "requestId": "request:wrong"}),
            (a, {**qualified, "capability": "execution.windows"}),
        ]
        for context, args in denied:
            before = len(owner.calls)
            with pytest.raises(ToolError):
                await server.call_tool("artifact.read", args, context)
            assert all(name != "artifact.read" for _, name, _ in owner.calls[before:])
        good = await server.call_tool("artifact.read", qualified, a)
        assert not good.is_error
        assert good.structured_content["content"] == "abc"
        assert owner.calls[-1][1] == "artifact.read"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "tool_name, arguments",
    [
        (
            "execution.submit",
            {
                "capability": "execution.linux",
                "requestId": "request:unqualified",
                "workspaceId": "ws-test",
                "executable": "/usr/bin/true",
                "args": [],
            },
        ),
        (
            "execution.resolve",
            {"capability": "execution.linux", "requestId": "request:unqualified"},
        ),
        (
            "execution.inspect",
            {"operationRef": "ordivon-exec:v1:runtime.linux:job-1"},
        ),
        (
            "execution.get",
            {"operationRef": "ordivon-exec:v1:runtime.linux:job-1"},
        ),
        (
            "execution.cancel",
            {"operationRef": "ordivon-exec:v1:runtime.linux:job-1"},
        ),
        (
            "artifact.read",
            {"operationRef": "ordivon-exec:v1:runtime.linux:job-1", "artifactId": "stdout"},
        ),
    ],
)
def test_http_missing_verified_execution_identity_cannot_reach_runtime(
    tool_name: str,
    arguments: dict[str, Any],
) -> None:
    """Prevent missing MCP context from downgrading to unscoped STDIO authority."""
    owner = PrincipalScopedOwner()
    server = build_server(GatewayService(owner), require_http_execution_identity=True)
    unverified = Context(
        request_context=SimpleNamespace(request=SimpleNamespace(scope={"state": {}})),
        mcp_server=server,
    )
    before = len(owner.calls)
    with pytest.raises(ToolError, match="verified ingress Principal"):
        asyncio.run(server.call_tool(tool_name, arguments, unverified))
    assert len(owner.calls) == before


def test_http_execution_identity_requirement_preserves_verified_and_stdio_paths() -> None:
    """HTTP verified identity is required; local STDIO compatibility remains explicit."""

    async def run() -> None:
        owner = PrincipalScopedOwner()
        protected = build_server(GatewayService(owner), require_http_execution_identity=True)
        verified = _context(protected, "principal:cf-access:A")
        command = {
            "capability": "execution.linux",
            "requestId": "request:bound",
            "workspaceId": "ws-test",
            "executable": "/usr/bin/true",
            "args": [],
        }
        receipt = await protected.call_tool("execution.submit", command, verified)
        assert not receipt.is_error
        assert owner.calls[-1][2]["clientRequestId"].startswith("request:gw-principal:")

        local_owner = PrincipalScopedOwner()
        stdio = build_server(GatewayService(local_owner))
        unverified = Context(
            request_context=SimpleNamespace(request=SimpleNamespace(scope={})),
            mcp_server=stdio,
        )
        local_result = await stdio.call_tool("execution.submit", command, unverified)
        assert not local_result.is_error
        assert local_owner.calls[-1][2]["clientRequestId"] == "request:bound"

    asyncio.run(run())


@pytest.mark.parametrize(
    "name,extra",
    [
        ("execution.get", {"waitMs": -1}),
        ("execution.get", {"waitMs": 30001}),
        ("artifact.read", {"artifactId": "stdout", "offset": -1}),
        ("artifact.read", {"artifactId": "stdout", "maxBytes": 0}),
        ("artifact.read", {"artifactId": "stdout", "maxBytes": 1048577}),
    ],
)
def test_verified_invalid_local_range_needs_no_owner_read(name, extra):
    owner = PrincipalScopedOwner()
    server = build_server(GatewayService(owner), require_http_execution_identity=True)
    verified = _context(server, "principal:cf-access:A")

    async def scenario():
        await server.call_tool(
            "execution.submit",
            {
                "capability": "execution.linux",
                "requestId": "req-local-range",
                "workspaceId": "ws-test",
                "executable": "/usr/bin/true",
                "args": [],
            },
            verified,
        )
        before = len(owner.calls)
        with pytest.raises(ToolError):
            await server.call_tool(
                name,
                {
                    "operationRef": "ordivon-exec:v1:runtime.linux:job-namespace-1",
                    "requestId": "req-local-range",
                    "capability": "execution.linux",
                    **extra,
                },
                verified,
            )
        assert owner.calls[before:] == []

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "name,extra",
    [
        ("execution.get", {"waitMs": -1}),
        ("artifact.read", {"artifactId": "stdout", "maxBytes": 0}),
    ],
)
def test_invalid_range_does_not_weaken_missing_ingress_identity(name, extra):
    owner = PrincipalScopedOwner()
    server = build_server(GatewayService(owner), require_http_execution_identity=True)
    unverified = Context(
        request_context=SimpleNamespace(request=SimpleNamespace(scope={"state": {}})),
        mcp_server=server,
    )
    with pytest.raises(ToolError, match="verified ingress Principal"):
        asyncio.run(
            server.call_tool(
                name,
                {
                    "operationRef": "ordivon-exec:v1:runtime.linux:job-namespace-1",
                    "requestId": "req-local-range",
                    "capability": "execution.linux",
                    **extra,
                },
                unverified,
            )
        )
    assert owner.calls == []


def test_harness_service_preserves_issuer_request_and_isolates_other_ingress() -> None:
    from ordivon_gateway.mcp_server import _verified_execution_request_id

    owner = PrincipalScopedOwner("runtime.harness")
    server = build_server(GatewayService(owner))
    local = _context(server, "principal:local-service:harness", "ordivon-local-service")
    other = _context(server, "principal:local-service:harness")
    req = "request:harness:" + "a" * 32
    probe = {"capability": "execution.harness", "requestId": req}

    async def scenario() -> None:
        submitted = await server.call_tool(
            "execution.submit",
            {**probe, "workspaceId": "ws-shared", "executable": "/usr/bin/true", "args": []},
            local,
        )
        assert not submitted.is_error
        assert owner.calls[-1][2]["clientRequestId"] == req
        operation = {**probe, "operationRef": submitted.structured_content["operation_ref"]}

        recovered = await server.call_tool("execution.resolve", probe, local)
        assert recovered.structured_content["resolution"] == "found"
        observed = await server.call_tool("execution.get", operation, local)
        assert observed.structured_content["native_id"] == "job-namespace-1"

        foreign = await server.call_tool("execution.resolve", probe, other)
        assert foreign.structured_content["resolution"] == "absent"
        with pytest.raises(ToolError, match="cannot be qualified"):
            await server.call_tool("execution.get", operation, other)
        assert _verified_execution_request_id(req, "execution.linux", local) != req
        reserved = "request:gw-principal:" + "b" * 64
        assert _verified_execution_request_id(reserved, "execution.harness", local) != reserved

    asyncio.run(scenario())


@pytest.mark.parametrize("wrong", ["workspaceId", "clientRequestId"])
def test_inspection_rejects_changed_binding_between_owner_reads(wrong):
    class ChangedOwner(PrincipalScopedOwner):
        async def call_tool(self, owner_id, tool_name, arguments):
            data = await super().call_tool(owner_id, tool_name, arguments)
            if tool_name == "job.get":
                data["job"][wrong] = "a-different-binding"
            return data

    owner = ChangedOwner()
    server = build_server(GatewayService(owner), require_http_execution_identity=True)
    context = _context(server, "principal:cf-access:A")

    async def scenario():
        args = {"capability": "execution.linux", "requestId": "inspection-one"}
        receipt = await server.call_tool(
            "execution.submit",
            {**args, "workspaceId": "ws", "executable": "/usr/bin/true", "args": []},
            context,
        )
        query = {**args, "operationRef": receipt.structured_content["operation_ref"]}
        rejected = await server.call_tool("execution.inspect", query, context)
        assert rejected.is_error
        assert rejected.structured_content["error"] == {
            "origin": "gateway_adapter",
            "code": "INSPECTION_IDENTITY_MISMATCH",
        }
        assert [name for _, name, _ in owner.calls] == ["workspace.exec", "job.list", "job.get"]

    asyncio.run(scenario())


def test_inspection_preserves_resolution_failure_without_fallback():
    from unittest.mock import AsyncMock

    from ordivon_gateway.logic.owner_protocol import OwnerCallError

    error = {"code": "OWNER_UNAVAILABLE", "retryClass": "safe_same_request"}
    owner = PrincipalScopedOwner()
    owner.call_tool = AsyncMock(
        side_effect=OwnerCallError(
            "Owner status unavailable", owner_id=owner.owner_id, tool_name="job.list", error=error
        )
    )
    server = build_server(GatewayService(owner), require_http_execution_identity=True)
    context = _context(server, "principal:cf-access:A")
    args = {
        "operationRef": "ordivon-exec:v1:runtime.linux:job-one",
        "capability": "execution.linux",
        "requestId": "request-one",
    }
    rejected = asyncio.run(server.call_tool("execution.inspect", args, context))
    assert rejected.is_error
    assert rejected.structured_content == {
        "error": error,
        "gatewayOwnerId": owner.owner_id,
        "gatewayOwnerTool": "job.list",
    }
    assert [call.args[1] for call in owner.call_tool.await_args_list] == ["job.list"]


@pytest.mark.parametrize("tool", ["execution.submit", "execution.resolve"])
def test_empty_request_is_rejected_before_principal_scoping(tool):
    owner = PrincipalScopedOwner()
    server = build_server(GatewayService(owner), require_http_execution_identity=True)
    context = _context(server, "principal:cf-access:A")
    args = {"capability": "execution.linux", "requestId": ""}
    if tool == "execution.submit":
        args.update(workspaceId="ws", executable="/usr/bin/true", args=[])
    with pytest.raises(ToolError):
        asyncio.run(server.call_tool(tool, args, context))
    assert owner.calls == []


def test_observation_input_domain_before_any_owner_io():
    from jsonschema import Draft202012Validator

    async def run():
        owner = PrincipalScopedOwner()
        server = build_server(GatewayService(owner), require_http_execution_identity=True)
        context = _context(server, "principal:cf-access:A")
        schemas = {t.name: t.input_schema for t in await server.list_tools()}
        original = {"capability": "execution.linux", "requestId": "original"}
        ref = {"operationRef": "ordivon-exec:v1:runtime.linux:job-fixture"}
        wires = {
            "execution.resolve": original,
            "execution.inspect": original | ref,
            "execution.get": original | ref,
            "artifact.read": original | ref | {"artifactId": "attempt.stdout"},
        }
        drift = []
        for name, args in wires.items():
            schema = Draft202012Validator(schemas[name])
            assert schema.is_valid(args)
            bad = [
                {"requestId": None},
                {"capability": None},
                {"requestId": " "},
                {"request_id": "unbound"},
                {"capability": ""},
            ]
            if "operationRef" in args:
                bad.extend(
                    {"operationRef": x}
                    for x in (
                        "",
                        "bad",
                        "ordivon-exec:v1:runtime.unknown:job",
                        "ordivon-exec:v1:runtime.linux: ",
                    )
                )
            if name == "execution.get":
                bad.extend(
                    [{"waitMs": -1}, {"waitMs": 30001}, {"wait_ms": 10}, {"eventLimit": False}]
                )
            if name == "artifact.read":
                bad.extend(
                    [
                        {"artifactId": ""},
                        {"artifactId": " "},
                        {"offset": -1},
                        {"maxBytes": 0},
                        {"maxBytes": 1048577},
                        {"max_bytes": 1},
                    ]
                )
            for patch in bad:
                request = args | patch
                owner.calls.clear()
                try:
                    result = await server.call_tool(name, request, context)
                    rejected = result.is_error
                except ToolError:
                    rejected = True
                if schema.is_valid(request) or not rejected or owner.calls:
                    drift.append(
                        (name, patch, schema.is_valid(request), [c[1] for c in owner.calls])
                    )
        assert not drift, drift

    asyncio.run(run())


def test_cross_owner_reference_is_rejected_locally():
    owner = PrincipalScopedOwner()
    server = build_server(GatewayService(owner), require_http_execution_identity=True)
    context = _context(server, "principal:cf-access:A")
    query = {
        "operationRef": "ordivon-exec:v1:runtime.windows:job-fixture",
        "capability": "execution.linux",
        "requestId": "original",
    }
    for name in ("execution.inspect", "execution.get", "artifact.read"):
        with pytest.raises(ToolError):
            asyncio.run(
                server.call_tool(
                    name,
                    query | ({"artifactId": "attempt.stdout"} if name == "artifact.read" else {}),
                    context,
                )
            )
    assert owner.calls == []


@pytest.mark.parametrize("request_id", ["null", "[]", "{}", " false "])
def test_original_request_text_round_trips_without_json_reinterpretation(request_id):
    async def run():
        owner = PrincipalScopedOwner()
        server = build_server(GatewayService(owner), require_http_execution_identity=True)
        ctx = _context(server, "principal:cf-access:A")
        original = {"capability": "execution.linux", "requestId": request_id}
        submitted = await server.call_tool(
            "execution.submit",
            original | {"workspaceId": "ws", "executable": "/usr/bin/true", "args": []},
            ctx,
        )
        resolve = await server.call_tool("execution.resolve", original, ctx)
        assert resolve.structured_content["request_id"] == request_id
        query = original | {"operationRef": submitted.structured_content["operation_ref"]}
        for tool in ("execution.inspect", "execution.get", "artifact.read", "execution.cancel"):
            extra = {"artifactId": "stdout"} if tool == "artifact.read" else {}
            read = await server.call_tool(tool, query | extra, ctx)
            assert not read.is_error
            assert read.structured_content["operation_ref"] == query["operationRef"]
        assert [t for _, t, _ in owner.calls].count("workspace.exec") == 1

    asyncio.run(run())


def test_reuse_public_receipt_and_resolution_only_for_a_unique_visible_read():
    class ReportingOwner(PrincipalScopedOwner):
        def is_configured(self, endpoint):
            return endpoint == "runtime.linux"

        async def call_tool(self, owner_id, tool_name, arguments):
            if tool_name == "runtime.describe":
                self.calls.append((owner_id, tool_name, arguments))
                return {
                    "schemaVersion": 1,
                    "node": {"nodeId": "linux"},
                    "targets": [{"target": "local_linux", "configured": True, "available": True}],
                }
            return await super().call_tool(owner_id, tool_name, arguments)

    async def run():
        owner = ReportingOwner()
        server = build_server(GatewayService(owner), require_http_execution_identity=True)
        ctx = _context(server, "principal:cf-access:A")
        original = {"capability": "execution.linux", "requestId": "request:public-a"}
        command = original | {"workspaceId": "fixture", "executable": "/usr/bin/true", "args": []}
        legacy = (await server.call_tool("execution.submit", command, ctx)).structured_content
        assert "request_id" not in legacy
        internal = owner.calls[-1][2]["clientRequestId"]
        sent = (
            await server.call_tool("execution.submit", command | {"includeRequestId": True}, ctx)
        ).structured_content
        assert sent.get("request_id") == original["requestId"]
        assert internal not in str(sent)
        resolved = (await server.call_tool("execution.resolve", original, ctx)).structured_content
        expected = original | {"operationRef": sent["operation_ref"]}
        visible = ["execution.inspect", "execution.get"]
        predicate = "owner.job_snapshot_observed"

        async def plan(receipt, **changes):
            owner.calls.clear()
            query = {
                "visibleActions": visible,
                "effectBudget": ["read"],
                "predicate": predicate,
                "receipt": receipt,
            } | changes
            reply = await server.call_tool(
                "capability.inquire", {"capability": "execution.linux", "readQuery": query}, ctx
            )
            assert not reply.is_error
            assert internal not in str(reply.structured_content)
            assert owner.calls and all(t == "runtime.describe" for _, t, _ in owner.calls)
            return reply.structured_content["readSelection"]

        for src in [sent, resolved]:
            result = await plan(src)
            assert result["scope"] == "receipt_arguments_only"
            assert result["standing"] == "unique"
            assert result["proposal"] == {"name": "execution.inspect", "arguments": expected}
            for patch in (
                {"visibleActions": ["execution.get"]},
                {"effectBudget": []},
                {"expectedRouteDigest": "sha256:" + "0" * 64},
            ):
                declined = await plan(src, **patch)
                assert not declined.get("proposal") and not declined["matches"]
                assert original["requestId"] not in str(declined)
        missing = await plan(legacy)
        assert missing["blocked"][0]["missingInputs"] == ["requestId"]
        for verdict in ["absent", "ambiguous"]:
            incomplete = await plan(
                resolved
                | {
                    "resolution": verdict,
                    "operation_ref": None,
                    "native_id": None,
                    "workspace_id": None,
                }
            )
            assert not incomplete.get("proposal")
            assert incomplete["blocked"][0]["missingInputs"] == ["operationRef"]
        for patch in [
            {"native_id": "job-other"},
            {"owner_id": "runtime.windows"},
            {"capability": "execution.harness"},
        ]:
            invalid = await plan(sent | patch)
            assert not invalid.get("proposal") and invalid["blocked"][0]["invalidInputs"]
        bound = (await plan(sent))["proposal"]
        actual = await server.call_tool(bound["name"], bound["arguments"], ctx)
        assert actual.structured_content["native_id"] == sent["native_id"]
        assert [t for _, t, _ in owner.calls if t != "runtime.describe"] == ["job.list", "job.get"]

    asyncio.run(run())
