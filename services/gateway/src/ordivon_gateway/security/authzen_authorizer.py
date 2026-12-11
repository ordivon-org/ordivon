from __future__ import annotations

import asyncio
import ipaddress
import re
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import requests
from mcp.server.context import ServerRequestContext

from .ingress_identity import IngressIdentity, identity_from_state, request_state
from .pdp_wire import decode_object, read_response


class AuthZenAuthorizerError(RuntimeError):
    pass


class FinanceReadDenied(AuthZenAuthorizerError):
    """A verified, well-formed PDP response explicitly denied this purpose."""


class FinanceReadIneligible(AuthZenAuthorizerError):
    """The original identity or operator-provided request could not be bound."""


def finance_authority_standing(fault: AuthZenAuthorizerError) -> str:
    if isinstance(fault, FinanceReadDenied):
        return "FINANCE_PURPOSE_NOT_AUTHORIZED"
    if isinstance(fault, FinanceReadIneligible):
        return "FINANCE_REQUEST_NOT_ELIGIBLE"
    return "FINANCE_AUTHORITY_UNAVAILABLE"


def _decode_response(content: bytes) -> dict[str, Any]:
    try:
        return decode_object(content)
    except ValueError as exc:
        raise AuthZenAuthorizerError("AuthZEN PDP returned invalid JSON") from exc


def _validate_endpoint(endpoint: str, *, allow_insecure_loopback: bool) -> str:
    value = endpoint.strip()
    parsed = urlsplit(value)
    if parsed.scheme == "https" and parsed.netloc and parsed.path:
        return value
    if allow_insecure_loopback and parsed.scheme == "http" and parsed.hostname:
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = parsed.hostname == "localhost"
        if loopback and parsed.port is not None and parsed.path:
            return value
    raise AuthZenAuthorizerError(
        "AuthZEN evaluation endpoint must use HTTPS; explicit loopback HTTP is canary-only"
    )


