from __future__ import annotations

import asyncio
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from anc_canonical import JsonValue, validate_json_value
from .ordivon.tool_errors import ToolBridgeError, ToolBridgeErrorKind


class McpHttpEndpoint(Protocol):
    url: str


def _read_private_bearer(path: Path) -> str:
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("MCP bearer credential must be one absolute non-symlink file")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 16_384:
        raise ValueError("MCP bearer credential file is invalid")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o007 or mode & 0o030:
        raise ValueError("MCP bearer credential permissions are too broad")
    token = path.read_text(encoding="utf-8").strip()
    if len(token) < 32 or any(ch.isspace() for ch in token):
        raise ValueError("MCP bearer credential is invalid")
    return token


class McpToolResponseLost(TimeoutError):
    """The SDK timed out awaiting tools/call after catalog validation."""


class HarnessMcpClient(Protocol):
    def list_tools(self) -> tuple[dict[str, JsonValue], ...]: ...

    def call_tool(
        self, name: str, arguments: dict[str, JsonValue]
    ) -> tuple[bool, dict[str, JsonValue]]: ...


def _require_exact_loopback_path(url: str, *, path: str) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or parsed.path != path
        or parsed.query
        or parsed.port is None
    ):
        raise ValueError(
            f"internal MCP endpoint must be exact loopback HTTP http://127.0.0.1:<port>{path}"
        )


@dataclass(frozen=True, slots=True)
class LoopbackClaimFinalizerEndpoint:
    """Original Run's authenticated native Claim owner; not a Tool executor.

    Deliberately accepts neither normal /mcp nor remote HTTPS. Credential
    authority remains the operator-owned independent bearer file; the
    endpoint's URL alone is never authorization or Domain completion.
    """

    url: str
    name: str = "ordivon-runtime-claim-finalizer"

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "type": "streamable-http", "url": self.url}

    def __post_init__(self) -> None:
        _require_exact_loopback_path(self.url, path="/harness/mcp")


@dataclass(frozen=True, slots=True)
class LoopbackMcpEndpoint:
    url: str
    name: str = "local-mcp"

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "type": "streamable-http", "url": self.url}

    def __post_init__(self) -> None:
        _require_exact_loopback_path(self.url, path="/mcp")


