from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from workstation.discord_agent_api import (
    DiscordAgentAPI,
    DiscordAgentAPIError,
    Freshness,
    Route,
    execute_agent_operation,
)
from workstation.discord_archive import DiscordArchive


class FakeProvider:
    def __init__(self, *, fail_history: bool = False) -> None:
        self.calls: list[tuple[str, object]] = []
        self.fail_history = fail_history

    async def status(self):
        self.calls.append(("status", None))
        return {"provider": "fake"}

    async def current_user(self):
        self.calls.append(("current_user", None))
        return {"id": "1", "name": "agent"}

    async def get_user(self, user_id):
        self.calls.append(("user", str(user_id)))
        return {"id": str(user_id), "name": "user"}

    async def list_guilds(self):
        self.calls.append(("guilds", None))
        return [{"id": "10"}]

    async def get_guild(self, guild_id):
        self.calls.append(("guild", guild_id))
        return {"id": str(guild_id)}

    async def get_channel(self, channel_id):
        self.calls.append(("channel", str(channel_id)))
        return {"id": str(channel_id), "type": "text"}

    async def list_channels(self, guild_id):
        self.calls.append(("channels", guild_id))
        return [{"id": "20", "guildId": str(guild_id)}]

    async def list_private_channels(self):
        self.calls.append(("dms", None))
        return [{"id": "30", "type": "dm"}]

    async def list_active_threads(self, guild_id):
        self.calls.append(("active_threads", guild_id))
        return [{"id": "40", "guildId": str(guild_id)}]

    async def list_channel_threads(self, channel_id):
        self.calls.append(("channel_threads", str(channel_id)))
        return [{"id": "41", "parentId": str(channel_id)}]

    async def list_archived_threads(
        self,
        channel_id,
        *,
        limit=100,
        before=None,
        private=False,
        joined=False,
    ):
        self.calls.append(
            (
                "archived_threads",
                {
                    "channelId": str(channel_id),
                    "limit": limit,
                    "before": before,
                    "private": private,
                    "joined": joined,
                },
            )
        )
        return [{"id": "42", "parentId": str(channel_id), "archived": True}]

    async def list_roles(self, guild_id):
        self.calls.append(("roles", str(guild_id)))
        return [{"id": "r1", "name": "role"}]

    async def channel_permissions(self, channel_id):
        self.calls.append(("channel_permissions", str(channel_id)))
        return {
            "channel": {"id": str(channel_id)},
            "currentUserPermissions": {"read_messages": True},
        }

    async def get_member(self, guild_id, member_id):
        self.calls.append(
            ("member", {"guildId": str(guild_id), "memberId": str(member_id)})
        )
        return {"id": str(member_id), "guildId": str(guild_id)}

    async def fetch_messages(
        self,
        channel_id,
        *,
        limit=100,
        before=None,
        after=None,
        around=None,
        oldest_first=None,
    ):
        self.calls.append(
            (
                "history",
                {
                    "channelId": str(channel_id),
                    "limit": limit,
                    "before": before,
                    "after": after,
                    "around": around,
                    "oldestFirst": oldest_first,
                },
            )
        )
        if self.fail_history:
            raise RuntimeError("synthetic provider outage")
        return [{"id": "50", "channelId": str(channel_id), "content": "fresh"}]

    async def fetch_message(self, channel_id, message_id):
        self.calls.append(
            (
                "message_current",
                {"channelId": str(channel_id), "messageId": str(message_id)},
            )
        )
        return {
            "id": str(message_id),
            "guildId": "10",
            "channelId": str(channel_id),
            "author": {"id": "2"},
            "content": "current",
            "createdAt": "2026-10-09T12:00:00+00:00",
        }

    async def list_pins(
        self,
        channel_id,
        *,
        limit=50,
        before=None,
        oldest_first=False,
    ):
        self.calls.append(
            (
                "pins",
                {
                    "channelId": str(channel_id),
                    "limit": limit,
                    "before": before,
                    "oldestFirst": oldest_first,
                },
            )
        )
        return [{"id": "51", "channelId": str(channel_id), "content": "pin"}]

    async def list_reaction_users(
        self,
        channel_id,
        message_id,
        emoji,
        *,
        limit=None,
        after=None,
    ):
        self.calls.append(
            (
                "reaction_users",
                {
                    "channelId": str(channel_id),
                    "messageId": str(message_id),
                    "emoji": emoji,
                    "limit": limit,
                    "after": after,
                },
            )
        )
        return [{"id": "u3", "name": "reactor"}]

    async def list_thread_members(self, thread_id):
        self.calls.append(("thread_members", str(thread_id)))
        return [{"id": "tm1"}]

    async def download_attachment(
        self,
        channel_id,
        message_id,
        attachment_id,
        output_path,
    ):
        self.calls.append(
            (
                "download_attachment",
                {
                    "channelId": str(channel_id),
                    "messageId": str(message_id),
                    "attachmentId": str(attachment_id),
                    "outputPath": str(output_path),
                },
            )
        )
        return {
            "messageId": str(message_id),
            "channelId": str(channel_id),
            "attachment": {"id": str(attachment_id)},
            "outputPath": str(output_path),
            "bytesWritten": 3,
        }

    async def list_members(self, guild_id, *, limit=1000):
        self.calls.append(("members", {"guildId": str(guild_id), "limit": limit}))
        return [{"id": "2"}]


