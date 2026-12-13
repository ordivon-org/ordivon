"""Minimal MCP lifecycle probe shared by Runtime operations scripts."""

from __future__ import annotations

import json
import os
import stat
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MODERN_PROTOCOL_VERSION = "2026-07-28"
LEGACY_PROTOCOL_VERSION = "2025-06-18"
PROBE_USER_AGENT = "ordivon-mcp-probe/1"
MAX_RUNTIME_ENV_FILE_BYTES = 64 * 1024
MAX_BEARER_TOKEN_FILE_BYTES = 16_384
MAX_MCP_RESPONSE_BYTES = 64 * 1024 * 1024  # Same bound for JSON and SSE, including error responses.
# Bound MCP catalog enumeration before it can authorize a release or a PG cutover.
MAX_TOOL_CATALOG_PAGES = 64
MAX_TOOL_CATALOG_NAMES = 4096


class McpProbeError(RuntimeError):
    pass


class McpRpcError(McpProbeError):
    def __init__(self, method: str, code: int, data: object) -> None:
        super().__init__(f"MCP {method} returned JSON-RPC error {code}")
        self.code = code
        self.data = data


class McpToolError(McpProbeError):
    """Preserve native Runtime structured tool rejection as typed evidence."""

    error_envelope_complete: bool = False

    def __init__(self, name: str, result: dict[str, Any]) -> None:
        super().__init__(f"tool {name} returned an error: {result}")
        self.tool_name = name
        structured = result.get("structuredContent")
        rejection = structured.get("error") if isinstance(structured, dict) else None
        self.error = rejection if isinstance(rejection, dict) else None


def _read_bounded_regular_file_text(
    path: Path,
    *,
    max_bytes: int,
    label: str,
    require_private: bool = False,
) -> str:
    """Read one exact regular-file object through one bounded descriptor."""

    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        raise McpProbeError(f"{label} secure nofollow open is unavailable")
    flags = os.O_RDONLY | os.O_NONBLOCK | nofollow | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise McpProbeError(f"cannot securely open {label}") from error
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise McpProbeError(f"{label} must be a regular file")
        if require_private and stat.S_IMODE(metadata.st_mode) & 0o077:
            raise McpProbeError(f"{label} must not be accessible by group or others")
        if metadata.st_size > max_bytes:
            raise McpProbeError(f"{label} exceeds the configured bound")

        remaining = max_bytes + 1
        chunks: list[bytes] = []
        while remaining > 0:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        if len(payload) > max_bytes:
            raise McpProbeError(f"{label} exceeds the configured bound")
        try:
            return payload.decode("utf-8")
        except UnicodeDecodeError as error:
            raise McpProbeError(f"{label} must contain valid UTF-8") from error
    finally:
        os.close(descriptor)


def load_environment_file(path: Path) -> dict[str, str]:
    """Read the bounded key=value subset used by Runtime's systemd EnvironmentFile."""
    values: dict[str, str] = {}
    payload = _read_bounded_regular_file_text(
        path,
        max_bytes=MAX_RUNTIME_ENV_FILE_BYTES,
        label="Runtime environment file",
    )
    for raw_line in payload.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise McpProbeError(f"invalid environment line in {path}: {raw_line}")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            raise McpProbeError(f"empty environment key in {path}")
        values[key] = value.strip().strip('"').strip("'")
    return values


def load_bearer_token(environment: dict[str, str]) -> str:
    """Resolve one local Runtime Bearer credential without coupling callers to service layout."""
    inline = environment.get("ORDIVON_BEARER_TOKEN")
    token_file = environment.get("ORDIVON_BEARER_TOKEN_FILE")
    if inline is not None and token_file is not None:
        raise McpProbeError("environment must define exactly one of ORDIVON_BEARER_TOKEN or ORDIVON_BEARER_TOKEN_FILE")
    if inline is not None:
        token = inline.strip()
    elif token_file is not None:
        path = Path(token_file)
        if not path.is_absolute():
            raise McpProbeError("ORDIVON_BEARER_TOKEN_FILE must be absolute")
        token = _read_bounded_regular_file_text(
            path,
            max_bytes=MAX_BEARER_TOKEN_FILE_BYTES,
            label="Runtime Bearer token file",
            require_private=True,
        ).strip()
    else:
        raise McpProbeError("environment must define one of ORDIVON_BEARER_TOKEN or ORDIVON_BEARER_TOKEN_FILE")
    if not token or any(character.isspace() for character in token):
        raise McpProbeError("Runtime Bearer token must contain one non-whitespace token")
    return token


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # JSON's default last-value-wins rule can replace an identity or outcome.
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise McpProbeError("duplicate field in MCP response")
    return obj


