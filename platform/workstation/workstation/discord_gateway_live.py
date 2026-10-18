#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import inspect
import json
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import discord as _discord
except ModuleNotFoundError:  # optional until the discord dependency group is installed
    _discord = None

from .discord_user_provider import load_user_token


class DiscordGatewayLiveError(RuntimeError):
    pass


def _iso_now() -> str:
    return datetime.now(UTC).isoformat()


def _id(value: Any) -> str | None:
    raw = getattr(value, "id", value)
    return None if raw is None else str(raw)


def _guild_id(value: Any) -> str | None:
    guild = getattr(value, "guild", None)
    return _id(guild) or _id(getattr(value, "guild_id", None))


def _channel_id(value: Any) -> str | None:
    channel = getattr(value, "channel", None)
    return _id(channel) or _id(getattr(value, "channel_id", None))


def _enum(value: Any) -> str | int | None:
    if value is None:
        return None
    name = getattr(value, "name", None)
    if name is not None:
        return str(name)
    raw = getattr(value, "value", None)
    if isinstance(raw, (str, int)):
        return raw
    return str(value)


def _jsonable(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        return repr(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(child, depth=depth + 1) for key, child in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(child, depth=depth + 1) for child in value]
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        with contextlib.suppress(Exception):
            result = to_dict()
            if isinstance(result, Mapping):
                return _jsonable(result, depth=depth + 1)
    raw = getattr(value, "__dict__", None)
    if isinstance(raw, Mapping):
        public = {
            str(key): child
            for key, child in raw.items()
            if not str(key).startswith("_")
        }
        if public:
            return _jsonable(public, depth=depth + 1)
    return str(value)


def _raw_payload(value: Any) -> dict[str, Any] | None:
    data = getattr(value, "data", None)
    if isinstance(data, Mapping):
        return _jsonable(data)
    if isinstance(value, Mapping):
        return _jsonable(value)
    return None


def _serialize_user(user: Any) -> dict[str, Any] | None:
    if user is None:
        return None
    return {
        "id": _id(user),
        "name": getattr(user, "name", None),
        "displayName": getattr(user, "display_name", None),
        "globalName": getattr(user, "global_name", None),
        "bot": bool(getattr(user, "bot", False)),
    }


def _serialize_attachment(item: Any) -> dict[str, Any]:
    return {
        "id": _id(item),
        "filename": getattr(item, "filename", None),
        "size": getattr(item, "size", None),
        "url": getattr(item, "url", None),
        "proxyUrl": getattr(item, "proxy_url", None),
        "contentType": getattr(item, "content_type", None),
        "height": getattr(item, "height", None),
        "width": getattr(item, "width", None),
        "ephemeral": bool(getattr(item, "ephemeral", False)),
    }


def _serialize_reaction(item: Any) -> dict[str, Any]:
    return {
        "emoji": str(getattr(item, "emoji", "")),
        "count": getattr(item, "count", None),
        "me": bool(getattr(item, "me", False)),
    }


def _serialize_message(message: Any) -> dict[str, Any]:
    reference = getattr(message, "reference", None)
    return {
        "id": _id(message),
        "guildId": _guild_id(message),
        "channelId": _channel_id(message),
        "author": _serialize_user(getattr(message, "author", None)),
        "content": getattr(message, "content", ""),
        "createdAt": _jsonable(getattr(message, "created_at", None)),
        "editedAt": _jsonable(getattr(message, "edited_at", None)),
        "type": _enum(getattr(message, "type", None)),
        "pinned": bool(getattr(message, "pinned", False)),
        "attachments": [
            _serialize_attachment(item)
            for item in (getattr(message, "attachments", ()) or ())
        ],
        "embeds": [
            _jsonable(item) for item in (getattr(message, "embeds", ()) or ())
        ],
        "reactions": [
            _serialize_reaction(item)
            for item in (getattr(message, "reactions", ()) or ())
        ],
        "mentions": [
            _id(item) for item in (getattr(message, "mentions", ()) or ())
        ],
        "reference": (
            {
                "messageId": _id(getattr(reference, "message_id", None)),
                "channelId": _id(getattr(reference, "channel_id", None)),
                "guildId": _id(getattr(reference, "guild_id", None)),
            }
            if reference is not None
            else None
        ),
    }


def _serialize_thread(thread: Any) -> dict[str, Any]:
    parent = getattr(thread, "parent", None)
    return {
        "id": _id(thread),
        "guildId": _guild_id(thread),
        "parentId": _id(parent) or _id(getattr(thread, "parent_id", None)),
        "name": getattr(thread, "name", None),
        "type": _enum(getattr(thread, "type", None)),
        "archived": getattr(thread, "archived", None),
        "locked": getattr(thread, "locked", None),
        "invitable": getattr(thread, "invitable", None),
        "autoArchiveDuration": getattr(thread, "auto_archive_duration", None),
        "appliedTagIds": [
            _id(tag) for tag in (getattr(thread, "applied_tags", ()) or ())
        ],
    }


@dataclass(frozen=True)
class GatewayEvent:
    event_id: str
    event_type: str
    observed_at: str
    gateway_sequence: int | None
    session_digest: str | None
    guild_id: str | None = None
    channel_id: str | None = None
    thread_id: str | None = None
    message_id: str | None = None
    user_id: str | None = None
    payload: Any = None
    raw: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord.gateway-event",
            "eventId": self.event_id,
            "eventType": self.event_type,
            "observedAt": self.observed_at,
            "gatewaySequence": self.gateway_sequence,
            "sessionDigest": self.session_digest,
            "guildId": self.guild_id,
            "channelId": self.channel_id,
            "threadId": self.thread_id,
            "messageId": self.message_id,
            "userId": self.user_id,
            "payload": _jsonable(self.payload),
            "raw": _jsonable(self.raw),
        }


