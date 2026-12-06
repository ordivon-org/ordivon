"""Host owner-side HTTP authentication falsifiers with native MCP/Starlette components."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx2
import pytest

from ordivon_host_v2.http_identity import (
    HOST_MCP_SCOPE,
    HostServiceTokenVerifier,
    protect_host_http_app,
)


async def responder(scope, receive, send):
    await send({"type": "http.response.start", "status": 204, "headers": []})
    await send({"type": "http.response.body", "body": b""})


async def request(app, headers=None):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://127.0.0.1:8898",
    ) as client:
        return await client.post("/mcp", headers=headers or {}, json={"method": "tools/list"})


def provision(tmp_path: Path):
    file = tmp_path / "service.token"
    file.write_text("s" * 48, encoding="utf-8")
    file.chmod(0o600)
    resource = "http://127.0.0.1:8898/mcp"
    return file, resource


def test_actual_native_mcp_http_gate_rejects_unauthorized_and_accepts_service(tmp_path):
    file, resource = provision(tmp_path)
    app = protect_host_http_app(responder, credential_file=str(file), resource_url=resource)
    for headers in (
        {},
        {"Authorization": "Bearer " + "x" * 48},
        {"cf-access-jwt-assertion": "forged", "X-Principal": "service:gateway"},
        {"Authorization": "Bearer " + "s" * 47},
    ):
        response = asyncio.run(request(app, headers))
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer ")
    allowed = asyncio.run(request(app, {"Authorization": "Bearer " + "s" * 48}))
    assert allowed.status_code == 204
    # Rotation revokes the old credential immediately, without process restart.
    file.write_text("t" * 48, encoding="utf-8")
    assert asyncio.run(request(app, {"Authorization": "Bearer " + "s" * 48})).status_code == 401
    assert asyncio.run(request(app, {"Authorization": "Bearer " + "t" * 48})).status_code == 204


def test_native_token_verifier_preserves_resource_and_scope(tmp_path):
    file, resource = provision(tmp_path)
    verifier = HostServiceTokenVerifier(str(file), resource)
    token = asyncio.run(verifier.verify_token("s" * 48))
    assert token is not None
    assert token.resource == resource
    assert token.scopes == [HOST_MCP_SCOPE]
    assert token.subject == "service:ordivon-gateway"
    assert asyncio.run(verifier.verify_token("forged")) is None


def test_non_ascii_bearer_is_rejected_by_native_http_gate(tmp_path):
    file, resource = provision(tmp_path)
    app = protect_host_http_app(responder, credential_file=str(file), resource_url=resource)
    malformed = [(b"authorization", b"Bearer " + b"s" * 47 + bytes([0xe9]))]
    assert asyncio.run(request(app, malformed)).status_code == 401
    assert asyncio.run(request(app, {"Authorization": "Bearer " + "s" * 48})).status_code == 204


def test_non_ascii_credential_rejected_before_binding(tmp_path):
    file, resource = provision(tmp_path)
    file.write_text("s" * 47 + "é", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid"):
        HostServiceTokenVerifier(str(file), resource)


def test_host_credential_source_rejects_unsafe_paths_and_file_modes(tmp_path):
    file, resource = provision(tmp_path)
    with pytest.raises(ValueError, match="absolute"):
        HostServiceTokenVerifier("relative.file", resource)
    alias = tmp_path / "alias"
    alias.symlink_to(file)
    with pytest.raises(OSError):
        HostServiceTokenVerifier(str(alias), resource)
    file.chmod(0o644)
    with pytest.raises(ValueError, match="permissive"):
        HostServiceTokenVerifier(str(file), resource)
    file.chmod(0o600)
    file.write_text("too-short", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid"):
        HostServiceTokenVerifier(str(file), resource)


def test_host_verifier_rejects_fifo_before_blocking(tmp_path: Path) -> None:
    import os

    fifo = tmp_path / "substituted-fifo"
    os.mkfifo(fifo, mode=0o600)
    with pytest.raises(ValueError, match="regular file"):
        HostServiceTokenVerifier(str(fifo), "http://127.0.0.1:8898/mcp")


def test_host_verifier_rejects_in_place_credential_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    file, resource = provision(tmp_path)
    verifier = HostServiceTokenVerifier(str(file), resource)
    original_read = os.read
    switched = False

    def rewrite_between_read_and_fstat(fd: int, length: int) -> bytes:
        nonlocal switched
        data = original_read(fd, length)
        if not switched:
            # Same inode; a path-only or symlink-only guard is insufficient.
            file.write_text("t" * 48, encoding="utf-8")
            switched = True
        return data

    monkeypatch.setattr(os, "read", rewrite_between_read_and_fstat)
    # Bad/mutable credential bytes cannot authenticate the Gateway service.
    assert asyncio.run(verifier.verify_token("s" * 48)) is None
    assert switched


def test_missing_host_credential_fails_startup_without_anonymous_fallback(tmp_path):
    with pytest.raises(FileNotFoundError):
        protect_host_http_app(
            responder,
            credential_file=str(tmp_path / "missing"),
            resource_url="http://127.0.0.1:8898/mcp",
        )


def test_actual_host_mcp_sdk_tools_list_requires_workload_bearer(tmp_path: Path):
    """Exercise native SDK sessions, not only a fake ASGI downstream."""
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.server.transport_security import TransportSecuritySettings

    from ordivon_host_v2.mcp_server import build_server

    token_file, resource = provision(tmp_path)
    server = build_server("postgresql://invalid-host-test-dsn")
    app = server.streamable_http_app(
        host="127.0.0.1",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*"],
            allowed_origins=["http://127.0.0.1:*"],
        ),
    )
    protected = protect_host_http_app(app, credential_file=str(token_file), resource_url=resource)

    async def exercise():
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=protected),
                base_url="http://127.0.0.1:8898",
                headers={"Authorization": "Bearer " + "s" * 48},
            ) as http:
                async with Client(
                    streamable_http_client(resource, http_client=http),
                    raise_exceptions=True,
                ) as client:
                    discovered = await client.list_tools()
                    names = {tool.name for tool in discovered.tools}
                    assert len(names) == 31
                    assert "host.pool.stats" in names
                    assert "work.create" in names and "message.post" in names
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=protected),
                base_url="http://127.0.0.1:8898",
            ) as http:
                rejected = await http.post(
                    "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
                )
                assert rejected.status_code == 401
                # Complete direct-Owner surface: every actually discovered
                # Host MCP Tool is behind the same HTTP identity boundary.
                for name in sorted(names):
                    denied = await http.post(
                        "/mcp",
                        json={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {
                                "name": name,
                                "arguments": {"actorRef": "actor:forged"},
                                "_meta": {"ordivon_access_principal": "forged"},
                            },
                        },
                    )
                    assert denied.status_code == 401, name

    asyncio.run(exercise())


def test_explicit_legacy_loopback_http_compatibility_preserves_existing_live_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A schema-only upgrade must not silently break the existing direct Host client."""
    from ordivon_host_v2 import http_transport, mcp_server

    monkeypatch.setattr(mcp_server.HostV2, "initialize", lambda self: None)
    from ordivon_host_v2.http_identity import AuthenticatedHostApp

    monkeypatch.setenv("ORDIVON_HOST_V2_TRANSPORT", "streamable-http")
    monkeypatch.setenv("ORDIVON_HOST_V2_DSN", "postgresql://invalid-host-test-dsn")
    monkeypatch.setenv("ORDIVON_HOST_V2_HOST", "127.0.0.1")
    monkeypatch.setenv("ORDIVON_HOST_V2_PUBLIC_ORIGIN", "https://host-mcp.ordivon.com")
    monkeypatch.setenv("ORDIVON_HOST_V2_LEGACY_DIRECT_HTTP", "true")
    monkeypatch.delenv("ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE", raising=False)
    observed: dict[str, object] = {}

    def capture_server(app, *, host, port, log_level) -> None:
        observed.update(app=app, host=host, port=port)

    monkeypatch.setattr(http_transport.uvicorn, "run", capture_server)
    mcp_server.main()
    assert observed["host"] == "127.0.0.1"
    assert not isinstance(observed["app"], AuthenticatedHostApp)


