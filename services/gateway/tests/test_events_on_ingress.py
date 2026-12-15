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

        bridge._post = post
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
