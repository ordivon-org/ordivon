"""One wiring point for Gateway ingress identity and capability policy.

Only this module interprets authorization environment variables or installs
permission middlewares. Business MCP tools do not select their own security
implementation. Behavior is intentionally unchanged by the extraction.
"""

from __future__ import annotations

import os

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from .access_auth import (
    CloudflareAccessConfig,
    CloudflareAccessMiddleware,
    CloudflareAccessVerifier,
)
from .authzen_authorizer import AuthZenPrincipalAuthorizer
from .capability_authz import CapabilityAuthorizer, GatewayCapabilityAuthorizationMiddleware
from .execution_access import require_http_execution_identity
from .http_ingress_guard import GatewayHTTPIngressGuard
from .ingress_identity import tool_context_state
from .owner_identity import OwnerCallError, _read_private_secret_file
from .trusted_operator import TrustedCloudflareOperator


def install_tool_security(
    server: MCPServer,
    *,
    capability_authorizer: CapabilityAuthorizer | None,
    protect_artifact_reads: bool,
    require_http_execution_identity: bool,
    trusted_operator: TrustedCloudflareOperator | None = None,
) -> None:
    """Apply ingress identity then trusted Cloudflare operator OR delegated PDP."""
    if require_http_execution_identity:
        server.middleware.append(GatewayHTTPIngressGuard())
    if (
        capability_authorizer is not None
        or protect_artifact_reads
        or require_http_execution_identity
    ):
        server.middleware.append(
            GatewayCapabilityAuthorizationMiddleware(
                capability_authorizer,
                trusted_operator=trusted_operator,
            )
        )


def install_finance_observer_tool(
    server: MCPServer,
    *,
    owner_caller,
    capability_authorizer: CapabilityAuthorizer | None,
    require_http_execution_identity: bool,
) -> None:
    """Register the fixed Finance operation only on the verified HTTP and purpose-PDP route."""
    if os.environ.get("ORDIVON_GATEWAY_FINANCE_OBSERVER") == "1":
        from .authzen_authorizer import (
            AuthZenAuthorizerError,
            finance_authority_standing,
        )
        from .finance_observer_issuer import ACTION, observe_once, result

        if (
            owner_caller is None
            or not require_http_execution_identity
            or not isinstance(capability_authorizer, AuthZenPrincipalAuthorizer)
        ):
            raise RuntimeError(
                "Finance observer requires verified HTTP and the purpose-specific AuthZEN adapter"
            )

        @server.tool(name=ACTION)
        async def finance_observer_read(ctx: Context) -> dict[str, object]:
            """One operator-configured signed readiness read. No caller-selected operation or credentials."""
            try:
                return await observe_once(owner_caller, capability_authorizer, ctx.request_context)
            except AuthZenAuthorizerError as exc:
                return result(finance_authority_standing(exc))
            except OSError, ValueError, KeyError, TypeError, OwnerCallError, TimeoutError:
                return result("READ_NOT_CONFIRMED")


def require_release_access(
    context: Context | None,
    require_verified_http: bool,
    authorizer: CapabilityAuthorizer | None,
    trusted_operator: TrustedCloudflareOperator | None = None,
) -> None:
    """Do not release Runtime from an unauthenticated/stdio-only request."""
    require_http_execution_identity(context)
    if not require_verified_http:
        raise ToolError("Runtime release requires an authenticated HTTP ingress")
    if trusted_operator is not None and trusted_operator.allows(tool_context_state(context)):
        return
    if authorizer is None:
        raise ToolError("Runtime release requires a configured HTTP Security PEP")


def _bool_env(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes"}:
        return True
    if normalized in {"0", "false", "no"}:
        return False
    raise RuntimeError(f"{name} must be true or false")


def trusted_operator_from_env() -> TrustedCloudflareOperator | None:
    """No implicit trust: operator selects Cloudflare Access as sole gateway PDP."""
    if not _bool_env("ORDIVON_GATEWAY_TRUSTED_CF_OPERATOR"):
        return None
    if not _bool_env("ORDIVON_GATEWAY_TRUST_CF_ACCESS"):
        raise RuntimeError("trusted CF operator requires JWT-verifying Cloudflare Access ingress")
    issuer = os.environ.get("ORDIVON_GATEWAY_CF_ACCESS_ISSUER", "").strip().rstrip("/")
    audience = os.environ.get("ORDIVON_GATEWAY_CF_ACCESS_AUDIENCE", "").strip()
    if not issuer.startswith("https://") or not audience:
        raise RuntimeError("trusted CF operator requires a configured issuer and audience")
    return TrustedCloudflareOperator(issuer=issuer)


def access_verifier_from_env() -> CloudflareAccessVerifier | None:
    if not _bool_env("ORDIVON_GATEWAY_TRUST_CF_ACCESS"):
        return None
    issuer = os.environ.get("ORDIVON_GATEWAY_CF_ACCESS_ISSUER", "").strip().rstrip("/")
    audience = os.environ.get("ORDIVON_GATEWAY_CF_ACCESS_AUDIENCE", "").strip()
    if not issuer or not audience:
        raise RuntimeError("Gateway Cloudflare Access trust requires issuer and audience")
    jwks_url = os.environ.get(
        "ORDIVON_GATEWAY_CF_ACCESS_JWKS_URL",
        f"{issuer}/cdn-cgi/access/certs",
    ).strip()
    return CloudflareAccessVerifier(
        CloudflareAccessConfig(
            issuer=issuer,
            audience=audience,
            jwks_url=jwks_url,
        )
    )


def capability_authorizer_from_env() -> CapabilityAuthorizer | None:
    endpoint = os.environ.get("ORDIVON_GATEWAY_AUTHZEN_EVALUATION_ENDPOINT", "").strip()
    token_file = os.environ.get("ORDIVON_GATEWAY_AUTHZEN_BEARER_TOKEN_FILE", "").strip()
    if bool(endpoint) != bool(token_file):
        raise RuntimeError(
            "Gateway AuthZEN requires both evaluation endpoint and private token file"
        )
    if not endpoint:
        return None
    return AuthZenPrincipalAuthorizer(
        endpoint,
        bearer_token_provider=lambda: _read_private_secret_file(
            token_file, "Gateway AuthZEN bearer token"
        ),
    )


def protect_http_app(
    app: object,
    *,
    access_verifier: CloudflareAccessVerifier | None,
    path: str,
    local_bearer_token_file: str | None,
) -> object:
    if access_verifier is not None or local_bearer_token_file is not None:
        return CloudflareAccessMiddleware(
            app,
            access_verifier,
            protected_path_prefix=path,
            local_bearer_token_file=local_bearer_token_file,
        )
    return app