class FakeIndex:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def search(self, query=None, **kwargs):
        self.calls.append(("search", {"query": query, **kwargs}))
        return {"messages": [{"messageId": "60", "content": "indexed"}], "hasMore": False}

    def message(self, message_id, version_scope="CURRENT"):
        self.calls.append(("message", {"messageId": message_id, "versionScope": version_scope}))
        return {"messageId": message_id, "content": "indexed"}

    def context(self, message_id, **kwargs):
        self.calls.append(("context", {"messageId": message_id, **kwargs}))
        return {"messageId": message_id, "messages": []}

    def thread(self, thread_id, limit=100, cursor=None):
        self.calls.append(
            ("thread", {"threadId": thread_id, "limit": limit, "cursor": cursor})
        )
        return {"threadId": thread_id, "messages": [], "nextCursor": None}

    def timeline(self, **kwargs):
        self.calls.append(("timeline", kwargs))
        return {"messages": [{"messageId": "61", "content": "historical"}], "hasMore": False}

    def attachments(self, message_id, **kwargs):
        self.calls.append(("attachments", {"messageId": message_id, **kwargs}))
        return {"messageId": message_id, "attachments": []}

    def source(self, message_id):
        self.calls.append(("source", message_id))
        return {"messageId": message_id, "evidence": []}

    def coverage(self, **kwargs):
        self.calls.append(("coverage", kwargs))
        return {"coverage": {"standing": "UNKNOWN"}}

    def resolve(self, locator):
        self.calls.append(("resolve", locator))
        return {"locator": locator, "message": None}

    def neighbors(self, message_id):
        self.calls.append(("neighbors", message_id))
        return {"messageId": message_id, "replies": []}


def test_auto_routes_current_provider_operations_direct() -> None:
    provider = FakeProvider()
    index = FakeIndex()
    api = DiscordAgentAPI(provider=provider, index=index)

    result = asyncio.run(api.execute("channels", {"guildId": "10"}))

    assert result["routeUsed"] == "DIRECT"
    assert result["freshness"]["standing"] == "LIVE_REQUEST"
    assert result["data"] == [{"id": "20", "guildId": "10"}]
    assert provider.calls == [("channels", "10")]
    assert index.calls == []


def test_auto_routes_search_to_local_index_with_structured_filters() -> None:
    provider = FakeProvider()
    index = FakeIndex()
    api = DiscordAgentAPI(provider=provider, index=index)

    result = asyncio.run(api.execute(
        "search",
        {
            "query": "release blocker",
            "guildId": "10",
            "channelId": "20",
            "authorId": "2",
            "hasAttachments": True,
            "mentionedUserId": "3",
            "repliesToMessageId": "4",
            "sinceMs": 100,
            "untilMs": 200,
            "versionScope": "ALL_OBSERVED",
            "limit": 25,
        },
    ))

    assert result["routeUsed"] == "INDEXED"
    assert result["data"]["messages"][0]["messageId"] == "60"
    operation, call = index.calls[0]
    assert operation == "search"
    assert call["query"] == "release blocker"
    assert call["guild_id"] == "10"
    assert call["channel_id"] == "20"
    assert call["author_id"] == "2"
    assert call["has_attachments"] is True
    assert call["mentioned_user_id"] == "3"
    assert call["replies_to_message_id"] == "4"
    assert call["since_ms"] == 100
    assert call["until_ms"] == 200
    assert call["version_scope"] == "ALL_OBSERVED"
    assert provider.calls == []


def test_history_defaults_direct_but_historical_hint_routes_indexed() -> None:
    provider = FakeProvider()
    index = FakeIndex()
    api = DiscordAgentAPI(provider=provider, index=index)

    fresh = asyncio.run(api.execute("history", {"channelId": "20", "limit": 5}))
    historical = asyncio.run(api.execute(
        "history",
        {"channelId": "20", "limit": 50},
        freshness=Freshness.HISTORICAL,
    ))

    assert fresh["routeUsed"] == "DIRECT"
    assert fresh["data"]["messages"][0]["content"] == "fresh"
    assert historical["routeUsed"] == "INDEXED"
    assert historical["data"]["messages"][0]["content"] == "historical"


def test_explicit_route_override_is_respected_and_invalid_override_fails() -> None:
    provider = FakeProvider()
    index = FakeIndex()
    api = DiscordAgentAPI(provider=provider, index=index)

    result = asyncio.run(api.execute(
        "history",
        {"channelId": "20"},
        route=Route.INDEXED,
    ))
    assert result["routeUsed"] == "INDEXED"

    with pytest.raises(DiscordAgentAPIError) as exc:
        asyncio.run(api.execute("search", {"query": "x"}, route=Route.DIRECT))
    assert exc.value.code == "ROUTE_UNSUPPORTED"