def parse_mcp_response(content_type: str, body: bytes) -> dict[str, Any]:
    if "text/event-stream" not in content_type:
        value = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
        if not isinstance(value, dict):
            raise McpProbeError("MCP response is not an object")
        return value

    # WHATWG event framing: CRLF/CR/LF delimit SSE lines, not Unicode
    # U+2028; multiple data fields belong to one event, not separate JSON.
    text = body.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    data_lines: list[str] = []
    final: dict[str, Any] | None = None
    for line in [*text.split("\n"), ""]:
        if not line:
            if not data_lines:
                continue
            value = json.loads("\n".join(data_lines), object_pairs_hook=_unique_fields)
            data_lines.clear()
            if not isinstance(value, dict):
                raise McpProbeError("MCP SSE event is not an object")
            if "id" not in value:
                if "result" in value or "error" in value:
                    raise McpProbeError("MCP SSE response omitted its request id")
                continue  # Progress notifications are not the Tool result.
            if final is not None:
                raise McpProbeError("MCP SSE stream contained multiple final responses")
            final = value
        elif not line.startswith(":"):
            field, sep, value = line.partition(":")
            if field == "data":
                data_lines.append(value[1:] if sep and value.startswith(" ") else value)
    if final is None:
        raise McpProbeError("MCP SSE stream omitted final JSON-RPC response")
    return final


def _read_bounded_mcp_body(stream: Any) -> bytes:
    """Reject excess bytes before JSON/SSE decoding; never trust Content-Length."""
    body = stream.read(MAX_MCP_RESPONSE_BYTES + 1)
    if len(body) > MAX_MCP_RESPONSE_BYTES:
        raise McpProbeError("MCP response exceeds the bounded response size")
    return body


