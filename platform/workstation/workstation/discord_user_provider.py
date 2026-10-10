#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import discord as _discord
except ModuleNotFoundError:  # optional dependency until the discord group is installed
    _discord = None


TOKEN_ENV = "ORDIVON_DISCORD_USER_TOKEN"
TOKEN_FILE_ENV = "ORDIVON_DISCORD_TOKEN_FILE"
DEFAULT_TOKEN_FILE = Path("~/.config/ordivon/discord/user-token").expanduser()


class DiscordUserProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class _SnowflakeRef:
    id: int


def load_user_token(
    *,
    token_file: str | os.PathLike[str] | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Load the Discord user token without printing or embedding it in provider output."""

    values = os.environ if env is None else env

    explicit_file = Path(token_file).expanduser() if token_file else None
    env_file = values.get(TOKEN_FILE_ENV)
    selected_file = explicit_file or (Path(env_file).expanduser() if env_file else None)

    if selected_file is not None:
        try:
            token = selected_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise DiscordUserProviderError(
                f"cannot read Discord credential file: {selected_file}"
            ) from exc
        if not token:
            raise DiscordUserProviderError(f"Discord credential file is empty: {selected_file}")
        return token

    token = values.get(TOKEN_ENV, "").strip()
    if token:
        return token

    if DEFAULT_TOKEN_FILE.is_file():
        token = DEFAULT_TOKEN_FILE.read_text(encoding="utf-8").strip()
        if token:
            return token

    raise DiscordUserProviderError(
        f"Discord user token not configured; set {TOKEN_FILE_ENV}, {TOKEN_ENV}, "
        f"or create {DEFAULT_TOKEN_FILE}"
    )


def _id(value: Any) -> str | None:
    raw = getattr(value, "id", value)
    return None if raw is None else str(raw)


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    isoformat = getattr(value, "isoformat", None)
    return isoformat() if callable(isoformat) else str(value)


def _parse_iso_datetime(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        result = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            result = datetime.fromisoformat(text)
        except ValueError as exc:
            raise DiscordUserProviderError(
                "archived-thread archive cursor must be an ISO-8601 timestamp"
            ) from exc
    if result.tzinfo is None:
        raise DiscordUserProviderError(
            "archived-thread archive cursor must include an explicit timezone"
        )
    return result


def _enum_name(value: Any) -> str | int | None:
    if value is None:
        return None
    name = getattr(value, "name", None)
    if name is not None:
        return str(name)
    numeric = getattr(value, "value", None)
    return numeric if isinstance(numeric, int) else str(value)


def _safe_dict(value: Any) -> dict[str, Any] | None:
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        result = to_dict()
        if isinstance(result, dict):
            return result
    return None


def _serialize_user(user: Any) -> dict[str, Any]:
    return {
        "id": _id(user),
        "name": getattr(user, "name", None),
        "displayName": getattr(user, "display_name", None),
        "globalName": getattr(user, "global_name", None),
        "discriminator": getattr(user, "discriminator", None),
        "bot": bool(getattr(user, "bot", False)),
        "system": bool(getattr(user, "system", False)),
    }


def _serialize_attachment(attachment: Any) -> dict[str, Any]:
    return {
        "id": _id(attachment),
        "filename": getattr(attachment, "filename", None),
        "size": getattr(attachment, "size", None),
        "url": getattr(attachment, "url", None),
        "proxyUrl": getattr(attachment, "proxy_url", None),
        "contentType": getattr(attachment, "content_type", None),
        "description": getattr(attachment, "description", None),
        "height": getattr(attachment, "height", None),
        "width": getattr(attachment, "width", None),
        "ephemeral": bool(getattr(attachment, "ephemeral", False)),
    }


def _serialize_reaction(reaction: Any) -> dict[str, Any]:
    return {
        "emoji": str(getattr(reaction, "emoji", "")),
        "count": getattr(reaction, "count", None),
        "me": bool(getattr(reaction, "me", False)),
    }


def _serialize_permissions(permissions: Any) -> dict[str, bool]:
    if permissions is None:
        return {}
    try:
        return {str(name): bool(value) for name, value in permissions}
    except TypeError:
        return {}


def _serialize_permission_overwrites(channel: Any) -> list[dict[str, Any]]:
    overwrites = getattr(channel, "overwrites", None) or {}
    result = []
    for target, overwrite in overwrites.items():
        values = {}
        try:
            values = {
                str(name): value
                for name, value in overwrite
                if value is not None
            }
        except TypeError:
            pass
        result.append(
            {
                "targetId": _id(target),
                "targetType": (
                    "role" if target.__class__.__name__.lower() == "role" else "member"
                ),
                "permissions": values,
            }
        )
    return result


def _serialize_role(role: Any) -> dict[str, Any]:
    colour = getattr(role, "colour", None) or getattr(role, "color", None)
    return {
        "id": _id(role),
        "name": getattr(role, "name", None),
        "position": getattr(role, "position", None),
        "hoist": bool(getattr(role, "hoist", False)),
        "managed": bool(getattr(role, "managed", False)),
        "mentionable": bool(getattr(role, "mentionable", False)),
        "colour": getattr(colour, "value", colour),
        "permissions": _serialize_permissions(getattr(role, "permissions", None)),
    }


def _serialize_member(member: Any) -> dict[str, Any]:
    base = _serialize_user(member)
    base.update(
        {
            "nick": getattr(member, "nick", None),
            "joinedAt": _iso(getattr(member, "joined_at", None)),
            "premiumSince": _iso(getattr(member, "premium_since", None)),
            "pending": bool(getattr(member, "pending", False)),
            "communicationDisabledUntil": _iso(
                getattr(member, "communication_disabled_until", None)
            ),
            "roleIds": [_id(role) for role in (getattr(member, "roles", ()) or ())],
            "guildPermissions": _serialize_permissions(
                getattr(member, "guild_permissions", None)
            ),
        }
    )
    return base


def _serialize_thread_member(member: Any) -> dict[str, Any]:
    resolved = getattr(member, "member", None) or getattr(member, "user", None)
    return {
        "id": _id(member),
        "threadId": _id(getattr(member, "thread_id", None)),
        "joinedAt": _iso(getattr(member, "joined_at", None)),
        "flags": getattr(member, "flags", None),
        "user": _serialize_user(resolved) if resolved is not None else None,
    }


def _serialize_forum_tag(tag: Any) -> dict[str, Any]:
    emoji = getattr(tag, "emoji", None)
    return {
        "id": _id(tag),
        "name": getattr(tag, "name", None),
        "moderated": bool(getattr(tag, "moderated", False)),
        "emoji": str(emoji) if emoji is not None else None,
    }


def _serialize_message(message: Any) -> dict[str, Any]:
    channel = getattr(message, "channel", None)
    guild = getattr(message, "guild", None) or getattr(channel, "guild", None)
    reference = getattr(message, "reference", None)
    embeds = []
    for embed in getattr(message, "embeds", ()) or ():
        embeds.append(_safe_dict(embed) or {"repr": str(embed)})

    return {
        "id": _id(message),
        "guildId": _id(guild),
        "channelId": _id(channel),
        "author": _serialize_user(getattr(message, "author", None)),
        "content": getattr(message, "content", ""),
        "createdAt": _iso(getattr(message, "created_at", None)),
        "editedAt": _iso(getattr(message, "edited_at", None)),
        "type": _enum_name(getattr(message, "type", None)),
        "pinned": bool(getattr(message, "pinned", False)),
        "tts": bool(getattr(message, "tts", False)),
        "mentionEveryone": bool(getattr(message, "mention_everyone", False)),
        "mentions": [_id(user) for user in (getattr(message, "mentions", ()) or ())],
        "roleMentions": [_id(role) for role in (getattr(message, "role_mentions", ()) or ())],
        "attachments": [
            _serialize_attachment(item)
            for item in (getattr(message, "attachments", ()) or ())
        ],
        "embeds": embeds,
        "reactions": [
            _serialize_reaction(item) for item in (getattr(message, "reactions", ()) or ())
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


def _serialize_channel(channel: Any) -> dict[str, Any]:
    guild = getattr(channel, "guild", None)
    parent = getattr(channel, "parent", None)
    applied_tags = getattr(channel, "applied_tags", ()) or ()
    available_tags = getattr(channel, "available_tags", ()) or ()
    recipient = getattr(channel, "recipient", None)
    recipients = list(getattr(channel, "recipients", ()) or ())
    if recipient is not None and all(_id(item) != _id(recipient) for item in recipients):
        recipients.insert(0, recipient)
    return {
        "id": _id(channel),
        "guildId": _id(guild),
        "parentId": _id(parent) or _id(getattr(channel, "parent_id", None)),
        "name": getattr(channel, "name", None),
        "type": _enum_name(getattr(channel, "type", None)),
        "position": getattr(channel, "position", None),
        "topic": getattr(channel, "topic", None),
        "nsfw": bool(getattr(channel, "nsfw", False)),
        "slowmodeDelay": getattr(channel, "slowmode_delay", None),
        "archived": getattr(channel, "archived", None),
        "locked": getattr(channel, "locked", None),
        "ownerId": _id(getattr(channel, "owner_id", None)),
        "messageCount": getattr(channel, "message_count", None),
        "memberCount": getattr(channel, "member_count", None),
        "archiveTimestamp": _iso(getattr(channel, "archive_timestamp", None)),
        "autoArchiveDuration": getattr(channel, "auto_archive_duration", None),
        "appliedTags": [_id(tag) for tag in applied_tags],
        "availableTags": [_serialize_forum_tag(tag) for tag in available_tags],
        "defaultReactionEmoji": (
            str(getattr(channel, "default_reaction_emoji", None))
            if getattr(channel, "default_reaction_emoji", None) is not None
            else None
        ),
        "defaultSortOrder": _enum_name(getattr(channel, "default_sort_order", None)),
        "defaultLayout": _enum_name(getattr(channel, "default_layout", None)),
        "bitrate": getattr(channel, "bitrate", None),
        "userLimit": getattr(channel, "user_limit", None),
        "rtcRegion": _enum_name(getattr(channel, "rtc_region", None)),
        "videoQualityMode": _enum_name(getattr(channel, "video_quality_mode", None)),
        "permissionsSynced": getattr(channel, "permissions_synced", None),
        "permissionOverwrites": _serialize_permission_overwrites(channel),
        "recipientId": _id(recipient),
        "recipientIds": [_id(item) for item in recipients],
        "recipients": [_serialize_user(item) for item in recipients],
    }


def _serialize_guild(guild: Any) -> dict[str, Any]:
    owner = getattr(guild, "owner", None)
    if isinstance(owner, bool) or owner is None:
        owner_projection: bool | dict[str, Any] | None = owner
    else:
        owner_projection = _serialize_user(owner)
    return {
        "id": _id(guild),
        "name": getattr(guild, "name", None),
        "owner": owner_projection,
        "ownerId": _id(getattr(guild, "owner_id", None)),
        "memberCount": getattr(guild, "member_count", None)
        or getattr(guild, "approximate_member_count", None),
        "presenceCount": getattr(guild, "approximate_presence_count", None),
        "features": list(getattr(guild, "features", ()) or ()),
        "unavailable": bool(getattr(guild, "unavailable", False)),
    }


async def _collect(value: Any, *, limit: int | None = None) -> list[Any]:
    if inspect.isawaitable(value):
        value = await value

    if hasattr(value, "__aiter__"):
        items = []
        async for item in value:
            items.append(item)
            if limit is not None and len(items) >= limit:
                break
        return items

    if isinstance(value, Iterable) and not isinstance(value, (str, bytes, dict)):
        items = list(value)
        return items if limit is None else items[:limit]

    raise DiscordUserProviderError(f"provider operation returned unsupported collection: {type(value)!r}")


class DiscordUserProvider:
    """On-demand Discord user-account provider backed by discord.py-self."""

    def __init__(
        self,
        token: str,
        *,
        client: Any | None = None,
        proxy: str | None = None,
    ) -> None:
        if not token or not token.strip():
            raise DiscordUserProviderError("Discord user token is empty")
        self._token = token.strip()
        self._client = client or self._create_client(proxy=proxy)
        self._logged_in = False
        self._gateway_active = False
        self._gateway_task: asyncio.Task[Any] | None = None

    @staticmethod
    def _create_client(*, proxy: str | None = None) -> Any:
        if _discord is None:
            raise DiscordUserProviderError(
                "discord.py-self is not installed; install dependency group 'discord'"
            )
        return _discord.Client(proxy=proxy) if proxy else _discord.Client()

    async def open(self) -> None:
        if self._logged_in:
            return
        await self._client.login(self._token)
        self._logged_in = True

    async def open_gateway(self, *, timeout: float = 30.0) -> None:
        self._require_open()
        if self._gateway_active:
            return
        connect = getattr(self._client, "connect", None)
        wait_until_ready = getattr(self._client, "wait_until_ready", None)
        if connect is None or wait_until_ready is None:
            raise DiscordUserProviderError("provider client does not support Gateway mode")
        self._gateway_task = asyncio.create_task(connect(reconnect=True))
        try:
            await asyncio.wait_for(wait_until_ready(), timeout=timeout)
        except Exception:
            task = self._gateway_task
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            self._gateway_task = None
            self._gateway_active = False
            raise
        self._gateway_active = True

    async def close(self) -> None:
        if not self._logged_in:
            return
        close = getattr(self._client, "close", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result
        if self._gateway_task is not None:
            try:
                await self._gateway_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        self._gateway_task = None
        self._gateway_active = False
        self._logged_in = False

    def _require_open(self) -> None:
        if not self._logged_in:
            raise DiscordUserProviderError("provider is not open")

    def _require_gateway(self) -> None:
        self._require_open()
        if not self._gateway_active:
            raise DiscordUserProviderError(
                "operation requires Gateway mode; call open_gateway() first"
            )

    async def current_user(self) -> dict[str, Any]:
        self._require_open()
        user = getattr(self._client, "user", None)
        if user is None:
            raise DiscordUserProviderError("Discord login completed without current user")
        return _serialize_user(user)

    async def get_user(self, user_id: str | int) -> dict[str, Any]:
        self._require_open()
        user = await self._client.fetch_user(int(user_id))
        return _serialize_user(user)

    async def list_guilds(self) -> list[dict[str, Any]]:
        self._require_open()
        guilds = await _collect(self._client.fetch_guilds(with_counts=True))
        return [_serialize_guild(guild) for guild in guilds]

    async def get_guild(self, guild_id: str | int) -> dict[str, Any]:
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        return _serialize_guild(guild)

    async def get_channel(self, channel_id: str | int) -> dict[str, Any]:
        self._require_open()
        channel = await self._client.fetch_channel(int(channel_id))
        return _serialize_channel(channel)

    async def list_channels(self, guild_id: str | int) -> list[dict[str, Any]]:
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        channels = await _collect(guild.fetch_channels())
        return [_serialize_channel(channel) for channel in channels]

    async def list_private_channels(self) -> list[dict[str, Any]]:
        self._require_open()
        channels = await _collect(self._client.fetch_private_channels())
        return [_serialize_channel(channel) for channel in channels]

    async def list_active_threads(self, guild_id: str | int) -> list[dict[str, Any]]:
        """Return the Gateway-backed active-thread view for a guild."""

        self._require_gateway()
        get_guild = getattr(self._client, "get_guild", None)
        guild = get_guild(int(guild_id)) if get_guild is not None else None
        if guild is None:
            raise DiscordUserProviderError(
                f"guild {guild_id} is not present in the Gateway cache"
            )
        return [_serialize_channel(thread) for thread in (getattr(guild, "threads", ()) or ())]

    async def list_channel_threads(self, channel_id: str | int) -> list[dict[str, Any]]:
        self._require_gateway()
        get_channel = getattr(self._client, "get_channel", None)
        channel = get_channel(int(channel_id)) if get_channel is not None else None
        if channel is None:
            raise DiscordUserProviderError(
                f"channel {channel_id} is not present in the Gateway cache"
            )
        return [_serialize_channel(thread) for thread in (getattr(channel, "threads", ()) or ())]

    async def fetch_archived_threads_page(
        self,
        channel_id: str | int,
        *,
        limit: int | None = 100,
        before: datetime | str | int | None = None,
        before_archive_timestamp: datetime | str | None = None,
        before_thread_id: str | int | None = None,
        private: bool = False,
        joined: bool = False,
    ) -> dict[str, Any]:
        """Fetch one archived-thread page with mode-correct continuation semantics.

        Public/private/forum archived enumeration is ordered by archive timestamp.
        Joined-private enumeration is ordered by thread Snowflake.
        """

        self._require_open()
        if limit is not None and limit < 1:
            raise DiscordUserProviderError("archived-thread limit must be positive or None")
        if joined and not private:
            raise DiscordUserProviderError(
                "joined archived-thread enumeration requires private=True"
            )
        if before is not None and (
            before_archive_timestamp is not None or before_thread_id is not None
        ):
            raise DiscordUserProviderError(
                "use before only as an alias; do not combine it with a typed archived-thread cursor"
            )

        channel = await self._client.fetch_channel(int(channel_id))
        archived = getattr(channel, "archived_threads", None)
        if archived is None:
            raise DiscordUserProviderError(
                f"channel {channel_id} does not support archived thread enumeration"
            )

        parameters = inspect.signature(archived).parameters
        if private and "private" not in parameters:
            raise DiscordUserProviderError(
                f"channel {channel_id} does not support private archived-thread enumeration"
            )
        if joined and "joined" not in parameters:
            raise DiscordUserProviderError(
                f"channel {channel_id} does not support joined archived-thread enumeration"
            )

        kwargs: dict[str, Any] = {"limit": limit}
        if "private" in parameters:
            kwargs["private"] = private
        if "joined" in parameters:
            kwargs["joined"] = joined

        if joined:
            if before_archive_timestamp is not None:
                raise DiscordUserProviderError(
                    "joined-private archived threads use before_thread_id, not archive timestamp"
                )
            thread_cursor = before_thread_id if before_thread_id is not None else before
            if thread_cursor is not None:
                if isinstance(thread_cursor, datetime):
                    raise DiscordUserProviderError(
                        "joined-private archived-thread cursor must be a thread Snowflake"
                    )
                try:
                    kwargs["before"] = _SnowflakeRef(int(thread_cursor))
                except (TypeError, ValueError) as exc:
                    raise DiscordUserProviderError(
                        "joined-private archived-thread cursor must be a thread Snowflake"
                    ) from exc
            cursor_kind = "THREAD_ID"
        else:
            if before_thread_id is not None:
                raise DiscordUserProviderError(
                    "public/private/forum archived threads use before_archive_timestamp, "
                    "not before_thread_id"
                )
            archive_cursor = (
                before_archive_timestamp if before_archive_timestamp is not None else before
            )
            if archive_cursor is not None:
                if isinstance(archive_cursor, int):
                    raise DiscordUserProviderError(
                        "public/private/forum archived-thread cursor must be an "
                        "archive timestamp, not a thread Snowflake"
                    )
                kwargs["before"] = _parse_iso_datetime(archive_cursor)
            cursor_kind = "ARCHIVE_TIMESTAMP"

        threads = await _collect(archived(**kwargs), limit=limit)
        serialized = [_serialize_channel(thread) for thread in threads]
        next_archive_timestamp = None
        next_thread_id = None
        if threads:
            if joined:
                next_thread_id = _id(threads[-1])
            else:
                next_archive_timestamp = _iso(
                    getattr(threads[-1], "archive_timestamp", None)
                )

        has_more: bool | None
        if limit is None or (limit is not None and len(threads) < limit):
            has_more = False
        else:
            has_more = None

        return {
            "threads": serialized,
            "page": {
                "hasMore": has_more,
                "cursorKind": cursor_kind,
                "nextBeforeArchiveTimestamp": next_archive_timestamp,
                "nextBeforeThreadId": next_thread_id,
            },
            "mode": "JOINED_PRIVATE" if joined else ("PRIVATE" if private else "PUBLIC"),
        }

    async def list_archived_threads(
        self,
        channel_id: str | int,
        *,
        limit: int | None = 100,
        before: datetime | str | int | None = None,
        before_archive_timestamp: datetime | str | None = None,
        before_thread_id: str | int | None = None,
        private: bool = False,
        joined: bool = False,
    ) -> list[dict[str, Any]]:
        page = await self.fetch_archived_threads_page(
            channel_id,
            limit=limit,
            before=before,
            before_archive_timestamp=before_archive_timestamp,
            before_thread_id=before_thread_id,
            private=private,
            joined=joined,
        )
        return page["threads"]

    async def list_roles(self, guild_id: str | int) -> list[dict[str, Any]]:
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        fetch_roles = getattr(guild, "fetch_roles", None)
        roles = await _collect(fetch_roles()) if fetch_roles is not None else list(
            getattr(guild, "roles", ()) or ()
        )
        return [_serialize_role(role) for role in roles]

    async def channel_permissions(
        self,
        channel_id: str | int,
    ) -> dict[str, Any]:
        self._require_open()
        channel = await self._client.fetch_channel(int(channel_id))
        guild = getattr(channel, "guild", None)
        if guild is None:
            return {
                "channel": _serialize_channel(channel),
                "currentUserPermissions": {},
            }
        current_user = getattr(self._client, "user", None)
        if current_user is None:
            raise DiscordUserProviderError("current Discord user is unavailable")
        member = await guild.fetch_member(int(current_user.id))
        effective = channel.permissions_for(member)
        return {
            "channel": _serialize_channel(channel),
            "currentUserPermissions": _serialize_permissions(effective),
        }

    async def get_member(
        self,
        guild_id: str | int,
        member_id: str | int,
    ) -> dict[str, Any]:
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        member = await guild.fetch_member(int(member_id))
        return _serialize_member(member)

    async def fetch_messages(
        self,
        channel_id: str | int,
        *,
        limit: int | None = 100,
        before: str | int | None = None,
        after: str | int | None = None,
        around: str | int | None = None,
        oldest_first: bool | None = None,
    ) -> list[dict[str, Any]]:
        self._require_open()
        if limit is not None and limit < 1:
            raise DiscordUserProviderError("message limit must be positive or None")
        if around is not None and (before is not None or after is not None):
            raise DiscordUserProviderError(
                "around cannot be combined with before or after"
            )

        channel = await self._client.fetch_channel(int(channel_id))
        history = getattr(channel, "history", None)
        if history is None:
            raise DiscordUserProviderError(f"channel {channel_id} does not support message history")

        kwargs: dict[str, Any] = {"limit": limit}
        if before is not None:
            kwargs["before"] = _SnowflakeRef(int(before))
        if after is not None:
            kwargs["after"] = _SnowflakeRef(int(after))
        if around is not None:
            kwargs["around"] = _SnowflakeRef(int(around))
        if oldest_first is not None:
            kwargs["oldest_first"] = oldest_first

        messages = await _collect(history(**kwargs), limit=limit)
        return [_serialize_message(message) for message in messages]

    async def fetch_message(
        self,
        channel_id: str | int,
        message_id: str | int,
    ) -> dict[str, Any]:
        self._require_open()
        channel = await self._client.fetch_channel(int(channel_id))
        fetch_message = getattr(channel, "fetch_message", None)
        if fetch_message is None:
            raise DiscordUserProviderError(
                f"channel {channel_id} does not support direct message lookup"
            )
        return _serialize_message(await fetch_message(int(message_id)))

    async def list_pins(
        self,
        channel_id: str | int,
        *,
        limit: int | None = 50,
        before: str | int | None = None,
        oldest_first: bool = False,
    ) -> list[dict[str, Any]]:
        self._require_open()
        channel = await self._client.fetch_channel(int(channel_id))
        pins = getattr(channel, "pins", None)
        if pins is None:
            raise DiscordUserProviderError(f"channel {channel_id} does not support pins")
        if limit is not None and limit < 1:
            raise DiscordUserProviderError("pin limit must be positive or None")
        kwargs: dict[str, Any] = {"limit": limit, "oldest_first": oldest_first}
        if before is not None:
            kwargs["before"] = _SnowflakeRef(int(before))
        messages = await _collect(pins(**kwargs), limit=limit)
        return [_serialize_message(message) for message in messages]

    async def list_reaction_users(
        self,
        channel_id: str | int,
        message_id: str | int,
        emoji: str,
        *,
        limit: int | None = None,
        after: str | int | None = None,
    ) -> list[dict[str, Any]]:
        self._require_open()
        if limit is not None and limit < 1:
            raise DiscordUserProviderError("reaction-user limit must be positive or None")
        channel = await self._client.fetch_channel(int(channel_id))
        fetch_message = getattr(channel, "fetch_message", None)
        if fetch_message is None:
            raise DiscordUserProviderError(
                f"channel {channel_id} does not support direct message lookup"
            )
        message = await fetch_message(int(message_id))
        reaction = next(
            (
                item
                for item in (getattr(message, "reactions", ()) or ())
                if str(getattr(item, "emoji", "")) == emoji
            ),
            None,
        )
        if reaction is None:
            return []
        users = getattr(reaction, "users", None)
        if users is None:
            raise DiscordUserProviderError("provider reaction does not expose users()")
        kwargs: dict[str, Any] = {"limit": limit}
        if after is not None:
            kwargs["after"] = _SnowflakeRef(int(after))
        values = await _collect(users(**kwargs), limit=limit)
        return [_serialize_user(user) for user in values]

    async def list_thread_members(self, thread_id: str | int) -> list[dict[str, Any]]:
        self._require_open()
        thread = await self._client.fetch_channel(int(thread_id))
        fetch_members = getattr(thread, "fetch_members", None)
        if fetch_members is None:
            raise DiscordUserProviderError(
                f"channel {thread_id} does not support thread member enumeration"
            )
        members = await _collect(fetch_members())
        return [_serialize_thread_member(member) for member in members]

    async def download_attachment(
        self,
        channel_id: str | int,
        message_id: str | int,
        attachment_id: str | int,
        output_path: str | os.PathLike[str],
    ) -> dict[str, Any]:
        self._require_open()
        channel = await self._client.fetch_channel(int(channel_id))
        fetch_message = getattr(channel, "fetch_message", None)
        if fetch_message is None:
            raise DiscordUserProviderError(
                f"channel {channel_id} does not support direct message lookup"
            )
        message = await fetch_message(int(message_id))
        wanted = str(attachment_id)
        attachment = next(
            (
                item
                for item in (getattr(message, "attachments", ()) or ())
                if _id(item) == wanted
            ),
            None,
        )
        if attachment is None:
            raise DiscordUserProviderError(
                f"attachment {attachment_id} not found on message {message_id}"
            )
        read = getattr(attachment, "read", None)
        if read is None:
            raise DiscordUserProviderError("provider attachment does not support byte download")
        data = await read()
        destination = Path(output_path).expanduser()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        return {
            "messageId": str(message_id),
            "channelId": str(channel_id),
            "attachment": _serialize_attachment(attachment),
            "outputPath": str(destination),
            "bytesWritten": len(data),
        }

    async def list_members(
        self,
        guild_id: str | int,
        *,
        limit: int | None = 1000,
    ) -> list[dict[str, Any]]:
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        if not self._gateway_active:
            raise DiscordUserProviderError(
                "guild member enumeration requires Gateway mode; call open_gateway() first"
            )
        fetch_members = getattr(guild, "fetch_members", None)
        if fetch_members is None:
            raise DiscordUserProviderError("provider does not expose guild member enumeration")
        members = await _collect(fetch_members(), limit=limit)
        return [_serialize_member(member) for member in members]

    async def status(self) -> dict[str, Any]:
        self._require_open()
        return {
            "schemaVersion": 1,
            "kind": "ordivon.workstation.discord-user-provider-status",
            "providerId": "provider/discord/discord-py-self-v1",
            "library": {
                "name": "discord.py-self",
                "version": getattr(_discord, "__version__", None) if _discord else None,
            },
            "currentUser": await self.current_user(),
            "capabilities": [
                "current-user",
                "users",
                "guilds",
                "channels",
                "private-channels",
                "message-history",
                "message-lookup",
                "reaction-users",
                "active-threads",
                "archived-threads",
                "thread-members",
                "forum-posts",
                "forum-metadata",
                "pins",
                "members",
                "members-via-gateway",
                "roles",
                "channel-permissions",
                "voice-stage-metadata",
                "attachment-download",
            ],
        }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ordivon Discord user-account provider")
    parser.add_argument(
        "--token-file",
        help=f"credential file (otherwise {TOKEN_FILE_ENV}, {TOKEN_ENV}, or {DEFAULT_TOKEN_FILE})",
    )
    parser.add_argument(
        "--proxy",
        help="HTTP proxy URL for Discord REST and Gateway transport",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status")
    sub.add_parser("current-user")

    user = sub.add_parser("user")
    user.add_argument("--user-id", required=True)

    sub.add_parser("guilds")
    sub.add_parser("private-channels")

    channel = sub.add_parser("channel")
    channel.add_argument("--channel-id", required=True)

    channels = sub.add_parser("channels")
    channels.add_argument("--guild-id", required=True)

    threads = sub.add_parser("threads")
    threads.add_argument("--guild-id", required=True)

    channel_threads = sub.add_parser("channel-threads")
    channel_threads.add_argument("--channel-id", required=True)

    archived_threads = sub.add_parser("archived-threads")
    archived_threads.add_argument("--channel-id", required=True)
    archived_threads.add_argument("--limit", type=int, default=100)
    archived_threads.add_argument(
        "--before",
        help="legacy mode-aware alias: ISO archive timestamp or joined-private thread ID",
    )
    archived_threads.add_argument("--before-archive-timestamp")
    archived_threads.add_argument("--before-thread-id")
    archived_threads.add_argument("--private", action="store_true")
    archived_threads.add_argument("--joined", action="store_true")

    roles = sub.add_parser("roles")
    roles.add_argument("--guild-id", required=True)

    permissions = sub.add_parser("permissions")
    permissions.add_argument("--channel-id", required=True)

    member = sub.add_parser("member")
    member.add_argument("--guild-id", required=True)
    member.add_argument("--member-id", required=True)

    members = sub.add_parser("members")
    members.add_argument("--guild-id", required=True)
    members.add_argument("--limit", type=int, default=1000)

    messages = sub.add_parser("messages")
    messages.add_argument("--channel-id", required=True)
    messages.add_argument("--limit", type=int, default=100)
    messages.add_argument("--before")
    messages.add_argument("--after")
    messages.add_argument("--around")
    messages.add_argument("--oldest-first", action="store_true")

    message = sub.add_parser("message")
    message.add_argument("--channel-id", required=True)
    message.add_argument("--message-id", required=True)

    pins = sub.add_parser("pins")
    pins.add_argument("--channel-id", required=True)
    pins.add_argument("--limit", type=int, default=50)
    pins.add_argument("--before")
    pins.add_argument("--oldest-first", action="store_true")

    reaction_users = sub.add_parser("reaction-users")
    reaction_users.add_argument("--channel-id", required=True)
    reaction_users.add_argument("--message-id", required=True)
    reaction_users.add_argument("--emoji", required=True)
    reaction_users.add_argument("--limit", type=int)

    thread_members = sub.add_parser("thread-members")
    thread_members.add_argument("--thread-id", required=True)

    attachment = sub.add_parser("attachment-download")
    attachment.add_argument("--channel-id", required=True)
    attachment.add_argument("--message-id", required=True)
    attachment.add_argument("--attachment-id", required=True)
    attachment.add_argument("--output", required=True)
    return parser


async def _run_cli(args: argparse.Namespace) -> Any:
    token = load_user_token(token_file=args.token_file)
    provider = DiscordUserProvider(token, proxy=args.proxy)
    await provider.open()
    try:
        if args.command in {"members", "threads", "channel-threads"}:
            await provider.open_gateway()
        if args.command == "status":
            return await provider.status()
        if args.command == "current-user":
            return await provider.current_user()
        if args.command == "user":
            return await provider.get_user(args.user_id)
        if args.command == "guilds":
            return await provider.list_guilds()
        if args.command == "private-channels":
            return await provider.list_private_channels()
        if args.command == "channel":
            return await provider.get_channel(args.channel_id)
        if args.command == "channels":
            return await provider.list_channels(args.guild_id)
        if args.command == "threads":
            return await provider.list_active_threads(args.guild_id)
        if args.command == "channel-threads":
            return await provider.list_channel_threads(args.channel_id)
        if args.command == "archived-threads":
            return await provider.fetch_archived_threads_page(
                args.channel_id,
                limit=args.limit,
                before=args.before,
                before_archive_timestamp=args.before_archive_timestamp,
                before_thread_id=args.before_thread_id,
                private=args.private,
                joined=args.joined,
            )
        if args.command == "roles":
            return await provider.list_roles(args.guild_id)
        if args.command == "permissions":
            return await provider.channel_permissions(args.channel_id)
        if args.command == "member":
            return await provider.get_member(args.guild_id, args.member_id)
        if args.command == "members":
            return await provider.list_members(args.guild_id, limit=args.limit)
        if args.command == "messages":
            return await provider.fetch_messages(
                args.channel_id,
                limit=args.limit,
                before=args.before,
                after=args.after,
                around=args.around,
                oldest_first=True if args.oldest_first else None,
            )
        if args.command == "message":
            return await provider.fetch_message(args.channel_id, args.message_id)
        if args.command == "pins":
            return await provider.list_pins(
                args.channel_id,
                limit=args.limit,
                before=args.before,
                oldest_first=args.oldest_first,
            )
        if args.command == "reaction-users":
            return await provider.list_reaction_users(
                args.channel_id,
                args.message_id,
                args.emoji,
                limit=args.limit,
            )
        if args.command == "thread-members":
            return await provider.list_thread_members(args.thread_id)
        if args.command == "attachment-download":
            return await provider.download_attachment(
                args.channel_id,
                args.message_id,
                args.attachment_id,
                args.output,
            )
        raise AssertionError(args.command)
    finally:
        await provider.close()


def main() -> int:
    args = _parser().parse_args()
    try:
        payload = asyncio.run(_run_cli(args))
    except DiscordUserProviderError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
