"""The scoped Runtime Wake MCP client, exclusively over the manager-owned Unix socket."""

from __future__ import annotations

import asyncio
import re
import stat
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from uuid import UUID

import httpx2
from mcp_types import (
    CallToolRequestParams,
    CallToolResult,
    ClientCapabilities,
    Implementation,
    InitializeRequestParams,
    InitializeResult,
    JSONRPCError,
    JSONRPCNotification,
    JSONRPCRequest,
    JSONRPCResponse,
    ListToolsResult,
)
from pydantic import TypeAdapter

WAKE_OWNER_SOCKET = Path("/run/ordivon-runtime-wake-owner/wake.sock")
_ENDPOINT = "http://localhost/wake/mcp"
_PROTOCOL = "2025-11-25"
_RESPONSE = TypeAdapter(JSONRPCResponse | JSONRPCError)
_MAX_REPLY_BYTES = 64 * 1024
_ACTIONS = {
    "wake.claim": frozenset(),
    "wake.current": frozenset(("eventId", "leaseToken")),
    "wake.finish": frozenset(("eventId", "leaseToken", "outcome")),
}
_FINISH = frozenset(
    (
        "send_started",
        "accepted",
        "duplicate",
        "expired",
        "no_subscription",
        "denied",
        "conflict",
        "timeout",
        "network",
    )
)


@dataclass(frozen=True)
class WakeOwnerEndpoint:
    socket: Path
    bearer: str = field(repr=False)


class WakeOwnerNotStarted(OSError):
    """The private owner attested to no action, or admission ended before its call."""


class WakeOwnerReplyUnknown(ConnectionError):
    """An attempted operation has no qualified reply; never replay it."""


def _custody(path: Path) -> tuple[int, int, int, int]:
    # The root-controlled socket namespace, not a group or a service UID,
    # identifies the expected manager. This is not mutual peer cryptography.
    root = Path("/run")
    if path == root or not path.is_relative_to(root) or ".." in path.parts:
        raise ValueError("wake owner must use the private runtime directory")
    parent_group = 0
    for parent in path.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("wake owner directory is not manager-controlled")
        if parent == path.parent:
            if stat.S_IMODE(info.st_mode) != 0o750:
                raise ValueError("wake owner directory is not dedicated")
            parent_group = info.st_gid
        if parent == root:
            break
    info = path.lstat()
    if (
        not stat.S_ISSOCK(info.st_mode)
        or info.st_uid != 0
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o660
        or parent_group == 0
        or info.st_gid != parent_group
    ):
        raise ValueError("wake owner requires a private manager-owned Unix socket")
    return info.st_dev, info.st_ino, info.st_uid, info.st_gid


def _structured(value, key: str):
    if not isinstance(value, dict) or set(value) != {key}:
        raise ValueError("unexpected wake owner result")
    return value[key]


def _outcome(value: str) -> dict[str, str | int]:
    if value in _FINISH:
        return {"kind": value}
    if match := re.fullmatch(r"http_([13-5][0-9]{2})", value):
        return {"kind": "http_status", "status": int(match[1])}
    raise ValueError("unsupported private wake outcome")