def test_auto_history_can_explicitly_fallback_from_provider_to_index() -> None:
    provider = FakeProvider(fail_history=True)
    index = FakeIndex()
    api = DiscordAgentAPI(provider=provider, index=index)

    result = asyncio.run(api.execute(
        "history",
        {"channelId": "20", "limit": 10},
        allow_fallback=True,
    ))

    assert result["routeUsed"] == "INDEXED"
    assert result["fallbackUsed"] is True
    assert result["fallback"] == {"from": "DIRECT", "reason": "RuntimeError"}
    assert result["data"]["messages"][0]["content"] == "historical"


def test_auto_history_does_not_silently_fallback_by_default() -> None:
    api = DiscordAgentAPI(provider=FakeProvider(fail_history=True), index=FakeIndex())

    with pytest.raises(RuntimeError, match="synthetic provider outage"):
        asyncio.run(api.execute("history", {"channelId": "20"}))


def test_missing_backend_is_typed() -> None:
    api = DiscordAgentAPI(provider=None, index=FakeIndex())
    with pytest.raises(DiscordAgentAPIError) as exc:
        asyncio.run(api.execute("current_user"))
    assert exc.value.code == "BACKEND_UNAVAILABLE"


def test_indexed_message_context_and_attachments_are_first_class() -> None:
    index = FakeIndex()
    api = DiscordAgentAPI(index=index)

    message = asyncio.run(api.execute("message", {"messageId": "60"}))
    context = asyncio.run(api.execute(
        "context",
        {
            "messageId": "60",
            "before": 3,
            "after": 4,
            "includeReplyAncestors": False,
        },
    ))
    attachments = asyncio.run(api.execute(
        "attachments",
        {"messageId": "60", "includeHistorical": True},
    ))

    assert message["routeUsed"] == "INDEXED"
    assert context["data"]["messageId"] == "60"
    assert attachments["data"]["messageId"] == "60"
    assert ("context", {
        "messageId": "60",
        "before": 3,
        "after": 4,
        "include_reply_ancestors": False,
    }) in index.calls


def test_capabilities_report_configured_routes_only() -> None:
    both = DiscordAgentAPI(provider=FakeProvider(), index=FakeIndex()).capabilities()
    index_only = DiscordAgentAPI(index=FakeIndex()).capabilities()

    assert "history" in both["routes"]["direct"]
    assert "history" in both["routes"]["indexed"]
    assert both["dualRouteOperations"] == ["history"]
    assert index_only["routes"]["direct"] == []
    assert "search" in index_only["routes"]["indexed"]


def test_functional_entry_point_is_wrapper_friendly() -> None:
    result = asyncio.run(
        execute_agent_operation(
            provider=FakeProvider(),
            index=FakeIndex(),
            operation="guilds",
        )
    )
    assert result["operation"] == "guilds"
    assert result["routeUsed"] == "DIRECT"


def test_history_route_is_inferred_from_route_specific_arguments() -> None:
    provider = FakeProvider()
    index = FakeIndex()
    api = DiscordAgentAPI(provider=provider, index=index)

    direct = asyncio.run(
        api.execute("history", {"channelId": "20", "before": "99"})
    )
    indexed = asyncio.run(
        api.execute(
            "history",
            {"channelId": "20", "sinceMs": 100, "untilMs": 200},
        )
    )

    assert direct["routeUsed"] == "DIRECT"
    assert provider.calls[0][0] == "history"
    assert provider.calls[0][1]["before"] == "99"

    assert indexed["routeUsed"] == "INDEXED"
    operation, kwargs = index.calls[-1]
    assert operation == "timeline"
    assert kwargs["since_ms"] == 100
    assert kwargs["until_ms"] == 200


def test_history_mixed_route_specific_arguments_fail_closed() -> None:
    api = DiscordAgentAPI(provider=FakeProvider(), index=FakeIndex())

    with pytest.raises(DiscordAgentAPIError) as exc:
        asyncio.run(
            api.execute(
                "history",
                {"channelId": "20", "before": "99", "sinceMs": 100},
            )
        )
    assert exc.value.code == "INVALID_ARGUMENT"


def test_history_explicit_route_rejects_arguments_it_cannot_preserve() -> None:
    api = DiscordAgentAPI(provider=FakeProvider(), index=FakeIndex())

    with pytest.raises(DiscordAgentAPIError) as direct_exc:
        asyncio.run(
            api.execute(
                "history",
                {"channelId": "20", "sinceMs": 100},
                route=Route.DIRECT,
            )
        )
    assert direct_exc.value.code == "ROUTE_ARGUMENT_UNSUPPORTED"

    with pytest.raises(DiscordAgentAPIError) as indexed_exc:
        asyncio.run(
            api.execute(
                "history",
                {"channelId": "20", "before": "99"},
                route=Route.INDEXED,
            )
        )
    assert indexed_exc.value.code == "ROUTE_ARGUMENT_UNSUPPORTED"


