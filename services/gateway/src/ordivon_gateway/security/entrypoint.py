"""One wiring point for Gateway ingress identity and capability policy.

Only this module interprets authorization environment variables or installs
permission middlewares. Business MCP tools do not select their own security
implementation. Behavior is intentionally unchanged by the extraction.
"""

from __future__ import annotations

import hmac
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from ..transport.wake_owner_client import WAKE_OWNER_SOCKET, WakeOwnerEndpoint
from .access_auth import (
    CloudflareAccessConfig,
    CloudflareAccessMiddleware,
    CloudflareAccessVerifier,
)
from .authzen_authorizer import AuthZenPrincipalAuthorizer
from .capability_authz import CapabilityAuthorizer, GatewayCapabilityAuthorizationMiddleware
from .execution_access import require_http_execution_identity
from .http_ingress_guard import GatewayHTTPIngressGuard
from .ingress_identity import IngressIdentity, tool_context_state
from .owner_identity import _read_private_secret_file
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
    event_pilot: bool = False,
) -> object:
    if access_verifier is not None or local_bearer_token_file is not None:
        return CloudflareAccessMiddleware(
            app,
            access_verifier,
            protected_path_prefix=path,
            local_bearer_token_file=local_bearer_token_file,
            event_pilot=event_pilot,
        )
    return app


_EVENTS_CALLBACK_PROXY_SOCKET = Path("/run/ordivon-gateway-callback/connect.sock")


_EVENTS_COLD_PG_ROOT = Path("/run")


def _events_pg_directory(configured: str) -> bool:
    path = Path(configured)
    if path.is_dir():
        return True
    # systemd may remove the private RuntimeDirectory between boots.
    # Only permit that absence below the canonical, owned runtime root.
    root = _EVENTS_COLD_PG_ROOT
    if not (
        sys.platform.startswith("linux")
        and str(path) == configured
        and ".." not in path.parts
        and path != root
        and path.is_relative_to(root)
    ):
        return False
    owners = (0, os.geteuid())
    for candidate in (path, *path.parents):
        try:
            metadata = candidate.lstat()
        except FileNotFoundError:
            if candidate == root:
                return False
            continue
        except OSError:
            return False
        allowed_owners = (0,) if candidate == root else owners
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid not in allowed_owners
            or metadata.st_mode & 0o022
        ):
            return False
        if candidate == root:
            return True
    return False


@dataclass(frozen=True)
class EventPilot:
    file: Path
    key: bytes = field(repr=False)
    host: str
    bearer: str | None
    database: tuple[str, int, str, str] | None
    ingress: IngressIdentity | None = None
    callback_proxy_socket: Path | None = None
    wake_owner: WakeOwnerEndpoint | None = None


