from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from ordivon_gateway.security.authzen_authorizer import (
    AuthZenAuthorizerError,
    AuthZenPrincipalAuthorizer,
)
from ordivon_gateway.security.capability_authz import GatewayCapabilityAuthorizationMiddleware


class FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        decision: object = True,
        request_id: str | None = None,
        json_error: bool = False,
        context: object = ...,
    ) -> None:
        self.status_code = status_code
        self._decision = decision
        self._request_id = request_id
        self._json_error = json_error
        self._context = context
        self.headers: dict[str, str] = {"Content-Type": "application/json"}
        self.closed = False

    def bind_request_id(self, request_id: str) -> None:
        self.headers["X-Request-ID"] = self._request_id or request_id

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.closed = True

    def iter_content(self, chunk_size):
        data = self.content
        yield from (data[i : i + chunk_size] for i in range(0, len(data), chunk_size))

    @property
    def content(self) -> bytes:
        if self._json_error:
            return b"invalid json"
        result: dict[str, object] = {"decision": self._decision}
        if self._context is not ...:
            result["context"] = self._context
        return json.dumps(result).encode("utf-8")


class FakeSession:
    def __init__(self, response: FakeResponse | RawPdpResponse) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def post(self, endpoint: str, **kwargs: Any) -> FakeResponse | RawPdpResponse:
        call = {"endpoint": endpoint, **kwargs}
        self.calls.append(call)
        self.response.bind_request_id(kwargs["headers"]["X-Request-ID"])
        return self.response


def _resource() -> dict[str, Any]:
    return {
        "type": "ordivon.runtime.artifact",
        "id": "runtime-artifact:v1:test",
        "properties": {
            "identityContract": "ordivon.runtime-artifact-resource-key.v1",
            "operationRef": "ordivon-exec:v1:runtime.linux:job-1",
            "ownerId": "runtime.linux",
            "jobId": "job-1",
            "artifactId": "artifact-1",
        },
    }


def _authorizer(
    response: FakeResponse | RawPdpResponse,
    *,
    endpoint: str = "https://pdp.example.test/access/v1/evaluation",
) -> tuple[AuthZenPrincipalAuthorizer, FakeSession]:
    session = FakeSession(response)
    authorizer = AuthZenPrincipalAuthorizer(
        endpoint,
        bearer_token_provider=lambda: "test-token-material-1234567890",
        session=session,  # type: ignore[arg-type]
        allow_insecure_loopback=endpoint.startswith("http://127.0.0.1"),
    )
    return authorizer, session


def _authorize(authorizer: AuthZenPrincipalAuthorizer) -> dict[str, Any]:
    result = asyncio.run(
        authorizer.authorize(
            principal_id="principal:cf-access:test",
            issuer="https://team.cloudflareaccess.com",
            requested_capability="artifact.runtime",
            requested_resource=_resource(),
            tool_name="artifact.read",
            arguments={"forged": "must-not-be-exported"},
            request_state={"untrusted": "must-not-be-exported"},
        )
    )
    return dict(result)


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(
        request=SimpleNamespace(
            scope={
                "state": {
                    "ordivon_access_principal": "principal:cf-access:test",
                    "ordivon_access_issuer": "https://team.cloudflareaccess.com",
                }
            }
        ),
        method="tools/call",
        params={
            "name": "artifact.read",
            "arguments": {
                "operationRef": "ordivon-exec:v1:runtime.linux:job-1",
                "artifactId": "artifact-1",
                "agentAdmission": {"outcome": "ALLOW"},
            },
        },
    )


async def _next(_ctx: Any) -> dict[str, Any]:
    return {"structuredContent": {"ownerReached": True}, "content": [], "isError": False}


