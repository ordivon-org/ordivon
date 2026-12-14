"""Harness portable tests gain isolated PostgreSQL fixtures only when supplied."""

from __future__ import annotations

import pytest

from tests.pg_test_support import isolated_harness_schema


@pytest.fixture
def pg_schema():
    with isolated_harness_schema() as binding:
        yield binding


@pytest.fixture
def mcp_loopback(monkeypatch):
    """One isolated SDK server per context, using a real ephemeral TCP listener."""
    from collections.abc import Iterator
    from contextlib import contextmanager
    import socket
    from threading import Event, Thread

    import uvicorn
    from mcp.server import MCPServer
    from ordivon_harness.mcp_http_client import LoopbackMcpEndpoint, OfficialMcpClient

    @contextmanager
    def connect(owner: MCPServer) -> Iterator[OfficialMcpClient]:
        ready = Event()

        async def notify() -> None:
            ready.set()

        app = owner.streamable_http_app(stateless_http=True, json_response=True)
        config = uvicorn.Config(app, host="127.0.0.1", log_level="error", callback_notify=notify)
        server = uvicorn.Server(config)
        with socket.create_server(("127.0.0.1", 0), backlog=8) as sock, monkeypatch.context() as env:
            for key in ("NO_PROXY", "no_proxy"):
                env.setenv(key, "127.0.0.1")
            port = sock.getsockname()[1]
            thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                assert ready.wait(10) and server.started
                yield OfficialMcpClient(LoopbackMcpEndpoint(f"http://127.0.0.1:{port}/mcp"))
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                assert not thread.is_alive()

    return connect
