from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import threading
import time
from unittest.mock import Mock
from typing import Any

import httpx2
import pytest
from mcp import MCPError
from mcp.server import MCPServer
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp import Client
import uvicorn

from ordivon_harness.mcp_http_client import OfficialMcpClient, LoopbackMcpEndpoint
from ordivon_harness.runtime_reattachment import SubmissionRef, response_lost
from ordivon_harness.runtime_stdout import PagePolicy, resume_stdout
from ordivon_harness.stdout_cli import _ReadPort


@pytest.mark.parametrize("failure,expected", [
    (httpx2.ReadTimeout("private"), True),
    (ExceptionGroup("private", [httpx2.ReadTimeout("private")]), True),
    (ExceptionGroup("private", [ExceptionGroup("nested", [httpx2.ReadTimeout("private")])]), True),
    (ExceptionGroup("private", [httpx2.ReadTimeout("private"), ValueError("private")]), False),
    (httpx2.ConnectTimeout("private"), False),
    (httpx2.ReadError("private"), False),
    (httpx2.RemoteProtocolError("private"), False),
    (MCPError(-32602, "private"), False),
])
def test_native_transport_classification(failure, expected):
    client = Mock()
    client.call_tool.side_effect = failure
    with pytest.raises(RuntimeError if not expected else TimeoutError) as stopped:
        _ReadPort(client).call_tool("artifact.read", {})
    assert response_lost(stopped.value) is expected
    assert "private" not in str(stopped.value)
    assert client.call_tool.call_count == 1


def test_real_sdk_transport_timeout_after_checked_prefix(monkeypatch):
    for key in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(key, "127.0.0.1")
    body = "A汉🙂BCéD"
    raw = body.encode()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    receipt = dict(workspaceId="ws", clientRequestId="req", jobId="job",
                   operationDigest="sha256:" + "1" * 64)
    events = []
    failures = [True]
    owner = MCPServer("stdout-native-transport-test")

    @owner.tool(name="job.get")
    def job_get(jobId: str, eventLimit: int, artifactRead: dict) -> dict[str, Any]:
        events.append(("job.get", None))
        assert jobId == "job" and eventLimit == 1
        return {
            "schemaVersion": 2,
            "job": {**receipt, "desiredState": "run", "semanticCompletionEvaluated": False,
                    "createdAtMs": 1, "mechanicallyConverged": True, "resolution": "succeeded"},
            "attempts": [{"state": "succeeded", "resultAvailable": True, "attemptId": "attempt",
                          "reservationState": "released", "exitCode": 0, "artifactCount": 1}],
            "attemptsTruncated": False, "artifacts": {"count": 1, "byKind": {"stdout": 1}},
            "artifactRead": {"kind": "proposed", "name": "artifact.read", "attemptId": "attempt",
                             "truncated": False, "retainedBytes": len(raw),
                             "arguments": {"schemaVersion": 1, "jobId": jobId, "artifactId": "out",
                                           "offset": 0, "maxBytes": artifactRead["maxBytes"],
                                           "expectedDigest": digest}},
        }

    @owner.tool(name="runtime.describe")
    def describe(projection: str, effectBudget: list[str], requiredEffects: list[str],
                 availableInputKeys: list[str], requiredSuccessKeys: list[str]) -> dict[str, Any]:
        events.append(("runtime.describe", None))
        return {"effectCeiling": ["read"],
                "effectMatches": [{"tool": "artifact.read", "effects": ["read"], "missingInputs": [],
                                  "requiredInputs": ["jobId", "artifactId", "offset", "maxBytes"]}],
                "inputKeySelection": {"kind": "unique_key_match", "tool": "artifact.read"}}

    @owner.tool(name="artifact.read")
    def artifact_read(jobId: str, artifactId: str, offset: int, maxBytes: int,
                      schemaVersion: int, expectedDigest: str) -> dict[str, Any]:
        events.append(("artifact.read", offset))
        assert (jobId, artifactId, schemaVersion, expectedDigest) == ("job", "out", 1, digest)
        chunk = raw[offset:offset+maxBytes].decode("utf-8", errors="ignore")
        end = offset + len(chunk.encode())
        return dict(jobId=jobId, artifactId=artifactId, digest=digest, offset=offset,
                    content=chunk, nextOffset=end, eof=end == len(raw))

    async def lose_response(response):
        request = response.request
        if request.method != "POST":
            return
        message = json.loads(request.content)
        params = message.get("params", {})
        if message.get("method") == "tools/call" and params.get("name") == "artifact.read":
            if params["arguments"]["offset"] == 4 and failures:
                failures.pop()
                await response.aread()
                await response.aclose()
                raise httpx2.ReadTimeout("private", request=request)

    def factory(**kwargs):
        http = create_mcp_http_client(**kwargs)
        http.event_hooks["response"].append(lose_response)
        return http

    monkeypatch.setattr(OfficialMcpClient, "_sdk",
                        staticmethod(lambda: (Client, factory, streamable_http_client)))
    app = owner.streamable_http_app(stateless_http=True, json_response=True)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", log_level="error"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(.01)
        assert server.started
        client = OfficialMcpClient(LoopbackMcpEndpoint(f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"))
        checked = resume_stdout(_ReadPort(client), SubmissionRef.parse(receipt),
                                PagePolicy("selection", 4, 8, max_reattachments=1))
        assert not failures and checked.text == body
        assert checked.ref.reattached_offsets == (4,)
        assert events[:8] == [
            ("job.get", None), ("runtime.describe", None), ("artifact.read", 0),
            ("artifact.read", 4), ("job.get", None), ("runtime.describe", None),
            ("artifact.read", 4), ("artifact.read", 8),
        ]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        assert not thread.is_alive()