def test_authzen_principal_authorizer_emits_exact_standard_request_and_bound_evidence() -> None:
    authorizer, session = _authorizer(FakeResponse(decision=True))
    result = _authorize(authorizer)

    assert result["schemaVersion"] == 3
    assert result["authorizationProfile"] == "interactive-principal-authzen"
    assert result["outcome"] == "ALLOW"
    assert result["authorityProjection"] is None
    assert result["effectAdmission"] is None
    assert result["authorizationEvidence"]["decision"] is True
    assert (
        result["authorizationEvidence"]["requestId"]
        == result["authorizationEvidence"]["responseRequestId"]
    )

    call = session.calls[0]
    assert call["endpoint"] == "https://pdp.example.test/access/v1/evaluation"
    assert call["json"] == {
        "subject": {
            "type": "user",
            "id": "principal:cf-access:test",
            "properties": {"issuer": "https://team.cloudflareaccess.com"},
        },
        "resource": _resource(),
        "action": {
            "name": "artifact.runtime",
            "properties": {"gatewayTool": "artifact.read"},
        },
    }
    assert "forged" not in repr(call["json"])
    assert "agentAdmission" not in repr(call["json"])
    assert call["headers"]["Authorization"] == "Bearer test-token-material-1234567890"
    assert "test-token-material" not in repr(result)


def test_authzen_deny_is_preserved_and_does_not_claim_effect_admission() -> None:
    authorizer, _ = _authorizer(FakeResponse(decision=False))
    result = _authorize(authorizer)
    assert result["outcome"] == "DENY"
    assert result["authorizationEvidence"]["decision"] is False
    assert result["authorityProjection"] is None
    assert result["effectAdmission"] is None


def test_authzen_transport_and_binding_fail_closed() -> None:
    wrong_echo, _ = _authorizer(FakeResponse(decision=True, request_id="different-request"))
    with pytest.raises(AuthZenAuthorizerError, match="echo"):
        _authorize(wrong_echo)

    bad_status, _ = _authorizer(FakeResponse(status_code=503, decision=True))
    with pytest.raises(AuthZenAuthorizerError, match="HTTP status 503"):
        _authorize(bad_status)

    invalid_decision, _ = _authorizer(FakeResponse(decision="yes"))
    with pytest.raises(AuthZenAuthorizerError, match="invalid evaluation response"):
        _authorize(invalid_decision)

    invalid_json, _ = _authorizer(FakeResponse(json_error=True))
    with pytest.raises(AuthZenAuthorizerError, match="invalid JSON"):
        _authorize(invalid_json)


def test_authzen_endpoint_requires_https_except_explicit_loopback_canary() -> None:
    with pytest.raises(AuthZenAuthorizerError, match="HTTPS"):
        AuthZenPrincipalAuthorizer(
            "http://pdp.example.test/access/v1/evaluation",
            bearer_token_provider=lambda: "test-token-material-1234567890",
        )

    AuthZenPrincipalAuthorizer(
        "http://127.0.0.1:18080/access/v1/evaluation",
        bearer_token_provider=lambda: "test-token-material-1234567890",
        allow_insecure_loopback=True,
    )


def test_gateway_middleware_accepts_bound_h2_authzen_allow() -> None:
    authorizer, _ = _authorizer(FakeResponse(decision=True))
    result = asyncio.run(GatewayCapabilityAuthorizationMiddleware(authorizer)(_ctx(), _next))
    assert result["structuredContent"]["ownerReached"] is True


def test_gateway_middleware_blocks_h2_authzen_deny_and_invalid_evidence() -> None:
    reached = False

    async def forbidden_next(_ctx: Any) -> dict[str, Any]:
        nonlocal reached
        reached = True
        return {"structuredContent": {"ownerReached": True}}

    denied, _ = _authorizer(FakeResponse(decision=False))
    result = asyncio.run(GatewayCapabilityAuthorizationMiddleware(denied)(_ctx(), forbidden_next))
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "CAPABILITY_AUTHZ_DENIED"
    assert reached is False

    class InvalidEvidenceAuthorizer:
        async def authorize(self, **kwargs: Any) -> dict[str, Any]:
            resource = kwargs["requested_resource"]
            return {
                "schemaVersion": 3,
                "kind": "ordivon.security.gateway-capability-authz",
                "principalId": kwargs["principal_id"],
                "issuer": kwargs["issuer"],
                "requestedCapability": kwargs["requested_capability"],
                "requestedResource": resource,
                "qualificationTarget": True,
                "authorizationProfile": "interactive-principal-authzen",
                "outcome": "ALLOW",
                "reason": "authzen-permit",
                "authorizationEvidence": {
                    "standard": "openid-authzen-authorization-api-1.0",
                    "requestId": "request-a",
                    "responseRequestId": "request-b",
                    "decision": True,
                },
                "authorityProjection": None,
                "effectAdmission": None,
            }

    result = asyncio.run(
        GatewayCapabilityAuthorizationMiddleware(InvalidEvidenceAuthorizer())(
            _ctx(), forbidden_next
        )
    )
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "CAPABILITY_AUTHZ_ALLOW_INCOMPLETE"
    assert reached is False


