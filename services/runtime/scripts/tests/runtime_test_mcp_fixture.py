from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@contextmanager
def mcp_server(
    tool_names: list[str],
    close_callback=None,
    *,
    close_arguments_callback=None,
    workspace_get_result=None,
    modern: bool = True,
):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format: str, *args) -> None:
            return

        def send_json(
            self,
            request: dict[str, object],
            *,
            result: dict[str, object] | None = None,
            error: dict[str, object] | None = None,
            status: int = 200,
            session_id: str | None = None,
        ) -> None:
            response: dict[str, object] = {
                "jsonrpc": "2.0",
                "id": request.get("id"),
            }
            if error is not None:
                response["error"] = error
            else:
                response["result"] = result or {}
            body = json.dumps(response).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if session_id is not None:
                self.send_header("Mcp-Session-Id", session_id)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length))
            method = request.get("method")
            params = request.get("params")
            params = params if isinstance(params, dict) else {}
            if method == "server/discover":
                if not modern:
                    self.send_json(
                        request,
                        error={"code": -32601, "message": "Method not found"},
                        status=404,
                    )
                    return
                self.send_json(
                    request,
                    result={
                        "supportedVersions": [
                            "2026-07-28",
                            "2025-11-25",
                            "2025-06-18",
                        ],
                        "capabilities": {"tools": {}},
                        "instructions": "test Runtime",
                        "ttlMs": 0,
                        "cacheScope": "private",
                        "_meta": {
                            "io.modelcontextprotocol/serverInfo": {
                                "name": "test-runtime",
                                "version": "1",
                                "title": "Test Runtime",
                            },
                            "com.ordivon/runtime/toolCatalogDigest": ("sha256:" + "a" * 64),
                        },
                    },
                )
                return
            if method == "initialize":
                requested_version = params.get("protocolVersion")
                protocol_version = requested_version if isinstance(requested_version, str) else "2025-06-18"
                self.send_json(
                    request,
                    result={
                        "protocolVersion": protocol_version,
                        "capabilities": {"tools": {}},
                        "serverInfo": {
                            "name": "test-runtime",
                            "version": "1",
                        },
                    },
                    session_id="test-session",
                )
                return
            if method == "notifications/initialized":
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not modern and self.headers.get("Mcp-Session-Id") != "test-session":
                self.send_json(
                    request,
                    error={"code": -32001, "message": "Missing session"},
                    status=400,
                )
                return
            if method == "tools/list":
                self.send_json(
                    request,
                    result={"tools": [{"name": name} for name in tool_names]},
                )
                return
            if method == "tools/call" and params.get("name") == "workspace.get":
                arguments = params.get("arguments")
                arguments = arguments if isinstance(arguments, dict) else {}
                workspace_id = str(arguments.get("workspaceId"))
                structured = dict(workspace_get_result or {})
                structured.setdefault("workspaceId", workspace_id)
                self.send_json(
                    request,
                    result={
                        "isError": False,
                        "structuredContent": structured,
                    },
                )
                return
            if method == "tools/call" and params.get("name") == "workspace.close":
                arguments = params.get("arguments")
                arguments = arguments if isinstance(arguments, dict) else {}
                workspace_id = str(arguments.get("workspaceId"))
                if close_callback is not None:
                    close_callback(workspace_id)
                if close_arguments_callback is not None:
                    close_arguments_callback(arguments)
                self.send_json(
                    request,
                    result={
                        "isError": False,
                        "structuredContent": {
                            "workspaceId": workspace_id,
                            "removed": True,
                            "closureDisposition": "removed",
                        },
                    },
                )
                return
            self.send_json(
                request,
                error={"code": -32601, "message": "Method not found"},
                status=404,
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
