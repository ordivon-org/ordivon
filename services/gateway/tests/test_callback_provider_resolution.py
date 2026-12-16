"""Gateway transport admission reads exactly one fresh owner-bound resolver frame."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import httpcore2
import pytest
from cryptography.fernet import Fernet
from mcp import MCPError

from ordivon_gateway.security import IngressIdentity
from ordivon_gateway.transport import mcp_events as ev
from ordivon_gateway.transport import webhook as wh

HOST = "connectors.api.openai.com"
V4_FIRST = "93.184.216.34"
V4_NEXT = "93.184.216.35"
V6 = "2600::1"


def provider_frame(transport: Path) -> dict:
    fs = transport.stat()
    return {
        "v": 1,
        "host": HOST,
        "family": "ipv4-only",
        "generation": "a" * 64,
        "transport": {"device": fs.st_dev, "inode": fs.st_ino},
        "ipv4": [V4_FIRST, V4_NEXT],
        "ipv6": [V6],
        "validThroughMonotonicNs": time.monotonic_ns() + 3_000_000_000,
    }


@pytest.mark.skipif(
    not hasattr(socket, "SO_PEERCRED"), reason="production callback admission is Linux Unix-only"
)
@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "absent-resolver",
        "wrong-unix-owner",
        "wrong-version-bool",
        "wrong-tenant-host",
        "wrong-family",
        "empty-v4",
        "private-ipv4",
        "private-ipv6",
        "wrong-inode",
        "rotated-transport-inode",
        "missing-peer-credentials",
        "epoch-schema",
        "wrong-epoch-valid-hex",
        "missing-stamp",
        "writable-stamp",
        "not-readonly-mounted",
        "stamp-wrong-resolver-inode",
        "stamp-replaced-after-frame",
        "stamp-replaced-before-native-dial",
        "expired-before-native-dial",
        "stale",
        "excessive-lifetime",
        "duplicated-key",
        "second-frame",
        "truncated-frame",
        "held-open-after-frame",
        "oversized",
    ],
)
def test_provider_gate_uses_one_bound_fresh_read_only_reply(tmp_path, monkeypatch, fault):
    async def run():
        # In regular Linux CI the two real Unix endpoints belong to the test runner.
        # Keep real inode and peer comparison; vary only the expected owner UID.
        monkeypatch.setattr(
            wh,
            "_PROVIDER_SOCKET_UID",
            os.geteuid() + (1 if fault == "wrong-unix-owner" else 0),
            raising=False,
        )
        monkeypatch.setattr(
            wh,
            "_provider_descriptor_is_read_only",
            lambda _fd: fault != "not-readonly-mounted",
            raising=False,
        )
        transport_s, resolver_s = tmp_path / "connect.sock", tmp_path / "resolve.sock"
        stamp = tmp_path / "generation.json"
        observed = {"pool": 0, "hostDNS": 0, "resolver": 0}
        reads = []
        called = set()
        replacement = None
        actual_resolution = b""
        native_effects = []
        held_connections = []
        peer_transport = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        peer_transport.bind(str(transport_s))

        async def resolver(reader, writer):
            nonlocal replacement
            task = asyncio.current_task()
            called.add(task)
            observed["resolver"] += 1
            try:
                response = provider_frame(transport_s)
                if fault == "expired-before-native-dial":
                    response["validThroughMonotonicNs"] = time.monotonic_ns() + 100_000_000
                elif fault == "wrong-version-bool":
                    response["v"] = True
                elif fault == "wrong-tenant-host":
                    response["host"] = "outside.invalid"
                elif fault == "wrong-family":
                    response["family"] = "ipv6-only"
                elif fault == "empty-v4":
                    response["ipv4"] = []
                elif fault == "private-ipv4":
                    response["ipv4"] = [V4_FIRST, "127.0.0.1"]
                elif fault == "private-ipv6":
                    response["ipv6"] = [V6, "fc00::1"]
                elif fault == "wrong-inode":
                    response["transport"]["inode"] += 1
                elif fault == "rotated-transport-inode":
                    transport_s.unlink()
                    replacement = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    replacement.bind(str(transport_s))
                elif fault == "wrong-epoch-valid-hex":
                    response["generation"] = "b" * 64
                elif fault == "epoch-schema":
                    response["generation"] = "not-a-generation"
                elif fault == "stale":
                    response["validThroughMonotonicNs"] = time.monotonic_ns() - 1
                elif fault == "excessive-lifetime":
                    response["validThroughMonotonicNs"] = time.monotonic_ns() + 9_000_000_000
                encoded = json.dumps(response).encode()
                if fault == "duplicated-key":
                    encoded = b'{"v":1,' + encoded[1:]
                elif fault == "second-frame":
                    encoded += b"\n" + encoded
                elif fault == "oversized":
                    encoded = b" " * 9_000 + encoded
                writer.write(encoded + (b"\n" if fault != "truncated-frame" else b""))
                with suppress(ConnectionError):
                    await writer.drain()
                    if fault == "stamp-replaced-after-frame":
                        unchanged_bytes = stamp.read_bytes()
                        temp_stamp = stamp.with_suffix(".replacement")
                        temp_stamp.write_bytes(unchanged_bytes)
                        temp_stamp.chmod(0o444)
                        temp_stamp.replace(stamp)
                    if fault != "held-open-after-frame":
                        writer.write_eof()
                    reads.append(await reader.read())
            except BrokenPipeError:
                pass
            finally:
                writer.close()
                with suppress(ConnectionError):
                    await writer.wait_closed()

        async def local_dns(*_args, **_kwargs):
            observed["hostDNS"] += 1
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (V4_FIRST, 443))]

        class Callback:
            status = 200

            async def aiter_stream(self):
                data = json.loads(actual_resolution)
                yield json.dumps({"challenge": data["challenge"]}).encode()

        class Pool:
            def __init__(self, *, proxy, uds, retries):
                observed["pool"] += 1
                assert proxy.url == httpcore2.URL("http://localhost")
                assert uds == str(transport_s) and retries == 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            @asynccontextmanager
            async def stream(self, method, peer, *, headers, content, extensions):
                nonlocal actual_resolution
                assert method == "POST" and peer.origin.host == V4_FIRST.encode()
                assert headers["Host"] == HOST and extensions["sni_hostname"] == HOST
                if fault == "expired-before-native-dial":
                    await asyncio.sleep(0.2)
                elif fault == "stamp-replaced-before-native-dial":
                    new_stamp = stamp.with_suffix(".second")
                    new_stamp.write_bytes(stamp.read_bytes())
                    new_stamp.chmod(0o444)
                    new_stamp.replace(stamp)
                if trace := extensions.get("trace"):
                    await trace("connection.connect_unix_socket.started", {"private": object()})
                    held_connections.append(True)
                native_effects.append(True)
                data = json.loads(content)
                assert data["type"] == "verification" and "webhook-signature" in headers
                actual_resolution = content
                yield Callback()

        if fault == "missing-peer-credentials":
            native_open = asyncio.open_unix_connection

            async def strip_kernel_witness(*args, **kwargs):
                reader, writer = await native_open(*args, **kwargs)
                extra = writer.get_extra_info
                monkeypatch.setattr(
                    writer, "get_extra_info", lambda name: None if name == "socket" else extra(name)
                )
                return reader, writer

            monkeypatch.setattr(asyncio, "open_unix_connection", strip_kernel_witness)

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", local_dns)
        monkeypatch.setattr(httpcore2, "AsyncConnectionPool", Pool)
        state = tmp_path / "subscriptions.bin"
        bridge = ev.EventBridge(
            state, Fernet.generate_key(), HOST, callback_proxy_socket=transport_s
        )
        # This fixture exercises the native callback, not a durable PG worker.
        admission = bridge._require_transport()
        owner = IngressIdentity("test-only-callback-provider", "https://issuer.example.invalid")
        spec = ev.Subscribe.model_validate(
            {
                "name": ev.NAME,
                "arguments": {"topicId": ev.TOPIC},
                "delivery": {
                    "mode": "webhook",
                    "url": "https://" + HOST + "/fixture",
                    "secret": "whsec_" + base64.b64encode(b"a" * 32).decode(),
                },
            }
        )
        sid = ev._sub_id(owner, spec.delivery.url)
        server = (
            None
            if fault == "absent-resolver"
            else await asyncio.start_unix_server(resolver, str(resolver_s))
        )
        if server is not None and fault != "missing-stamp":
            transport_actual, resolver_actual = transport_s.stat(), resolver_s.stat()
            descriptor = {
                "v": 1,
                "host": HOST,
                "generation": "a" * 64,
                "transport": {"device": transport_actual.st_dev, "inode": transport_actual.st_ino},
                "resolver": {
                    "device": resolver_actual.st_dev,
                    "inode": resolver_actual.st_ino
                    + (1 if fault == "stamp-wrong-resolver-inode" else 0),
                },
            }
            stamp.write_text(json.dumps(descriptor) + "\n")
            stamp.chmod(0o644 if fault == "writable-stamp" else 0o444)
        started = time.monotonic()
        try:
            if fault == "none":
                got = await bridge._subscribe(owner, sid, spec, None, admission)
                assert got["id"] == sid and state.is_file()
                assert observed == {"hostDNS": 0, "pool": 1, "resolver": 1}
                assert native_effects == held_connections == [True]
            else:
                with pytest.raises(MCPError) as exc:
                    await bridge._subscribe(owner, sid, spec, None, admission)
                assert exc.value.error.code == -32015 and not state.exists()
                assert observed["hostDNS"] == 0 and not native_effects
                if fault in ("expired-before-native-dial", "stamp-replaced-before-native-dial"):
                    assert observed["pool"] == 1 and not held_connections
                else:
                    assert observed["pool"] == 0
                if fault == "held-open-after-frame":
                    assert exc.value.error.data["reason"] == "timeout"
                    assert 4.9 <= time.monotonic() - started < 8
        finally:
            peer_transport.close()
            if replacement is not None:
                replacement.close()
            if server is not None:
                server.close()
                await server.wait_closed()
            if called:
                await asyncio.gather(*called)
            assert all(not r for r in reads)
            if fault == "none":
                assert reads == [b""]

    asyncio.run(run())