@dataclass
class McpClient:
    endpoint: str
    token: str
    client_name: str
    lifecycle: str = "modern"
    protocol_version: str = MODERN_PROTOCOL_VERSION
    timeout: float = 5.0
    request_id: int = 0
    session_id: str | None = None

    def _metadata(self) -> dict[str, Any]:
        return {
            "io.modelcontextprotocol/protocolVersion": self.protocol_version,
            "io.modelcontextprotocol/clientInfo": {"name": self.client_name, "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }

    def exchange(
        self, method: str, params: dict[str, Any] | None = None, *, notification: bool = False
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        request_id: int | None = None
        if not notification:
            self.request_id += 1
            request_id = self.request_id
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if request_id is not None:
            payload["id"] = request_id
        request_params = dict(params or {})
        if self.lifecycle == "modern":
            request_params["_meta"] = self._metadata()
        if request_params:
            payload["params"] = request_params
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
            # Do not inherit Python urllib's non-browser default signature. Public MCP
            # endpoints may legitimately enable browser-integrity or bot controls; a
            # stable product identity makes this machine client observable and exemptable.
            "User-Agent": PROBE_USER_AGENT,
        }
        if self.lifecycle == "modern":
            headers["Mcp-Method"] = method
            if method == "tools/call" and isinstance(params, dict):
                name = params.get("name")
                if isinstance(name, str):
                    headers["Mcp-Name"] = name
        elif self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = urllib.request.Request(
            self.endpoint, data=json.dumps(payload).encode("utf-8"), method="POST", headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = int(response.status)
                body = _read_bounded_mcp_body(response)
                message = (
                    {}
                    if notification and not body
                    else parse_mcp_response(response.headers.get("Content-Type", ""), body)
                )
                response_headers = {key.lower(): value for key, value in response.headers.items()}
        except urllib.error.HTTPError as error:
            with error:
                status = int(error.code)
                message = parse_mcp_response(error.headers.get("Content-Type", ""), _read_bounded_mcp_body(error))
                response_headers = {key.lower(): value for key, value in error.headers.items()}
        if request_id is not None:
            # We issue integer IDs. Python also considers True and 1.0 equal to 1.
            reply_id = message.get("id")
            if type(reply_id) is not int or reply_id != request_id:
                raise McpProbeError(f"unexpected response id for {method}")
            if (message.get("jsonrpc") != "2.0" or "method" in message
                    or ("result" in message) == ("error" in message)):
                raise McpProbeError(f"invalid JSON-RPC response for {method}")
        return status, message, response_headers

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        status, message, _ = self.exchange(method, params)
        error = message.get("error")
        if status == 200 and isinstance(error, dict) and type(error.get("code")) is int:
            raise McpRpcError(method, error["code"], error.get("data"))
        if status >= 400 or isinstance(error, dict):
            raise McpProbeError(f"MCP {method} failed with HTTP {status}: {error or message}")
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpProbeError(f"MCP {method} response lacks an object result")
        return result

    def discover(self) -> dict[str, Any]:
        if self.lifecycle != "modern":
            raise McpProbeError("server/discover requires modern lifecycle")
        return self.request("server/discover", {})

    def initialize(self) -> dict[str, Any]:
        if self.lifecycle != "legacy":
            raise McpProbeError("initialize requires legacy lifecycle")
        status, message, headers = self.exchange(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": "1"},
            },
        )
        error = message.get("error")
        if status >= 400 or isinstance(error, dict):
            raise McpProbeError(f"MCP initialize failed with HTTP {status}: {error or message}")
        session_id = headers.get("mcp-session-id")
        if not session_id:
            raise McpProbeError("legacy initialize omitted Mcp-Session-Id")
        self.session_id = session_id
        notify_status, _, _ = self.exchange("notifications/initialized", notification=True)
        if notify_status not in {200, 202, 204}:
            raise McpProbeError(f"initialized notification failed with HTTP {notify_status}")
        result = message.get("result")
        if not isinstance(result, dict):
            raise McpProbeError("initialize response lacks an object result")
        return result

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        failed = result.get("isError", False)
        if type(failed) is not bool:
            raise McpProbeError(f"tool {name} returned an invalid isError flag")
        structured = result.get("structuredContent")
        if isinstance(structured, dict) and "error" in structured:
            # Only a coherent native rejection may drive downstream recovery.
            if not failed or len(structured) != 1:
                raise McpProbeError(f"tool {name} returned conflicting outcome evidence")
        if failed:
            failure = McpToolError(name, result)
            failure.error_envelope_complete = failure.error is not None
            raise failure
        if not isinstance(structured, dict):
            raise McpProbeError(f"tool {name} omitted structuredContent")
        return structured


def _catalog_result(
    client: McpClient,
    lifecycle_result: dict[str, Any],
    *,
    expected_tool_count: int | None,
    required_tools: tuple[str, ...],
) -> dict[str, object]:
    # Both modern and legacy MCP support cursor pagination. A required tool on
    # the first page is NOT sufficient evidence that the catalog is complete.
    # Keep one bounded and exact consumer-owned read set across all pages.
    names: list[str] = []
    seen_names: set[str] = set()
    seen_cursors: set[str] = set()
    cursor: str | None = None
    for _ in range(MAX_TOOL_CATALOG_PAGES):
        page = client.request("tools/list", {"cursor": cursor}) if cursor is not None else client.request("tools/list")
        if not isinstance(page, dict) or not isinstance(page.get("tools"), list):
            raise McpProbeError("MCP tools/list lacks a tools array")
        if page.get("resultType", "complete") != "complete":
            raise McpProbeError("MCP tool catalog page was not complete")
        for tool in page["tools"]:
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not tool["name"]:
                raise McpProbeError("MCP tool catalog contains an invalid tool entry")
            name = tool["name"]
            if name in seen_names:
                raise McpProbeError(f"MCP tool catalog contains duplicate tool name: {name}")
            seen_names.add(name)
            names.append(name)
            if len(names) > MAX_TOOL_CATALOG_NAMES:
                raise McpProbeError("MCP tool catalog exceeds the bounded tool count")
        next_cursor = page.get("nextCursor")
        if next_cursor is None:
            break
        if not isinstance(next_cursor, str):
            raise McpProbeError("MCP tools/list returned an invalid nextCursor")
        if next_cursor in seen_cursors:
            raise McpProbeError("MCP tools/list repeated an already visited cursor")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        raise McpProbeError("MCP tool catalog exceeded the bounded page count")
    names.sort()
    if expected_tool_count is not None and len(names) != expected_tool_count:
        raise McpProbeError(f"MCP tool count {len(names)} does not equal expected {expected_tool_count}")
    missing = sorted(set(required_tools) - set(names))
    if missing:
        raise McpProbeError("MCP probe is missing required tools: " + ", ".join(missing))
    if client.lifecycle == "modern":
        metadata = lifecycle_result.get("_meta")
        metadata = metadata if isinstance(metadata, dict) else {}
        digest = metadata.get("com.ordivon/runtime/toolCatalogDigest")
        supported = lifecycle_result.get("supportedVersions")
        if not isinstance(supported, list) or MODERN_PROTOCOL_VERSION not in supported:
            raise McpProbeError("modern discovery omitted the stable protocol version")
        if not isinstance(digest, str) or not digest.startswith("sha256:") or len(digest) != 71:
            raise McpProbeError("modern discovery omitted a valid toolCatalogDigest")
        server_info = metadata.get("io.modelcontextprotocol/serverInfo")
        if not isinstance(server_info, dict):
            raise McpProbeError("modern discovery omitted serverInfo")
        protocol_version = MODERN_PROTOCOL_VERSION
    else:
        digest = None
        supported = [str(lifecycle_result.get("protocolVersion", client.protocol_version))]
        server_info = lifecycle_result.get("serverInfo")
        protocol_version = str(lifecycle_result.get("protocolVersion", client.protocol_version))
    return {
        "lifecycle": client.lifecycle,
        "protocolVersion": protocol_version,
        "supportedVersions": supported,
        "serverInfo": server_info,
        "toolCatalogDigest": digest,
        "toolCount": len(names),
        "toolNames": names,
        "requiredTools": sorted(required_tools),
    }


def probe_catalog(
    endpoint: str,
    token: str,
    *,
    client_name: str,
    expected_tool_count: int | None,
    required_tools: tuple[str, ...],
    wait_seconds: float,
    require_modern: bool,
    allow_legacy_fallback: bool,
) -> dict[str, object]:
    deadline = time.monotonic() + wait_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            modern = McpClient(endpoint, token, client_name, timeout=min(5.0, wait_seconds))
            return _catalog_result(
                modern, modern.discover(), expected_tool_count=expected_tool_count, required_tools=required_tools
            )
        except Exception as modern_error:
            last_error = modern_error
            if not require_modern and allow_legacy_fallback:
                try:
                    legacy = McpClient(
                        endpoint,
                        token,
                        client_name,
                        lifecycle="legacy",
                        protocol_version=LEGACY_PROTOCOL_VERSION,
                        timeout=min(5.0, wait_seconds),
                    )
                    return _catalog_result(
                        legacy,
                        legacy.initialize(),
                        expected_tool_count=expected_tool_count,
                        required_tools=required_tools,
                    )
                except Exception as legacy_error:
                    last_error = McpProbeError(
                        f"modern probe failed: {modern_error}; legacy probe failed: {legacy_error}"
                    )
            time.sleep(0.2)
    raise McpProbeError(f"MCP readiness probe failed: {last_error}")


def connect_compatible(endpoint: str, token: str, *, client_name: str, timeout: float = 30.0) -> McpClient:
    modern = McpClient(endpoint, token, client_name, timeout=timeout)
    try:
        modern.discover()
        return modern
    except Exception as modern_error:
        legacy = McpClient(
            endpoint, token, client_name, lifecycle="legacy", protocol_version=LEGACY_PROTOCOL_VERSION, timeout=timeout
        )
        try:
            legacy.initialize()
            return legacy
        except Exception as legacy_error:
            raise McpProbeError(
                f"modern connection failed: {modern_error}; legacy connection failed: {legacy_error}"
            ) from legacy_error
