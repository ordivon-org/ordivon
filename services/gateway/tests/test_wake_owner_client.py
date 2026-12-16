"""Real AF_UNIX exchange: private wake actions must never be reissued by the client."""

import asyncio
import json
import sys
from uuid import UUID

import pytest

from ordivon_gateway.transport import wake_owner_client as wake

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="native Linux Owner socket")


@pytest.mark.parametrize(
    ("standing", "outcome"),
    [
        ("committed", None),
        ("role-unavailable", wake.WakeOwnerNotStarted),
        ("http-503-with-not-started", wake.WakeOwnerReplyUnknown),
        ("ordinary-disconnect", wake.WakeOwnerReplyUnknown),
        ("input-required", wake.WakeOwnerReplyUnknown),
        ("stateful-owner", wake.WakeOwnerReplyUnknown),
    ],
)
def test_private_owner_keeps_one_effect_post_and_reports_disconnect(
    tmp_path, monkeypatch, standing, outcome
):
    async def verify():
        sock = tmp_path / "owner.sock"
        posted = []
        tool_names = {
            "wake.claim": (),
            "wake.current": ("eventId", "leaseToken"),
            "wake.finish": ("eventId", "leaseToken", "outcome"),
        }

        # CI's tmp_path is not root-managed /run. Keep real AF_UNIX and inode
        # observations; production custody is validated in the native fixture.
        def fixture_custody(path):
            assert path == sock
            entry = path.lstat()
            return entry.st_dev, entry.st_ino, entry.st_uid

        monkeypatch.setattr(wake, "_custody", fixture_custody)

        async def receive(reader, writer):
            try:
                while True:
                    head = await reader.readuntil(b"\r\n\r\n")
                    start, *header_lines = head[:-4].split(b"\r\n")
                    headers = {
                        k.lower(): v.strip()
                        for k, v in (line.split(b":", 1) for line in header_lines)
                    }
                    assert start == b"POST /wake/mcp HTTP/1.1"
                    assert headers[b"authorization"] == b"Bearer test-only"
                    assert b"mcp-session-id" not in headers
                    raw = await reader.readexactly(int(headers[b"content-length"]))
                    payload = json.loads(raw)
                    method = payload["method"]
                    posted.append(method)
                    if method == "notifications/initialized":
                        writer.write(b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n")
                        await writer.drain()
                        continue
                    response = {"jsonrpc": "2.0", "id": payload["id"]}
                    extra_headers = b""
                    status = b"200 OK"
                    if method == "initialize":
                        response["result"] = {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "ordivon-runtime-wake-owner", "version": "test"},
                        }
                        if standing == "stateful-owner":
                            extra_headers = b"Mcp-Session-Id: test-fixture-legacy\r\n"
                    elif method == "tools/list":
                        response["result"] = {
                            "tools": [
                                {
                                    "name": name,
                                    "inputSchema": {
                                        "type": "object",
                                        "required": list(args),
                                        "properties": {arg: {} for arg in args},
                                    },
                                }
                                for name, args in tool_names.items()
                            ]
                        }
                    else:
                        assert method == "tools/call"
                        assert payload["params"] == {
                            "name": "wake.finish",
                            "arguments": {
                                "eventId": "runtime/linux-pg/job-test/7",
                                "leaseToken": str(UUID(int=2)),
                                "outcome": {"kind": "accepted"},
                            },
                        }
                        if standing == "ordinary-disconnect":
                            writer.transport.abort()
                            return
                        if standing in ("role-unavailable", "http-503-with-not-started"):
                            if standing == "http-503-with-not-started":
                                status = b"503 Service Unavailable"
                            response["error"] = {
                                "code": -32061,
                                "message": "WakeStoreUnavailable",
                                "data": {
                                    "commitState": "not_started",
                                    "retryClass": "observe_then_reassess",
                                },
                            }
                        else:
                            response["result"] = {
                                "content": [],
                                "structuredContent": {"committed": True},
                                "resultType": "input_required"
                                if standing == "input-required"
                                else "complete",
                            }
                    body = json.dumps(response).encode()
                    writer.write(
                        b"HTTP/1.1 "
                        + status
                        + b"\r\nContent-Type: application/json\r\n"
                        + extra_headers
                        + b"Content-Length: "
                        + str(len(body)).encode()
                        + b"\r\n\r\n"
                        + body
                    )
                    await writer.drain()
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_unix_server(receive, sock)
        async with server:
            endpoint = wake.WakeOwnerEndpoint(sock, "test-only")
            if standing == "stateful-owner":
                with pytest.raises(outcome):
                    await wake.WakeOwnerClient.connect(endpoint)
                assert posted == ["initialize"]
                return
            client = await wake.WakeOwnerClient.connect(endpoint)
            try:
                binding = ("runtime/linux-pg/job-test/7", str(UUID(int=2)))
                if outcome is None:
                    assert await client.finish(binding, "accepted") is True
                else:
                    with pytest.raises(outcome):
                        await client.finish(binding, "accepted")
                assert posted == [
                    "initialize",
                    "notifications/initialized",
                    "tools/list",
                    "tools/call",
                ]
            finally:
                await client.close()

    asyncio.run(verify())