def test_history_freshness_hint_cannot_conflict_with_route_specific_arguments() -> None:
    api = DiscordAgentAPI(provider=FakeProvider(), index=FakeIndex())

    with pytest.raises(DiscordAgentAPIError) as fresh_exc:
        asyncio.run(
            api.execute(
                "history",
                {"channelId": "20", "sinceMs": 100},
                freshness=Freshness.FRESH,
            )
        )
    assert fresh_exc.value.code == "INVALID_ARGUMENT"

    with pytest.raises(DiscordAgentAPIError) as historical_exc:
        asyncio.run(
            api.execute(
                "history",
                {"channelId": "20", "before": "99"},
                freshness=Freshness.HISTORICAL,
            )
        )
    assert historical_exc.value.code == "INVALID_ARGUMENT"


def test_history_fallback_never_drops_direct_only_cursor_arguments() -> None:
    provider = FakeProvider(fail_history=True)
    index = FakeIndex()
    api = DiscordAgentAPI(provider=provider, index=index)

    with pytest.raises(RuntimeError, match="synthetic provider outage"):
        asyncio.run(
            api.execute(
                "history",
                {"channelId": "20", "before": "99"},
                allow_fallback=True,
            )
        )

    assert index.calls == []


def test_direct_and_indexed_history_share_stable_message_core_schema() -> None:
    class SameMessageProvider(FakeProvider):
        async def fetch_messages(
            self,
            channel_id,
            *,
            limit=100,
            before=None,
            after=None,
            around=None,
            oldest_first=None,
        ):
            return [
                {
                    "id": "50",
                    "guildId": "10",
                    "channelId": str(channel_id),
                    "author": {"id": "2", "name": "alice"},
                    "content": "same",
                    "createdAt": "2026-10-09T12:00:00+00:00",
                    "editedAt": "2026-10-09T12:01:00+00:00",
                    "attachments": [{"id": "a1", "filename": "x.txt"}],
                    "embeds": [],
                    "reactions": [],
                    "reference": None,
                }
            ]

    class SameMessageIndex(FakeIndex):
        def timeline(self, **kwargs):
            return {
                "messages": [
                    {
                        "messageId": "50",
                        "guildId": "10",
                        "channelId": "20",
                        "authorId": "2",
                        "content": "same",
                        "createdAtMs": 1791547200000,
                        "editedAtMs": 1791547260000,
                        "observedAtMs": 1791547261000,
                        "state": "PRESENT",
                    }
                ],
                "coverage": {"standing": "UNKNOWN"},
                "hasMore": False,
            }

    api = DiscordAgentAPI(provider=SameMessageProvider(), index=SameMessageIndex())
    direct = asyncio.run(
        api.execute("history", {"channelId": "20"}, route=Route.DIRECT)
    )
    indexed = asyncio.run(
        api.execute("history", {"channelId": "20"}, route=Route.INDEXED)
    )

    direct_message = direct["data"]["messages"][0]
    indexed_message = indexed["data"]["messages"][0]
    core = (
        "messageId",
        "guildId",
        "channelId",
        "authorId",
        "content",
        "createdAtMs",
        "editedAtMs",
        "source",
        "sourceFreshness",
        "observedAtMs",
    )
    assert tuple(key for key in core if key in direct_message) == core
    assert tuple(key for key in core if key in indexed_message) == core
    assert {
        key: direct_message[key]
        for key in ("messageId", "guildId", "channelId", "authorId", "content", "createdAtMs", "editedAtMs")
    } == {
        key: indexed_message[key]
        for key in ("messageId", "guildId", "channelId", "authorId", "content", "createdAtMs", "editedAtMs")
    }
    assert direct_message["source"] == "DIRECT"
    assert direct_message["sourceFreshness"] == "LIVE_REQUEST"
    assert direct_message["observedAtMs"] is None
    assert direct_message["attachments"][0]["filename"] == "x.txt"
    assert indexed_message["source"] == "INDEXED"
    assert indexed_message["sourceFreshness"] == "LOCAL_INDEX"
    assert indexed_message["observedAtMs"] == 1791547261000


def test_history_outer_shape_and_direct_continuation_are_route_stable() -> None:
    api = DiscordAgentAPI(provider=FakeProvider(), index=FakeIndex())

    direct = asyncio.run(
        api.execute("history", {"channelId": "20", "limit": 5})
    )
    indexed = asyncio.run(
        api.execute(
            "history",
            {"channelId": "20", "limit": 5},
            freshness=Freshness.HISTORICAL,
        )
    )

    assert set(direct["data"]) == {"messages", "page", "coverage"}
    assert set(indexed["data"]) == {"messages", "page", "coverage"}
    assert direct["data"]["page"]["hasMore"] is None
    assert direct["data"]["page"]["nextBeforeMessageId"] == "50"
    assert indexed["data"]["page"]["hasMore"] is False


