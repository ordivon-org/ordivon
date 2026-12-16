"""Signed, single-hop delivery. Never follow redirects or re-resolve a validated peer."""

from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import json
import os
import socket
import stat
import struct
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpcore2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_OFFICIAL_CALLBACK_HOST = "connectors.api.openai.com"
_PROVIDER_SOCKET_UID = 0
_RESOLUTION_FRAME_MAX = 8192
_RESOLUTION_MAX_NS = 5_000_000_000
_PEER_CREDENTIALS = struct.Struct("3i")


class _TransportSocketIdentity(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    device: int = Field(ge=0, le=2**64 - 1)
    inode: int = Field(gt=0, le=2**64 - 1)


class _ProviderScope(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    v: int = Field(ge=1, le=1)
    host: str = Field(max_length=len(_OFFICIAL_CALLBACK_HOST))
    generation: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    transport: _TransportSocketIdentity


class _ProviderDescriptor(_ProviderScope):
    resolver: _TransportSocketIdentity


class _ProviderResolution(_ProviderScope):
    family: Literal["ipv4-only"]
    ipv4: list[str] = Field(min_length=1, max_length=48)
    ipv6: list[str] = Field(max_length=48)
    validThroughMonotonicNs: int = Field(gt=0, le=2**64 - 1)


@dataclass(frozen=True)
class _ProviderBinding:
    descriptor: _ProviderDescriptor
    file_identity: tuple[int, int, int, int, int]


def signing_key(secret: str) -> bytes:
    if not secret.startswith("whsec_"):
        raise ValueError("invalid webhook key")
    key = base64.b64decode(secret[6:], validate=True)
    if not 24 <= len(key) <= 64:
        raise ValueError("invalid webhook key")
    return key


def signed_headers(sub_id: str, event_id: str, body: bytes, secrets: list[str]) -> dict[str, str]:
    timestamp = str(int(time.time()))
    signed = f"{event_id}.{timestamp}.".encode() + body
    signatures = [
        "v1," + base64.b64encode(hmac.digest(signing_key(secret), signed, "sha256")).decode()
        for secret in secrets
    ]
    return {
        "Content-Type": "application/json",
        "webhook-id": event_id,
        "webhook-timestamp": timestamp,
        "webhook-signature": " ".join(signatures),
        "X-MCP-Subscription-Id": sub_id,
    }


def callback_host(url: str) -> str:
    parsed = urlsplit(url)
    if (
        not url.isascii()
        or not url.isprintable()
        or " " in url
        or "\\" in url
        or "#" in url
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.netloc != parsed.hostname
        or not parsed.path.startswith("/")
        or len(url) > 2048
    ):
        raise ValueError("invalid callback")
    return parsed.hostname


def check_callback_proxy_socket(host: str, path: Path) -> None:
    if host != _OFFICIAL_CALLBACK_HOST or not path.is_absolute() or ".." in path.parts:
        raise ValueError(
            "callback proxy requires the official receiver and an absolute Unix socket"
        )


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not (
            isinstance(address, ipaddress.IPv6Address)
            and (address.ipv4_mapped or address.sixtofour or address.teredo)
        )
    )


def _owned_socket_identity(path: Path) -> tuple[int, int]:
    found = path.stat(follow_symlinks=False)
    if found.st_uid != _PROVIDER_SOCKET_UID or not stat.S_ISSOCK(found.st_mode):
        raise ValueError("callback provider socket is not an owned Unix socket")
    return found.st_dev, found.st_ino


def _unique_json_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("callback provider reply is not a unique object")
    return result


def _require_fresh_provider_resolution(deadline: int) -> None:
    now = time.monotonic_ns()
    if not now < deadline <= now + _RESOLUTION_MAX_NS:
        raise ValueError("callback provider reply is not fresh")


def _provider_descriptor_is_read_only(fd: int) -> bool:
    return bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY)


def _descriptor_identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _decode_provider_frame(frame: bytes) -> object:
    if (
        not frame.endswith(b"\n")
        or frame.endswith(b"\r\n")
        or b"\n" in frame[:-1]
        or len(frame) > _RESOLUTION_FRAME_MAX
    ):
        raise ValueError("callback provider must return one bounded frame")
    return json.loads(frame, object_pairs_hook=_unique_json_fields)


def _provider_binding(transport: Path) -> _ProviderBinding:
    path = transport.with_name("generation.json")
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as reader:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != _PROVIDER_SOCKET_UID
            or stat.S_IMODE(info.st_mode) != 0o444
            or not _provider_descriptor_is_read_only(fd)
        ):
            raise ValueError("callback provider descriptor is not an owner read-only mount")
        identity = _descriptor_identity(info)
        frame = reader.read(_RESOLUTION_FRAME_MAX + 1)
        if identity != _descriptor_identity(os.fstat(fd)):
            raise ValueError("callback provider descriptor changed while reading")
    try:
        descriptor = _ProviderDescriptor.model_validate(_decode_provider_frame(frame))
    except ValidationError, ValueError:
        raise ValueError("invalid callback provider descriptor") from None
    if (
        descriptor.host != _OFFICIAL_CALLBACK_HOST
        or (descriptor.transport.device, descriptor.transport.inode)
        != _owned_socket_identity(transport)
        or (descriptor.resolver.device, descriptor.resolver.inode)
        != _owned_socket_identity(transport.with_name("resolve.sock"))
    ):
        raise ValueError("callback provider descriptor does not bind current sockets")
    return _ProviderBinding(descriptor, identity)


