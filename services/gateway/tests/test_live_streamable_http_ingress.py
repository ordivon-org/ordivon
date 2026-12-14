"""Native TCP MCP consumer for authenticated versus unverified HTTP ingress."""

from __future__ import annotations

import asyncio
import socket

import httpx2
import pytest
import uvicorn
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from ordivon_gateway.logic.owner_protocol import OwnerCallError
from ordivon_gateway.mcp_server import build_http_app, build_server
from ordivon_gateway.service import GatewayService


class HostStatusOwner:
    responses: dict
    reject = False

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def is_configured(self, owner: str) -> bool:
        return owner == "host"

    def configuration_error(self, owner: str) -> str | None:
        return None if owner == "host" else "unconfigured"

    async def call_tool(self, owner: str, tool: str, args: dict) -> dict:
        self.calls.append((owner, tool))
        if tool in self.responses:
            if self.reject:
                raise OwnerCallError(
                    "owner denied", owner_id=owner, tool_name=tool, error={"code": "NOT_FOUND"}
                )
            return self.responses[tool]
        assert (owner, tool) == ("host", "host.status")
        return {"schemaVersion": 3, "kind": "ordivon.host-status"}


class SourceAuthZenStub:
    """Test-only PDP response, never evidence of an installed Security grant."""

    outcome = "ALLOW"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def authorize(self, **kwargs):
        self.calls.append(kwargs)
        if self.outcome == "UNAVAILABLE":
            raise RuntimeError("test-PDP unavailable")
        permitted = self.outcome == "ALLOW"
        return {
            "schemaVersion": 3,
            "kind": "ordivon.security.gateway-capability-authz",
            "principalId": kwargs["principal_id"],
            "issuer": kwargs["issuer"],
            "requestedCapability": kwargs["requested_capability"],
            "requestedResource": kwargs["requested_resource"],
            "qualificationTarget": True,
            "authorizationProfile": "interactive-principal-authzen",
            "outcome": self.outcome,
            "reason": "test-PDP",
            "authorizationEvidence": {
                "standard": "openid-authzen-authorization-api-1.0",
                "requestId": "test-trace",
                "responseRequestId": "test-trace",
                "decision": permitted,
            },
            "authorityProjection": None,
            "effectAdmission": None,
        }


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
def test_tcp_mcp_requires_real_http_service_identity_before_host_owner_call(
    tmp_path, host_reads, mode
) -> None:
    """A transport-authenticated local Principal, not Tool args, gates Host forwarding."""
    secret = tmp_path / "gateway-bearer"
    secret.write_text("X" * 64, encoding="utf-8")
    secret.chmod(0o600)

    async def verify() -> None:
        owner = HostStatusOwner()
        owner.responses = host_reads
        policy = SourceAuthZenStub()
        app = build_http_app(
            build_server(
                service=GatewayService(owner),
                capability_authorizer=policy,
                require_http_execution_identity=True,
                protect_artifact_reads=True,
            ),
            host="127.0.0.1",
            path="/mcp",
            public_origin=None,
            access_verifier=None,
            local_bearer_token_file=str(secret),
        )
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
        )
        serving = asyncio.create_task(server.serve())
        try:
            for _ in range(200):
                if server.started:
                    break
                await asyncio.sleep(0.02)
            assert server.started
            url = f"http://127.0.0.1:{port}/mcp"

            async with httpx2.AsyncClient(
                timeout=httpx2.Timeout(15, read=30), trust_env=False
            ) as anonymous:
                forbidden = await anonymous.post(
                    url, json={"jsonrpc": "2.0", "method": "tools/list", "id": 1}
                )
                assert forbidden.status_code == 403
                assert owner.calls == []

            async with httpx2.AsyncClient(
                headers={"Authorization": "Bearer " + "X" * 64},
                timeout=httpx2.Timeout(15, read=30),
                trust_env=False,
            ) as authorized:
                async with Client(
                    streamable_http_client(url, http_client=authorized),
                    mode=mode,
                    raise_exceptions=False,
                ) as client:
                    listed = await client.list_tools()
                    assert "host.status" in {tool.name for tool in listed.tools}
                    result = await client.call_tool("host.status", {})
                    assert result.is_error is False
                    assert result.structured_content == {
                        "schemaVersion": 3,
                        "kind": "ordivon.host-status",
                    }
                    assert owner.calls == [("host", "host.status")]
                    assert policy.calls[0]["requested_capability"] == "host.legacy-read"
                    assert policy.calls[0]["requested_resource"]["properties"]["unscoped"] is True
                    assert policy.calls[0]["principal_id"] == ("principal:local-service:harness")

                    # A valid HTTP service bearer is not enough to bypass PDP.
                    policy.outcome = "DENY"
                    denied = await client.call_tool("host.status", {})
                    assert denied.is_error is True
                    assert denied.structured_content["error"]["code"] == ("CAPABILITY_AUTHZ_DENIED")
                    assert owner.calls == [("host", "host.status")]

                    policy.outcome = "UNAVAILABLE"
                    missing = await client.call_tool("host.status", {})
                    assert missing.is_error is True
                    assert missing.structured_content["error"]["code"] == (
                        "CAPABILITY_AUTHZ_UNAVAILABLE"
                    )
                    assert owner.calls == [("host", "host.status")]
                    tools = {t.name: t for t in listed.tools}
                    for name, args in (
                        (
                            "message.get",
                            {
                                "messageRef": "message:demo:one",
                                "expectedDigest": "sha256:" + "a" * 64,
                            },
                        ),
                        ("work.list", {"limit": 1}),
                    ):
                        original = host_reads[name]
                        schema = Draft202012Validator(tools[name].output_schema)
                        assert schema.is_valid(original) and not schema.is_valid({})
                        policy.outcome = "ALLOW"
                        allowed = await client.call_tool(name, args)
                        assert not allowed.is_error and allowed.structured_content == original
                        assert owner.calls[-1] == ("host", name)
                        previous = owner.calls.copy()
                        policy.outcome = "DENY"
                        refused = await client.call_tool(name, args)
                        assert (
                            refused.is_error
                            and refused.structured_content["error"]["code"]
                            == "CAPABILITY_AUTHZ_DENIED"
                        )
                        assert previous == owner.calls
                        policy.outcome = "ALLOW"
                        owner.reject = True
                        absent = await client.call_tool(name, args)
                        assert (
                            absent.is_error
                            and absent.structured_content["error"]["code"] == "NOT_FOUND"
                        )
                        owner.reject = False
                        for invalid in (
                            {"debugOnly": "do-not-forward"},
                            {"kind": "do-not-forward"},
                            {"sequence": (1 << 53)}
                            if name == "message.get"
                            else {"hasMore": "true"},
                        ):
                            owner.responses[name] = original | invalid
                            bad = await client.call_tool(name, args)
                            assert (
                                bad.is_error
                                and bad.structured_content["error"]["code"] == "OWNER_CALL_FAILED"
                            )
                            assert "do-not-forward" not in bad.model_dump_json()
                        owner.responses[name] = original
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=12)

    asyncio.run(verify())