class WakeOwnerClient:
    """One authenticated generated session and exact local route for a worker lifetime."""

    def __init__(self, endpoint: WakeOwnerEndpoint):
        self.endpoint = endpoint
        self.generation = _custody(endpoint.socket)
        self.closed = False
        self._ids = count(1)
        self._http = httpx2.AsyncClient(
            transport=httpx2.AsyncHTTPTransport(
                uds=str(endpoint.socket), trust_env=False, retries=0
            ),
            trust_env=False,
            follow_redirects=False,
            headers={
                "Authorization": "Bearer " + endpoint.bearer,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": _PROTOCOL,
            },
            timeout=3,
        )

    def _same_route(self):
        try:
            return _custody(self.endpoint.socket) == self.generation
        except OSError, ValueError:
            return False

    async def _post(self, message: JSONRPCRequest | JSONRPCNotification):
        if self.closed or not self._same_route():
            raise WakeOwnerNotStarted("private wake owner route changed")
        try:
            # Using official typed envelopes over one standard AF_UNIX POST
            # avoids the streaming SDK's child-task cancellation and relist/reissue.
            async with self._http.stream(
                "POST", _ENDPOINT, json=message.model_dump(by_alias=True, exclude_none=True)
            ) as response:
                if not self._same_route() or "mcp-session-id" in response.headers:
                    raise ValueError("private wake owner must be same-route and stateless")
                if isinstance(message, JSONRPCNotification):
                    if response.status_code != 202:
                        raise ValueError("private wake owner notification rejected")
                    return None
                if response.status_code != 200:
                    raise WakeOwnerReplyUnknown("private wake owner did not confirm the request")
                if response.headers.get("content-type", "").split(";", 1)[0] != "application/json":
                    raise ValueError("private wake owner reply is not JSON")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_REPLY_BYTES:
                        raise ValueError("private wake owner reply exceeds bound")
                    body.extend(chunk)
                reply = _RESPONSE.validate_json(bytes(body), extra="forbid")
                if not self._same_route() or reply.id != message.id:
                    raise ValueError("private wake owner reply not bound")
                if isinstance(reply, JSONRPCError):
                    data = reply.error.data
                    if (
                        reply.error.code in (-32061, -32063)
                        and isinstance(data, dict)
                        and data.get("commitState") == "not_started"
                        and data.get("retryClass") == "observe_then_reassess"
                    ):
                        raise WakeOwnerNotStarted("private wake owner did not start the action")
                    raise WakeOwnerReplyUnknown("private wake owner result unavailable")
                return reply.result
        except WakeOwnerNotStarted, WakeOwnerReplyUnknown:
            raise
        except (OSError, TimeoutError, httpx2.HTTPError, ValueError) as error:
            raise WakeOwnerReplyUnknown("private wake owner result unavailable") from error

    async def _request(self, method: str, params: dict):
        return await self._post(
            JSONRPCRequest(jsonrpc="2.0", id=next(self._ids), method=method, params=params)
        )

    async def qualify(self):
        result = ListToolsResult.model_validate(await self._request("tools/list", {}))
        if (
            result.next_cursor is not None
            or result.result_type != "complete"
            or result.cache_scope != "private"
            or result.ttl_ms != 0
            or len(result.tools) != len(_ACTIONS)
            or set(_ACTIONS) != {tool.name for tool in result.tools}
        ):
            raise ValueError("unexpected private wake owner surface")
        for tool in result.tools:
            schema = tool.input_schema
            if (
                schema.get("type") != "object"
                or frozenset(schema.get("properties", {})) != _ACTIONS[tool.name]
                or frozenset(schema.get("required", [])) != _ACTIONS[tool.name]
            ):
                raise ValueError("unexpected private wake owner contract")

    @classmethod
    async def connect(cls, endpoint: WakeOwnerEndpoint):
        session = cls(endpoint)
        try:
            result = InitializeResult.model_validate(
                await session._request(
                    "initialize",
                    InitializeRequestParams(
                        protocolVersion=_PROTOCOL,
                        capabilities=ClientCapabilities(),
                        clientInfo=Implementation(name="ordivon-gateway-wake", version="1"),
                    ).model_dump(by_alias=True, exclude_none=True),
                )
            )
            if (
                result.protocol_version != _PROTOCOL
                or result.server_info.name != "ordivon-runtime-wake-owner"
                or result.capabilities.tools is None
            ):
                raise ValueError("unexpected private wake owner protocol")
            await session._post(
                JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized")
            )
            await session.qualify()
        except BaseException:
            await session.close()
            raise
        return session

    def invalidate(self):
        self.closed = True

    async def close(self):
        self.invalidate()
        await self._http.aclose()

    async def _call(self, name: str, args: dict, key: str):
        result = await self._request(
            "tools/call",
            CallToolRequestParams(name=name, arguments=args).model_dump(
                by_alias=True, exclude_none=True
            ),
        )
        try:
            parsed = CallToolResult.model_validate(result)
            if parsed.is_error or parsed.result_type != "complete":
                raise ValueError("wake owner result not qualified")
            return _structured(parsed.structured_content, key)
        except ValueError as error:
            raise WakeOwnerReplyUnknown("private wake owner result unavailable") from error

    async def claim(self):
        # Reuse the actual external Event signature/identity contract, with the
        # one private lease field removed before the existing Bridge sees it.
        from .mcp_events import Event

        wire = await self._call("wake.claim", {}, "event")
        if wire is None:
            return None
        try:
            if not isinstance(wire, dict):
                raise ValueError
            event = Event.model_validate(
                {k: v for k, v in wire.items() if k != "leaseToken"}, strict=True
            )
            token = wire.get("leaseToken")
            if type(token) is not str or str(UUID(token)) != token:
                raise ValueError
            event.encode()
        except ValueError, TypeError:
            raise WakeOwnerReplyUnknown("private wake owner claim not qualified") from None
        return {
            "event_id": event.eventId,
            "runtime_id": event.runtimeId,
            "job_id": event.jobId,
            "event_sequence": event.eventSequence,
            "topic_id": event.topicId,
            "revision": event.revision,
            "status": event.status,
            "timestamp": event.timestamp,
            "lease_token": token,
        }

    async def current(self, binding: tuple):
        event_id, lease = binding
        result = await self._call(
            "wake.current", {"eventId": event_id, "leaseToken": lease}, "current"
        )
        if type(result) is not bool:
            raise WakeOwnerReplyUnknown("private wake owner current reply not qualified")
        return result

    async def finish(self, binding: tuple, outcome: str):
        event_id, lease = binding
        result = await self._call(
            "wake.finish",
            {"eventId": event_id, "leaseToken": lease, "outcome": _outcome(outcome)},
            "committed",
        )
        if type(result) is not bool:
            raise WakeOwnerReplyUnknown("private wake owner finish reply not qualified")
        return result

    async def recheck(self):
        standing = "unavailable"
        try:
            async with asyncio.timeout(3):
                await self.qualify()
                return None
        except ValueError:
            standing = "unqualified"
        except OSError, TimeoutError, httpx2.HTTPError:
            pass
        self.invalidate()
        return standing
