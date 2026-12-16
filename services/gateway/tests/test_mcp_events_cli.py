"""Invoke the installed console script over TCP, using only temporary loopback credentials."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPSServer
from pathlib import Path

import httpx2
import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp_types import Request
from pydantic import TypeAdapter
from test_mcp_events import NAME, SUB, TOPIC, UNSUB

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="single-writer Linux pilot")


def private(path: Path, body: bytes) -> str:
    path.write_bytes(body)
    path.chmod(0o600)
    return str(path)


def pdp_files(root: Path):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "Test PDP")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=5))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    return (
        private(root / "cert.pem", cert.public_bytes(pem)),
        private(
            root / "server.pem",
            key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        ),
    )


def test_real_command_with_local_https_authorizer(tmp_path):
    observed = []

    class Policy(BaseHTTPRequestHandler):
        def do_POST(self):
            obj = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            identity = obj["subject"]["id"]
            action = obj["action"]["properties"]["gatewayTool"]
            assert identity == "principal:local-service:events-pilot"
            assert self.headers["Authorization"] == "Bearer " + "P" * 32
            assert obj["action"]["name"] == "gateway.attention-events"
            assert obj["resource"]["id"] == TOPIC
            observed.append(action)
            # Only discovery and stop permitted. No callback, DNS or external traffic.
            result = json.dumps(
                {"decision": action in ("events/list", "events/unsubscribe")}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.send_header("X-Request-ID", self.headers["X-Request-ID"])
            self.end_headers()
            self.wfile.write(result)

        def log_message(self, *args):
            pass

    async def run(env):
        proc = await asyncio.create_subprocess_exec(
            str(Path(sys.executable).with_name("ordivon-gateway")),
            cwd=tmp_path,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            async with asyncio.timeout(12):
                while True:
                    line = await proc.stdout.readline()
                    assert line, "gateway exited before binding"
                    if found := re.search(rb"Uvicorn running on (http://127\.0\.0\.1:\d+)", line):
                        url = found.group(1).decode() + "/mcp"
                        break
                async with httpx2.AsyncClient(trust_env=False) as http:
                    blocked = await http.post(
                        url, json={"jsonrpc": "2.0", "id": 1, "method": "events/list"}
                    )
                    assert blocked.status_code == 403
                    http.headers["Authorization"] = "Bearer " + "L" * 32
                    for mode in ("legacy", "2026-07-28"):
                        async with Client(
                            streamable_http_client(url, http_client=http), mode=mode
                        ) as client:

                            async def rpc(method, params):
                                return await client.session.send_request(
                                    Request[dict, str](method=method, params=params),
                                    TypeAdapter(dict),
                                )

                            assert not (await client.list_tools()).tools
                            desc = await rpc("events/list", {})
                            assert [e["name"] for e in desc["events"]] == [NAME]
                            with pytest.raises(MCPError) as err:
                                await rpc(
                                    "events/subscribe",
                                    SUB
                                    | {
                                        "delivery": SUB["delivery"]
                                        | {"url": "https://receiver.example.invalid/events"}
                                    },
                                )
                            assert err.value.code == -32003
                            await rpc(
                                "events/unsubscribe",
                                UNSUB
                                | {
                                    "delivery": UNSUB["delivery"]
                                    | {"url": "https://receiver.example.invalid/events"}
                                },
                            )
        finally:
            if proc.returncode is None:
                proc.terminate()
            await asyncio.wait_for(proc.wait(), 5)

    cert, key = pdp_files(tmp_path)
    with ThreadingHTTPSServer(("127.0.0.1", 0), Policy, certfile=cert, keyfile=key) as pdp:
        thread = threading.Thread(target=pdp.serve_forever, daemon=True)
        thread.start()
        config = {
            # The isolated pilot must not load general-purpose owner configurations.
            "WINDOWS_RUNTIME_URL": "https://owner.example.invalid/mcp",
            "WINDOWS_RUNTIME_MCP_MODE": "unsupported-in-ordinary-Gateway",
            "TRANSPORT": "streamable-http",
            "HOST": "127.0.0.1",
            "PORT": "0",
            "EVENTS_PILOT_BEARER_FILE": private(tmp_path / "local", b"L" * 32),
            "AUTHZEN_EVALUATION_ENDPOINT": f"https://127.0.0.1:{pdp.server_port}/access/v1/evaluation",
            "AUTHZEN_BEARER_TOKEN_FILE": private(tmp_path / "pdp", b"P" * 32),
            "EVENTS_PILOT": "true",
            "EVENTS_PILOT_DIR": str(tmp_path),
            "EVENTS_PILOT_KEY_FILE": private(tmp_path / "pilot.key", Fernet.generate_key()),
            "EVENTS_PILOT_CALLBACK_HOST": "receiver.example.invalid",
        }
        env = {"REQUESTS_CA_BUNDLE": cert, **{"ORDIVON_GATEWAY_" + k: v for k, v in config.items()}}
        try:
            asyncio.run(run(env))
        finally:
            pdp.shutdown()
            thread.join()
    assert observed == ["events/list", "events/subscribe", "events/unsubscribe"] * 2
    assert not (tmp_path / "subscriptions.bin").exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("EVENTS_PILOT_DIR", ""),
        ("EVENTS_PILOT_KEY_FILE", ""),
        ("EVENTS_PILOT_CALLBACK_HOST", "localhost"),
        ("EVENTS_PILOT_BEARER_FILE", ""),
        ("PUBLIC_ORIGIN", "https://gateway.invalid"),
        ("AUTHZEN_EVALUATION_ENDPOINT", "https://pdp.example.invalid/test"),
        ("TRUST_CF_ACCESS", "true"),
        ("HOST", "0.0.0.0"),
        ("TRANSPORT", "stdio"),
    ],
)
def test_pilot_configuration_fails_closed(tmp_path, monkeypatch, field, value):
    from ordivon_gateway.security import event_pilot_from_env

    settings = {
        "EVENTS_PILOT": "true",
        "EVENTS_PILOT_DIR": str(tmp_path),
        "EVENTS_PILOT_KEY_FILE": private(tmp_path / "pilot.key", Fernet.generate_key()),
        "EVENTS_PILOT_CALLBACK_HOST": "receiver.example.invalid",
        "AUTHZEN_EVALUATION_ENDPOINT": "https://127.0.0.1:9999/test",
        "EVENTS_PILOT_BEARER_FILE": private(tmp_path / "local", b"L" * 32),
        "AUTHZEN_BEARER_TOKEN_FILE": private(tmp_path / "pdp", b"P" * 32),
        "HOST": "127.0.0.1",
        "TRANSPORT": "streamable-http",
    }
    for name, item in (settings | {field: value}).items():
        monkeypatch.setenv("ORDIVON_GATEWAY_" + name, item)
    with pytest.raises(RuntimeError):
        event_pilot_from_env()
    monkeypatch.delenv("ORDIVON_GATEWAY_EVENTS_PILOT")
    assert event_pilot_from_env() is None


@pytest.mark.parametrize(
    "bad",
    [
        {"LOCAL_BEARER_TOKEN_FILE": "harness"},
        {"EVENTS_PILOT_BEARER_FILE": ""},
        {"EVENTS_PILOT_PG_PORT": "0"},
        {"EVENTS_PILOT_PG_SOCKET": "localhost"},
        {"EVENTS_PILOT_PG_SCHEMA": "public"},
        {"EVENTS_PILOT_PG_SCHEMA": "pg_temp"},
        {"EVENTS_PILOT_PG_SCHEMA": "fresh,public"},
        {"EVENTS_PILOT_PG_DATABASE": "db user=postgres"},
        {"EVENTS_PILOT_CALLBACK_HOST": "connectors.api.openai.com.other.com"},
        {"PGHOSTADDR": "127.0.0.1"},
        {"PGSERVICE": "not-the-pilot"},
    ],
)
def test_only_explicit_private_pg_and_single_receiver(monkeypatch, tmp_path, bad):
    import os

    from ordivon_gateway.security import event_pilot_from_env

    for name in os.environ.copy():
        if name.startswith("PG"):
            monkeypatch.delenv(name)
    settings = {
        "EVENTS_PILOT": "true",
        "EVENTS_PILOT_DIR": str(tmp_path),
        "EVENTS_PILOT_KEY_FILE": private(tmp_path / "pilot.key", Fernet.generate_key()),
        "EVENTS_PILOT_CALLBACK_HOST": "connectors.api.openai.com",
        "AUTHZEN_EVALUATION_ENDPOINT": "https://127.0.0.1:9999/test",
        "EVENTS_PILOT_BEARER_FILE": private(tmp_path / "local", b"L" * 32),
        "AUTHZEN_BEARER_TOKEN_FILE": private(tmp_path / "pdp", b"P" * 32),
        "HOST": "127.0.0.1",
        "TRANSPORT": "streamable-http",
        "EVENTS_PILOT_PG_SOCKET": str(tmp_path),
        "EVENTS_PILOT_PG_PORT": "5432",
        "EVENTS_PILOT_PG_DATABASE": "pilot",
        "EVENTS_PILOT_PG_SCHEMA": "fresh",
    }
    for name, value in settings.items():
        monkeypatch.setenv("ORDIVON_GATEWAY_" + name, value)
    assert event_pilot_from_env() is not None
    private(tmp_path / "local", b"P" * 32)
    with pytest.raises(RuntimeError):
        event_pilot_from_env()
    private(tmp_path / "local", b"L" * 32)
    for name, value in bad.items():
        monkeypatch.setenv(name if name.startswith("PG") else "ORDIVON_GATEWAY_" + name, value)
    with pytest.raises(RuntimeError):
        event_pilot_from_env()


# The launch contract is a single fixed Network-v2 endpoint, not a URL.
_CALLBACK_SOCKET_ENV = "ORDIVON_GATEWAY_EVENTS_CALLBACK_PROXY_SOCKET"
_CALLBACK_SOCKET = "/run/ordivon-gateway-callback/connect.sock"


@pytest.fixture
def shared_callback_config(tmp_path, monkeypatch):
    import os

    for name in tuple(os.environ):
        if name.startswith(("ORDIVON_GATEWAY_", "PG")):
            monkeypatch.delenv(name)
    values = {
        "EVENTS_ON_INGRESS": "true",
        "TRUST_CF_ACCESS": "true",
        "CF_ACCESS_ISSUER": "https://issuer.example.invalid",
        "CF_ACCESS_AUDIENCE": "synthetic-gateway-audience",
        "EVENTS_CF_PRINCIPAL": "principal:cf-access:" + "a" * 64,
        "PUBLIC_ORIGIN": "https://gateway.example.invalid",
        "TRANSPORT": "streamable-http",
        "HOST": "127.0.0.1",
        "EVENTS_PILOT_DIR": str(tmp_path),
        "EVENTS_PILOT_KEY_FILE": private(tmp_path / "pilot.key", Fernet.generate_key()),
        "EVENTS_PILOT_CALLBACK_HOST": "connectors.api.openai.com",
        "AUTHZEN_EVALUATION_ENDPOINT": "https://127.0.0.1:9999/test",
        "AUTHZEN_BEARER_TOKEN_FILE": private(tmp_path / "pdp", b"P" * 32),
        "EVENTS_PILOT_PG_SOCKET": str(tmp_path),
        "EVENTS_PILOT_PG_PORT": "5432",
        "EVENTS_PILOT_PG_DATABASE": "pilot",
        "EVENTS_PILOT_PG_SCHEMA": "gateway_wake",
    }
    for label, value in values.items():
        monkeypatch.setenv("ORDIVON_GATEWAY_" + label, value)


def test_callback_socket_unselected_and_off_are_independent(shared_callback_config, monkeypatch):
    from ordivon_gateway.security import event_pilot_from_env

    config = event_pilot_from_env()
    assert config is not None and config.callback_proxy_socket is None
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_ON_INGRESS", "false")
    monkeypatch.setenv(_CALLBACK_SOCKET_ENV, "http://unrelated.invalid:81")
    assert event_pilot_from_env() is None


@pytest.mark.parametrize(
    "inadmissible",
    [
        "http://localhost:8888",
        "/tmp/alternate.sock",
        "relative.sock",
        "/run/ordivon-gateway-callback/../ordivon-gateway-callback/connect.sock",
        _CALLBACK_SOCKET + " ",
    ],
)
def test_callback_socket_only_accepts_fixed_native_consumer_mount(
    shared_callback_config, monkeypatch, inadmissible
):
    from ordivon_gateway.security import event_pilot_from_env

    monkeypatch.setenv(_CALLBACK_SOCKET_ENV, inadmissible)
    with pytest.raises(RuntimeError, match="Callback proxy requires the private Network-v2 socket"):
        event_pilot_from_env()


def test_callback_socket_never_enables_old_bearer_pilot(
    shared_callback_config, tmp_path, monkeypatch
):
    from ordivon_gateway.security import event_pilot_from_env

    for name in ("EVENTS_CF_PRINCIPAL", "PUBLIC_ORIGIN", "TRUST_CF_ACCESS"):
        monkeypatch.delenv("ORDIVON_GATEWAY_" + name)
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_ON_INGRESS", "false")
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_PILOT", "true")
    monkeypatch.setenv("ORDIVON_GATEWAY_EVENTS_PILOT_CALLBACK_HOST", "receiver.example.invalid")
    monkeypatch.setenv(
        "ORDIVON_GATEWAY_EVENTS_PILOT_BEARER_FILE",
        private(tmp_path / "local", b"L" * 32),
    )
    assert event_pilot_from_env() is not None
    monkeypatch.setenv(_CALLBACK_SOCKET_ENV, _CALLBACK_SOCKET)
    with pytest.raises(RuntimeError, match="Callback proxy requires the private Network-v2 socket"):
        event_pilot_from_env()


def test_callback_socket_selected_launcher_does_not_probe_socket(
    shared_callback_config, monkeypatch
):
    from ordivon_gateway import mcp_server
    from ordivon_gateway.security import event_pilot_from_env
    from ordivon_gateway.transport import mcp_events

    monkeypatch.setenv(_CALLBACK_SOCKET_ENV, _CALLBACK_SOCKET)
    want = Path(_CALLBACK_SOCKET)
    captured, running = [], []
    real_bridge = mcp_events.EventBridge

    def make_bridge(*args, **kwargs):
        captured.append(kwargs.get("callback_proxy_socket"))
        return real_bridge(*args, **kwargs)

    def never_probe():
        raise AssertionError("startup may not probe or require the optional Network socket")

    orig_stat = Path.stat

    def stat(path, *args, **kwargs):
        if path == want:
            never_probe()
        return orig_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(mcp_events, "EventBridge", make_bridge)
    monkeypatch.setattr(mcp_server.uvicorn, "run", lambda app, **kw: running.append((app, kw)))
    assert event_pilot_from_env().callback_proxy_socket == want
    mcp_server.main()
    assert captured == [want] and len(running) == 1 and running[0][1]["host"] == "127.0.0.1"
