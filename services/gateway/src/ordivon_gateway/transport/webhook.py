"""Signed, single-hop delivery. Never follow redirects or re-resolve a validated peer."""

from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import socket
import time
from urllib.parse import urlsplit

import httpcore2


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


async def post_https(url: str, body: bytes, headers: dict[str, str]) -> tuple[int, bytes]:
    host = callback_host(url)
    parsed = urlsplit(url)
    target = parsed.path + ("?" + parsed.query if parsed.query else "")
    addresses = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    public = [ipaddress.ip_address(row[4][0]) for row in addresses]
    if not public or any(
        not addr.is_global
        or addr.is_multicast
        or addr.is_reserved
        or (
            isinstance(addr, ipaddress.IPv6Address)
            and (addr.ipv4_mapped or addr.sixtofour or addr.teredo)
        )
        for addr in public
    ):
        raise ValueError("callback destination not public")
    peer = httpcore2.URL(scheme="https", host=str(public[0]), port=443, target=target)
    async with httpcore2.AsyncConnectionPool() as pool:
        async with pool.stream(
            "POST",
            peer,
            headers={**headers, "Host": host},
            content=body,
            extensions={"sni_hostname": host},
        ) as response:
            # Delivery needs only status; challenge echoes are tiny.
            result = bytearray()
            if "webhook-id" in headers and headers["webhook-id"].startswith("msg_verification_"):
                async for chunk in response.aiter_stream():
                    if len(result) + len(chunk) > 4096:
                        raise ValueError("callback response too large")
                    result.extend(chunk)
            return response.status, bytes(result)