def test_search_and_message_reads_use_normalized_message_core() -> None:
    api = DiscordAgentAPI(index=FakeIndex())

    search = asyncio.run(api.execute("search", {"query": "x"}))
    message = asyncio.run(api.execute("message", {"messageId": "60"}))

    assert search["data"]["messages"][0]["messageId"] == "60"
    assert search["data"]["messages"][0]["source"] == "INDEXED"
    assert message["data"]["messageId"] == "60"
    assert message["data"]["source"] == "INDEXED"
    assert "createdAtMs" in message["data"]
    assert "authorId" in message["data"]


def test_provider_r2_e_level_direct_surface_is_agent_callable() -> None:
    provider = FakeProvider()
    api = DiscordAgentAPI(provider=provider)

    user = asyncio.run(api.execute("user", {"userId": "2"}))
    channel = asyncio.run(api.execute("channel", {"channelId": "20"}))
    member = asyncio.run(
        api.execute("member", {"guildId": "10", "memberId": "2"})
    )
    roles = asyncio.run(api.execute("roles", {"guildId": "10"}))
    permissions = asyncio.run(
        api.execute("channel_permissions", {"channelId": "20"})
    )
    channel_threads = asyncio.run(
        api.execute("channel_threads", {"channelId": "20"})
    )
    archived = asyncio.run(
        api.execute(
            "archived_threads",
            {
                "channelId": "20",
                "limit": 25,
                "beforeThreadId": "99",
                "private": True,
                "joined": True,
            },
        )
    )
    current_message = asyncio.run(
        api.execute(
            "message_current",
            {"channelId": "20", "messageId": "50"},
        )
    )
    reaction_users = asyncio.run(
        api.execute(
            "reaction_users",
            {
                "channelId": "20",
                "messageId": "50",
                "emoji": "👍",
                "limit": 10,
                "afterUserId": "8",
            },
        )
    )
    thread_members = asyncio.run(
        api.execute("thread_members", {"threadId": "40"})
    )
    download = asyncio.run(
        api.execute(
            "download_attachment",
            {
                "channelId": "20",
                "messageId": "50",
                "attachmentId": "a1",
                "outputPath": "/tmp/a.bin",
            },
        )
    )

    assert user["data"]["id"] == "2"
    assert channel["data"]["id"] == "20"
    assert member["data"]["id"] == "2"
    assert roles["data"][0]["id"] == "r1"
    assert permissions["data"]["currentUserPermissions"]["read_messages"] is True
    assert channel_threads["data"][0]["id"] == "41"
    assert archived["data"][0]["id"] == "42"
    assert current_message["data"]["messageId"] == "50"
    assert current_message["data"]["source"] == "DIRECT"
    assert reaction_users["data"][0]["id"] == "u3"
    assert thread_members["data"][0]["id"] == "tm1"
    assert download["data"]["bytesWritten"] == 3

    assert (
        "archived_threads",
        {
            "channelId": "20",
            "limit": 25,
            "before": "99",
            "private": True,
            "joined": True,
        },
    ) in provider.calls
    assert (
        "reaction_users",
        {
            "channelId": "20",
            "messageId": "50",
            "emoji": "👍",
            "limit": 10,
            "after": "8",
        },
    ) in provider.calls


def test_provider_r2_history_around_and_pin_parameters_are_preserved() -> None:
    provider = FakeProvider()
    api = DiscordAgentAPI(provider=provider)

    history = asyncio.run(
        api.execute(
            "history",
            {"channelId": "20", "aroundMessageId": "50", "limit": 7},
        )
    )
    pins = asyncio.run(
        api.execute(
            "pins",
            {
                "channelId": "20",
                "limit": 9,
                "beforeMessageId": "55",
                "oldestFirst": True,
            },
        )
    )

    assert history["routeUsed"] == "DIRECT"
    assert (
        "history",
        {
            "channelId": "20",
            "limit": 7,
            "before": None,
            "after": None,
            "around": "50",
            "oldestFirst": None,
        },
    ) in provider.calls
    assert pins["data"]["messages"][0]["messageId"] == "51"
    assert (
        "pins",
        {
            "channelId": "20",
            "limit": 9,
            "before": "55",
            "oldestFirst": True,
        },
    ) in provider.calls


def test_capabilities_mark_gateway_backed_provider_r2_operations() -> None:
    caps = DiscordAgentAPI(provider=FakeProvider()).capabilities()
    assert caps["operationRequirements"] == {
        "active_threads": ["gateway"],
        "channel_threads": ["gateway"],
        "members": ["gateway"],
    }
    for operation in (
        "user",
        "channel",
        "archived_threads",
        "roles",
        "channel_permissions",
        "member",
        "message_current",
        "reaction_users",
        "thread_members",
        "download_attachment",
    ):
        assert operation in caps["routes"]["direct"]