def event_pilot_from_env() -> EventPilot | None:
    """Keep the bearer-only pilot distinct from an explicitly pinned CF ingress."""
    pilot = _bool_env("ORDIVON_GATEWAY_EVENTS_PILOT")
    shared = _bool_env("ORDIVON_GATEWAY_EVENTS_ON_INGRESS")
    if pilot and shared:
        raise RuntimeError("Choose one event ingress")
    if not (pilot or shared):
        return None

    def setting(name: str) -> str:
        return os.environ.get(f"ORDIVON_GATEWAY_{name}", "").strip()

    directory = Path(setting("EVENTS_PILOT_DIR"))
    key = setting("EVENTS_PILOT_KEY_FILE")
    host = setting("EVENTS_PILOT_CALLBACK_HOST")
    callback_proxy_socket = None
    if raw_socket := os.environ.get("ORDIVON_GATEWAY_EVENTS_CALLBACK_PROXY_SOCKET"):
        if (
            not shared
            or host != "connectors.api.openai.com"
            or raw_socket != str(_EVENTS_CALLBACK_PROXY_SOCKET)
        ):
            raise RuntimeError("Callback proxy requires the private Network-v2 socket")
        callback_proxy_socket = _EVENTS_CALLBACK_PROXY_SOCKET
    pdp = urlsplit(setting("AUTHZEN_EVALUATION_ENDPOINT"))
    ingress = Path(setting("EVENTS_PILOT_BEARER_FILE"))
    pg = None
    socket, port, db, schema = (
        setting("EVENTS_PILOT_PG_" + name) for name in ("SOCKET", "PORT", "DATABASE", "SCHEMA")
    )
    owner_file = setting("EVENTS_PILOT_WAKE_OWNER_BEARER_FILE")
    if owner_file and any((socket, port, db, schema)):
        raise RuntimeError("Choose one private event transport")
    if setting("EVENTS_PILOT_WAKE_OWNER_SOCKET") or (owner_file and not shared):
        raise RuntimeError("Wake Owner uses the fixed private shared-ingress socket")
    if any((socket, port, db, schema)):
        if (
            not re.fullmatch(r"/[A-Za-z0-9_./-]+", socket)
            or not _events_pg_directory(socket)
            or not re.fullmatch(r"[0-9]{1,5}", port)
            or not 1 <= int(port) <= 65535
            or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", db)
            or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema)
            or schema in ("public", "information_schema")
            or schema.startswith("pg_")
            or any(name.startswith("PG") for name in os.environ)
        ):
            raise RuntimeError(
                "Pilot requires explicit socket, port, database and private schema; no PG environment"
            )
        pg = (socket, int(port), db, schema)

    if (
        not sys.platform.startswith("linux")
        or setting("TRANSPORT") != "streamable-http"
        or setting("HOST") != "127.0.0.1"
        or not setting("AUTHZEN_BEARER_TOKEN_FILE")
        or pdp.scheme != "https"
        or pdp.hostname != "127.0.0.1"
        or pdp.username is not None
        or pdp.password is not None
        or not directory.is_absolute()
        or not directory.is_dir()
        or directory.is_symlink()
        or directory.stat().st_uid != os.geteuid()
        or directory.stat().st_mode & 0o077
        or not key
        or not (
            re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.invalid", host)
            or ((pg is not None or owner_file) and host == "connectors.api.openai.com")
        )
    ):
        raise RuntimeError(
            "Events need loopback HTTP, local HTTPS PDP, private directory and approved receiver"
        )
    secret = _read_private_secret_file(key, "Gateway Events pilot key")
    policy_path = Path(setting("AUTHZEN_BEARER_TOKEN_FILE"))
    policy = _read_private_secret_file(str(policy_path), "Gateway AuthZEN bearer token")
    file = directory / "subscriptions.bin"
    if (
        not secret.isascii()
        or not policy.isascii()
        or hmac.compare_digest(secret, policy)
        or file in (Path(key), policy_path)
    ):
        raise RuntimeError("Event state and policy require separate credentials")
    if shared:
        principal = setting("EVENTS_CF_PRINCIPAL")
        issuer = setting("CF_ACCESS_ISSUER").rstrip("/")
        if (
            not setting("PUBLIC_ORIGIN")
            or not _bool_env("ORDIVON_GATEWAY_TRUST_CF_ACCESS")
            or not issuer.startswith("https://")
            or not setting("CF_ACCESS_AUDIENCE")
            or not re.fullmatch(r"principal:cf-access:[0-9a-f]{64}", principal)
            or setting("EVENTS_PILOT_BEARER_FILE")
            or host != "connectors.api.openai.com"
            or (pg is None and not owner_file)
        ):
            raise RuntimeError("Shared Events require a pinned identity and one private transport")
        owner = None
        if owner_file:
            bearer = _read_private_secret_file(owner_file, "Runtime Wake Owner bearer")
            if (
                not bearer
                or any(not 33 <= ord(ch) <= 126 for ch in bearer)
                or any(hmac.compare_digest(bearer, value) for value in (secret, policy))
                or Path(owner_file) == file
            ):
                raise RuntimeError("Runtime Wake Owner requires a separate private credential")
            owner = WakeOwnerEndpoint(WAKE_OWNER_SOCKET, bearer)
        if local := setting("LOCAL_BEARER_TOKEN_FILE"):
            local_bearer = _read_private_secret_file(local, "local service bearer").encode()
            if Path(local) == file or hmac.compare_digest(secret.encode(), local_bearer):
                raise RuntimeError("Event state must be separate from local ingress")
            if owner is not None and hmac.compare_digest(owner.bearer.encode(), local_bearer):
                raise RuntimeError("Runtime Wake Owner requires a separate private credential")
        return EventPilot(
            file,
            secret.encode("ascii"),
            host,
            None,
            pg,
            IngressIdentity(principal, issuer),
            callback_proxy_socket=callback_proxy_socket,
            wake_owner=owner,
        )

    if (
        setting("EVENTS_CF_PRINCIPAL")
        or setting("PUBLIC_ORIGIN")
        or _bool_env("ORDIVON_GATEWAY_TRUST_CF_ACCESS")
        or setting("LOCAL_BEARER_TOKEN_FILE")
        or ingress.parent != directory
        or not ingress.is_file()
        or ingress.is_symlink()
        or ingress.stat().st_mode & 0o077
        or ingress.stat().st_uid != os.geteuid()
        or ingress.name == "subscriptions.bin"
        or ingress == Path(key)
        or ingress == Path(setting("AUTHZEN_BEARER_TOKEN_FILE"))
    ):
        raise RuntimeError("Events pilot requires a dedicated private bearer and no public origin")
    bearer = _read_private_secret_file(str(ingress), "Gateway Events pilot bearer")
    if (
        len(bearer) < 32
        or not bearer.isascii()
        or any(ch.isspace() for ch in bearer)
        or hmac.compare_digest(bearer, policy)
        or hmac.compare_digest(bearer, secret)
    ):
        raise RuntimeError(
            "Pilot ingress, verification, state and policy require separate credentials"
        )
    return EventPilot(file, secret.encode("ascii"), host, str(ingress), pg)
