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
    }


def _serialize_guild(guild: Any) -> dict[str, Any]:
    return {
        "id": _id(guild),
        "name": getattr(guild, "name", None),
        "owner": getattr(guild, "owner", None),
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

    def __init__(self, token: str, *, client: Any | None = None) -> None:
        if not token or not token.strip():
            raise DiscordUserProviderError("Discord user token is empty")
        self._token = token.strip()
        self._client = client or self._create_client()
        self._logged_in = False

    @staticmethod
    def _create_client() -> Any:
        if _discord is None:
            raise DiscordUserProviderError(
                "discord.py-self is not installed; install dependency group 'discord'"
            )
        return _discord.Client()

    async def open(self) -> None:
        if self._logged_in:
            return
        await self._client.login(self._token)
        self._logged_in = True

    async def close(self) -> None:
        if not self._logged_in:
            return
        close = getattr(self._client, "close", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result
        self._logged_in = False

    def _require_open(self) -> None:
        if not self._logged_in:
            raise DiscordUserProviderError("provider is not open")

    async def current_user(self) -> dict[str, Any]:
        self._require_open()
        user = getattr(self._client, "user", None)
        if user is None:
            raise DiscordUserProviderError("Discord login completed without current user")
        return _serialize_user(user)

    async def list_guilds(self) -> list[dict[str, Any]]:
        self._require_open()
        guilds = await _collect(self._client.fetch_guilds(with_counts=True))
        return [_serialize_guild(guild) for guild in guilds]

    async def get_guild(self, guild_id: str | int) -> dict[str, Any]:
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        return _serialize_guild(guild)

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
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        fetch = getattr(guild, "fetch_active_threads", None)
        if fetch is None:
            return [_serialize_channel(thread) for thread in (getattr(guild, "threads", ()) or ())]
        threads = await _collect(fetch())
        return [_serialize_channel(thread) for thread in threads]

    async def fetch_messages(
        self,
        channel_id: str | int,
        *,
        limit: int | None = 100,
        before: str | int | None = None,
        after: str | int | None = None,
        oldest_first: bool | None = None,
    ) -> list[dict[str, Any]]:
        self._require_open()
        if limit is not None and limit < 1:
            raise DiscordUserProviderError("message limit must be positive or None")

        channel = await self._client.fetch_channel(int(channel_id))
        history = getattr(channel, "history", None)
        if history is None:
            raise DiscordUserProviderError(f"channel {channel_id} does not support message history")

        kwargs: dict[str, Any] = {"limit": limit}
        if before is not None:
            kwargs["before"] = _SnowflakeRef(int(before))
        if after is not None:
            kwargs["after"] = _SnowflakeRef(int(after))
        if oldest_first is not None:
            kwargs["oldest_first"] = oldest_first

        messages = await _collect(history(**kwargs), limit=limit)
        return [_serialize_message(message) for message in messages]

    async def list_pins(self, channel_id: str | int) -> list[dict[str, Any]]:
        self._require_open()
        channel = await self._client.fetch_channel(int(channel_id))
        pins = getattr(channel, "pins", None)
        if pins is None:
            raise DiscordUserProviderError(f"channel {channel_id} does not support pins")
        messages = await _collect(pins())
        return [_serialize_message(message) for message in messages]

    async def list_members(
        self,
        guild_id: str | int,
        *,
        limit: int | None = 1000,
    ) -> list[dict[str, Any]]:
        self._require_open()
        guild = await self._client.fetch_guild(int(guild_id))
        fetch_members = getattr(guild, "fetch_members", None)
        if fetch_members is None:
            raise DiscordUserProviderError("provider does not expose guild member enumeration")
        members = await _collect(fetch_members(limit=limit), limit=limit)
        return [_serialize_user(member) for member in members]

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
                "guilds",
                "channels",
                "private-channels",
                "message-history",
                "active-threads",
                "pins",
                "members",
            ],
        }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ordivon Discord user-account provider")
    parser.add_argument(
        "--token-file",
        help=f"credential file (otherwise {TOKEN_FILE_ENV}, {TOKEN_ENV}, or {DEFAULT_TOKEN_FILE})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status")
    sub.add_parser("current-user")
    sub.add_parser("guilds")
    sub.add_parser("private-channels")

    channels = sub.add_parser("channels")
    channels.add_argument("--guild-id", required=True)

    threads = sub.add_parser("threads")
    threads.add_argument("--guild-id", required=True)

    members = sub.add_parser("members")
    members.add_argument("--guild-id", required=True)
    members.add_argument("--limit", type=int, default=1000)

    messages = sub.add_parser("messages")
    messages.add_argument("--channel-id", required=True)
    messages.add_argument("--limit", type=int, default=100)
    messages.add_argument("--before")
    messages.add_argument("--after")
    messages.add_argument("--oldest-first", action="store_true")

    pins = sub.add_parser("pins")
    pins.add_argument("--channel-id", required=True)
    return parser


async def _run_cli(args: argparse.Namespace) -> Any:
    token = load_user_token(token_file=args.token_file)
    provider = DiscordUserProvider(token)
    await provider.open()
    try:
        if args.command == "status":
            return await provider.status()
        if args.command == "current-user":
            return await provider.current_user()
        if args.command == "guilds":
            return await provider.list_guilds()
        if args.command == "private-channels":
            return await provider.list_private_channels()
        if args.command == "channels":
            return await provider.list_channels(args.guild_id)
        if args.command == "threads":
            return await provider.list_active_threads(args.guild_id)
        if args.command == "members":
            return await provider.list_members(args.guild_id, limit=args.limit)
        if args.command == "messages":
            return await provider.fetch_messages(
                args.channel_id,
                limit=args.limit,
                before=args.before,
                after=args.after,
                oldest_first=True if args.oldest_first else None,
            )
        if args.command == "pins":
            return await provider.list_pins(args.channel_id)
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