@dataclass
class GatewayCheckpoint:
    schema_version: int = 1
    run_count: int = 0
    connection_count: int = 0
    resume_count: int = 0
    disconnect_count: int = 0
    event_count: int = 0
    dropped_event_count: int = 0
    last_gateway_sequence: int | None = None
    last_session_digest: str | None = None
    last_event_id: str | None = None
    last_event_type: str | None = None
    last_event_at: str | None = None
    ready: bool = False
    opened_at: str | None = None
    closed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["schemaVersion"] = value.pop("schema_version")
        value["kind"] = "ordivon.discord.gateway-checkpoint"
        return value


_LIFECYCLE_EVENT_TYPES = frozenset(
    {
        "gateway.connect",
        "gateway.ready",
        "gateway.disconnect",
        "gateway.resumed",
    }
)


_EVENT_NAMES = (
    "on_connect",
    "on_disconnect",
    "on_resumed",
    "on_ready",
    "on_message",
    "on_raw_message_edit",
    "on_raw_message_delete",
    "on_raw_bulk_message_delete",
    "on_raw_reaction_add",
    "on_raw_reaction_remove",
    "on_raw_reaction_clear",
    "on_raw_reaction_clear_emoji",
    "on_thread_create",
    "on_thread_update",
    "on_raw_thread_delete",
    "on_thread_join",
    "on_thread_remove",
    "on_thread_member_join",
    "on_thread_member_remove",
    "on_raw_thread_member_remove",
)