async def _provider_peer(
    transport: Path,
) -> tuple[ipaddress.IPv4Address, int, _ProviderBinding]:
    resolver = transport.with_name("resolve.sock")
    binding = _provider_binding(transport)
    reader, writer = await asyncio.open_unix_connection(resolver, limit=_RESOLUTION_FRAME_MAX)
    try:
        peer = writer.get_extra_info("socket")
        if peer is None:
            raise ValueError("callback resolver has no native socket witness")
        credentials = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEER_CREDENTIALS.size)
        if len(credentials) != _PEER_CREDENTIALS.size:
            raise ValueError("callback resolver has no native peer witness")
        _, uid, _ = _PEER_CREDENTIALS.unpack(credentials)
        if uid != _PROVIDER_SOCKET_UID:
            raise ValueError("callback resolver socket is not owner-bound")
        try:
            frame = await reader.readuntil(b"\n")
            if await reader.read(1):
                raise ValueError("callback provider must return one bounded frame")
        except asyncio.IncompleteReadError, asyncio.LimitOverrunError:
            raise ValueError("callback provider did not return a complete frame") from None
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()
    try:
        result = _ProviderResolution.model_validate(_decode_provider_frame(frame))
    except ValidationError, ValueError:
        raise ValueError("invalid callback provider reply") from None
    if (
        result.host != _OFFICIAL_CALLBACK_HOST
        or result.generation != binding.descriptor.generation
        or result.transport != binding.descriptor.transport
        or binding != _provider_binding(transport)
    ):
        raise ValueError("callback provider socket pair changed")
    _require_fresh_provider_resolution(result.validThroughMonotonicNs)
    ipv4 = tuple(ipaddress.IPv4Address(value) for value in result.ipv4)
    ipv6 = tuple(ipaddress.IPv6Address(value) for value in result.ipv6)
    if any(not _is_public(address) for address in (*ipv4, *ipv6)) or any(
        address.scope_id is not None for address in ipv6
    ):
        raise ValueError("callback provider selected non-public destination")
    # Exactly this owner route admits IPv4, not an implicit fallback on failure.
    return ipv4[0], result.validThroughMonotonicNs, binding


async def post_https(
    url: str, body: bytes, headers: dict[str, str], *, proxy_socket: Path | None = None
) -> tuple[int, bytes]:
    host = callback_host(url)
    if proxy_socket is not None:
        check_callback_proxy_socket(host, proxy_socket)
    parsed = urlsplit(url)
    target = parsed.path + ("?" + parsed.query if parsed.query else "")
    extensions: dict[str, object] = {"sni_hostname": host}
    if proxy_socket is None:
        addresses = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        public = [ipaddress.ip_address(row[4][0]) for row in addresses]
        if not public or any(not _is_public(address) for address in public):
            raise ValueError("callback destination not public")
        address = str(public[0])
        pool = httpcore2.AsyncConnectionPool()
    else:
        transport = proxy_socket
        resolved, deadline, binding = await _provider_peer(transport)
        _require_fresh_provider_resolution(deadline)
        address = str(resolved)

        async def guard_dial(event: str, _info: object) -> None:
            if event == "connection.connect_unix_socket.started":
                if _provider_binding(transport) != binding:
                    raise ValueError("callback provider changed before native dial")
                _require_fresh_provider_resolution(deadline)

        # This exact locked httpcore2 hook runs before opening the Unix socket.
        extensions["trace"] = guard_dial
        # The literal is HTTP origin metadata for CONNECT; native I/O uses only uds.
        pool = httpcore2.AsyncConnectionPool(
            proxy=httpcore2.Proxy("http://localhost"), uds=str(proxy_socket), retries=0
        )
    peer = httpcore2.URL(scheme="https", host=address, port=443, target=target)
    async with pool:
        async with pool.stream(
            "POST",
            peer,
            headers={**headers, "Host": host},
            content=body,
            extensions=extensions,
        ) as response:
            # Delivery needs only status; challenge echoes are tiny.
            result = bytearray()
            if "webhook-id" in headers and headers["webhook-id"].startswith("msg_verification_"):
                async for chunk in response.aiter_stream():
                    if len(result) + len(chunk) > 4096:
                        raise ValueError("callback response too large")
                    result.extend(chunk)
            return response.status, bytes(result)
