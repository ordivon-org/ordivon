"""Ordinary Gateway MCP over TCP with a signed synthetic CF identity and no real peers."""

import asyncio
import json
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import jwt
import pytest
import uvicorn
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp_types import Request
from pydantic import TypeAdapter
from test_live_streamable_http_ingress import HostStatusOwner, SourceAuthZenStub
from test_mcp_events import NAME, ROW, SUB, TOPIC, UNSUB, Receiver
from test_mcp_events_cli import private
from test_trusted_cloudflare_operator import AUDIENCE, ISSUER

from ordivon_gateway import mcp_server
from ordivon_gateway.security import event_pilot_from_env
from ordivon_gateway.security.access_auth import CloudflareAccessConfig, CloudflareAccessVerifier
from ordivon_gateway.transport.mcp_events import deliver_claim

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux Gateway wake transport")


@pytest.fixture
def shared(tmp_path, monkeypatch):
    key = rsa.generate_private_key(65537, 2048)
    verifier = CloudflareAccessVerifier(
        CloudflareAccessConfig(ISSUER, AUDIENCE, ISSUER + "/keys"),
        key_resolver=lambda _: key.public_key(),
    )

    def assertion(sub):
        return jwt.encode(
            {"iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 120, "sub": sub},
            key,
            algorithm="RS256",
            headers={"kid": "synthetic"},
        )

    owner = assertion("target")
    principal = verifier.verify_identity(owner).principal
    for name in tuple(os.environ):
        if name.startswith(("PG", "ORDIVON_GATEWAY_")):
            monkeypatch.delenv(name)
    settings = {
        "EVENTS_ON_INGRESS": "1",
        "EVENTS_CF_PRINCIPAL": principal,
        "EVENTS_PILOT_DIR": str(tmp_path),
        "EVENTS_PILOT_KEY_FILE": private(tmp_path / "state.key", Fernet.generate_key()),
        "EVENTS_PILOT_CALLBACK_HOST": "connectors.api.openai.com",
        "EVENTS_PILOT_PG_SOCKET": str(tmp_path),
        "EVENTS_PILOT_PG_PORT": "5432",
        "EVENTS_PILOT_PG_DATABASE": "isolated",
        "EVENTS_PILOT_PG_SCHEMA": "fresh",
        "AUTHZEN_EVALUATION_ENDPOINT": "https://127.0.0.1:18787/policy",
        "AUTHZEN_BEARER_TOKEN_FILE": private(tmp_path / "pdp", b"P" * 32),
        "LOCAL_BEARER_TOKEN_FILE": private(tmp_path / "local", b"L" * 32),
        "HOST": "127.0.0.1",
        "PATH": "/mcp",
        "TRANSPORT": "streamable-http",
        "PUBLIC_ORIGIN": "https://gateway.example.invalid",
        "TRUST_CF_ACCESS": "true",
        "CF_ACCESS_ISSUER": ISSUER,
        "CF_ACCESS_AUDIENCE": AUDIENCE,
        "TRUSTED_CF_OPERATOR": "true",
    }
    for name, value in settings.items():
        monkeypatch.setenv("ORDIVON_GATEWAY_" + name, value)
    return owner, assertion("other"), verifier, principal


@pytest.mark.parametrize(
    "field,value",
    [
        ("EVENTS_PILOT", "true"),
        ("EVENTS_PILOT_BEARER_FILE", "unrelated"),
        ("EVENTS_CF_PRINCIPAL", ""),
        ("EVENTS_CF_PRINCIPAL", "principal:local-service:harness"),
        ("PUBLIC_ORIGIN", ""),
        ("TRUST_CF_ACCESS", "false"),
        ("CF_ACCESS_ISSUER", ""),
        ("CF_ACCESS_AUDIENCE", ""),
        ("AUTHZEN_BEARER_TOKEN_FILE", ""),
        ("EVENTS_PILOT_PG_PORT", ""),
        ("EVENTS_PILOT_CALLBACK_HOST", "receiver.invalid"),
        ("EVENTS_PILOT_PG_SCHEMA", "public"),
    ],
)
def test_shared_config_denies_mixed_or_incomplete(shared, monkeypatch, field, value):
    assert event_pilot_from_env() is not None
    monkeypatch.setenv("ORDIVON_GATEWAY_" + field, value)
    with pytest.raises(RuntimeError):
        event_pilot_from_env()


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
def test_shared_console_binding(tmp_path, monkeypatch, shared, mode, host_reads, caplog):
    caplog.set_level("INFO", logger="ordivon_gateway.transport.mcp_events.catalog")
    from ordivon_gateway.transport import wake_transport

    owner, other, verifier, principal = shared
    policy = SourceAuthZenStub()
    receiver = Receiver()
    seen = []
    peer = HostStatusOwner()
    peer.responses = host_reads
    apps = []

    @asynccontextmanager
    async def isolated_worker(bridge, database, directory):
        assert database == (str(tmp_path), 5432, "isolated", "fresh") and directory == tmp_path
        seen.append(bridge)

        async def post(url, body, headers):
            assert url == "https://connectors.api.openai.com/events/test"
            return await receiver("https://receiver.example.com/events/test", body, headers)

        async def still_ready():
            return None

        bridge._post = post
        bridge.transport_qualified(still_ready)
        yield

    monkeypatch.setattr(wake_transport, "worker", isolated_worker)
    monkeypatch.setattr(mcp_server.McpOwnerCaller, "from_env", lambda: peer)
    monkeypatch.setattr(mcp_server, "_access_verifier_from_env", lambda: verifier)
    monkeypatch.setattr(mcp_server, "_capability_authorizer_from_env", lambda: policy)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: apps.append(app))
    mcp_server.main()
    url = "https://connectors.api.openai.com/events/test"
    sub = SUB | {"delivery": SUB["delivery"] | {"url": url}}
    stop = UNSUB | {"delivery": UNSUB["delivery"] | {"url": url}}

    async def verify():
        server = uvicorn.Server(uvicorn.Config(apps[0], log_level="error"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        await asyncio.sleep(0.01)
                assert len(seen) == 1
                wire = []

                async def record(resp):
                    if "application/json" in resp.headers.get("content-type", ""):
                        await resp.aread()
                        if resp.content:
                            wire.append(resp.json())

                async with httpx2.AsyncClient(
                    trust_env=False, event_hooks={"response": [record]}
                ) as http:
                    assert (
                        await http.post(
                            endpoint, json={"jsonrpc": "2.0", "id": 0, "method": "events/list"}
                        )
                    ).status_code == 403
                    for headers, permitted in [
                        ({"cf-access-jwt-assertion": owner}, True),
                        ({"cf-access-jwt-assertion": other}, False),
                        ({"Authorization": "Bearer " + "L" * 32}, False),
                    ]:
                        wire.clear()
                        http.headers.clear()
                        http.headers.update(headers)
                        async with Client(
                            streamable_http_client(endpoint, http_client=http), mode=mode
                        ) as client:

                            async def rpc(method, params):
                                return await client.session.send_request(
                                    Request[dict, str](method=method, params=params),
                                    TypeAdapter(dict),
                                )

                            if mode != "legacy":
                                wire.append({"result": await client.session.send_discover(mode)})
                            listed = await client.list_tools()
                            expected = json.loads(
                                (Path(__file__).parents[1] / "mcp-surface.json").read_text()
                            )["tools"]
                            assert sorted(t.name for t in listed.tools) == sorted(expected)
                            assert not (await client.call_tool("host.status", {})).is_error
                            caps = next(
                                r["result"]["capabilities"]
                                for r in wire
                                if "capabilities" in r.get("result", {})
                            )
                            assert ("events" in caps) == permitted
                            if not permitted:
                                for method, args in [
                                    ("events/list", {}),
                                    ("events/subscribe", sub),
                                    ("events/unsubscribe", stop),
                                ]:
                                    with pytest.raises(MCPError) as err:
                                        await rpc(method, args)
                                    assert err.value.code == -32003
                                continue
                            assert [
                                d["name"] for d in (await rpc("events/list", {}))["events"]
                            ] == [NAME]
                            with pytest.raises(MCPError) as invalid:
                                await rpc("events/list", {"cursor": "invalid"})
                            assert invalid.value.code == -32602
                            policy.outcome = "DENY"
                            assert (await rpc("events/list", {}))["events"] == []
                            with pytest.raises(MCPError) as err:
                                await rpc("events/subscribe", sub)
                            assert err.value.code == -32003
                            policy.outcome = "ALLOW"
                            with pytest.raises(MCPError):
                                await rpc(
                                    "events/subscribe",
                                    sub | {"arguments": {"topicId": "topic:other"}},
                                )
                            assert not receiver.calls
                            assert (await rpc("events/subscribe", sub))["id"].startswith("sub_")
                            policy.outcome = "DENY"
                            assert await deliver_claim(seen[0], ROW) == "denied"
                            policy.outcome = "ALLOW"
                            assert await deliver_claim(seen[0], ROW) == "accepted"
                            assert await rpc("events/unsubscribe", stop) == {}
                            assert await deliver_claim(seen[0], ROW) == "no_subscription"
                            # An observational provider failure cannot alter successful or error wire.
                            from ordivon_gateway.transport import mcp_events

                            def logger_unavailable(*_args, **_kwargs):
                                raise RuntimeError("synthetic unavailable logger")

                            with monkeypatch.context() as fault:
                                fault.setattr(mcp_events._catalog_log, "info", logger_unavailable)
                                assert [
                                    x["name"] for x in (await rpc("events/list", {}))["events"]
                                ] == [NAME]
                                with pytest.raises(MCPError) as invalid:
                                    await rpc("events/list", {"cursor": "invalid"})
                                assert invalid.value.code == -32602
                    assert len(receiver.calls) == 2
                    assert peer.calls == [("host", "host.status")] * 3
                    calls = [
                        c
                        for c in policy.calls
                        if c["requested_capability"] == "gateway.attention-events"
                    ]
                    assert len(calls) == 8
                    capture = [
                        r.getMessage()
                        for r in caplog.records
                        if r.name == "ordivon_gateway.transport.mcp_events.catalog"
                    ]
                    from re import fullmatch

                    assert capture and all(
                        fullmatch(
                            r"mcp_events phase=(initialize|server/discover|events/list(?::unbound|:invalid_shape)?) count=(0|1|not-returned)",
                            msg,
                        )
                        for msg in capture
                    )
                    phase = "initialize" if mode == "legacy" else "server/discover"
                    assert f"mcp_events phase={phase} count=0" in capture
                    assert f"mcp_events phase={phase} count=1" in capture
                    assert "mcp_events phase=events/list count=1" in capture
                    assert "mcp_events phase=events/list count=0" in capture
                    assert "mcp_events phase=events/list:unbound count=not-returned" in capture
                    assert (
                        "mcp_events phase=events/list:invalid_shape count=not-returned" in capture
                    )
                    assert all(
                        c["principal_id"] == principal and c["requested_resource"]["id"] == TOPIC
                        for c in calls
                    )
            finally:
                server.should_exit = True
                await task

    asyncio.run(verify())


@pytest.mark.parametrize("socket_directory_present", [True, False])
def test_shared_gateway_remains_readable_when_private_wake_database_is_down(
    tmp_path, monkeypatch, shared, host_reads, socket_directory_present
):
    from ordivon_gateway.security import entrypoint
    from ordivon_gateway.transport import mcp_events

    socket_root = tmp_path / "system-runtime"
    socket_root.mkdir(mode=0o700)
    socket_dir = socket_root / "dedicated-pg"
    if socket_directory_present:
        socket_dir.mkdir(mode=0o700)
    native_lstat = Path.lstat

    def lstat(path):
        metadata = native_lstat(path)
        if path == socket_root:
            return os.stat_result(metadata[:4] + (0,) + metadata[5:])
        return metadata

    # Model only the service UID-independent owner of /run. The private
    # PostgreSQL directory and the worker's socket connect stay real.
    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(entrypoint, "_EVENTS_COLD_PG_ROOT", socket_root, raising=False)
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_PILOT_PG_SOCKET", str(socket_dir))
    owner, _, verifier, _ = shared
    peer = HostStatusOwner()
    peer.responses = host_reads
    policy = SourceAuthZenStub()
    apps, callbacks = [], []
    bridge_class = mcp_events.EventBridge

    def capture_bridge(*args, **kwargs):
        bridge = bridge_class(*args, **kwargs)

        async def post(url, body, headers):
            callbacks.append((url, body, headers))
            raise AssertionError("unavailable transport must not start a signed challenge")

        bridge._post = post
        return bridge

    # Only the ordinary Owner/PDP and callback destination are fixtures. The
    # worker's real socket connect must fail against an empty directory.
    assert not (socket_dir / ".s.PGSQL.5432").exists()
    monkeypatch.setattr(mcp_events, "EventBridge", capture_bridge)
    monkeypatch.setattr(mcp_server.McpOwnerCaller, "from_env", lambda: peer)
    monkeypatch.setattr(mcp_server, "_access_verifier_from_env", lambda: verifier)
    monkeypatch.setattr(mcp_server, "_capability_authorizer_from_env", lambda: policy)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: apps.append(app))
    mcp_server.main()

    class TestServer(uvicorn.Server):
        async def startup(self, sockets=None):
            try:
                await super().startup(sockets=sockets)
            except SystemExit as exc:
                raise RuntimeError("private wake PostgreSQL blocked ordinary Gateway") from exc

    async def verify():
        server = TestServer(uvicorn.Config(apps[0], log_level="error"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            endpoint = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(8):
                    while not server.started:
                        assert not task.done(), "private wake PostgreSQL blocked ordinary Gateway"
                        await asyncio.sleep(0.01)
                async with httpx2.AsyncClient(
                    headers={"cf-access-jwt-assertion": owner}, trust_env=False
                ) as http:
                    async with Client(
                        streamable_http_client(endpoint, http_client=http), mode="2026-07-28"
                    ) as client:
                        assert len((await client.list_tools()).tools) == 43
                        assert not (await client.call_tool("host.status", {})).is_error

                        async def rpc(method, params):
                            return await client.session.send_request(
                                Request[dict, str](method=method, params=params),
                                TypeAdapter(dict),
                            )

                        url = "https://connectors.api.openai.com/events/test"
                        assert [e["name"] for e in (await rpc("events/list", {}))["events"]] == [
                            NAME
                        ]
                        with pytest.raises(MCPError) as error:
                            await rpc(
                                "events/subscribe",
                                SUB | {"delivery": SUB["delivery"] | {"url": url}},
                            )
                        assert error.value.error.data["reason"] == "event_transport_not_ready"
                        assert not callbacks and not (tmp_path / "subscriptions.bin").exists()
                        await rpc(
                            "events/unsubscribe",
                            UNSUB | {"delivery": UNSUB["delivery"] | {"url": url}},
                        )
            finally:
                server.should_exit = True
                await task

    asyncio.run(verify())


@pytest.mark.parametrize(
    "kind",
    ["dangling", "file", "writable_ancestor", "outside", "malformed", "noncanonical", "dotdot"],
)
def test_missing_events_pg_directory_needs_an_owned_runtime_ancestor(
    tmp_path, monkeypatch, shared, kind
):
    from ordivon_gateway.security import entrypoint

    root = tmp_path / "system-runtime"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(entrypoint, "_EVENTS_COLD_PG_ROOT", root, raising=False)
    directory = root / "dedicated-pg"
    if kind == "dangling":
        directory.symlink_to(root / "missing", target_is_directory=True)
    elif kind == "file":
        directory.touch()
    elif kind == "writable_ancestor":
        directory.mkdir(mode=0o777)
        directory.chmod(0o777)
        directory = directory / "absent"
    elif kind == "outside":
        directory = tmp_path / "not-anchored"
    elif kind == "malformed":
        directory = Path("relative/socket")
    configured = str(directory)
    if kind == "noncanonical":
        configured = str(root) + "//absent"
    elif kind == "dotdot":
        configured = str(root / ".." / "absent")
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_PILOT_PG_SOCKET", configured)
    with pytest.raises(RuntimeError, match="Pilot requires explicit socket"):
        event_pilot_from_env()


def test_missing_events_pg_directory_requires_root_owned_runtime_anchor(tmp_path, monkeypatch):
    from ordivon_gateway.security import entrypoint

    root = tmp_path / "system-runtime"
    root.mkdir(mode=0o700)
    service_dir = root / "dedicated-pg"
    service_dir.mkdir(mode=0o700)
    service_uid = 61184
    root_uid = service_uid
    native_lstat = Path.lstat

    def lstat(path):
        metadata = native_lstat(path)
        owner = root_uid if path == root else service_uid
        return os.stat_result(metadata[:4] + (owner,) + metadata[5:])

    monkeypatch.setattr(entrypoint, "_EVENTS_COLD_PG_ROOT", root)
    monkeypatch.setattr(os, "geteuid", lambda: service_uid)
    monkeypatch.setattr(Path, "lstat", lstat)
    missing = str(service_dir / "absent")
    assert not entrypoint._events_pg_directory(missing)
    root_uid = 0
    assert entrypoint._events_pg_directory(missing)


def test_shared_events_selects_only_fixed_runtime_wake_owner(tmp_path, monkeypatch, shared):
    for name in ("SOCKET", "PORT", "DATABASE", "SCHEMA"):
        monkeypatch.delenv("ORDIVON_GATEWAY_EVENTS_PILOT_PG_" + name)
    credential = private(tmp_path / "runtime-wake-owner", b"W" * 32)
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_PILOT_WAKE_OWNER_BEARER_FILE", credential)
    config = event_pilot_from_env()
    assert config is not None
    assert config.database is None
    assert config.wake_owner.socket == Path("/run/ordivon-runtime-wake-owner/wake.sock")
    assert "W" * 32 not in repr(config)


def test_shared_events_rejects_ambiguous_wake_backends(tmp_path, monkeypatch, shared):
    credential = private(tmp_path / "runtime-wake-owner", b"W" * 32)
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_PILOT_WAKE_OWNER_BEARER_FILE", credential)
    with pytest.raises(RuntimeError, match="Choose one private event transport"):
        event_pilot_from_env()