@pytest.mark.parametrize(
    "context",
    [
        {
            "obligations": [
                {"id": "step-up-1", "type": "step-up", "properties": {"acr_value": "high"}}
            ]
        },
        {"obligations": ["unrecognized"]},
        {"obligations": "not-an-array"},
        {"obligations": None},
        {"obligations": {}},
    ],
)
@pytest.mark.parametrize("decision", [True, False])
def test_authzen_unfulfilled_obligation_never_reaches_owner(
    context: object,
    decision: bool,
) -> None:
    """PDP decisions with mandatory actions cannot silently reach the owner."""
    authorizer, _ = _authorizer(FakeResponse(decision=decision, context=context))
    with pytest.raises(AuthZenAuthorizerError, match="obligations"):
        _authorize(authorizer)

    reached = False

    async def forbidden_next(_ctx: Any) -> dict[str, Any]:
        nonlocal reached
        reached = True
        return {"structuredContent": {"ownerReached": True}}

    result = asyncio.run(
        GatewayCapabilityAuthorizationMiddleware(authorizer)(_ctx(), forbidden_next)
    )
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "CAPABILITY_AUTHZ_UNAVAILABLE"
    assert reached is False


def test_authzen_ordinary_context_and_empty_obligations_preserve_decision() -> None:
    for ctx in ({}, {"trace": "opaque"}, {"obligations": []}):
        authorizer, _ = _authorizer(FakeResponse(decision=True, context=ctx))
        assert _authorize(authorizer)["outcome"] == "ALLOW"

    denied, _ = _authorizer(FakeResponse(decision=False, context={"obligations": []}))
    assert _authorize(denied)["outcome"] == "DENY"


@pytest.mark.parametrize("invalid_context", [None, [], "context", True])
def test_authzen_malformed_context_is_not_an_authorization_decision(
    invalid_context: object,
) -> None:
    authorizer, _ = _authorizer(FakeResponse(decision=True, context=invalid_context))
    with pytest.raises(AuthZenAuthorizerError, match="decision context"):
        _authorize(authorizer)


class RawPdpResponse(requests.Response):
    """Use the actual HTTP client response decoder, not a pre-parsed dict."""

    def __init__(self, body: bytes) -> None:
        super().__init__()
        self.status_code = 200
        self._content = body
        self._content_consumed = True
        self.headers["Content-Type"] = "application/json"

    def bind_request_id(self, request_id: str) -> None:
        self.headers["X-Request-ID"] = request_id


@pytest.mark.parametrize(
    "body",
    [
        b'{"decision":false,"decision":true}',
        b'{"decision":true,"context":{"obligations":[{}]},"context":{}}',
        b'{"decision":true,"context":{"nested":{"x":1,"x":2}}}',
        rb'{"decision":false,"decisi\u006fn":true}',
        b'{"decision":true,"context":{"number":NaN}}',
        b'{"decision":true,"context":{"number":Infinity}}',
        b'{"decision":true,"context":{"number":1e999}}',
        b'{"decision":true,"context":{"text":"\xff"}}',
        rb'{"decision":true,"context":{"text":"\ud800"}}',
        b'{"decision":true,"context":{"padding":"' + b"x" * 65536 + b'"}}',
    ],
)
def test_authzen_ambiguous_wire_never_reaches_owner(body: bytes) -> None:
    authorizer, session = _authorizer(RawPdpResponse(body))
    reached = False

    async def forbidden_next(_ctx: Any) -> dict[str, Any]:
        nonlocal reached
        reached = True
        return {"structuredContent": {"ownerReached": True}}

    result = asyncio.run(
        GatewayCapabilityAuthorizationMiddleware(authorizer)(_ctx(), forbidden_next)
    )
    assert not reached, "invalid wire reached Owner"
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "CAPABILITY_AUTHZ_UNAVAILABLE"
    assert len(session.calls) == 1