def test_legacy_http_compatibility_never_overrides_declared_host_bearer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ordivon_host_v2 import http_transport, mcp_server

    monkeypatch.setattr(mcp_server.HostV2, "initialize", lambda self: None)

    credential, _ = provision(tmp_path)
    monkeypatch.setenv("ORDIVON_HOST_V2_TRANSPORT", "streamable-http")
    monkeypatch.setenv("ORDIVON_HOST_V2_DSN", "postgresql://invalid-host-test-dsn")
    monkeypatch.setenv("ORDIVON_HOST_V2_LEGACY_DIRECT_HTTP", "true")
    monkeypatch.setenv("ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE", str(credential))
    monkeypatch.setattr(http_transport.uvicorn, "run", lambda *_args, **_kwargs: None)
    with pytest.raises(RuntimeError, match="cannot coexist"):
        mcp_server.main()


def test_http_cli_refuses_missing_credential_before_network_bind(
    monkeypatch: pytest.MonkeyPatch,
):
    from ordivon_host_v2 import mcp_server

    monkeypatch.setattr(mcp_server.HostV2, "initialize", lambda self: None)
    main = mcp_server.main

    monkeypatch.setenv("ORDIVON_HOST_V2_TRANSPORT", "streamable-http")
    monkeypatch.setenv("ORDIVON_HOST_V2_DSN", "postgresql://invalid-host-test-dsn")
    monkeypatch.delenv("ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE", raising=False)
    with pytest.raises(RuntimeError, match="ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE"):
        main()


