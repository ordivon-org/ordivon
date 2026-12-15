"""Real SDK -> loopback /mcp with a test-only policy and webhook receiver."""

import asyncio
import base64
import hashlib
import hmac
import json
import socket
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx2
import pytest
import uvicorn
from cryptography.fernet import Fernet
from jsonschema import Draft202012Validator
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp_types import Request
from pydantic import TypeAdapter
from test_live_streamable_http_ingress import HostStatusOwner, SourceAuthZenStub

from ordivon_gateway.mcp_server import build_http_app, build_server
from ordivon_gateway.service import GatewayService
from ordivon_gateway.transport.mcp_events import EventBridge, deliver_claim


@asynccontextmanager
async def connect(root, mode, policy, **options):
    token = root / "test-token"
    token.write_text("Z" * 64)
    token.chmod(0o600)
    server = build_server(
        service=GatewayService(HostStatusOwner()),
        require_http_execution_identity=True,
        capability_authorizer=policy,
        **options,
    )
    app = build_http_app(
        server,
        host="127.0.0.1",
        path="/mcp",
        public_origin=None,
        access_verifier=None,
        local_bearer_token_file=str(token),
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        listener = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        serving = asyncio.create_task(listener.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(8):
                while not listener.started:
                    await asyncio.sleep(0.01)
            wire = []

            async def record(resp):
                if "application/json" in resp.headers.get("content-type", ""):
                    await resp.aread()
                    if resp.content:
                        wire.append(resp.json())

            async with httpx2.AsyncClient(
                trust_env=False, event_hooks={"response": [record]}
            ) as http:
                anon = await http.post(
                    url, json={"jsonrpc": "2.0", "id": 0, "method": "events/list"}
                )
                assert anon.status_code == 403
                http.headers["Authorization"] = "Bearer " + "Z" * 64
                async with Client(
                    streamable_http_client(url, http_client=http), mode=mode
                ) as client:
                    if mode != "legacy":
                        wire.append({"result": await client.session.send_discover(mode)})
                    assert bool((await client.list_tools()).tools) == ("events" not in options)

                    async def rpc(method, **params):
                        return await client.session.send_request(
                            Request[dict, str](method=method, params=params), TypeAdapter(dict)
                        )

                    yield (
                        rpc,
                        next(
                            r["result"]["capabilities"]
                            for r in wire
                            if "capabilities" in r.get("result", {})
                        ),
                    )
        finally:
            listener.should_exit = True
            await serving


NAME = "ordivon.attention_required"
TOPIC = "topic:gateway:attention"
URL = "https://receiver.example.com/events/test"
SECRET = "whsec_" + base64.b64encode(b"a" * 32).decode()
FILTER = {"name": NAME, "arguments": {"topicId": TOPIC}}
SUB = {**FILTER, "delivery": {"mode": "webhook", "url": URL, "secret": SECRET}}
UNSUB = {**FILTER, "delivery": {"mode": "webhook", "url": URL}}
ROW = dict(
    runtime_id="runtime.linux",
    job_id="job-abc",
    event_sequence=42,
    event_id="runtime/runtime.linux/job-abc/42",
    topic_id=TOPIC,
    status="failed",
    revision=7,
    timestamp=datetime(2026, 12, 15, 0, 1, 2, tzinfo=UTC),
    lease_token="never-in-event",
)


class Receiver:
    challenge_ok = True
    codes = None

    def __init__(self):
        self.calls = []

    async def __call__(self, url, body, headers):
        event = json.loads(body)
        self.calls.append((event, headers))
        assert url == URL
        assert headers["X-MCP-Subscription-Id"].startswith("sub_")
        key = b"a" * 32
        signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
        assert (
            "v1," + base64.b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()
        ) in headers["webhook-signature"].split()
        if event.get("type") == "verification":
            return 200, json.dumps(
                {"challenge": event["challenge"] if self.challenge_ok else "wrong"}
            ).encode()
        assert headers["webhook-id"] == event["eventId"] == ROW["event_id"]
        assert event["name"] == NAME and event["cursor"] is None
        return (self.codes.pop(0) if self.codes else 204), b""


def build(root, key, post):
    return EventBridge(root / "subscriptions.bin", key, "receiver.example.com", post)


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
def test_events_discovery(tmp_path, mode):
    async def check():
        policy = SourceAuthZenStub()
        receiver = Receiver()
        key = Fernet.generate_key()
        bridge = build(tmp_path, key, receiver)
        async with connect(tmp_path, mode, policy, events=bridge) as (rpc, caps):
            assert "events" in caps
            (desc,) = (await rpc("events/list"))["events"]
            assert desc["name"] == NAME
            assert desc["delivery"] == ["webhook"]
            Draft202012Validator(desc["inputSchema"]).validate(SUB["arguments"])
            policy.outcome = "DENY"
            assert not (await rpc("events/list"))["events"]
            with pytest.raises(MCPError):
                await rpc("events/subscribe", **SUB)
            policy.outcome = "ALLOW"
            for extra in [
                {"name": "other"},
                {"cursor": "unsupported"},
                {"arguments": {"topicId": "topic:other"}},
                {"arguments": {"topicId": TOPIC, "principal": "spoof"}},
                {"delivery": {**SUB["delivery"], "secret": "whsec_AA=="}},
                {"delivery": {**SUB["delivery"], "url": "http://127.0.0.1/"}},
                {"delivery": {**SUB["delivery"], "url": "https://bad.example/"}},
            ]:
                with pytest.raises(MCPError):
                    await rpc("events/subscribe", **(SUB | extra))
            assert not receiver.calls
            receiver.challenge_ok = False
            with pytest.raises(MCPError) as err:
                await rpc("events/subscribe", **SUB)
            assert err.value.code == -32015
            assert err.value.error.data["reason"] == "challenge_failed"
            assert await deliver_claim(bridge, ROW) == "no_subscription"
            receiver.challenge_ok = True
            sub = await rpc("events/subscribe", **SUB)
            assert sub["cursor"] is None and sub["truncated"] is False
            assert sub["id"] == (await rpc("events/subscribe", **SUB))["id"]
            assert len(receiver.calls) == 2
            assert SECRET not in str(policy.calls)
            assert SECRET.encode() not in (tmp_path / "subscriptions.bin").read_bytes()
            for bad in [{"topic_id": "other"}, {"event_sequence": 41}, {"status": "succeeded"}]:
                with pytest.raises(ValueError):
                    await deliver_claim(bridge, ROW | bad)
            policy.outcome = "DENY"
            assert await deliver_claim(bridge, ROW) == "denied"
            assert len(receiver.calls) == 2
            policy.outcome = "ALLOW"
            results = await asyncio.gather(*(deliver_claim(bridge, ROW) for _ in range(5)))
            assert sorted(results) == ["accepted"] + ["duplicate"] * 4
            assert len(receiver.calls) == 3
            payload, headers = receiver.calls[-1]
            assert headers["X-MCP-Subscription-Id"] == sub["id"]
            assert datetime.fromisoformat(payload["timestamp"]) == ROW["timestamp"]
            assert payload["data"] == {
                "runtimeId": "runtime.linux",
                "jobId": "job-abc",
                "eventSequence": 42,
                "topicId": TOPIC,
                "revision": 7,
                "status": "failed",
            }
            Draft202012Validator(desc["payloadSchema"]).validate(payload["data"])
            assert await deliver_claim(bridge, ROW | {"revision": 8}) == "conflict"
        # New server, same encrypted store. Neither a 204 nor duplicate has a business ACK.
        restarted = build(tmp_path, key, receiver)
        async with connect(tmp_path, mode, policy, events=restarted) as (rpc, _):
            assert await deliver_claim(restarted, ROW) == "duplicate"
            for _ in range(2):
                assert not await rpc("events/unsubscribe", **UNSUB)
            assert await deliver_claim(restarted, ROW) == "no_subscription"
            assert len(receiver.calls) == 3

    asyncio.run(check())


@pytest.mark.parametrize(
    ("codes", "result"),
    [([410], "http_410"), ([413], "http_413"), ([302], "http_302"), ([503, 204], "accepted")],
)
def test_delivery_classification(tmp_path, codes, result):
    async def check():
        receiver = Receiver()
        bridge = build(tmp_path, Fernet.generate_key(), receiver)
        async with connect(tmp_path, "legacy", SourceAuthZenStub(), events=bridge) as (rpc, _):
            await rpc("events/subscribe", **SUB)
            receiver.codes = list(codes)
            assert await deliver_claim(bridge, ROW) == result
            assert len(receiver.calls) == 1 + len(codes)
            if len(codes) > 1:
                assert receiver.calls[1][0] == receiver.calls[2][0]
                assert (
                    receiver.calls[1][1]["webhook-signature"]
                    != receiver.calls[2][1]["webhook-signature"]
                )
            if result == "http_410":
                assert await deliver_claim(bridge, ROW) == "no_subscription"

    asyncio.run(check())


def test_off_by_default(tmp_path):
    async def check():
        async with connect(tmp_path, "legacy", SourceAuthZenStub()) as (rpc, caps):
            assert "events" not in caps
            with pytest.raises(MCPError) as err:
                await rpc("events/list")
            assert err.value.code == -32601

    asyncio.run(check())


@pytest.mark.parametrize(
    "forbidden",
    [
        "127.0.0.1",
        "169.254.169.254",
        "10.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "ff02::1",
        "fe80::3",
        "224.0.0.1",
    ],
)
def test_nonpublic_address_never_connects(forbidden, monkeypatch):
    import httpcore2

    from ordivon_gateway.transport.webhook import post_https

    async def check():
        async def resolve(*args, **kwargs):
            return [(0, 0, 0, None, (addr, 443)) for addr in ("93.184.216.34", forbidden)]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpcore2, "AsyncConnectionPool", lambda **kw: pytest.fail("opened"))
        with pytest.raises(ValueError):
            await post_https(URL, b"{}", {})

    asyncio.run(check())


def test_resolves_every_send_and_pins_tls_hostname(monkeypatch):
    import httpcore2

    from ordivon_gateway.transport.webhook import post_https

    observed = []

    class Reply:
        status = 302

        async def aiter_stream(self):
            yield b""

    @asynccontextmanager
    async def inspect(self, method, url, **kw):
        observed.append((url.host, kw["extensions"]["sni_hostname"], kw["headers"]["Host"]))
        yield Reply()

    async def check():
        addresses = iter(["93.184.216.34", "127.0.0.1"])

        async def resolve(*args, **kwargs):
            return [(0, 0, 0, None, (next(addresses), 443))]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpcore2.AsyncConnectionPool, "stream", inspect)
        assert (await post_https(URL, b"{}", {}))[0] == 302
        with pytest.raises(ValueError):
            await post_https(URL, b"{}", {})
        assert observed == [(b"93.184.216.34", "receiver.example.com", "receiver.example.com")]

    asyncio.run(check())