@pytest.mark.parametrize("decision", [True, False])
def test_authzen_valid_raw_wire_preserves_decision(decision: bool) -> None:
    literal = b"true" if decision else b"false"
    body = b'{"decision":' + literal + b',"context":{"obligations":[],"metadata":[{"value":1.5}]}}'
    authorizer, session = _authorizer(RawPdpResponse(body))
    assert _authorize(authorizer)["outcome"] == ("ALLOW" if decision else "DENY")
    assert len(session.calls) == 1


def test_finance_observer_always_binds_ingress_and_server_cut_to_pdp() -> None:
    principal = "principal:cf-access:" + "c" * 64
    ctx = _ctx()
    ctx.request.scope["state"].update(
        {
            "ordivon_access_principal": principal,
            "ordivon_access_verified_by_gateway": "cloudflare_access_jwt",
        }
    )
    cut = {
        "request_id": "a" * 32,
        "carrier_generation": "b" * 32,
        "worker_release": "sha256:" + "d" * 64,
    }
    auth, transport = _authorizer(FakeResponse(decision=True))
    identity = asyncio.run(auth.require_finance_binance_read(ctx, **cut))
    assert identity.principal == principal and len(transport.calls) == 1
    wire = transport.calls[0]["json"]
    assert wire["subject"]["id"] == principal
    assert wire["action"] == {
        "name": "finance.binance.read_account_configuration",
        "properties": {"gatewayTool": "finance.binance.read_account_configuration"},
    }
    assert wire["resource"] == {
        "type": "ordivon.finance.binance-observer-read",
        "id": "finance:binance:usdm:read:v1:" + cut["request_id"],
        "properties": {
            "requestId": cut["request_id"],
            "purpose": "futures_account_configuration",
            "nodeId": "linux-pg",
            "carrierGeneration": cut["carrier_generation"],
            "workerRelease": cut["worker_release"],
        },
    }
    auth, denied = _authorizer(FakeResponse(decision=False))
    with pytest.raises(AuthZenAuthorizerError, match="DENIED"):
        asyncio.run(auth.require_finance_binance_read(ctx, **cut))
    assert len(denied.calls) == 1
    with pytest.raises(AuthZenAuthorizerError, match="INVALID"):
        asyncio.run(auth.require_finance_binance_read(ctx, **{**cut, "worker_release": "unbound"}))
    del ctx.request.scope["state"]["ordivon_access_verified_by_gateway"]
    with pytest.raises(AuthZenAuthorizerError, match="IDENTITY"):
        asyncio.run(auth.require_finance_binance_read(ctx, **cut))
    assert len(denied.calls) == 1


@pytest.mark.parametrize(
    ("wire", "expected"),
    [
        (False, "FINANCE_PURPOSE_NOT_AUTHORIZED"),
        ("not-a-boolean", "FINANCE_AUTHORITY_UNAVAILABLE"),
        (None, "FINANCE_AUTHORITY_UNAVAILABLE"),
    ],
)
def test_finance_status_distinguishes_denial_from_unavailable_or_invalid(wire, expected):
    from ordivon_gateway.security.authzen_authorizer import finance_authority_standing

    ctx = _ctx()
    ctx.request.scope["state"].update(
        ordivon_access_principal="principal:cf-access:" + "f" * 64,
        ordivon_access_verified_by_gateway="cloudflare_access_jwt",
    )
    auth, session = _authorizer(FakeResponse(decision=wire))
    if wire is None:

        def unavailable(*args, **kwargs):
            raise requests.Timeout("private transport detail must not leave the gateway")

        session.post = unavailable
    with pytest.raises(AuthZenAuthorizerError) as fault:
        asyncio.run(
            auth.require_finance_binance_read(
                ctx,
                request_id="a" * 32,
                carrier_generation="b" * 32,
                worker_release="sha256:" + "d" * 64,
            )
        )
    assert finance_authority_standing(fault.value) == expected