def test_systemd_credential_group_read_is_supported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    directory = tmp_path / "credentials"
    directory.mkdir(mode=0o750)
    credential = directory / "host-mcp-bearer"
    credential.write_text("n" * 48, encoding="utf-8")
    credential.chmod(0o440)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(directory))
    verifier = HostServiceTokenVerifier(str(credential), "http://127.0.0.1:8898/mcp")
    assert asyncio.run(verifier.verify_token("n" * 48)) is not None
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    with pytest.raises(ValueError, match="permissive"):
        HostServiceTokenVerifier(str(credential), "http://127.0.0.1:8898/mcp")


def test_host_http_main_installs_native_bearer_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from ordivon_host_v2 import http_transport, mcp_server

    monkeypatch.setattr(mcp_server.HostV2, "initialize", lambda self: None)
    from ordivon_host_v2.http_identity import AuthenticatedHostApp

    credential, _resource = provision(tmp_path)
    monkeypatch.setenv("ORDIVON_HOST_V2_TRANSPORT", "streamable-http")
    monkeypatch.setenv("ORDIVON_HOST_V2_DSN", "postgresql://invalid-host-test-dsn")
    monkeypatch.setenv("ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE", str(credential))
    observed = {}

    def capture_server(app, *, host, port, log_level):
        observed.update({"app": app, "host": host, "port": port})

    monkeypatch.setattr(http_transport.uvicorn, "run", capture_server)
    mcp_server.main()
    assert isinstance(observed["app"], AuthenticatedHostApp)
    assert observed["host"] in {"127.0.0.1", "localhost", "::1"}
    assert observed["port"] == 8898
    # The actual CLI-composed app, not only a helper unit, rejects without identity.
    assert asyncio.run(request(observed["app"])).status_code == 401


def test_http_access_rules_live_only_in_transport_module() -> None:
    """Do not reintroduce credential/legacy HTTP decisions into business MCP code."""
    import inspect

    from ordivon_host_v2 import http_transport, mcp_server

    server_source = inspect.getsource(mcp_server)
    ingress_source = inspect.getsource(http_transport)
    assert "ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE" not in server_source
    assert "ORDIVON_HOST_V2_LEGACY_DIRECT_HTTP" not in server_source
    assert "protect_host_http_app" not in server_source
    assert "ORDIVON_HOST_V2_OWNER_BEARER_TOKEN_FILE" in ingress_source
    assert "ORDIVON_HOST_V2_LEGACY_DIRECT_HTTP" in ingress_source
