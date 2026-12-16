"""Opt-in, single-consumer MCP Events pilot; Runtime/Host own business state."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

import httpcore2
from cryptography.fernet import Fernet
from mcp import MCPError
from mcp.server.context import CallNext, ServerRequestContext
from pydantic import BaseModel, ConfigDict, Field

from ..security import CapabilityAuthorizer, EventPermission, IngressIdentity
from .wake_owner_client import WakeOwnerEndpoint
from .webhook import (
    callback_host,
    check_callback_proxy_socket,
    post_https,
    signed_headers,
    signing_key,
)

TOPIC = "topic:gateway:attention"
NAME = "ordivon.attention_required"
_catalog_log = logging.getLogger(__name__ + ".catalog")
_subscription_log = logging.getLogger(__name__ + ".subscription")
Post = Callable[[str, bytes, dict[str, str]], Awaitable[tuple[int, bytes]]]


def _observe_catalog(phase: str, count: int | Literal["not-returned"]) -> None:
    """Best-effort wire metadata only; a broken log sink cannot change MCP."""
    with suppress(Exception):
        _catalog_log.info("mcp_events phase=%s count=%s", phase, count)


# Fixed internal markers only. Never attach user, RPC, callback or event material.
EventOperation = Literal["subscribe", "challenge", "persist", "unsubscribe"]
EventOutcome = Literal[
    "received",
    "unbound",
    "invalid_shape",
    "callback_rejected",
    "denied",
    "authorized",
    "other_active",
    "store_unavailable",
    "transport_not_ready",
    "attempted",
    "timeout",
    "failed",
    "non_2xx",
    "echo_mismatch",
    "verified",
    "cached",
    "committed",
    "unconfirmed",
    "removed",
    "not_present",
]


def _observe_event_operation(phase: EventOperation, outcome: EventOutcome) -> None:
    """Best-effort metadata; an observation never controls an MCP response."""
    with suppress(Exception):
        _subscription_log.info("mcp_events operation=%s outcome=%s", phase, outcome)


class Closed(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Filter(Closed):
    topicId: Literal[TOPIC]


class Data(Filter):
    runtimeId: str = Field(pattern="^[A-Za-z0-9_.:-]{1,128}$")
    jobId: str = Field(pattern="^[A-Za-z0-9_.:-]{1,128}$")
    eventSequence: int = Field(ge=1, le=2**53 - 1)
    revision: int = Field(ge=1, le=2**53 - 1)
    status: Literal["failed", "timed_out", "lost", "orphaned"]


class Event(Data):
    eventId: str
    timestamp: str

    def encode(self) -> bytes:
        if self.eventId != f"runtime/{self.runtimeId}/{self.jobId}/{self.eventSequence}":
            raise ValueError("noncanonical event identity")
        occurrence = datetime.fromisoformat(self.timestamp)
        if occurrence.tzinfo is None:
            raise ValueError("timezone required")
        return _encoded(
            {
                "name": NAME,
                "eventId": self.eventId,
                "cursor": None,
                "timestamp": _utc(occurrence),
                "data": self.model_dump(exclude={"eventId", "timestamp"}),
            }
        )


class Callback(Closed):
    mode: Literal["webhook"]
    url: str = Field(repr=False, max_length=2048)


class SignedCallback(Callback):
    secret: str = Field(repr=False, max_length=96)


class Unsubscribe(Closed):
    name: Literal[NAME]
    arguments: Filter
    delivery: Callback


class Subscribe(Unsubscribe):
    delivery: SignedCallback
    ttlMs: int | None = Field(default=None, gt=0)
    cursor: None = None


class Subscription(Closed):
    id: str
    principal: str
    issuer: str
    url: str = Field(repr=False)
    secret: str = Field(repr=False)
    expires: float
    verified: float
    old_secret: str | None = Field(default=None, repr=False)
    rotate_until: float = 0
    accepted: dict[str, str] = Field(default_factory=dict)


def _utc(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _encoded(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sub_id(identity: IngressIdentity, url: str) -> str:
    value = _encoded(
        {
            "principal": identity.principal,
            "issuer": identity.issuer,
            "name": NAME,
            "arguments": {"topicId": TOPIC},
            "url": url,
        }
    )
    return "sub_" + hashlib.sha256(value).hexdigest()


def _endpoint_error(reason: str) -> MCPError:
    return MCPError(-32015, "CallbackEndpointError", {"reason": reason})


type TransportUnavailable = Literal["unavailable", "unqualified"]


@dataclass(frozen=True, eq=False)
class WakeTransportAdmission:
    """A private, non-reusable generation for a qualified worker connection."""

    still_ready: Callable[[], Awaitable[TransportUnavailable | None]] | None = None


class EventBridge:
    """One single-writer store per pilot, using a caller-managed encryption key."""

    def __init__(
        self,
        file: Path,
        key: bytes,
        callback_host: str,
        post: Post = post_https,
        *,
        database: tuple[str, int, str, str] | None = None,
        wake_owner: WakeOwnerEndpoint | None = None,
        ingress: IngressIdentity | None = None,
        callback_proxy_socket: Path | None = None,
    ):
        if file.parent.stat().st_mode & 0o077:
            raise ValueError("private subscription directory required")
        self.ingress = ingress
        if database is not None and wake_owner is not None:
            raise ValueError("choose one private event transport")
        self._backend = wake_owner if wake_owner is not None else database
        self._transport: WakeTransportAdmission | TransportUnavailable = (
            WakeTransportAdmission() if self._backend is None else "unavailable"
        )
        self._path = file
        self._cipher = Fernet(key)
        self._host = callback_host
        if callback_proxy_socket is not None:
            if post is not post_https:
                raise ValueError("callback proxy requires the native transport")
            check_callback_proxy_socket(callback_host, callback_proxy_socket)
        self._proxied = callback_proxy_socket is not None
        self._post = (
            post
            if callback_proxy_socket is None
            else partial(post_https, proxy_socket=callback_proxy_socket)
        )
        self._lock = asyncio.Lock()
        self._pep = None

    @asynccontextmanager
    async def running(self):
        if self._backend is None:
            yield
            return
        from .wake_transport import worker

        async with worker(self, self._backend, self._path.parent):
            yield

    def transport_qualified(
        self, still_ready: Callable[[], Awaitable[TransportUnavailable | None]]
    ) -> None:
        self._transport = WakeTransportAdmission(still_ready)

    def transport_degraded(self, standing: TransportUnavailable) -> None:
        self._transport = standing

    def _require_transport(
        self, expected: WakeTransportAdmission | None = None
    ) -> WakeTransportAdmission:
        current = self._transport
        if isinstance(current, WakeTransportAdmission) and (
            expected is None or current is expected
        ):
            return current
        standing = "changed" if isinstance(current, WakeTransportAdmission) else current
        _observe_event_operation("subscribe", "transport_not_ready")
        raise MCPError(
            -32000,
            "Event transport is not ready",
            {"reason": "event_transport_not_ready", "standing": standing},
        )

    async def subscribed(self) -> bool:
        async with self._lock:
            return self._load() is not None

    def bind(self, authorizer: CapabilityAuthorizer):
        if self._pep is not None:
            raise ValueError("pilot already bound")
        self._pep = EventPermission(authorizer, NAME, TOPIC, self._host)
        return self

    def _save(self, sub: Subscription | None) -> None:
        if sub is None:
            self._path.unlink(missing_ok=True)
        else:
            with tempfile.NamedTemporaryFile(dir=self._path.parent, delete=False) as stream:
                stream.write(self._cipher.encrypt(sub.model_dump_json().encode()))
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(stream.name, self._path)
        directory = os.open(self._path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _load(self) -> Subscription | None:
        try:
            data = self._path.read_bytes()
        except FileNotFoundError:
            return None
        sub = Subscription.model_validate_json(self._cipher.decrypt(data))
        owner = IngressIdentity(sub.principal, sub.issuer)
        if (
            sub.id != _sub_id(owner, sub.url)
            or callback_host(sub.url) != self._host
            or (self.ingress is not None and self.ingress != owner)
        ):
            raise ValueError("subscription binding mismatch")
        if sub.expires <= time.time():
            self._save(None)
            return None
        if sub.old_secret and time.time() >= sub.rotate_until:
            sub.old_secret = None
            self._save(sub)
        return sub

    async def _allowed(
        self, owner: IngressIdentity, method: str, sub_id: str | None = None
    ) -> bool:
        if self._pep is None or (self.ingress is not None and owner != self.ingress):
            return False
        return await self._pep.allows(owner, method, sub_id)

    async def __call__(self, ctx: ServerRequestContext, call_next: CallNext):
        method = ctx.method
        if method in ("initialize", "server/discover"):
            result = await call_next(ctx)
            if EventPermission.identity(ctx, self.ingress) is not None:
                result["capabilities"]["events"] = {}
            # Discover counts advertised Events capabilities, not event definitions.
            capabilities = result.get("capabilities")
            _observe_catalog(
                method, int(isinstance(capabilities, dict) and "events" in capabilities)
            )
            return result
        if (
            method not in ("events/list", "events/subscribe", "events/unsubscribe")
            or ctx.request_id is None
        ):
            return await call_next(ctx)
        operation = (
            "subscribe"
            if method == "events/subscribe"
            else "unsubscribe"
            if method == "events/unsubscribe"
            else None
        )
        if operation is not None:
            _observe_event_operation(operation, "received")
        owner = EventPermission.identity(ctx, self.ingress)
        if owner is None:
            if method == "events/list":
                _observe_catalog("events/list:unbound", "not-returned")
            elif operation is not None:
                _observe_event_operation(operation, "unbound")
            raise MCPError(-32003, "Verified ingress required")
        params = dict(ctx.params or {})
        params.pop("_meta", None)
        if method == "events/list":
            if params not in ({}, {"cursor": None}):
                _observe_catalog("events/list:invalid_shape", "not-returned")
                raise MCPError(-32602, "Invalid cursor")
            if not await self._allowed(owner, method):
                _observe_catalog("events/list", 0)
                return {"events": []}
            result = {
                "events": [
                    {
                        "name": NAME,
                        "delivery": ["webhook"],
                        "description": "A terminal Runtime exception on the isolated Ordivon test Topic.",
                        "inputSchema": Filter.model_json_schema(),
                        "payloadSchema": Data.model_json_schema(),
                    }
                ]
            }
            _observe_catalog("events/list", len(result["events"]))
            return result
        callback_rejected = False
        try:
            spec = (Subscribe if method == "events/subscribe" else Unsubscribe).model_validate(
                params
            )
            if callback_host(spec.delivery.url) != self._host:
                callback_rejected = True
                raise ValueError("unapproved receiver")
            if isinstance(spec, Subscribe):
                signing_key(spec.delivery.secret)
        except ValueError:
            if operation is not None:
                _observe_event_operation(
                    operation, "callback_rejected" if callback_rejected else "invalid_shape"
                )
            raise MCPError(-32602, "Invalid event parameters") from None
        sub_id = _sub_id(owner, spec.delivery.url)
        async with self._lock:
            if not await self._allowed(owner, method, sub_id):
                if operation is not None:
                    _observe_event_operation(operation, "denied")
                raise MCPError(-32003, "Subscription denied")
            if operation is not None:
                _observe_event_operation(operation, "authorized")
            try:
                current = self._load()
            except Exception:
                if operation is not None:
                    _observe_event_operation(operation, "store_unavailable")
                raise
            if isinstance(spec, Subscribe):
                if current and current.id != sub_id:
                    _observe_event_operation("subscribe", "other_active")
                    raise MCPError(-32003, "Subscription denied")
                admission = self._require_transport()
                return await self._subscribe(owner, sub_id, spec, current, admission)
            if current and current.id == sub_id:
                try:
                    self._save(None)
                except Exception:
                    _observe_event_operation("unsubscribe", "unconfirmed")
                    raise
                _observe_event_operation("unsubscribe", "removed")
            else:
                _observe_event_operation("unsubscribe", "not_present")
            return {}

    async def _subscribe(
        self,
        owner: IngressIdentity,
        sub_id: str,
        spec: Subscribe,
        current: Subscription | None,
        admission: WakeTransportAdmission,
    ):
        key = spec.delivery.secret
        verified = current.verified if current else 0
        if time.time() >= verified + 300:
            challenge = secrets.token_urlsafe(32)
            body = _encoded({"type": "verification", "challenge": challenge})
            headers = signed_headers(
                sub_id, "msg_verification_" + secrets.token_hex(16), body, [key]
            )
            _observe_event_operation("challenge", "attempted")
            failure: EventOutcome = "failed"
            try:
                async with asyncio.timeout(5):
                    status, raw = await self._post(spec.delivery.url, body, headers)
                if not 200 <= status < 300:
                    failure = "non_2xx"
                    raise ValueError
                if len(raw) > 4096:
                    raise ValueError
                echo = json.loads(raw)
                if (
                    not isinstance(echo, dict)
                    or not isinstance(echo.get("challenge"), str)
                    or not hmac.compare_digest(echo["challenge"].encode(), challenge.encode())
                ):
                    failure = "echo_mismatch"
                    raise ValueError
            except TimeoutError, httpcore2.TimeoutException:
                _observe_event_operation("challenge", "timeout")
                raise _endpoint_error("timeout") from None
            except (
                OSError,
                ValueError,
                httpcore2.NetworkError,
                httpcore2.ProtocolError,
                httpcore2.ProxyError,
            ):
                _observe_event_operation("challenge", failure)
                raise _endpoint_error("challenge_failed") from None
            verified = time.time()
            _observe_event_operation("challenge", "verified")
        else:
            _observe_event_operation("challenge", "cached")
        self._require_transport(admission)
        if admission.still_ready is not None:
            loss = await admission.still_ready()
            if loss is not None and self._transport is admission:
                self.transport_degraded(loss)
        self._require_transport(admission)
        now = time.time()
        expires = now + min(spec.ttlMs or 3600000, 3600000) / 1000
        sub = current or Subscription(
            id=sub_id,
            principal=owner.principal,
            issuer=owner.issuer,
            url=spec.delivery.url,
            secret=key,
            expires=expires,
            verified=verified,
        )
        if sub.secret != key:
            sub.old_secret, sub.secret, sub.rotate_until = sub.secret, key, now + 60
        sub.verified, sub.expires = verified, expires
        try:
            self._save(sub)
        except Exception:
            _observe_event_operation("persist", "unconfirmed")
            raise
        _observe_event_operation("persist", "committed")
        return {
            "id": sub_id,
            "refreshBefore": _utc(datetime.fromtimestamp(expires, UTC)),
            "cursor": None,
            "truncated": False,
        }

    async def deliver(
        self,
        event: Mapping[str, Any],
        current: Callable[[], Awaitable[bool]] | None = None,
        *,
        begin_send: Callable[[], Awaitable[bool]] | None = None,
    ) -> dict[str, str]:
        """Report transport only; a durable claim never retries an ambiguous POST."""
        message = Event.model_validate(event)
        body = message.encode()
        digest = hashlib.sha256(body).hexdigest()
        first = None
        for delay in (0,) if begin_send is not None else (0, 1, 2):
            if delay:
                await asyncio.sleep(delay)
            async with self._lock:
                sub = self._load()
                if not sub or (first and sub.id != first):
                    return {first: "expired"} if first else {}
                first = sub.id
                owner = IngressIdentity(sub.principal, sub.issuer)
                if not await self._allowed(owner, "events/deliver", sub.id):
                    return {sub.id: "denied"}
                if current is not None and not await current():
                    return {sub.id: "fenced"}
                if sub.expires <= time.time():
                    return {sub.id: "expired"}
                if previous := sub.accepted.get(message.eventId):
                    return {sub.id: "duplicate" if previous == digest else "conflict"}
                if self._proxied and begin_send is None:
                    return {sub.id: "fenced"}
                keys = [sub.secret]
                if sub.old_secret and time.time() < sub.rotate_until:
                    keys.append(sub.old_secret)
                headers = signed_headers(sub.id, message.eventId, body, keys)
                if begin_send is not None:
                    if not await begin_send():
                        return {sub.id: "fenced"}
                    # A committed send fence is not proof of a network effect.
                    if sub.expires <= time.time():
                        return {sub.id: "expired"}
                    # Refresh the same exact permission after awaiting the fence.
                    # This narrows, but cannot make revocation and POST atomic.
                    if not await self._allowed(owner, "events/deliver", sub.id):
                        return {sub.id: "denied"}
                    if sub.expires <= time.time():
                        return {sub.id: "expired"}
                try:
                    async with asyncio.timeout(5):
                        code, _ = await self._post(sub.url, body, headers)
                except TimeoutError, httpcore2.TimeoutException:
                    reason = "timeout"
                except (
                    OSError,
                    httpcore2.NetworkError,
                    httpcore2.ProtocolError,
                    httpcore2.ProxyError,
                ):
                    reason = "network"
                except ValueError:
                    return {sub.id: "denied"}
                else:
                    if 200 <= code < 300:
                        sub.accepted[message.eventId] = digest
                        self._save(sub)
                        return {sub.id: "accepted"}
                    reason = f"http_{code}"
                    if code == 410:
                        self._save(None)
                    if code not in (408, 429) and not 500 <= code < 600:
                        return {sub.id: reason}
        return {first: reason}


async def deliver_claim(
    bridge: EventBridge,
    row: Mapping[str, Any],
    current: Callable[[], Awaitable[bool]] | None = None,
    *,
    begin_send: Callable[[], Awaitable[bool]] | None = None,
) -> str:
    """Closed projection: no lease token, command, log or user text crosses the wire."""
    stamp = row["timestamp"]
    result = await bridge.deliver(
        {
            "eventId": row["event_id"],
            "runtimeId": row["runtime_id"],
            "jobId": row["job_id"],
            "eventSequence": row["event_sequence"],
            "topicId": row["topic_id"],
            "revision": row["revision"],
            "status": row["status"],
            "timestamp": stamp.isoformat() if isinstance(stamp, datetime) else stamp,
        },
        current,
        begin_send=begin_send,
    )
    return next(iter(result.values()), "no_subscription")