@pytest.mark.parametrize("field", ["event_sequence", "revision"])
@pytest.mark.parametrize("value", [0, -1, 2**53, True, "1"])
def test_reject_nonportable_integer(tmp_path, field, value):
    row = ROW | {field: value}
    row["event_id"] = f"runtime/runtime.linux/job-abc/{row['event_sequence']}"
    with pytest.raises(ValueError):
        asyncio.run(deliver_claim(build(tmp_path, Fernet.generate_key(), Receiver()), row))


def test_scope_rotation_expiry_and_restart(tmp_path):
    from types import SimpleNamespace

    async def check():
        policy = SourceAuthZenStub()
        receiver = Receiver()
        bridge = build(tmp_path, Fernet.generate_key(), receiver)
        async with connect(tmp_path, "legacy", policy, events=bridge) as (rpc, _):
            sub = await rpc("events/subscribe", **SUB)
            other = {
                "ordivon_access_principal": "principal:different",
                "ordivon_access_issuer": "issuer:other",
            }
            ctx = SimpleNamespace(
                request=SimpleNamespace(scope={"state": other}),
                method="events/subscribe",
                request_id=5,
                params=SUB,
            )
            with pytest.raises(MCPError):
                await bridge(ctx, None)
            ctx.params = UNSUB
            ctx.method = "events/unsubscribe"
            assert await bridge(ctx, None) == {}
            assert len(receiver.calls) == 1
            # Same authenticated account and URL rotate in place, without a new challenge.
            key = "whsec_" + base64.b64encode(b"b" * 24).decode()
            renewal = SUB | {"delivery": {**SUB["delivery"], "secret": key}}
            renewed = await rpc("events/subscribe", **renewal)
            assert renewed["id"] == sub["id"]
            assert await deliver_claim(bridge, ROW) == "accepted"
            assert len(receiver.calls) == 2
            payload, headers = receiver.calls[-1]
            body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
            assert headers["webhook-signature"].split() == [
                "v1," + base64.b64encode(hmac.digest(k, signed, "sha256")).decode()
                for k in (b"b" * 24, b"a" * 32)
            ]
            await rpc("events/subscribe", **renewal, ttlMs=5)
            await asyncio.sleep(0.02)
            assert await deliver_claim(bridge, ROW) == "no_subscription"
            assert len(receiver.calls) == 2

    asyncio.run(check())


def test_timeouts_and_private_permissions(tmp_path):
    async def timeout(*args):
        raise TimeoutError

    async def check():
        public = tmp_path / "public"
        public.mkdir()
        public.chmod(0o755)
        with pytest.raises(ValueError):
            build(public, Fernet.generate_key(), timeout)
        bridge = build(tmp_path, Fernet.generate_key(), timeout)
        with pytest.raises(ValueError):
            build_server(events=bridge)
        async with connect(tmp_path, "legacy", SourceAuthZenStub(), events=bridge) as (rpc, _):
            with pytest.raises(MCPError) as err:
                await rpc("events/subscribe", **SUB)
            assert err.value.error.data["reason"] == "timeout"
            assert await deliver_claim(bridge, ROW) == "no_subscription"

    asyncio.run(check())