class DiscordGatewayLiveAdapter:
    """On-demand discord.py-self Gateway adapter for Agent-facing live events."""

    def __init__(
        self,
        token: str | None = None,
        *,
        client: Any | None = None,
        provider: Any | None = None,
        checkpoint_path: str | Path | None = None,
        queue_limit: int = 4096,
        cache_messages: int | None = 1000,
        capture_raw_gateway: bool = False,
    ) -> None:
        if provider is not None and client is not None:
            raise DiscordGatewayLiveError("provider and client are mutually exclusive")
        if queue_limit < 1:
            raise DiscordGatewayLiveError("queue_limit must be positive")

        self._provider = provider
        self._attached = False
        if provider is not None:
            resolved_client = getattr(provider, "_client", None)
            if resolved_client is None:
                raise DiscordGatewayLiveError("provider does not expose a Discord client")
            self._token = None
            self._client = resolved_client
        else:
            if not token or not token.strip():
                raise DiscordGatewayLiveError("Discord user token is empty")
            self._token = token.strip()
            self._client = client or self._create_client(
                cache_messages=cache_messages,
                capture_raw_gateway=capture_raw_gateway,
            )

        self._capture_raw_gateway = capture_raw_gateway
        self._debug_events_previous: bool | None = None
        self._debug_existing_ws: Any | None = None
        self._debug_existing_ws_log_had_instance = False
        self._debug_existing_ws_log_original: Any = None
        self._checkpoint_path = Path(checkpoint_path) if checkpoint_path else None
        self._checkpoint_loaded = False
        self._checkpoint_load_error: str | None = None
        self._checkpoint = self._load_checkpoint()
        self._queue: asyncio.Queue[GatewayEvent] = asyncio.Queue(maxsize=queue_limit)
        self._runner: asyncio.Task[Any] | None = None
        self._listeners: dict[str, dict[str, Any]] = {}
        self._local_counter = 0
        self._recent_event_ids: deque[str] = deque(maxlen=8192)
        self._recent_event_id_set: set[str] = set()

    @staticmethod
    def _create_client(*, cache_messages: int | None, capture_raw_gateway: bool) -> Any:
        if _discord is None:
            raise DiscordGatewayLiveError(
                "discord.py-self is not installed; install dependency group 'discord'"
            )
        return _discord.Client(
            max_messages=cache_messages,
            enable_debug_events=capture_raw_gateway,
            guild_subscriptions=True,
            chunk_guilds_at_startup=False,
        )

    @property
    def client(self) -> Any:
        return self._client

    @property
    def checkpoint(self) -> GatewayCheckpoint:
        return GatewayCheckpoint(**asdict(self._checkpoint))

    def status(self) -> dict[str, Any]:
        runner_error = None
        if self._runner is not None and self._runner.done() and not self._runner.cancelled():
            with contextlib.suppress(Exception):
                error = self._runner.exception()
                if error is not None:
                    runner_error = f"{type(error).__name__}: {error}"
        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord.gateway-status",
            "providerId": "provider/discord/discord-py-self-gateway-v1",
            "running": self._is_running(),
            "lifecycleMode": "provider-attached" if self._provider is not None else "standalone",
            "queueDepth": self._queue.qsize(),
            "captureRawGateway": self._capture_raw_gateway,
            "runnerError": runner_error,
            "checkpointLoaded": self._checkpoint_loaded,
            "checkpointLoadError": self._checkpoint_load_error,
            "checkpoint": self._checkpoint.to_dict(),
        }

    def _enable_attached_raw_debug(self) -> None:
        if self._provider is None or not self._capture_raw_gateway:
            return

        previous = bool(getattr(self._client, "_enable_debug_events", False))
        self._debug_events_previous = previous
        if previous:
            return

        setattr(self._client, "_enable_debug_events", True)
        ws = getattr(self._client, "ws", None)
        if ws is None:
            return

        debug_receive = getattr(ws, "debug_log_receive", None)
        if not callable(debug_receive):
            raise DiscordGatewayLiveError(
                "attached provider websocket does not expose debug_log_receive"
            )

        instance_dict = getattr(ws, "__dict__", {})
        self._debug_existing_ws = ws
        self._debug_existing_ws_log_had_instance = (
            isinstance(instance_dict, dict) and "log_receive" in instance_dict
        )
        if self._debug_existing_ws_log_had_instance:
            self._debug_existing_ws_log_original = instance_dict["log_receive"]
        else:
            self._debug_existing_ws_log_original = None
        setattr(ws, "log_receive", debug_receive)

    @staticmethod
    def _bound_method_matches(value: Any, expected: Any) -> bool:
        if value is None or expected is None:
            return False
        return (
            getattr(value, "__self__", None) is getattr(expected, "__self__", None)
            and getattr(value, "__func__", None) is getattr(expected, "__func__", None)
        )

    def _restore_attached_raw_debug(self) -> None:
        previous = self._debug_events_previous
        if previous is None:
            return

        setattr(self._client, "_enable_debug_events", previous)
        if previous:
            self._debug_events_previous = None
            return

        current_ws = getattr(self._client, "ws", None)
        if current_ws is not None:
            if current_ws is self._debug_existing_ws:
                if self._debug_existing_ws_log_had_instance:
                    setattr(
                        current_ws,
                        "log_receive",
                        self._debug_existing_ws_log_original,
                    )
                else:
                    with contextlib.suppress(AttributeError):
                        delattr(current_ws, "log_receive")
            else:
                instance_dict = getattr(current_ws, "__dict__", {})
                if isinstance(instance_dict, dict):
                    current_log = instance_dict.get("log_receive")
                    debug_log = getattr(current_ws, "debug_log_receive", None)
                    if self._bound_method_matches(current_log, debug_log):
                        with contextlib.suppress(AttributeError):
                            delattr(current_ws, "log_receive")

                    current_send = instance_dict.get("send")
                    debug_send = getattr(current_ws, "debug_send", None)
                    if self._bound_method_matches(current_send, debug_send):
                        with contextlib.suppress(AttributeError):
                            delattr(current_ws, "send")

        self._debug_events_previous = None
        self._debug_existing_ws = None
        self._debug_existing_ws_log_had_instance = False
        self._debug_existing_ws_log_original = None

    def _is_running(self) -> bool:
        if self._provider is None:
            return self._runner is not None and not self._runner.done()
        if not self._attached:
            return False
        is_ready = getattr(self._client, "is_ready", None)
        if callable(is_ready):
            with contextlib.suppress(Exception):
                return bool(is_ready())
        return bool(getattr(self._provider, "_gateway_active", False))

    def _gateway_sequence(self) -> int | None:
        ws = getattr(self._client, "ws", None)
        value = getattr(ws, "sequence", None)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _session_digest(self) -> str | None:
        ws = getattr(self._client, "ws", None)
        value = getattr(ws, "session_id", None)
        if not value:
            return None
        return "sha256:" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()

    def _event_id(
        self,
        event_type: str,
        sequence: int | None,
        session_digest: str | None,
        *,
        guild_id: str | None,
        channel_id: str | None,
        thread_id: str | None,
        message_id: str | None,
        user_id: str | None,
        payload: Any,
        raw: dict[str, Any] | None,
    ) -> str:
        if event_type in _LIFECYCLE_EVENT_TYPES:
            self._local_counter += 1
            sequence_part = "none" if sequence is None else str(sequence)
            session_part = session_digest[7:23] if session_digest else "none"
            return f"lifecycle:{session_part}:{sequence_part}:{self._local_counter}:{event_type}"

        if sequence is not None and session_digest:
            identity = {
                "eventType": event_type,
                "sequence": sequence,
                "guildId": guild_id,
                "channelId": channel_id,
                "threadId": thread_id,
                "messageId": message_id,
                "userId": user_id,
                "payload": _jsonable(payload),
                "raw": _jsonable(raw),
            }
            encoded = json.dumps(
                identity,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            fingerprint = hashlib.sha256(encoded).hexdigest()[:24]
            return f"gw:{session_digest[7:23]}:{sequence}:{fingerprint}"
        self._local_counter += 1
        return f"local:{self._local_counter}:{event_type}"

    def _remember_event_id(self, event_id: str) -> bool:
        if event_id in self._recent_event_id_set:
            return False
        if len(self._recent_event_ids) == self._recent_event_ids.maxlen:
            oldest = self._recent_event_ids.popleft()
            self._recent_event_id_set.discard(oldest)
        self._recent_event_ids.append(event_id)
        self._recent_event_id_set.add(event_id)
        return True

    async def _emit(
        self,
        event_type: str,
        *,
        sequence: int | None = None,
        guild_id: str | None = None,
        channel_id: str | None = None,
        thread_id: str | None = None,
        message_id: str | None = None,
        user_id: str | None = None,
        payload: Any = None,
        raw: dict[str, Any] | None = None,
    ) -> None:
        sequence = self._gateway_sequence() if sequence is None else sequence
        session_digest = self._session_digest()
        event_id = self._event_id(
            event_type,
            sequence,
            session_digest,
            guild_id=guild_id,
            channel_id=channel_id,
            thread_id=thread_id,
            message_id=message_id,
            user_id=user_id,
            payload=payload,
            raw=raw,
        )
        if not self._remember_event_id(event_id):
            return

        event = GatewayEvent(
            event_id=event_id,
            event_type=event_type,
            observed_at=_iso_now(),
            gateway_sequence=sequence,
            session_digest=session_digest,
            guild_id=guild_id,
            channel_id=channel_id,
            thread_id=thread_id,
            message_id=message_id,
            user_id=user_id,
            payload=_jsonable(payload),
            raw=_jsonable(raw),
        )

        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
                self._checkpoint.dropped_event_count += 1
        self._queue.put_nowait(event)

        self._checkpoint.event_count += 1
        self._checkpoint.last_gateway_sequence = sequence
        self._checkpoint.last_session_digest = session_digest
        self._checkpoint.last_event_id = event.event_id
        self._checkpoint.last_event_type = event.event_type
        self._checkpoint.last_event_at = event.observed_at
        self._persist_checkpoint()

    def _load_checkpoint(self) -> GatewayCheckpoint:
        path = self._checkpoint_path
        if path is None or not path.is_file():
            return GatewayCheckpoint()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                raise ValueError("checkpoint root must be an object")
            if raw.get("schemaVersion") != 1:
                raise ValueError("unsupported checkpoint schemaVersion")

            fields = GatewayCheckpoint.__dataclass_fields__
            kwargs: dict[str, Any] = {}
            for name, definition in fields.items():
                if name == "schema_version":
                    kwargs[name] = 1
                    continue
                if name in raw:
                    kwargs[name] = raw[name]
                elif definition.default is not None:
                    kwargs[name] = definition.default

            checkpoint = GatewayCheckpoint(**kwargs)
            checkpoint.ready = False
            self._checkpoint_loaded = True
            return checkpoint
        except Exception as exc:
            self._checkpoint_load_error = f"{type(exc).__name__}: {exc}"
            return GatewayCheckpoint()

    def _persist_checkpoint(self) -> None:
        if self._checkpoint_path is None:
            return
        self._checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        target = self._checkpoint_path
        temporary = target.with_name(f".{target.name}.{time.time_ns()}.tmp")
        temporary.write_text(
            json.dumps(self._checkpoint.to_dict(), sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)

    def _register_listener(
        self,
        name: str,
        callback: Callable[..., Awaitable[None]],
    ) -> None:
        add_listener = getattr(self._client, "add_listener", None)
        remove_listener = getattr(self._client, "remove_listener", None)
        if callable(add_listener) and callable(remove_listener):
            add_listener(callback, name)
            self._listeners[name] = {
                "mode": "listener",
                "callback": callback,
            }
            return

        instance_dict = getattr(self._client, "__dict__", {})
        had_instance_attribute = isinstance(instance_dict, dict) and name in instance_dict
        original = getattr(self._client, name, None)

        async def chained(*args: Any, **kwargs: Any) -> None:
            if callable(original):
                result = original(*args, **kwargs)
                if inspect.isawaitable(result):
                    await result
            await callback(*args, **kwargs)

        setattr(self._client, name, chained)
        self._listeners[name] = {
            "mode": "attribute",
            "callback": callback,
            "hadInstanceAttribute": had_instance_attribute,
            "original": original,
        }

    def _register_listeners(self) -> None:
        handlers: dict[str, Callable[..., Awaitable[None]]] = {
            "on_connect": self._on_connect,
            "on_disconnect": self._on_disconnect,
            "on_resumed": self._on_resumed,
            "on_ready": self._on_ready,
            "on_message": self._on_message,
            "on_raw_message_edit": self._on_raw_message_edit,
            "on_raw_message_delete": self._on_raw_message_delete,
            "on_raw_bulk_message_delete": self._on_raw_bulk_message_delete,
            "on_raw_reaction_add": self._on_raw_reaction_add,
            "on_raw_reaction_remove": self._on_raw_reaction_remove,
            "on_raw_reaction_clear": self._on_raw_reaction_clear,
            "on_raw_reaction_clear_emoji": self._on_raw_reaction_clear_emoji,
            "on_thread_create": self._on_thread_create,
            "on_thread_update": self._on_thread_update,
            "on_raw_thread_delete": self._on_raw_thread_delete,
            "on_thread_join": self._on_thread_join,
            "on_thread_remove": self._on_thread_remove,
            "on_thread_member_join": self._on_thread_member_join,
            "on_thread_member_remove": self._on_thread_member_remove,
            "on_raw_thread_member_remove": self._on_raw_thread_member_remove,
        }
        if self._capture_raw_gateway:
            handlers["on_socket_raw_receive"] = self._on_socket_raw_receive
        for name, callback in handlers.items():
            self._register_listener(name, callback)

    def _remove_listeners(self) -> None:
        remove_listener = getattr(self._client, "remove_listener", None)
        for name, record in self._listeners.items():
            if record["mode"] == "listener":
                if callable(remove_listener):
                    with contextlib.suppress(Exception):
                        remove_listener(record["callback"], name)
                continue

            original = record["original"]
            if record["hadInstanceAttribute"]:
                setattr(self._client, name, original)
            else:
                with contextlib.suppress(AttributeError):
                    delattr(self._client, name)
        self._listeners.clear()

    async def open(self, *, ready_timeout: float = 30.0) -> None:
        if self._is_running():
            return
        if ready_timeout <= 0:
            raise DiscordGatewayLiveError("ready_timeout must be positive")

        self._register_listeners()
        self._checkpoint.run_count += 1
        self._checkpoint.opened_at = _iso_now()
        self._checkpoint.closed_at = None

        if self._provider is not None:
            open_gateway = getattr(self._provider, "open_gateway", None)
            if not callable(open_gateway):
                self._remove_listeners()
                raise DiscordGatewayLiveError("provider does not support open_gateway()")
            try:
                self._enable_attached_raw_debug()
                result = open_gateway(timeout=ready_timeout)
                if inspect.isawaitable(result):
                    await result
                self._attached = True
                self._checkpoint.ready = True
                self._persist_checkpoint()
                return
            except Exception:
                self._attached = False
                self._restore_attached_raw_debug()
                self._remove_listeners()
                raise

        start = getattr(self._client, "start", None)
        wait_until_ready = getattr(self._client, "wait_until_ready", None)
        if not callable(start) or not callable(wait_until_ready):
            self._remove_listeners()
            raise DiscordGatewayLiveError("Discord client lacks start/wait_until_ready")

        self._runner = asyncio.create_task(
            start(self._token, reconnect=True),
            name="ordivon-discord-gateway",
        )
        ready_task = asyncio.create_task(wait_until_ready())

        try:
            done, _ = await asyncio.wait(
                {self._runner, ready_task},
                timeout=ready_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if ready_task in done:
                await ready_task
                if self._runner.done():
                    error = self._runner.exception()
                    raise DiscordGatewayLiveError(
                        "Discord Gateway runner ended during startup"
                        + (f": {error}" if error else "")
                    )
                return

            ready_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ready_task
            if self._runner in done:
                error = self._runner.exception()
                raise DiscordGatewayLiveError(
                    "Discord Gateway runner ended before ready"
                    + (f": {error}" if error else "")
                )
            raise DiscordGatewayLiveError("Discord Gateway did not become ready before timeout")
        except Exception:
            await self.close()
            raise

    async def close(self) -> None:
        if self._provider is not None:
            self._attached = False
            self._checkpoint.ready = False
            self._checkpoint.closed_at = _iso_now()
            self._persist_checkpoint()
            self._restore_attached_raw_debug()
            self._remove_listeners()
            return

        close = getattr(self._client, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                result = close()
                if inspect.isawaitable(result):
                    await result

        runner = self._runner
        self._runner = None
        if runner is not None:
            if not runner.done():
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(runner), timeout=2.0)
            if not runner.done():
                runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner

        self._checkpoint.ready = False
        self._checkpoint.closed_at = _iso_now()
        self._persist_checkpoint()
        self._remove_listeners()

    async def __aenter__(self) -> DiscordGatewayLiveAdapter:
        await self.open()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            item = await self._queue.get()
            yield item.to_dict()

    async def next_event(self, *, timeout: float | None = None) -> dict[str, Any]:
        if timeout is None:
            item = await self._queue.get()
        else:
            item = await asyncio.wait_for(self._queue.get(), timeout=timeout)
        return item.to_dict()

    async def collect(
        self,
        *,
        max_events: int = 100,
        timeout: float = 10.0,
    ) -> list[dict[str, Any]]:
        if max_events < 1:
            raise DiscordGatewayLiveError("max_events must be positive")
        if timeout <= 0:
            raise DiscordGatewayLiveError("timeout must be positive")

        deadline = asyncio.get_running_loop().time() + timeout
        items: list[dict[str, Any]] = []
        while len(items) < max_events:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                items.append(await self.next_event(timeout=remaining))
            except TimeoutError:
                break
        return items

    async def _on_connect(self) -> None:
        self._checkpoint.connection_count += 1
        await self._emit("gateway.connect")

    async def _on_disconnect(self) -> None:
        self._checkpoint.disconnect_count += 1
        self._checkpoint.ready = False
        await self._emit("gateway.disconnect")

    async def _on_resumed(self) -> None:
        self._checkpoint.resume_count += 1
        self._checkpoint.ready = True
        await self._emit("gateway.resumed")

    async def _on_ready(self) -> None:
        self._checkpoint.ready = True
        await self._emit(
            "gateway.ready",
            user_id=_id(getattr(self._client, "user", None)),
            payload={"currentUserId": _id(getattr(self._client, "user", None))},
        )

    async def _on_message(self, message: Any) -> None:
        await self._emit(
            "message.create",
            guild_id=_guild_id(message),
            channel_id=_channel_id(message),
            message_id=_id(message),
            user_id=_id(getattr(message, "author", None)),
            payload=_serialize_message(message),
        )

    async def _on_raw_message_edit(self, item: Any) -> None:
        await self._emit(
            "message.update",
            guild_id=_id(getattr(item, "guild_id", None)),
            channel_id=_id(getattr(item, "channel_id", None)),
            message_id=_id(getattr(item, "message_id", None)),
            payload={
                "cachedMessage": _serialize_message(getattr(item, "cached_message", None))
                if getattr(item, "cached_message", None) is not None
                else None
            },
            raw=_raw_payload(item),
        )

    async def _on_raw_message_delete(self, item: Any) -> None:
        await self._emit(
            "message.delete",
            guild_id=_id(getattr(item, "guild_id", None)),
            channel_id=_id(getattr(item, "channel_id", None)),
            message_id=_id(getattr(item, "message_id", None)),
            raw=_raw_payload(item),
        )

    async def _on_raw_bulk_message_delete(self, item: Any) -> None:
        await self._emit(
            "message.bulk_delete",
            guild_id=_id(getattr(item, "guild_id", None)),
            channel_id=_id(getattr(item, "channel_id", None)),
            payload={
                "messageIds": sorted(
                    str(value) for value in (getattr(item, "message_ids", ()) or ())
                )
            },
            raw=_raw_payload(item),
        )

    async def _on_raw_reaction_add(self, item: Any) -> None:
        await self._reaction_event("reaction.add", item)

    async def _on_raw_reaction_remove(self, item: Any) -> None:
        await self._reaction_event("reaction.remove", item)

    async def _on_raw_reaction_clear(self, item: Any) -> None:
        await self._reaction_event("reaction.clear", item)

    async def _on_raw_reaction_clear_emoji(self, item: Any) -> None:
        await self._reaction_event("reaction.clear_emoji", item)

    async def _reaction_event(self, event_type: str, item: Any) -> None:
        await self._emit(
            event_type,
            guild_id=_id(getattr(item, "guild_id", None)),
            channel_id=_id(getattr(item, "channel_id", None)),
            message_id=_id(getattr(item, "message_id", None)),
            user_id=_id(getattr(item, "user_id", None)),
            payload={
                "emoji": str(getattr(item, "emoji", ""))
                if getattr(item, "emoji", None) is not None
                else None,
                "eventType": getattr(item, "event_type", None),
            },
            raw=_raw_payload(item),
        )

    async def _on_thread_create(self, thread: Any) -> None:
        await self._thread_event("thread.create", thread)

    async def _on_thread_update(self, before: Any, after: Any) -> None:
        await self._emit(
            "thread.update",
            guild_id=_guild_id(after),
            channel_id=_id(getattr(after, "parent", None))
            or _id(getattr(after, "parent_id", None)),
            thread_id=_id(after),
            payload={
                "before": _serialize_thread(before),
                "after": _serialize_thread(after),
            },
        )

    async def _on_raw_thread_delete(self, item: Any) -> None:
        await self._emit(
            "thread.delete",
            guild_id=_id(getattr(item, "guild_id", None)),
            channel_id=_id(getattr(item, "parent_id", None)),
            thread_id=_id(getattr(item, "thread_id", None)),
            payload={"type": _enum(getattr(item, "type", None))},
            raw=_raw_payload(item),
        )

    async def _on_thread_join(self, thread: Any) -> None:
        await self._thread_event("thread.join", thread)

    async def _on_thread_remove(self, thread: Any) -> None:
        await self._thread_event("thread.remove", thread)

    async def _thread_event(self, event_type: str, thread: Any) -> None:
        await self._emit(
            event_type,
            guild_id=_guild_id(thread),
            channel_id=_id(getattr(thread, "parent", None))
            or _id(getattr(thread, "parent_id", None)),
            thread_id=_id(thread),
            payload=_serialize_thread(thread),
        )

    async def _on_thread_member_join(self, member: Any) -> None:
        await self._thread_member_event("thread.member_join", member)

    async def _on_thread_member_remove(self, member: Any) -> None:
        await self._thread_member_event("thread.member_remove", member)

    async def _on_raw_thread_member_remove(self, *args: Any) -> None:
        if len(args) == 1:
            item = args[0]
            await self._emit(
                "thread.member_remove",
                guild_id=_id(getattr(item, "guild_id", None)),
                thread_id=_id(getattr(item, "thread_id", None)),
                user_id=_id(getattr(item, "user_id", None)),
                raw=_raw_payload(item),
            )
            return

        if len(args) == 2:
            thread, member_id = args
            await self._emit(
                "thread.member_remove",
                guild_id=_guild_id(thread),
                channel_id=_id(getattr(thread, "parent", None))
                or _id(getattr(thread, "parent_id", None)),
                thread_id=_id(thread),
                user_id=_id(member_id),
                payload={"source": "thread-member-remove-fallback"},
            )
            return

        raise DiscordGatewayLiveError(
            "raw_thread_member_remove received an unsupported provider signature"
        )

    async def _thread_member_event(self, event_type: str, member: Any) -> None:
        thread = getattr(member, "thread", None)
        await self._emit(
            event_type,
            guild_id=_guild_id(thread) if thread is not None else None,
            channel_id=_id(getattr(thread, "parent", None)) if thread is not None else None,
            thread_id=_id(thread) or _id(getattr(member, "thread_id", None)),
            user_id=_id(getattr(member, "user_id", None))
            or _id(getattr(member, "member", None)),
            payload=_jsonable(member),
        )

    async def _on_socket_raw_receive(self, packet: Any) -> None:
        if not self._capture_raw_gateway:
            return

        if isinstance(packet, (str, bytes, bytearray)):
            try:
                packet = json.loads(packet)
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
                return

        if not isinstance(packet, Mapping):
            return
        if packet.get("op") != 0:
            return
        sequence = packet.get("s")
        sequence = (
            sequence
            if isinstance(sequence, int) and not isinstance(sequence, bool)
            else None
        )
        event_name = packet.get("t")
        await self._emit(
            "gateway.raw_dispatch",
            sequence=sequence,
            payload={"dispatchType": event_name},
            raw=_jsonable(packet),
        )


async def capture_gateway_events(
    token: str,
    *,
    seconds: float = 10.0,
    max_events: int = 100,
    checkpoint_path: str | Path | None = None,
    capture_raw_gateway: bool = False,
) -> dict[str, Any]:
    adapter = DiscordGatewayLiveAdapter(
        token,
        checkpoint_path=checkpoint_path,
        capture_raw_gateway=capture_raw_gateway,
    )
    await adapter.open()
    events: list[dict[str, Any]] = []
    try:
        events = await adapter.collect(max_events=max_events, timeout=seconds)
    finally:
        await adapter.close()
    return {
        "schemaVersion": 1,
        "kind": "ordivon.discord.gateway-capture",
        "events": events,
        "status": adapter.status(),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Capture on-demand discord.py-self Gateway events")
    parser.add_argument("--token-file")
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--max-events", type=int, default=100)
    parser.add_argument("--checkpoint")
    parser.add_argument("--raw-gateway", action="store_true")
    return parser


async def _run_cli(args: argparse.Namespace) -> dict[str, Any]:
    token = load_user_token(token_file=args.token_file)
    return await capture_gateway_events(
        token,
        seconds=args.seconds,
        max_events=args.max_events,
        checkpoint_path=args.checkpoint,
        capture_raw_gateway=args.raw_gateway,
    )


def main() -> int:
    args = _parser().parse_args()
    try:
        result = asyncio.run(_run_cli(args))
    except DiscordGatewayLiveError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