def test_search_forwards_full_agent5_p1c_filter_surface() -> None:
    index = FakeIndex()
    api = DiscordAgentAPI(index=index)

    result = asyncio.run(
        api.execute(
            "search",
            {
                "query": "deployment",
                "guildId": "10",
                "channelId": "20",
                "threadId": "30",
                "parentChannelId": "21",
                "authorId": "2",
                "messageType": "reply",
                "hasAttachments": False,
                "mentionedUserId": "3",
                "repliesToMessageId": "4",
                "isDm": True,
                "sinceMs": 100,
                "untilMs": 200,
                "state": "PRESENT",
                "versionScope": "CURRENT",
                "limit": 17,
                "cursor": "cursor-1",
            },
        )
    )

    assert result["routeUsed"] == "INDEXED"
    operation, call = index.calls[-1]
    assert operation == "search"
    assert call["query"] == "deployment"
    assert call["guild_id"] == "10"
    assert call["channel_id"] == "20"
    assert call["thread_id"] == "30"
    assert call["parent_channel_id"] == "21"
    assert call["author_id"] == "2"
    assert call["message_type"] == "reply"
    assert call["has_attachments"] is False
    assert call["mentioned_user_id"] == "3"
    assert call["replies_to_message_id"] == "4"
    assert call["is_dm"] is True
    assert call["since_ms"] == 100
    assert call["until_ms"] == 200
    assert call["state"] == "PRESENT"
    assert call["version_scope"] == "CURRENT"
    assert call["limit"] == 17
    assert call["cursor"] == "cursor-1"


def test_real_agent5_archive_search_is_callable_through_agent_facade(tmp_path: Path) -> None:
    archive = DiscordArchive(tmp_path / "agent-api-integration.sqlite")
    try:
        fixture = (
            Path(__file__).parent
            / "fixtures"
            / "discord_archive"
            / "dce_v1.json"
        ).read_text(encoding="utf-8")
        archive.import_dce_text(
            fixture,
            content_representation="DISCORD_MARKDOWN",
        )

        result = asyncio.run(
            DiscordAgentAPI(index=archive).execute(
                "search",
                {
                    "query": "cont*",
                    "guildId": "100000000000000001",
                    "channelId": "100000000000000010",
                    "parentChannelId": "100000000000000009",
                    "authorId": "100000000000000202",
                    "messageType": "Reply",
                    "hasAttachments": True,
                    "mentionedUserId": "100000000000000201",
                    "repliesToMessageId": "100000000000000101",
                    "isDm": False,
                },
            )
        )

        assert result["routeUsed"] == "INDEXED"
        assert [item["messageId"] for item in result["data"]["messages"]] == [
            "100000000000000102"
        ]
        assert result["data"]["messages"][0]["messageType"] == 19
        assert result["data"]["messages"][0]["isDm"] is False
        assert result["data"]["filters"]["parentChannelId"] == "100000000000000009"
        assert result["data"]["filters"]["messageType"] == 19
        assert result["data"]["filters"]["isDm"] is False
    finally:
        archive.close()



def test_direct_history_after_defaults_to_next_after_continuation() -> None:
    provider = FakeProvider()
    result = asyncio.run(
        DiscordAgentAPI(provider=provider).execute(
            "history",
            {"channelId": "20", "afterMessageId": "40", "limit": 5},
        )
    )

    assert result["routeUsed"] == "DIRECT"
    assert result["data"]["page"]["hasMore"] is None
    assert result["data"]["page"]["nextAfterMessageId"] == "50"
    assert result["data"]["page"]["nextBeforeMessageId"] is None


def test_pins_do_not_claim_terminal_without_exhaustion_proof() -> None:
    result = asyncio.run(
        DiscordAgentAPI(provider=FakeProvider()).execute(
            "pins",
            {"channelId": "20", "limit": 1},
        )
    )

    assert result["data"]["page"] == {
        "hasMore": None,
        "nextCursor": None,
        "nextBeforeMessageId": None,
        "nextAfterMessageId": None,
    }


def test_indexed_history_cursor_is_routed_and_forwarded() -> None:
    index = FakeIndex()
    result = asyncio.run(
        DiscordAgentAPI(index=index).execute(
            "history",
            {"channelId": "20", "limit": 1, "cursor": "cursor-2"},
        )
    )

    assert result["routeUsed"] == "INDEXED"
    operation, call = index.calls[-1]
    assert operation == "timeline"
    assert call["cursor"] == "cursor-2"


def test_indexed_thread_cursor_is_forwarded() -> None:
    index = FakeIndex()
    asyncio.run(
        DiscordAgentAPI(index=index).execute(
            "thread",
            {"threadId": "30", "limit": 2, "cursor": "thread-cursor"},
        )
    )

    assert index.calls[-1] == (
        "thread",
        {"threadId": "30", "limit": 2, "cursor": "thread-cursor"},
    )


