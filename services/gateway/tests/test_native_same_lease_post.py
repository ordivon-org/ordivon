"""Independent actual loopback TLS tests for same-lease webhook effects."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import inspect
import json
import socket
import ssl
import threading
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPSServer
from time import time
from types import SimpleNamespace

import httpcore2
import pytest
from cryptography.fernet import Fernet
from test_mcp_events import ROW, SUB, URL, SourceAuthZenStub, build, connect
from test_mcp_events_cli import pdp_files

from ordivon_gateway.transport import mcp_events


@asynccontextmanager
async def receiver(root, first):
    cert, key = pdp_files(root)
    effects, signatures, errors = [], [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            try:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                event_id = self.headers["webhook-id"]
                scope = self.headers["X-MCP-Subscription-Id"]
                signed = f"{event_id}.{self.headers['webhook-timestamp']}.".encode() + body
                expected = (
                    "v1," + base64.b64encode(hmac.digest(b"a" * 32, signed, "sha256")).decode()
                )
                assert expected == self.headers["webhook-signature"]
                obj = json.loads(body)
                if obj.get("type") == "verification":
                    code, wire = 200, json.dumps({"challenge": obj["challenge"]}).encode()
                else:
                    assert event_id == obj["eventId"] == ROW["event_id"]
                    assert obj["cursor"] is None and scope.startswith("sub_")
                    # Count validated application effects before returning any HTTP result.
                    effects.append((scope, event_id))
                    signatures.append(hashlib.sha256(body).hexdigest())
                    if first == "lost" and len(effects) == 1:
                        self.close_connection = True
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return
                    code, wire = (
                        (first if isinstance(first, int) and len(effects) == 1 else 204),
                        b"",
                    )
                self.send_response(code)
                self.send_header("Content-Length", str(len(wire)))
                self.end_headers()
                if wire:
                    self.wfile.write(wire)
            except Exception as exc:
                errors.append(type(exc).__name__)
                raise

    with ThreadingHTTPSServer(("127.0.0.1", 0), Handler, certfile=cert, keyfile=key) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            tls = ssl.create_default_context(cafile=cert)
            url = f"https://127.0.0.1:{http.server_port}/events"

            async def post(wanted, body, headers):
                assert wanted == URL  # Only this simulator; never resolve the nominal address.
                async with httpcore2.AsyncConnectionPool(ssl_context=tls) as pool:
                    async with pool.stream("POST", url, headers=headers, content=body) as r:
                        return r.status, await r.aread()

            yield post, effects, signatures
        finally:
            http.shutdown()
            thread.join(5)
            assert not errors


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
@pytest.mark.parametrize(
    "first,result", [("lost", "network"), (503, "http_503"), (408, "http_408"), (429, "http_429")]
)
def test_durable_offer_avoids_second_real_http(tmp_path, mode, first, result):
    async def main():
        async with receiver(tmp_path, first) as (post, effects, signatures):
            bridge = build(tmp_path, Fernet.generate_key(), post)
            really_marked = []

            async def begin():
                really_marked.append(True)
                return True

            async with connect(tmp_path, mode, SourceAuthZenStub(), events=bridge) as (rpc, _):
                await rpc("events/subscribe", **SUB)
                # On RED, exercise f00's actual old, unfenced API. On GREEN, require
                # the integrated durable send hook, not simply a changed test double.
                supported = "begin_send" in inspect.signature(mcp_events.deliver_claim).parameters
                kwargs = {"begin_send": begin} if supported else {}
                outcome = await mcp_events.deliver_claim(bridge, ROW, **kwargs)
                assert (outcome, len(effects)) == (result, 1)
                assert really_marked == [True] and len(signatures) == 1

    asyncio.run(main())


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
def test_direct_loopback_helper_has_explicit_legacy_compatibility(tmp_path, mode):
    async def main():
        async with receiver(tmp_path, 503) as (post, effects, _):
            bridge = build(tmp_path, Fernet.generate_key(), post)
            async with connect(tmp_path, mode, SourceAuthZenStub(), events=bridge) as (rpc, _):
                await rpc("events/subscribe", **SUB)
                assert await mcp_events.deliver_claim(bridge, ROW) == "accepted"
                assert len(effects) == 2  # Test-only API; production worker always carries fence.

    asyncio.run(main())


@pytest.mark.parametrize(
    "reason",
    [
        "no_fence",
        "expiry",
        "expiry_in_final_policy",
        "after_fence_revocation",
        "after_fence_unavailable",
        "after_final_policy_revocation",
        "accepted",
    ],
)
def test_fence_timing_distinguishes_no_attempt_ack_and_inflight_revocation(
    tmp_path, monkeypatch, reason
):
    async def main():
        now = time()
        if reason in ("expiry", "expiry_in_final_policy"):
            # Freeze only the subscription clock so client/CI scheduling cannot
            # expire the row before the intended boundary is reached.
            monkeypatch.setattr(mcp_events, "time", SimpleNamespace(time=lambda: now))

        def expire_subscription():
            nonlocal now
            now += 0.31

        class Policy(SourceAuthZenStub):
            deliver_count = 0

            async def authorize(self, **kwargs):
                if (
                    kwargs["requested_resource"].get("properties", {}).get("operation")
                    == "events/deliver"
                ):
                    self.deliver_count += 1
                    if reason == "expiry_in_final_policy" and self.deliver_count == 2:
                        expire_subscription()
                return await super().authorize(**kwargs)

        policy = Policy()
        async with receiver(tmp_path, 204) as (post, effects, signatures):

            async def post_after_sample(url, body, headers):
                if reason == "after_final_policy_revocation" and "eventId" in json.loads(body):
                    policy.outcome = "DENY"
                return await post(url, body, headers)

            bridge = build(tmp_path, Fernet.generate_key(), post_after_sample)
            marked = []

            async def begin():
                if reason == "no_fence":
                    return False
                marked.append(True)
                if reason == "expiry":
                    expire_subscription()
                if reason == "after_fence_revocation":
                    policy.outcome = "DENY"
                if reason == "after_fence_unavailable":
                    policy.outcome = "UNAVAILABLE"
                return True

            async with connect(tmp_path, "2026-07-28", policy, events=bridge) as (rpc, _):
                sub = SUB | (
                    {"ttlMs": 300} if reason in ("expiry", "expiry_in_final_policy") else {}
                )
                await rpc("events/subscribe", **sub)
                outcome = await mcp_events.deliver_claim(bridge, ROW, begin_send=begin)
                if reason == "no_fence":
                    assert outcome == "fenced" and not marked and not effects
                elif reason in ("expiry", "expiry_in_final_policy"):
                    # Intent committed, but this running process did not invoke HTTP.
                    # A crash at the boundary could not prove that fact on restart.
                    assert outcome == "expired" and marked == [True] and not effects
                    assert policy.deliver_count == (1 if reason == "expiry" else 2)
                elif reason in ("after_fence_revocation", "after_fence_unavailable"):
                    assert outcome == "denied" and marked == [True] and not effects
                    assert policy.deliver_count == 2
                else:
                    # A previous successful authorization sample does not fence a
                    # later external revocation at the network call. Still one POST.
                    assert outcome == "accepted" and marked == [True] and len(effects) == 1
                    assert policy.deliver_count == 2
                    if reason == "accepted":
                        assert (
                            await mcp_events.deliver_claim(bridge, ROW, begin_send=begin)
                            == "duplicate"
                        )
                        assert (
                            await mcp_events.deliver_claim(
                                bridge, ROW | {"revision": 8}, begin_send=begin
                            )
                            == "conflict"
                        )
                        assert marked == [True] and len(effects) == len(signatures) == 1

    asyncio.run(main())


def test_cancellation_while_waiting_for_fence_is_not_a_wire_observation(tmp_path):
    async def main():
        async with receiver(tmp_path, 204) as (post, effects, _):
            bridge = build(tmp_path, Fernet.generate_key(), post)
            entered = asyncio.Event()

            async def begin():
                entered.set()
                await asyncio.Event().wait()
                raise AssertionError("cancelled test cannot reach transport")

            async with connect(tmp_path, "2026-07-28", SourceAuthZenStub(), events=bridge) as (
                rpc,
                _,
            ):
                await rpc("events/subscribe", **SUB)
                task = asyncio.create_task(mcp_events.deliver_claim(bridge, ROW, begin_send=begin))
                await asyncio.wait_for(entered.wait(), 2)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert not effects

    asyncio.run(main())


@pytest.mark.parametrize(
    ("mode", "current", "finish", "expected", "posts", "operations"),
    [
        ("legacy", False, False, "fenced", 0, ["claim", "current"]),
        ("legacy", True, True, "accepted", 1, ["claim", "current", "send_started", "accepted"]),
        (
            "2026-07-28",
            True,
            False,
            "transport_ack_unsettled",
            1,
            ["claim", "current", "send_started", "accepted"],
        ),
    ],
)
def test_dispatch_distinguishes_pre_post_fence_from_ack_without_pg_finish(
    tmp_path, mode, current, finish, expected, posts, operations
):
    from ordivon_gateway.transport.wake_transport import dispatch

    async def main():
        calls = []
        binding = ROW["event_id"], ROW["lease_token"]

        class Row:
            def __init__(self, value):
                self.value = value

            async def fetchone(self):
                return self.value

        class PgBoundary:
            async def execute(self, query, parameters=()):
                if query == "SELECT * FROM wake_pilot_claim(2)":
                    calls.append("claim")
                    return Row(ROW)
                if query == "SELECT wake_pilot_current(%s,%s) AS ok":
                    assert parameters == binding
                    calls.append("current")
                    return Row({"ok": current})
                assert query == "SELECT wake_pilot_finish(%s,%s,%s) AS ok"
                assert parameters[:2] == binding
                outcome = parameters[2]
                calls.append(outcome)
                if outcome == "send_started":
                    return Row({"ok": True})
                assert outcome == "accepted"
                return Row({"ok": finish})

        async with receiver(tmp_path, 204) as (post, effects, signatures):
            bridge = build(tmp_path, Fernet.generate_key(), post)
            async with connect(tmp_path, mode, SourceAuthZenStub(), events=bridge) as (rpc, _):
                await rpc("events/subscribe", **SUB)
                actual = await dispatch(bridge, PgBoundary())
                assert calls == operations
                assert len(effects) == len(signatures) == posts
                assert actual == expected

    asyncio.run(main())