class AuthZenPrincipalAuthorizer:
    """H2 Principal-profile AuthZEN PEP adapter.

    This adapter transports one already-verified ingress Principal plus a Gateway-derived
    capability/resource target to a standards-compatible PDP. It does not mint Agent identity,
    Delegation Grants, approvals, effect receipts, or provider truth. No request is retried.
    """

    def __init__(
        self,
        evaluation_endpoint: str,
        *,
        bearer_token_provider: Callable[[], str],
        timeout_seconds: float = 3.0,
        allow_insecure_loopback: bool = False,
        session: requests.Session | None = None,
    ) -> None:
        if timeout_seconds <= 0 or timeout_seconds > 30:
            raise AuthZenAuthorizerError("AuthZEN timeout must be within (0, 30] seconds")
        self._endpoint = _validate_endpoint(
            evaluation_endpoint, allow_insecure_loopback=allow_insecure_loopback
        )
        self._bearer_token_provider = bearer_token_provider
        self._timeout_seconds = timeout_seconds
        self._session = session or requests.Session()

    async def authorize(
        self,
        *,
        principal_id: str,
        issuer: str,
        requested_capability: str,
        requested_resource: Mapping[str, Any],
        tool_name: str,
        arguments: Mapping[str, Any],
        request_state: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        del arguments, request_state
        return await asyncio.to_thread(
            self._authorize_sync,
            principal_id,
            issuer,
            requested_capability,
            dict(requested_resource),
            tool_name,
        )

    async def require_finance_binance_read(
        self,
        ctx: ServerRequestContext[Any, Any],
        *,
        request_id: str,
        carrier_generation: str,
        worker_release: str,
    ) -> IngressIdentity:
        """Check this server-resolved operation; neither a public tool nor a dispatch permit.

        The issuer supplies its native request and operator-resolved generation/release.
        Neither the principal nor those fields are taken from MCP arguments or metadata.
        The returned subject must match the native attempt; re-evaluation is not consumption.
        """
        state = request_state(ctx)
        identity = identity_from_state(state)
        if (
            identity is None
            or state.get("ordivon_access_verified_by_gateway") != "cloudflare_access_jwt"
            or not re.fullmatch(r"principal:cf-access:[0-9a-f]{64}", identity.principal)
        ):
            raise FinanceReadIneligible("FINANCE_OBSERVER_VERIFIED_IDENTITY_REQUIRED")
        if not all(
            isinstance(value, str) and re.fullmatch(pattern, value)
            for value, pattern in (
                (request_id, r"[0-9a-f]{32}"),
                (carrier_generation, r"[0-9a-f]{32}"),
                (worker_release, r"sha256:[0-9a-f]{64}"),
            )
        ):
            raise FinanceReadIneligible("FINANCE_OBSERVER_OPERATION_INVALID")
        action = "finance.binance.read_account_configuration"
        resource = {
            "type": "ordivon.finance.binance-observer-read",
            "id": "finance:binance:usdm:read:v1:" + request_id,
            "properties": {
                "requestId": request_id,
                "purpose": "futures_account_configuration",
                "nodeId": "linux-pg",
                "carrierGeneration": carrier_generation,
                "workerRelease": worker_release,
            },
        }
        decision = await self.authorize(
            principal_id=identity.principal,
            issuer=identity.issuer,
            requested_capability=action,
            tool_name=action,
            requested_resource=resource,
            arguments={},
            request_state=state,
        )
        if decision.get("outcome") == "DENY":
            raise FinanceReadDenied("FINANCE_OBSERVER_READ_DENIED")
        if decision.get("outcome") != "ALLOW":
            raise AuthZenAuthorizerError("Finance purpose decision was unavailable")
        return identity

    def _authorize_sync(
        self,
        principal_id: str,
        issuer: str,
        requested_capability: str,
        requested_resource: dict[str, Any],
        tool_name: str,
    ) -> Mapping[str, Any]:
        token = self._bearer_token_provider().strip()
        if len(token) < 16 or any(ch.isspace() for ch in token):
            raise AuthZenAuthorizerError("AuthZEN bearer token provider returned invalid material")

        request_id = str(uuid.uuid4())
        payload = {
            "subject": {
                "type": "user",
                "id": principal_id,
                "properties": {"issuer": issuer},
            },
            "resource": requested_resource,
            "action": {
                "name": requested_capability,
                "properties": {"gatewayTool": tool_name},
            },
        }
        deadline = time.monotonic() + self._timeout_seconds
        try:
            with self._session.post(
                self._endpoint,
                json=payload,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "X-Request-ID": request_id,
                },
                timeout=self._timeout_seconds,
                allow_redirects=False,
                stream=True,
            ) as response:
                if response.status_code != 200:
                    raise AuthZenAuthorizerError(
                        f"AuthZEN PDP returned unexpected HTTP status {response.status_code}"
                    )
                response_request_id = response.headers.get("X-Request-ID")
                if response_request_id != request_id:
                    raise AuthZenAuthorizerError("AuthZEN PDP did not echo the exact X-Request-ID")
                body = _decode_response(read_response(response, deadline=deadline))
        except requests.RequestException as exc:
            raise AuthZenAuthorizerError("AuthZEN PDP transport failed") from exc
        except ValueError as exc:
            raise AuthZenAuthorizerError("AuthZEN PDP returned invalid JSON response") from exc

        if not isinstance(body, dict) or not isinstance(body.get("decision"), bool):
            raise AuthZenAuthorizerError("AuthZEN PDP returned an invalid evaluation response")

        # AuthZEN 1.0 permits response context. The draft Obligations profile
        # makes every returned obligation mandatory, including on PERMIT.
        # This thin PEP cannot execute any obligations. Never discard them
        # and turn a conditional PDP permit into an unconditional ALLOW.
        if "context" in body:
            context = body["context"]
            if not isinstance(context, dict):
                raise AuthZenAuthorizerError("AuthZEN PDP returned invalid decision context")
            if "obligations" in context:
                obligations = context["obligations"]
                if not isinstance(obligations, list) or obligations:
                    raise AuthZenAuthorizerError(
                        "AuthZEN PDP obligations are not supported by this PEP"
                    )

        allowed = body["decision"]
        return {
            "schemaVersion": 3,
            "kind": "ordivon.security.gateway-capability-authz",
            "principalId": principal_id,
            "issuer": issuer,
            "requestedCapability": requested_capability,
            "requestedResource": requested_resource,
            "qualificationTarget": True,
            "authorizationProfile": "interactive-principal-authzen",
            "outcome": "ALLOW" if allowed else "DENY",
            "reason": "authzen-permit" if allowed else "authzen-deny",
            "authorizationEvidence": {
                "standard": "openid-authzen-authorization-api-1.0",
                "requestId": request_id,
                "responseRequestId": response_request_id,
                "decision": allowed,
            },
            "authorityProjection": None,
            "effectAdmission": None,
            "claimBoundary": (
                "Interactive Principal capability authorization only. This AuthZEN decision does "
                "not establish Agent identity, Delegation Grant, effect admission, provider "
                "execution, Artifact bytes, external effect occurrence, or domain success."
            ),
        }