@dataclass(slots=True)
class OfficialMcpClient:
    """Synchronous Harness port over the official MCP v2 async Client.

    Endpoint policy is owned by the supplied component. Agent Plugin components remain
    HTTPS-only; internal control-plane callers may use LoopbackMcpEndpoint. Authentication
    remains an embedding concern and is never copied or reinterpreted here.
    """

    component: McpHttpEndpoint
    auth: Any | None = None
    headers: dict[str, str] | None = None
    bearer_token_file: Path | None = None
    timeout_seconds: float = 30.0

    def _request_headers(self) -> dict[str, str] | None:
        headers = dict(self.headers or {})
        if self.bearer_token_file is not None:
            if any(key.lower() == "authorization" for key in headers):
                raise ValueError("MCP bearer credential conflicts with explicit Authorization header")
            headers["Authorization"] = "Bearer " + _read_private_bearer(Path(self.bearer_token_file))
        return headers or None

    def _run(self, coroutine):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coroutine)
        raise RuntimeError(
            "OfficialMcpClient synchronous port cannot run inside an active event loop"
        )

    @staticmethod
    def _sdk():
        try:
            from mcp import Client
            from mcp.client.streamable_http import (
                create_mcp_http_client,
                streamable_http_client,
            )
        except ImportError as exc:
            raise RuntimeError(
                "OfficialMcpClient requires the standard MCP adapter; install ordivon-harness[mcp]"
            ) from exc
        return Client, create_mcp_http_client, streamable_http_client

    @staticmethod
    async def _collect_tool_pages(client: Any) -> tuple[Any, ...]:
        """Use SDK-native pagination and seed this session's output schemas."""
        tools = []
        seen_cursors: set[str] = set()
        cursor: str | None = None
        while True:
            page = await client.list_tools(cursor=cursor)
            tools.extend(page.tools)
            next_cursor = page.next_cursor
            if next_cursor is None:
                break
            if not isinstance(next_cursor, str):
                raise ToolBridgeError(
                    "MCP tools/list returned an invalid pagination cursor",
                    kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                )
            if next_cursor in seen_cursors:
                raise ToolBridgeError(
                    "MCP tools/list repeated a pagination cursor",
                    kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                )
            if len(seen_cursors) >= 255:
                raise ToolBridgeError(
                    "MCP tools/list exceeded the bounded page budget",
                    kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        # Avoid making a malformed page sequence authoritative for SDK's
        # per-tool schema validator. This is protocol validation, not a grant.
        names = [tool.name for tool in tools]
        if len(names) != len(set(names)):
            raise ToolBridgeError(
                "MCP tools/list returned duplicate tool names across pages",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        return tuple(tools)

    async def _list_tools(self) -> tuple[dict[str, JsonValue], ...]:
        Client, create_mcp_http_client, streamable_http_client = self._sdk()
        async with create_mcp_http_client(headers=self._request_headers(), auth=self.auth) as http_client:
            transport = streamable_http_client(self.component.url, http_client=http_client)
            async with Client(
                transport,
                mode="auto",
                raise_exceptions=False,
                read_timeout_seconds=self.timeout_seconds,
            ) as client:
                tools = await self._collect_tool_pages(client)
        return self._tool_values(tools)

    @staticmethod
    def _tool_values(tools: tuple[Any, ...]) -> tuple[dict[str, JsonValue], ...]:
        values: list[dict[str, JsonValue]] = []
        for tool in tools:
            value = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
            validate_json_value(value)
            values.append(value)
        return tuple(values)

    def list_tools(self) -> tuple[dict[str, JsonValue], ...]:
        return self._run(self._list_tools())

    async def _call_tool(
        self, name: str, arguments: dict[str, JsonValue],
        validate_catalog: Callable[[tuple[dict[str, JsonValue], ...]], None] | None = None,
    ) -> tuple[bool, dict[str, JsonValue]]:
        Client, create_mcp_http_client, streamable_http_client = self._sdk()
        from mcp import MCPError
        from mcp_types import REQUEST_TIMEOUT

        lost = False
        async with create_mcp_http_client(headers=self._request_headers(), auth=self.auth) as http_client:
            transport = streamable_http_client(self.component.url, http_client=http_client)
            async with Client(
                transport,
                mode="auto",
                raise_exceptions=False,
                read_timeout_seconds=self.timeout_seconds,
            ) as client:
                # The SDK's call_tool() may validate output only against the
                # FIRST tools/list page. A second-page Tool can otherwise
                # return malformed structured content without an exception.
                # Load ALL pages into the same session BEFORE any Tool call;
                # never retry an effect after a post-call schema failure.
                visible_tools = await self._collect_tool_pages(client)
                listed = any(tool.name == name for tool in visible_tools)
                rejected = None
                if validate_catalog is not None:
                    try:
                        validate_catalog(self._tool_values(visible_tools))
                    except ToolBridgeError as exc:
                        # Propagate the original decision after SDK task-group cleanup.
                        rejected = exc
                if listed and rejected is None:
                    try:
                        result = await client.call_tool(name, arguments)
                    except MCPError as exc:
                        if exc.code != REQUEST_TIMEOUT:
                            raise
                        lost = True
                    except TimeoutError:
                        lost = True
        if lost:
            raise McpToolResponseLost("MCP tools/call response timed out")
        if rejected is not None:
            raise rejected
        if not listed:
            # Raise after SDK session cleanup: an exception thrown inside
            # the task-group context is wrapped in a noisy ExceptionGroup.
            # No Tool effect was sent in the missing-listing case.
            raise ToolBridgeError(
                f"MCP Tool {name} is missing from tools/list",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        content = result.structured_content
        if result.is_error and not isinstance(content, dict):
            # Official MCP 2.x permits text-only Tool errors; this is a
            # provider failure, not a broken JSON-RPC or transport envelope.
            error_result = result.model_dump(mode="json", by_alias=True, exclude_none=True)
            validate_json_value(error_result)
            return True, error_result
        if not isinstance(content, dict):
            raise ToolBridgeError(
                f"MCP Tool {name} omitted structured object content",
                kind=ToolBridgeErrorKind.PROTOCOL_INVALID,
            )
        validate_json_value(content)
        return bool(result.is_error), dict(content)

    def call_tool(
        self, name: str, arguments: dict[str, JsonValue], *,
        validate_catalog: Callable[[tuple[dict[str, JsonValue], ...]], None] | None = None,
    ) -> tuple[bool, dict[str, JsonValue]]:
        validate_json_value(arguments)
        return self._run(self._call_tool(name, arguments, validate_catalog))


__all__ = [
    "HarnessMcpClient",
    "McpToolResponseLost",
    "LoopbackMcpEndpoint",
    "LoopbackClaimFinalizerEndpoint",
    "McpHttpEndpoint",
    "OfficialMcpClient",
]
