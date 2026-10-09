from __future__ import annotations

import inspect
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol


class DiscordAgentAPIError(RuntimeError):
    """Typed Agent-facing routing failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Route(StrEnum):
    AUTO = "AUTO"
    DIRECT = "DIRECT"
    INDEXED = "INDEXED"


class Freshness(StrEnum):
    ANY = "ANY"
    FRESH = "FRESH"
    HISTORICAL = "HISTORICAL"


class DirectProvider(Protocol):
    async def status(self) -> dict[str, Any]: ...
    async def current_user(self) -> dict[str, Any]: ...
    async def get_user(self, user_id: str | int) -> dict[str, Any]: ...
    async def list_guilds(self) -> list[dict[str, Any]]: ...
    async def get_guild(self, guild_id: str | int) -> dict[str, Any]: ...
    async def get_channel(self, channel_id: str | int) -> dict[str, Any]: ...
    async def list_channels(self, guild_id: str | int) -> list[dict[str, Any]]: ...
    async def list_private_channels(self) -> list[dict[str, Any]]: ...
    async def list_active_threads(self, guild_id: str | int) -> list[dict[str, Any]]: ...
    async def list_channel_threads(self, channel_id: str | int) -> list[dict[str, Any]]: ...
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
    ) -> dict[str, Any]: ...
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
    ) -> list[dict[str, Any]]: ...
    async def list_roles(self, guild_id: str | int) -> list[dict[str, Any]]: ...
    async def channel_permissions(self, channel_id: str | int) -> dict[str, Any]: ...
    async def get_member(
        self,
        guild_id: str | int,
        member_id: str | int,
    ) -> dict[str, Any]: ...
    async def fetch_messages(
        self,
        channel_id: str | int,
        *,
        limit: int | None = 100,
        before: str | int | None = None,
        after: str | int | None = None,
        around: str | int | None = None,
        oldest_first: bool | None = None,
    ) -> list[dict[str, Any]]: ...
    async def fetch_message(
        self,
        channel_id: str | int,
        message_id: str | int,
    ) -> dict[str, Any]: ...
    async def list_pins(
        self,
        channel_id: str | int,
        *,
        limit: int | None = 50,
        before: str | int | None = None,
        oldest_first: bool = False,
    ) -> list[dict[str, Any]]: ...
    async def list_reaction_users(
        self,
        channel_id: str | int,
        message_id: str | int,
        emoji: str,
        *,
        limit: int | None = None,
        after: str | int | None = None,
    ) -> list[dict[str, Any]]: ...
    async def list_thread_members(self, thread_id: str | int) -> list[dict[str, Any]]: ...
    async def download_attachment(
        self,
        channel_id: str | int,
        message_id: str | int,
        attachment_id: str | int,
        output_path: str,
    ) -> dict[str, Any]: ...
    async def list_members(
        self,
        guild_id: str | int,
        *,
        limit: int | None = 1000,
    ) -> list[dict[str, Any]]: ...


class IndexedConversation(Protocol):
    def search(self, query: str | None = None, **kwargs: Any) -> dict[str, Any]: ...
    def message(self, message_id: str, version_scope: str = "CURRENT") -> dict[str, Any] | None: ...
    def context(self, message_id: str, **kwargs: Any) -> dict[str, Any]: ...
    def thread(
        self,
        thread_id: str,
        limit: int = 100,
        cursor: str | None = None,
    ) -> dict[str, Any]: ...
    def timeline(self, **kwargs: Any) -> dict[str, Any]: ...
    def attachments(self, message_id: str, **kwargs: Any) -> dict[str, Any]: ...
    def source(self, message_id: str) -> dict[str, Any]: ...
    def coverage(self, **kwargs: Any) -> dict[str, Any]: ...
    def resolve(self, locator: str) -> dict[str, Any]: ...
    def neighbors(self, message_id: str) -> dict[str, Any]: ...


_DIRECT_ONLY = {
    "status",
    "current_user",
    "user",
    "guilds",
    "guild",
    "channel",
    "channels",
    "dms",
    "active_threads",
    "channel_threads",
    "archived_threads",
    "roles",
    "channel_permissions",
    "member",
    "message_current",
    "pins",
    "reaction_users",
    "thread_members",
    "download_attachment",
    "members",
}
_INDEXED_ONLY = {
    "search",
    "message",
    "context",
    "thread",
    "timeline",
    "attachments",
    "source",
    "coverage",
    "resolve",
    "neighbors",
}
_DUAL = {"history"}
_ALL_OPERATIONS = _DIRECT_ONLY | _INDEXED_ONLY | _DUAL
_HISTORY_DIRECT_ONLY = {
    "before",
    "beforeMessageId",
    "after",
    "afterMessageId",
    "around",
    "aroundMessageId",
    "oldestFirst",
    "oldest_first",
}
_HISTORY_INDEXED_ONLY = {
    "threadId",
    "thread_id",
    "authorId",
    "author_id",
    "sinceMs",
    "since_ms",
    "untilMs",
    "until_ms",
    "cursor",
}


def _enum_value(value: str | StrEnum, enum_type: type[StrEnum], field: str) -> StrEnum:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(str(value).upper())
    except ValueError as exc:
        allowed = ", ".join(item.value for item in enum_type)
        raise DiscordAgentAPIError(
            "INVALID_ARGUMENT",
            f"{field} must be one of: {allowed}",
        ) from exc


def _require(args: Mapping[str, Any], key: str) -> Any:
    value = args.get(key)
    if value is None or value == "":
        raise DiscordAgentAPIError("INVALID_ARGUMENT", f"{key} is required")
    return value


def _pick(args: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in args:
            return args[name]
    return default


def _present_keys(args: Mapping[str, Any], names: set[str]) -> set[str]:
    return {name for name in names if name in args and args[name] is not None}


def _history_argument_families(
    args: Mapping[str, Any],
) -> tuple[set[str], set[str]]:
    return (
        _present_keys(args, _HISTORY_DIRECT_ONLY),
        _present_keys(args, _HISTORY_INDEXED_ONLY),
    )


_MESSAGE_TYPE_NAMES_BY_CODE = {
    0: "Default",
    1: "RecipientAdd",
    2: "RecipientRemove",
    3: "Call",
    4: "ChannelNameChange",
    5: "ChannelIconChange",
    6: "ChannelPinnedMessage",
    7: "UserJoin",
    8: "GuildBoost",
    9: "GuildBoostTier1",
    10: "GuildBoostTier2",
    11: "GuildBoostTier3",
    12: "ChannelFollowAdd",
    14: "GuildDiscoveryDisqualified",
    15: "GuildDiscoveryRequalified",
    16: "GuildDiscoveryGracePeriodInitialWarning",
    17: "GuildDiscoveryGracePeriodFinalWarning",
    18: "ThreadCreated",
    19: "Reply",
    20: "ChatInputCommand",
    21: "ThreadStarterMessage",
    22: "GuildInviteReminder",
    23: "ContextMenuCommand",
    24: "AutoModerationAction",
    25: "RoleSubscriptionPurchase",
    26: "InteractionPremiumUpsell",
    27: "StageStart",
    28: "StageEnd",
    29: "StageSpeaker",
    31: "StageTopic",
    32: "GuildApplicationPremiumSubscription",
}
_MESSAGE_TYPE_CODES_BY_KEY = {
    "".join(character for character in name.casefold() if character.isalnum()): code
    for code, name in _MESSAGE_TYPE_NAMES_BY_CODE.items()
}


def _message_type_identity(value: Any) -> tuple[int | None, str | None]:
    if value is None or isinstance(value, bool):
        return None, None
    if isinstance(value, int):
        return value, _MESSAGE_TYPE_NAMES_BY_CODE.get(value)
    text = str(value).strip()
    if text.isdecimal():
        code = int(text)
        return code, _MESSAGE_TYPE_NAMES_BY_CODE.get(code)
    key = "".join(character for character in text.casefold() if character.isalnum())
    code = _MESSAGE_TYPE_CODES_BY_KEY.get(key)
    if code is None:
        return None, None
    return code, _MESSAGE_TYPE_NAMES_BY_CODE[code]


def _timestamp_ms(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp() * 1000)


def _normalized_message(
    value: Mapping[str, Any],
    *,
    route: Route,
) -> dict[str, Any]:
    author = value.get("author")
    author_id = value.get("authorId")
    if author_id is None and isinstance(author, Mapping):
        author_id = author.get("id")

    message_id = value.get("messageId")
    if message_id is None:
        message_id = value.get("id")

    created_at_ms = value.get("createdAtMs")
    if created_at_ms is None:
        created_at_ms = _timestamp_ms(value.get("createdAt"))
    else:
        created_at_ms = _timestamp_ms(created_at_ms)

    edited_at_ms = value.get("editedAtMs")
    if edited_at_ms is None:
        edited_at_ms = _timestamp_ms(value.get("editedAt"))
    else:
        edited_at_ms = _timestamp_ms(edited_at_ms)

    guild_id = (
        None if value.get("guildId") is None else str(value.get("guildId"))
    )
    raw_message_type = value.get("messageType")
    if raw_message_type is None:
        raw_message_type = value.get("type")
    message_type_code, message_type_name = _message_type_identity(raw_message_type)
    explicit_is_dm = value.get("isDm")
    is_dm = guild_id is None if explicit_is_dm is None else bool(explicit_is_dm)

    result: dict[str, Any] = {
        "messageId": None if message_id is None else str(message_id),
        "guildId": guild_id,
        "channelId": (
            None if value.get("channelId") is None else str(value.get("channelId"))
        ),
        "authorId": None if author_id is None else str(author_id),
        "content": str(value.get("content") or ""),
        "createdAtMs": created_at_ms,
        "editedAtMs": edited_at_ms,
        "messageType": message_type_code,
        "messageTypeName": message_type_name,
        "isDm": is_dm,
        "source": route.value,
        "sourceFreshness": "LIVE_REQUEST" if route is Route.DIRECT else "LOCAL_INDEX",
        "observedAtMs": _timestamp_ms(value.get("observedAtMs")),
    }

    rich_fields = (
        "author",
        "attachments",
        "embeds",
        "reactions",
        "reference",
        "mentions",
        "roleMentions",
        "pinned",
        "type",
        "tts",
        "mentionEveryone",
        "state",
        "deletedAtMs",
        "versionRef",
        "versions",
        "matchedVersionRef",
        "score",
    )
    for field in rich_fields:
        if field in value:
            result[field] = value[field]
    return result


def _normalized_messages(
    values: Any,
    *,
    route: Route,
) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        raise DiscordAgentAPIError(
            "BACKEND_CONTRACT_ERROR",
            "message collection backend result must be a list",
        )
    normalized = []
    for value in values:
        if not isinstance(value, Mapping):
            raise DiscordAgentAPIError(
                "BACKEND_CONTRACT_ERROR",
                "message collection item must be an object",
            )
        normalized.append(_normalized_message(value, route=route))
    return normalized


class DiscordAgentAPI:
    """Agent-facing facade over direct Discord and local indexed conversation backends.

    The facade deliberately keeps the provider and local index as separate truth/freshness
    sources. AUTO chooses a route from the task shape, while DIRECT and INDEXED remain
    explicit overrides.
    """

    def __init__(
        self,
        *,
        provider: DirectProvider | None = None,
        index: IndexedConversation | None = None,
        provider_id: str = "provider/discord/direct",
        index_id: str = "index/discord/local",
    ) -> None:
        self.provider = provider
        self.index = index
        self.provider_id = provider_id
        self.index_id = index_id

    def capabilities(self) -> dict[str, Any]:
        direct = sorted(_DIRECT_ONLY | (_DUAL if self.provider is not None else set()))
        indexed = sorted(_INDEXED_ONLY | (_DUAL if self.index is not None else set()))
        return {
            "schemaVersion": 1,
            "kind": "ordivon.discord-agent-api-capabilities",
            "routes": {
                "direct": direct if self.provider is not None else [],
                "indexed": indexed if self.index is not None else [],
            },
            "dualRouteOperations": sorted(_DUAL),
            "routeModes": [item.value for item in Route],
            "freshnessHints": [item.value for item in Freshness],
            "operationRequirements": {
                "active_threads": ["gateway"],
                "channel_threads": ["gateway"],
                "members": ["gateway"],
            },
        }

    def choose_route(
        self,
        operation: str,
        *,
        route: Route | str = Route.AUTO,
        freshness: Freshness | str = Freshness.ANY,
        arguments: Mapping[str, Any] | None = None,
    ) -> Route:
        operation = operation.strip().lower()
        if operation not in _ALL_OPERATIONS:
            raise DiscordAgentAPIError(
                "UNSUPPORTED_OPERATION",
                f"unsupported Discord Agent API operation: {operation}",
            )
        requested = _enum_value(route, Route, "route")
        freshness_value = _enum_value(freshness, Freshness, "freshness")
        args = dict(arguments or {})

        direct_history_args: set[str] = set()
        indexed_history_args: set[str] = set()
        if operation == "history":
            direct_history_args, indexed_history_args = _history_argument_families(args)
            if direct_history_args and indexed_history_args:
                raise DiscordAgentAPIError(
                    "INVALID_ARGUMENT",
                    "history mixes direct-only and indexed-only arguments",
                )

        if requested is Route.DIRECT:
            if operation in _INDEXED_ONLY:
                raise DiscordAgentAPIError(
                    "ROUTE_UNSUPPORTED",
                    f"{operation} is not available on the direct provider route",
                )
            if operation == "history" and indexed_history_args:
                raise DiscordAgentAPIError(
                    "ROUTE_ARGUMENT_UNSUPPORTED",
                    "direct history cannot preserve indexed-only filters: "
                    + ", ".join(sorted(indexed_history_args)),
                )
            return Route.DIRECT

        if requested is Route.INDEXED:
            if operation in _DIRECT_ONLY:
                raise DiscordAgentAPIError(
                    "ROUTE_UNSUPPORTED",
                    f"{operation} is not available on the indexed route",
                )
            if operation == "history" and direct_history_args:
                raise DiscordAgentAPIError(
                    "ROUTE_ARGUMENT_UNSUPPORTED",
                    "indexed history cannot preserve direct-only cursors: "
                    + ", ".join(sorted(direct_history_args)),
                )
            return Route.INDEXED

        if operation in _DIRECT_ONLY:
            return Route.DIRECT
        if operation in _INDEXED_ONLY:
            return Route.INDEXED

        if freshness_value is Freshness.FRESH and indexed_history_args:
            raise DiscordAgentAPIError(
                "INVALID_ARGUMENT",
                "FRESH history conflicts with indexed-only historical filters",
            )
        if freshness_value is Freshness.HISTORICAL and direct_history_args:
            raise DiscordAgentAPIError(
                "INVALID_ARGUMENT",
                "HISTORICAL history conflicts with direct-only provider cursors",
            )
        if indexed_history_args or freshness_value is Freshness.HISTORICAL:
            return Route.INDEXED
        return Route.DIRECT

    async def execute(
        self,
        operation: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        route: Route | str = Route.AUTO,
        freshness: Freshness | str = Freshness.ANY,
        allow_fallback: bool = False,
    ) -> dict[str, Any]:
        operation = operation.strip().lower()
        args = dict(arguments or {})
        requested_route = _enum_value(route, Route, "route")
        freshness_value = _enum_value(freshness, Freshness, "freshness")
        selected = self.choose_route(
            operation,
            route=requested_route,
            freshness=freshness_value,
            arguments=args,
        )

        try:
            data = await self._execute_on(selected, operation, args)
            data = self._normalize_result_data(
                operation,
                data,
                route=selected,
                arguments=args,
            )
            return self._envelope(
                operation=operation,
                route_requested=requested_route,
                route_used=selected,
                freshness=freshness_value,
                data=data,
                fallback_used=False,
            )
        except Exception as primary_exc:
            if not (
                allow_fallback
                and requested_route is Route.AUTO
                and operation in _DUAL
            ):
                raise

            fallback = Route.INDEXED if selected is Route.DIRECT else Route.DIRECT
            if not self._route_available(fallback):
                raise
            direct_history_args, indexed_history_args = _history_argument_families(args)
            if (
                fallback is Route.INDEXED and direct_history_args
            ) or (fallback is Route.DIRECT and indexed_history_args):
                raise
            try:
                data = await self._execute_on(fallback, operation, args)
                data = self._normalize_result_data(
                    operation,
                    data,
                    route=fallback,
                    arguments=args,
                )
            except Exception:
                raise primary_exc
            return self._envelope(
                operation=operation,
                route_requested=requested_route,
                route_used=fallback,
                freshness=freshness_value,
                data=data,
                fallback_used=True,
                fallback_from=selected,
                fallback_reason=type(primary_exc).__name__,
            )

    def _route_available(self, route: Route) -> bool:
        if route is Route.DIRECT:
            return self.provider is not None
        if route is Route.INDEXED:
            return self.index is not None
        return False

    async def _execute_on(
        self,
        route: Route,
        operation: str,
        args: Mapping[str, Any],
    ) -> Any:
        if route is Route.DIRECT:
            if self.provider is None:
                raise DiscordAgentAPIError(
                    "BACKEND_UNAVAILABLE",
                    "direct Discord provider is not configured",
                )
            return await self._direct(operation, args)

        if self.index is None:
            raise DiscordAgentAPIError(
                "BACKEND_UNAVAILABLE",
                "local Discord index is not configured",
            )
        return self._indexed(operation, args)

    async def _direct(self, operation: str, args: Mapping[str, Any]) -> Any:
        provider = self.provider
        if provider is None:
            raise DiscordAgentAPIError("BACKEND_UNAVAILABLE", "direct provider unavailable")

        if operation == "status":
            return await provider.status()
        if operation == "current_user":
            return await provider.current_user()
        if operation == "user":
            return await provider.get_user(_require(args, "userId"))
        if operation == "guilds":
            return await provider.list_guilds()
        if operation == "guild":
            return await provider.get_guild(_require(args, "guildId"))
        if operation == "channel":
            return await provider.get_channel(_require(args, "channelId"))
        if operation == "channels":
            return await provider.list_channels(_require(args, "guildId"))
        if operation == "dms":
            return await provider.list_private_channels()
        if operation == "active_threads":
            return await provider.list_active_threads(_require(args, "guildId"))
        if operation == "channel_threads":
            return await provider.list_channel_threads(_require(args, "channelId"))
        if operation == "archived_threads":
            fetch_page = getattr(provider, "fetch_archived_threads_page", None)
            before_archive_timestamp = _pick(
                args,
                "beforeArchiveTimestamp",
                "before_archive_timestamp",
            )
            before_thread_id = _pick(
                args,
                "beforeThreadId",
                "before_thread_id",
            )
            if callable(fetch_page):
                return await fetch_page(
                    _require(args, "channelId"),
                    limit=_pick(args, "limit", default=100),
                    before=_pick(args, "before"),
                    before_archive_timestamp=before_archive_timestamp,
                    before_thread_id=before_thread_id,
                    private=bool(_pick(args, "private", default=False)),
                    joined=bool(_pick(args, "joined", default=False)),
                )
            if before_archive_timestamp is not None:
                raise DiscordAgentAPIError(
                    "ROUTE_ARGUMENT_UNSUPPORTED",
                    "legacy archived-thread provider cannot preserve beforeArchiveTimestamp",
                )
            return await provider.list_archived_threads(
                _require(args, "channelId"),
                limit=_pick(args, "limit", default=100),
                before=(
                    before_thread_id
                    if before_thread_id is not None
                    else _pick(args, "before")
                ),
                private=bool(_pick(args, "private", default=False)),
                joined=bool(_pick(args, "joined", default=False)),
            )
        if operation == "roles":
            return await provider.list_roles(_require(args, "guildId"))
        if operation == "channel_permissions":
            return await provider.channel_permissions(_require(args, "channelId"))
        if operation == "member":
            return await provider.get_member(
                _require(args, "guildId"),
                _require(args, "memberId"),
            )
        if operation == "history":
            _, indexed_history_args = _history_argument_families(args)
            if indexed_history_args:
                raise DiscordAgentAPIError(
                    "ROUTE_ARGUMENT_UNSUPPORTED",
                    "direct history cannot preserve indexed-only filters: "
                    + ", ".join(sorted(indexed_history_args)),
                )
            return await provider.fetch_messages(
                _require(args, "channelId"),
                limit=_pick(args, "limit", default=100),
                before=_pick(args, "before", "beforeMessageId"),
                after=_pick(args, "after", "afterMessageId"),
                around=_pick(args, "around", "aroundMessageId"),
                oldest_first=_pick(args, "oldestFirst", "oldest_first"),
            )
        if operation == "message_current":
            return await provider.fetch_message(
                _require(args, "channelId"),
                _require(args, "messageId"),
            )
        if operation == "pins":
            return await provider.list_pins(
                _require(args, "channelId"),
                limit=_pick(args, "limit", default=50),
                before=_pick(args, "before", "beforeMessageId"),
                oldest_first=bool(
                    _pick(args, "oldestFirst", "oldest_first", default=False)
                ),
            )
        if operation == "reaction_users":
            return await provider.list_reaction_users(
                _require(args, "channelId"),
                _require(args, "messageId"),
                str(_require(args, "emoji")),
                limit=_pick(args, "limit"),
                after=_pick(args, "after", "afterUserId"),
            )
        if operation == "thread_members":
            return await provider.list_thread_members(_require(args, "threadId"))
        if operation == "download_attachment":
            return await provider.download_attachment(
                _require(args, "channelId"),
                _require(args, "messageId"),
                _require(args, "attachmentId"),
                str(_require(args, "outputPath")),
            )
        if operation == "members":
            return await provider.list_members(
                _require(args, "guildId"),
                limit=_pick(args, "limit", default=1000),
            )
        raise DiscordAgentAPIError(
            "ROUTE_UNSUPPORTED",
            f"{operation} is not implemented on the direct route",
        )

    def _indexed(self, operation: str, args: Mapping[str, Any]) -> Any:
        index = self.index
        if index is None:
            raise DiscordAgentAPIError("BACKEND_UNAVAILABLE", "local index unavailable")

        if operation == "search":
            return index.search(
                _pick(args, "query"),
                guild_id=_pick(args, "guildId", "guild_id"),
                channel_id=_pick(args, "channelId", "channel_id"),
                thread_id=_pick(args, "threadId", "thread_id"),
                parent_channel_id=_pick(
                    args,
                    "parentChannelId",
                    "parent_channel_id",
                ),
                author_id=_pick(args, "authorId", "author_id"),
                message_type=_pick(args, "messageType", "message_type"),
                has_attachments=_pick(args, "hasAttachments", "has_attachments"),
                mentioned_user_id=_pick(args, "mentionedUserId", "mentioned_user_id"),
                replies_to_message_id=_pick(args, "repliesToMessageId", "replies_to_message_id"),
                is_dm=_pick(args, "isDm", "is_dm"),
                since_ms=_pick(args, "sinceMs", "since_ms"),
                until_ms=_pick(args, "untilMs", "until_ms"),
                state=_pick(args, "state", default="PRESENT"),
                version_scope=_pick(args, "versionScope", "version_scope", default="CURRENT"),
                limit=_pick(args, "limit", default=50),
                cursor=_pick(args, "cursor"),
            )
        if operation == "message":
            return index.message(
                str(_require(args, "messageId")),
                version_scope=_pick(args, "versionScope", "version_scope", default="CURRENT"),
            )
        if operation == "context":
            return index.context(
                str(_require(args, "messageId")),
                before=_pick(args, "before", default=2),
                after=_pick(args, "after", default=2),
                include_reply_ancestors=_pick(
                    args,
                    "includeReplyAncestors",
                    "include_reply_ancestors",
                    default=True,
                ),
            )
        if operation == "thread":
            return index.thread(
                str(_require(args, "threadId")),
                limit=_pick(args, "limit", default=100),
                cursor=_pick(args, "cursor"),
            )
        if operation in {"timeline", "history"}:
            if operation == "history":
                direct_history_args, _ = _history_argument_families(args)
                if direct_history_args:
                    raise DiscordAgentAPIError(
                        "ROUTE_ARGUMENT_UNSUPPORTED",
                        "indexed history cannot preserve direct-only cursors: "
                        + ", ".join(sorted(direct_history_args)),
                    )
            return index.timeline(
                channel_id=_pick(args, "channelId", "channel_id"),
                thread_id=_pick(args, "threadId", "thread_id"),
                author_id=_pick(args, "authorId", "author_id"),
                since_ms=_pick(args, "sinceMs", "since_ms"),
                until_ms=_pick(args, "untilMs", "until_ms"),
                limit=_pick(args, "limit", default=100),
                cursor=_pick(args, "cursor"),
            )
        if operation == "attachments":
            return index.attachments(
                str(_require(args, "messageId")),
                include_missing=_pick(args, "includeMissing", "include_missing", default=True),
                include_historical=_pick(
                    args,
                    "includeHistorical",
                    "include_historical",
                    default=False,
                ),
            )
        if operation == "source":
            return index.source(str(_require(args, "messageId")))
        if operation == "coverage":
            return index.coverage(
                channel_id=_pick(args, "channelId", "channel_id"),
                thread_id=_pick(args, "threadId", "thread_id"),
            )
        if operation == "resolve":
            return index.resolve(str(_require(args, "locator")))
        if operation == "neighbors":
            return index.neighbors(str(_require(args, "messageId")))
        raise DiscordAgentAPIError(
            "ROUTE_UNSUPPORTED",
            f"{operation} is not implemented on the indexed route",
        )

    def _normalize_result_data(
        self,
        operation: str,
        data: Any,
        *,
        route: Route,
        arguments: Mapping[str, Any],
    ) -> Any:
        if operation == "history":
            if route is Route.DIRECT:
                messages = _normalized_messages(data, route=route)
                page: dict[str, Any] = {
                    "hasMore": None,
                    "nextCursor": None,
                    "nextBeforeMessageId": None,
                    "nextAfterMessageId": None,
                }
                if messages:
                    last_message_id = messages[-1]["messageId"]
                    explicit_oldest_first = _pick(
                        arguments,
                        "oldestFirst",
                        "oldest_first",
                    )
                    effective_oldest_first = (
                        bool(explicit_oldest_first)
                        if explicit_oldest_first is not None
                        else _pick(arguments, "after", "afterMessageId") is not None
                    )
                    if effective_oldest_first:
                        page["nextAfterMessageId"] = last_message_id
                    else:
                        page["nextBeforeMessageId"] = last_message_id
                return {
                    "messages": messages,
                    "page": page,
                    "coverage": None,
                }

            if not isinstance(data, Mapping):
                raise DiscordAgentAPIError(
                    "BACKEND_CONTRACT_ERROR",
                    "indexed history backend result must be an object",
                )
            return {
                "messages": _normalized_messages(data.get("messages", []), route=route),
                "page": {
                    "hasMore": data.get("hasMore"),
                    "nextCursor": data.get("nextCursor"),
                    "nextBeforeMessageId": None,
                    "nextAfterMessageId": None,
                },
                "coverage": data.get("coverage"),
                **(
                    {"ordering": data["ordering"]}
                    if "ordering" in data
                    else {}
                ),
            }

        if operation in {"search", "timeline", "thread"}:
            if not isinstance(data, Mapping):
                raise DiscordAgentAPIError(
                    "BACKEND_CONTRACT_ERROR",
                    f"{operation} backend result must be an object",
                )
            result = dict(data)
            result["messages"] = _normalized_messages(
                data.get("messages", []),
                route=route,
            )
            return result

        if operation in {"message", "message_current"}:
            if data is None:
                return None
            if not isinstance(data, Mapping):
                raise DiscordAgentAPIError(
                    "BACKEND_CONTRACT_ERROR",
                    "message backend result must be an object",
                )
            return _normalized_message(data, route=route)

        if operation == "context":
            if not isinstance(data, Mapping):
                raise DiscordAgentAPIError(
                    "BACKEND_CONTRACT_ERROR",
                    "context backend result must be an object",
                )
            result = dict(data)
            result["messages"] = _normalized_messages(
                data.get("messages", []),
                route=route,
            )
            ancestors = data.get("replyAncestors", [])
            if isinstance(ancestors, list):
                normalized_ancestors = []
                for value in ancestors:
                    if isinstance(value, Mapping):
                        normalized_ancestors.append(
                            _normalized_message(value, route=route)
                        )
                result["replyAncestors"] = normalized_ancestors
            return result

        if operation == "pins":
            return {
                "messages": _normalized_messages(data, route=route),
                "page": {
                    "hasMore": None,
                    "nextCursor": None,
                    "nextBeforeMessageId": None,
                    "nextAfterMessageId": None,
                },
            }

        return data

    def _envelope(
        self,
        *,
        operation: str,
        route_requested: Route,
        route_used: Route,
        freshness: Freshness,
        data: Any,
        fallback_used: bool,
        fallback_from: Route | None = None,
        fallback_reason: str | None = None,
    ) -> dict[str, Any]:
        direct = route_used is Route.DIRECT
        envelope = {
            "schemaVersion": 1,
            "kind": "ordivon.discord-agent-api-result",
            "operation": operation,
            "routeRequested": route_requested.value,
            "routeUsed": route_used.value,
            "backend": {
                "id": self.provider_id if direct else self.index_id,
                "kind": "DIRECT_PROVIDER" if direct else "LOCAL_INDEX",
            },
            "freshness": {
                "requested": freshness.value,
                "standing": "LIVE_REQUEST" if direct else "LOCAL_INDEX",
            },
            "fallbackUsed": fallback_used,
            "data": data,
        }
        if fallback_used:
            envelope["fallback"] = {
                "from": fallback_from.value if fallback_from is not None else None,
                "reason": fallback_reason,
            }
        return envelope


async def execute_agent_operation(
    *,
    provider: DirectProvider | None,
    index: IndexedConversation | None,
    operation: str,
    arguments: Mapping[str, Any] | None = None,
    route: Route | str = Route.AUTO,
    freshness: Freshness | str = Freshness.ANY,
    allow_fallback: bool = False,
) -> dict[str, Any]:
    """Small functional entry point for tool/MCP wrappers."""

    api = DiscordAgentAPI(provider=provider, index=index)
    result = api.execute(
        operation,
        arguments,
        route=route,
        freshness=freshness,
        allow_fallback=allow_fallback,
    )
    if inspect.isawaitable(result):
        return await result
    return result