def test_direct_and_indexed_message_classification_is_stable() -> None:
    class ClassifiedProvider(FakeProvider):
        async def fetch_messages(
            self,
            channel_id,
            *,
            limit=100,
            before=None,
            after=None,
            around=None,
            oldest_first=None,
        ):
            return [
                {
                    "id": "50",
                    "guildId": None,
                    "channelId": str(channel_id),
                    "author": {"id": "2"},
                    "content": "reply",
                    "type": "reply",
                }
            ]

    class ClassifiedIndex(FakeIndex):
        def timeline(self, **kwargs):
            return {
                "messages": [
                    {
                        "messageId": "50",
                        "guildId": None,
                        "channelId": "20",
                        "authorId": "2",
                        "content": "reply",
                        "messageType": 19,
                        "isDm": True,
                    }
                ],
                "hasMore": False,
                "nextCursor": None,
            }

    api = DiscordAgentAPI(provider=ClassifiedProvider(), index=ClassifiedIndex())
    direct = asyncio.run(
        api.execute("history", {"channelId": "20"}, route=Route.DIRECT)
    )
    indexed = asyncio.run(
        api.execute("history", {"channelId": "20"}, route=Route.INDEXED)
    )

    direct_message = direct["data"]["messages"][0]
    indexed_message = indexed["data"]["messages"][0]
    for message in (direct_message, indexed_message):
        assert message["isDm"] is True
        assert message["messageType"] == 19
        assert message["messageTypeName"] == "Reply"
    assert direct_message["type"] == "reply"


def test_real_agent5_indexed_history_paginates_through_agent_facade(
    tmp_path: Path,
) -> None:
    archive = DiscordArchive(tmp_path / "agent-api-pagination.sqlite")
    try:
        fixture = (
            Path(__file__).parent
            / "fixtures"
            / "discord_archive"
            / "dce_v1.json"
        ).read_text(encoding="utf-8")
        archive.import_dce_text(
            fixture,
            content_representation="DISCORD_MARKDOWN",
        )
        api = DiscordAgentAPI(index=archive)

        first = asyncio.run(
            api.execute(
                "history",
                {"channelId": "100000000000000010", "limit": 1},
                freshness=Freshness.HISTORICAL,
            )
        )
        cursor = first["data"]["page"]["nextCursor"]
        assert first["routeUsed"] == "INDEXED"
        assert [item["messageId"] for item in first["data"]["messages"]] == [
            "100000000000000101"
        ]
        assert first["data"]["page"]["hasMore"] is True
        assert isinstance(cursor, str) and cursor

        second = asyncio.run(
            api.execute(
                "history",
                {
                    "channelId": "100000000000000010",
                    "limit": 1,
                    "cursor": cursor,
                },
            )
        )
        assert second["routeUsed"] == "INDEXED"
        assert [item["messageId"] for item in second["data"]["messages"]] == [
            "100000000000000102"
        ]
        assert second["data"]["page"]["hasMore"] is False
        assert second["data"]["page"]["nextCursor"] is None
    finally:
        archive.close()



def test_archived_threads_public_timestamp_cursor_uses_provider_r4_page_contract() -> None:
    class ProviderR4Page(FakeProvider):
        async def fetch_archived_threads_page(
            self,
            channel_id,
            *,
            limit=100,
            before=None,
            before_archive_timestamp=None,
            before_thread_id=None,
            private=False,
            joined=False,
        ):
            self.calls.append(
                (
                    "archived_threads_page",
                    {
                        "channelId": str(channel_id),
                        "limit": limit,
                        "before": before,
                        "beforeArchiveTimestamp": before_archive_timestamp,
                        "beforeThreadId": before_thread_id,
                        "private": private,
                        "joined": joined,
                    },
                )
            )
            return {
                "threads": [{"id": "42", "parentId": str(channel_id), "archived": True}],
                "page": {
                    "hasMore": None,
                    "cursorKind": "ARCHIVE_TIMESTAMP",
                    "nextBeforeArchiveTimestamp": "2026-01-31T23:00:00+00:00",
                    "nextBeforeThreadId": None,
                },
                "mode": "PUBLIC",
            }

    provider = ProviderR4Page()
    result = asyncio.run(
        DiscordAgentAPI(provider=provider).execute(
            "archived_threads",
            {
                "channelId": "20",
                "limit": 1,
                "beforeArchiveTimestamp": "2026-02-01T00:00:00+00:00",
            },
        )
    )

    assert result["routeUsed"] == "DIRECT"
    assert provider.calls[-1] == (
        "archived_threads_page",
        {
            "channelId": "20",
            "limit": 1,
            "before": None,
            "beforeArchiveTimestamp": "2026-02-01T00:00:00+00:00",
            "beforeThreadId": None,
            "private": False,
            "joined": False,
        },
    )
    assert result["data"]["threads"][0]["id"] == "42"
    assert result["data"]["page"] == {
        "hasMore": None,
        "cursorKind": "ARCHIVE_TIMESTAMP",
        "nextBeforeArchiveTimestamp": "2026-01-31T23:00:00+00:00",
        "nextBeforeThreadId": None,
    }
    assert result["data"]["mode"] == "PUBLIC"


