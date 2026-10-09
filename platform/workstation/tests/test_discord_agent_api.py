from __future__ import annotations

import asyncio

import pytest

from workstation.discord_agent_api import (
    DiscordAgentAPI,
    DiscordAgentAPIError,
    Freshness,
    Route,
    execute_agent_operation,
)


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

    async def list_guilds(self):
        self.calls.append(("guilds", None))
        return [{"id": "10"}]

    async def get_guild(self, guild_id):
        self.calls.append(("guild", guild_id))
        return {"id": str(guild_id)}

    async def list_channels(self, guild_id):
        self.calls.append(("channels", guild_id))
        return [{"id": "20", "guildId": str(guild_id)}]

    async def list_private_channels(self):
        self.calls.append(("dms", None))
        return [{"id": "30", "type": "dm"}]

    async def list_active_threads(self, guild_id):
        self.calls.append(("active_threads", guild_id))
        return [{"id": "40", "guildId": str(guild_id)}]

    async def fetch_messages(
        self,
        channel_id,
        *,
        limit=100,
        before=None,
        after=None,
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
                    "oldestFirst": oldest_first,
                },
            )
        )
        if self.fail_history:
            raise RuntimeError("synthetic provider outage")
        return [{"id": "50", "channelId": str(channel_id), "content": "fresh"}]

    async def list_pins(self, channel_id):
        self.calls.append(("pins", channel_id))
        return [{"id": "51", "channelId": str(channel_id)}]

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

    def thread(self, thread_id, limit=100):
        self.calls.append(("thread", {"threadId": thread_id, "limit": limit}))
        return {"threadId": thread_id, "messages": []}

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