def test_archived_threads_joined_private_typed_cursor_and_wrong_kind() -> None:
    class PageProvider(FakeProvider):
        async def fetch_archived_threads_page(
            self,
            channel_id,
            *,
            limit=100,
            before=None,
            before_archive_timestamp=None,
            before_thread_id=None,
            private=False,
            joined=False,
        ):
            if joined and before_archive_timestamp is not None:
                raise ValueError("joined-private archived threads use before_thread_id")
            self.calls.append(
                (
                    "archived_threads_page",
                    {
                        "beforeArchiveTimestamp": before_archive_timestamp,
                        "beforeThreadId": before_thread_id,
                        "private": private,
                        "joined": joined,
                    },
                )
            )
            return {
                "threads": [{"id": "52" if before_thread_id is None else "51"}],
                "page": {
                    "hasMore": None if before_thread_id is None else False,
                    "cursorKind": "THREAD_ID",
                    "nextBeforeArchiveTimestamp": None,
                    "nextBeforeThreadId": "52" if before_thread_id is None else "51",
                },
                "mode": "JOINED_PRIVATE",
            }

    provider = PageProvider()
    api = DiscordAgentAPI(provider=provider)
    first = asyncio.run(
        api.execute(
            "archived_threads",
            {"channelId": "20", "limit": 1, "private": True, "joined": True},
        )
    )
    cursor = first["data"]["page"]["nextBeforeThreadId"]
    second = asyncio.run(
        api.execute(
            "archived_threads",
            {
                "channelId": "20",
                "limit": 1,
                "private": True,
                "joined": True,
                "beforeThreadId": cursor,
            },
        )
    )

    assert first["data"]["threads"][0]["id"] == "52"
    assert second["data"]["threads"][0]["id"] == "51"
    assert provider.calls[-1][1]["beforeThreadId"] == "52"
    assert second["data"]["page"]["cursorKind"] == "THREAD_ID"

    with pytest.raises(ValueError, match="before_thread_id"):
        asyncio.run(
            api.execute(
                "archived_threads",
                {
                    "channelId": "20",
                    "private": True,
                    "joined": True,
                    "beforeArchiveTimestamp": "2026-02-01T00:00:00+00:00",
                },
            )
        )


def test_archived_threads_joined_private_forwards_thread_cursor_page_contract() -> None:
    class ProviderR4Page(FakeProvider):
        async def fetch_archived_threads_page(
            self,
            channel_id,
            *,
            limit=100,
            before=None,
            before_archive_timestamp=None,
            before_thread_id=None,
            private=False,
            joined=False,
        ):
            self.calls.append(
                (
                    "archived_threads_page",
                    {
                        "channelId": str(channel_id),
                        "limit": limit,
                        "before": before,
                        "beforeArchiveTimestamp": before_archive_timestamp,
                        "beforeThreadId": before_thread_id,
                        "private": private,
                        "joined": joined,
                    },
                )
            )
            return {
                "threads": [{"id": "43", "parentId": str(channel_id), "archived": True}],
                "page": {
                    "hasMore": None,
                    "cursorKind": "THREAD_ID",
                    "nextBeforeArchiveTimestamp": None,
                    "nextBeforeThreadId": "42",
                },
                "mode": "JOINED_PRIVATE",
            }

    provider = ProviderR4Page()
    result = asyncio.run(
        DiscordAgentAPI(provider=provider).execute(
            "archived_threads",
            {
                "channelId": "20",
                "limit": 1,
                "beforeThreadId": "99",
                "private": True,
                "joined": True,
            },
        )
    )

    assert provider.calls[-1] == (
        "archived_threads_page",
        {
            "channelId": "20",
            "limit": 1,
            "before": None,
            "beforeArchiveTimestamp": None,
            "beforeThreadId": "99",
            "private": True,
            "joined": True,
        },
    )
    assert result["data"]["page"]["cursorKind"] == "THREAD_ID"
    assert result["data"]["page"]["nextBeforeThreadId"] == "42"
    assert result["data"]["mode"] == "JOINED_PRIVATE"


def test_archived_threads_wrong_typed_cursor_error_propagates() -> None:
    class ProviderR4Page(FakeProvider):
        async def fetch_archived_threads_page(
            self,
            channel_id,
            *,
            limit=100,
            before=None,
            before_archive_timestamp=None,
            before_thread_id=None,
            private=False,
            joined=False,
        ):
            if joined and before_archive_timestamp is not None:
                raise RuntimeError(
                    "joined-private archived threads use before_thread_id, not archive timestamp"
                )
            raise AssertionError("test requires joined-private wrong cursor")

    api = DiscordAgentAPI(provider=ProviderR4Page())
    with pytest.raises(
        RuntimeError,
        match="joined-private archived threads use before_thread_id",
    ):
        asyncio.run(
            api.execute(
                "archived_threads",
                {
                    "channelId": "20",
                    "beforeArchiveTimestamp": "2026-02-01T00:00:00+00:00",
                    "private": True,
                    "joined": True,
                },
            )
        )


def test_legacy_archived_threads_rejects_unrepresentable_timestamp_cursor() -> None:
    api = DiscordAgentAPI(provider=FakeProvider())

    with pytest.raises(DiscordAgentAPIError) as exc:
        asyncio.run(
            api.execute(
                "archived_threads",
                {
                    "channelId": "20",
                    "beforeArchiveTimestamp": "2026-02-01T00:00:00+00:00",
                },
            )
        )

    assert exc.value.code == "ROUTE_ARGUMENT_UNSUPPORTED"
