from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import workstation.discord_user_provider as provider_module
from workstation.discord_user_provider import (
    DiscordUserProvider,
    DiscordUserProviderError,
    load_user_token,
)


@dataclass
class FakeType:
    name: str


class FakePermissions:
    def __iter__(self):
        return iter((("view_channel", True), ("read_message_history", True), ("send_messages", True)))


class FakeOverwrite:
    def __iter__(self):
        return iter((("view_channel", True), ("send_messages", False), ("manage_channels", None)))


class FakeRole:
    def __init__(self, role_id=50, name="reader"):
        self.id = role_id
        self.name = name
        self.position = 1
        self.hoist = False
        self.managed = False
        self.mentionable = True
        self.colour = SimpleNamespace(value=123)
        self.permissions = FakePermissions()


class FakeAttachment:
    def __init__(self):
        self.id = 31
        self.filename = "note.txt"
        self.size = 5
        self.url = "https://cdn.invalid/note.txt"
        self.proxy_url = "https://proxy.invalid/note.txt"
        self.content_type = "text/plain"
        self.description = None
        self.height = None
        self.width = None
        self.ephemeral = False

    async def read(self):
        return b"hello"


class FakeReaction:
    def __init__(self, emoji="👍"):
        self.emoji = emoji
        self.count = 2
        self.me = False
        self.user_calls = []

    def users(self, *, limit=None, after=None):
        self.user_calls.append({"limit": limit, "after": after})
        values = [fake_user(60, "reactor"), fake_user(61, "reactor2")]
        return FakeAsyncItems(values if limit is None else values[:limit])


class FakeThreadMember:
    def __init__(self, user_id, thread_id):
        self.id = user_id
        self.thread_id = thread_id
        self.joined_at = datetime(2026, 10, 9, 12, 1, tzinfo=UTC)
        self.flags = 0
        self.user = fake_user(user_id, "thread-user")


class FakeAsyncItems:
    def __init__(self, items):
        self.items = list(items)

    def __aiter__(self):
        async def iterate():
            for item in self.items:
                yield item

        return iterate()


class FakeChannel:
    def __init__(self, channel_id, *, guild=None, name="general", messages=()):
        self.id = channel_id
        self.guild = guild
        self.name = name
        self.type = FakeType("text")
        self.parent = None
        self.parent_id = None
        self.position = 1
        self.topic = "topic"
        self.nsfw = False
        self.slowmode_delay = 0
        self.archived = None
        self.locked = None
        self.owner_id = None
        self.message_count = None
        self.member_count = None
        self.archive_timestamp = None
        self.auto_archive_duration = None
        self.applied_tags = []
        self.recipient = None
        self.recipients = []
        self.available_tags = [
            SimpleNamespace(id=71, name="help", moderated=False, emoji="❓")
        ]
        self.default_reaction_emoji = "✅"
        self.default_sort_order = FakeType("latest_activity")
        self.default_layout = FakeType("list_view")
        self.bitrate = None
        self.user_limit = None
        self.rtc_region = None
        self.video_quality_mode = None
        self.permissions_synced = True
        self.overwrites = {FakeRole(): FakeOverwrite()} if guild is not None else {}
        self.threads = []
        self.archived = []
        self._messages = list(messages)
        self.history_calls = []
        self.archived_calls = []
        self.thread_members = []

    def history(self, **kwargs):
        self.history_calls.append(kwargs)
        return FakeAsyncItems(self._messages)

    async def pins(self, **kwargs):
        self.pin_kwargs = kwargs
        limit = kwargs.get("limit")
        values = self._messages[:1]
        return values if limit is None else values[:limit]

    async def fetch_message(self, message_id):
        return next(message for message in self._messages if message.id == message_id)

    def archived_threads(
        self,
        *,
        private=False,
        joined=False,
        limit=100,
        before=None,
    ):
        self.archived_calls.append(
            {
                "private": private,
                "joined": joined,
                "limit": limit,
                "before": before,
            }
        )
        return FakeAsyncItems(self.archived[:limit])

    def permissions_for(self, _member):
        return FakePermissions()

    async def fetch_members(self):
        return self.thread_members


class FakeGuild:
    def __init__(self, guild_id=1, name="Guild"):
        self.id = guild_id
        self.name = name
        self.owner = fake_user(99, "owner")
        self.owner_id = 99
        self.member_count = 3
        self.approximate_presence_count = 2
        self.features = ["COMMUNITY"]
        self.unavailable = False
        self.threads = []
        self.channels = []
        self.roles = [FakeRole()]

    async def fetch_channels(self):
        return self.channels

    async def fetch_roles(self):
        return self.roles

    async def fetch_member(self, member_id):
        member = fake_user(member_id, "current")
        member.nick = "Current"
        member.joined_at = datetime(2026, 1, 1, tzinfo=UTC)
        member.premium_since = None
        member.pending = False
        member.communication_disabled_until = None
        member.roles = [FakeRole()]
        member.guild_permissions = FakePermissions()
        return member

    async def fetch_members(self):
        values = [
            SimpleNamespace(
                id=10,
                name="alice",
                display_name="Alice",
                global_name="Alice",
                discriminator="0",
                bot=False,
                system=False,
            ),
            SimpleNamespace(
                id=11,
                name="bob",
                display_name="Bob",
                global_name="Bob",
                discriminator="0",
                bot=False,
                system=False,
            ),
        ]
        return values


def fake_user(user_id=7, name="user"):
    return SimpleNamespace(
        id=user_id,
        name=name,
        display_name=name.title(),
        global_name=name.title(),
        discriminator="0",
        bot=False,
        system=False,
    )


def fake_message(message_id, *, channel, content="hello"):
    return SimpleNamespace(
        id=message_id,
        channel=channel,
        guild=channel.guild,
        author=fake_user(20, "author"),
        content=content,
        created_at=datetime(2026, 10, 9, 12, 0, tzinfo=UTC),
        edited_at=None,
        type=FakeType("default"),
        pinned=False,
        tts=False,
        mention_everyone=False,
        mentions=[fake_user(21, "mentioned")],
        role_mentions=[],
        attachments=[FakeAttachment()],
        embeds=[],
        reactions=[FakeReaction()],
        reference=SimpleNamespace(message_id=41, channel_id=channel.id, guild_id=channel.guild.id),
    )


class FakeClient:
    def __init__(self):
        self.user = fake_user()
        self.logged_token = None
        self.closed = False
        self.guild = FakeGuild()
        self.channel = FakeChannel(2, guild=self.guild)
        self.channel._messages = [fake_message(100, channel=self.channel)]
        self.guild.channels = [self.channel]
        thread = FakeChannel(3, guild=self.guild, name="thread")
        thread.type = FakeType("public_thread")
        thread.thread_members = [FakeThreadMember(80, 3)]
        archived = FakeChannel(5, guild=self.guild, name="archived-thread")
        archived.archived = True
        archived.archive_timestamp = datetime(2026, 2, 1, tzinfo=UTC)
        self.thread = thread
        self.guild.threads = [thread]
        self.channel.threads = [thread]
        self.channel.archived = [archived]
        dm = FakeChannel(4, guild=None, name="dm")
        dm.type = FakeType("private")
        dm.recipient = fake_user(77, "dm-recipient")
        dm.recipients = [dm.recipient]

        group_dm = FakeChannel(6, guild=None, name="group")
        group_dm.type = FakeType("group")
        group_dm.recipients = [
            fake_user(78, "group-one"),
            fake_user(79, "group-two"),
        ]

        self.private = [dm, group_dm]
        self.gateway_connected = False

    async def login(self, token):
        self.logged_token = token

    async def connect(self, *, reconnect=True):
        assert reconnect is True
        self.gateway_connected = True
        while not self.closed:
            await asyncio.sleep(0.001)

    async def wait_until_ready(self):
        while not self.gateway_connected:
            await asyncio.sleep(0)

    async def close(self):
        self.closed = True

    async def fetch_guilds(self, *, with_counts=True):
        assert with_counts is True
        return [self.guild]

    async def fetch_guild(self, guild_id):
        assert guild_id == self.guild.id
        return self.guild

    def get_guild(self, guild_id):
        return self.guild if guild_id == self.guild.id else None

    async def fetch_user(self, user_id):
        return fake_user(user_id, "fetched")

    async def fetch_channel(self, channel_id):
        if channel_id == self.channel.id:
            return self.channel
        if channel_id == self.thread.id:
            return self.thread
        raise LookupError(channel_id)

    def get_channel(self, channel_id):
        if channel_id == self.channel.id:
            return self.channel
        if channel_id == self.thread.id:
            return self.thread
        return None

    async def fetch_private_channels(self):
        return self.private


def run(awaitable):
    return asyncio.run(awaitable)


def test_load_user_token_from_explicit_file(tmp_path: Path):
    path = tmp_path / "token"
    path.write_text("  abc.def.ghi  \n", encoding="utf-8")
    assert load_user_token(token_file=path, env={}) == "abc.def.ghi"


def test_load_user_token_from_env():
    assert load_user_token(env={"ORDIVON_DISCORD_USER_TOKEN": "abc"}) == "abc"


def test_load_user_token_rejects_empty_explicit_file(tmp_path: Path):
    path = tmp_path / "token"
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(DiscordUserProviderError, match="empty"):
        load_user_token(token_file=path, env={})


def test_provider_requires_open():
    provider = DiscordUserProvider("token", client=FakeClient())
    with pytest.raises(DiscordUserProviderError, match="not open"):
        run(provider.current_user())


def test_provider_core_read_surface():
    client = FakeClient()
    provider = DiscordUserProvider("secret-token", client=client)

    async def scenario():
        await provider.open()
        status = await provider.status()
        user = await provider.get_user(70)
        guilds = await provider.list_guilds()
        channel = await provider.get_channel(2)
        channels = await provider.list_channels(1)
        await provider.open_gateway()
        threads = await provider.list_active_threads(1)
        channel_threads = await provider.list_channel_threads(2)
        archived_threads = await provider.list_archived_threads(
            2,
            limit=10,
            before=300,
            private=True,
            joined=True,
        )
        private_channels = await provider.list_private_channels()
        roles = await provider.list_roles(1)
        permissions = await provider.channel_permissions(2)
        member = await provider.get_member(1, 7)
        message = await provider.fetch_message(2, 100)
        reaction_users = await provider.list_reaction_users(2, 100, "👍", limit=1, after=59)
        thread_members = await provider.list_thread_members(3)
        around_messages = await provider.fetch_messages(2, limit=1, around=100)
        members = await provider.list_members(1, limit=2)
        messages = await provider.fetch_messages(2, limit=1, before=200, after=50)
        pins = await provider.list_pins(2)
        await provider.close()
        return (
            status,
            user,
            guilds,
            channel,
            channels,
            threads,
            channel_threads,
            archived_threads,
            private_channels,
            roles,
            permissions,
            member,
            message,
            reaction_users,
            thread_members,
            around_messages,
            members,
            messages,
            pins,
        )

    (
        status,
        user,
        guilds,
        channel,
        channels,
        threads,
        channel_threads,
        archived_threads,
        private_channels,
        roles,
        permissions,
        member,
        message,
        reaction_users,
        thread_members,
        around_messages,
        members,
        messages,
        pins,
    ) = run(scenario())

    assert client.logged_token == "secret-token"
    assert client.closed is True
    assert status["providerId"] == "provider/discord/discord-py-self-v1"
    assert status["currentUser"]["id"] == "7"
    assert user["id"] == "70"
    assert guilds[0]["id"] == "1"
    assert guilds[0]["ownerId"] == "99"
    assert guilds[0]["owner"]["id"] == "99"
    assert channel["id"] == "2"
    assert channel["availableTags"][0]["name"] == "help"
    assert channel["defaultLayout"] == "list_view"
    assert channels[0]["id"] == "2"
    assert threads[0]["id"] == "3"
    assert channel_threads[0]["id"] == "3"
    assert archived_threads[0]["id"] == "5"
    assert private_channels[0]["id"] == "4"
    assert private_channels[0]["recipientId"] == "77"
    assert private_channels[0]["recipientIds"] == ["77"]
    assert private_channels[0]["recipients"][0]["id"] == "77"
    assert private_channels[1]["id"] == "6"
    assert private_channels[1]["recipientId"] is None
    assert private_channels[1]["recipientIds"] == ["78", "79"]
    assert roles[0]["id"] == "50"
    assert roles[0]["permissions"]["view_channel"] is True
    assert permissions["currentUserPermissions"]["send_messages"] is True
    assert member["id"] == "7"
    assert member["roleIds"] == ["50"]
    assert message["id"] == "100"
    assert reaction_users[0]["id"] == "60"
    assert thread_members[0]["threadId"] == "3"
    assert around_messages[0]["id"] == "100"
    assert [member["id"] for member in members] == ["10", "11"]
    assert messages[0]["content"] == "hello"
    assert messages[0]["attachments"][0]["filename"] == "note.txt"
    assert messages[0]["reactions"][0]["count"] == 2
    assert messages[0]["reference"]["messageId"] == "41"
    assert pins[0]["id"] == "100"

    history_call = client.channel.history_calls[-1]
    assert history_call["limit"] == 1
    assert history_call["before"].id == 200
    assert history_call["after"].id == 50
    around_call = client.channel.history_calls[-2]
    assert around_call["around"].id == 100

    # Credential is an input to the provider, never part of ordinary structured output.
    assert "secret-token" not in repr(
        [
            status,
            user,
            guilds,
            channel,
            channels,
            threads,
            channel_threads,
            archived_threads,
            private_channels,
            roles,
            permissions,
            member,
            message,
            reaction_users,
            thread_members,
            around_messages,
            members,
            messages,
            pins,
        ]
    )


def test_provider_rejects_non_positive_history_limit():
    provider = DiscordUserProvider("token", client=FakeClient())

    async def scenario():
        await provider.open()
        try:
            with pytest.raises(DiscordUserProviderError, match="positive"):
                await provider.fetch_messages(2, limit=0)
        finally:
            await provider.close()

    run(scenario())


def test_member_enumeration_requires_gateway_mode():
    provider = DiscordUserProvider("token", client=FakeClient())

    async def scenario():
        await provider.open()
        try:
            with pytest.raises(DiscordUserProviderError, match="Gateway mode"):
                await provider.list_members(1, limit=1)
        finally:
            await provider.close()

    run(scenario())


def test_attachment_download_on_demand(tmp_path: Path):
    provider = DiscordUserProvider("token", client=FakeClient())
    output = tmp_path / "downloaded" / "note.txt"

    async def scenario():
        await provider.open()
        try:
            return await provider.download_attachment(2, 100, 31, output)
        finally:
            await provider.close()

    result = run(scenario())
    assert output.read_bytes() == b"hello"
    assert result["bytesWritten"] == 5
    assert result["attachment"]["filename"] == "note.txt"


def test_active_threads_require_gateway_mode():
    provider = DiscordUserProvider("token", client=FakeClient())

    async def scenario():
        await provider.open()
        try:
            with pytest.raises(DiscordUserProviderError, match="Gateway mode"):
                await provider.list_active_threads(1)
        finally:
            await provider.close()

    run(scenario())


def test_gateway_open_failure_cleans_task_state():
    class FailingReadyClient(FakeClient):
        async def wait_until_ready(self):
            raise RuntimeError("ready failed")

    provider = DiscordUserProvider("token", client=FailingReadyClient())

    async def scenario():
        await provider.open()
        try:
            with pytest.raises(RuntimeError, match="ready failed"):
                await provider.open_gateway()
            assert provider._gateway_task is None
            assert provider._gateway_active is False
        finally:
            await provider.close()

    run(scenario())


def test_guild_and_private_channel_projection_is_json_safe():
    provider = DiscordUserProvider("token", client=FakeClient())

    async def scenario():
        await provider.open()
        try:
            return await provider.list_guilds(), await provider.list_private_channels()
        finally:
            await provider.close()

    guilds, private_channels = run(scenario())
    import json

    payload = json.dumps(
        {"guilds": guilds, "privateChannels": private_channels},
        sort_keys=True,
    )
    assert '"ownerId": "99"' in payload
    assert '"recipientId": "77"' in payload
    assert '"recipientIds": ["78", "79"]' in payload


def test_archived_thread_page_uses_archive_timestamp_for_non_joined_modes():
    client = FakeClient()
    provider = DiscordUserProvider("token", client=client)

    async def scenario():
        await provider.open()
        try:
            return await provider.fetch_archived_threads_page(
                2,
                limit=1,
                before_archive_timestamp="2026-03-01T00:00:00+00:00",
                private=True,
            )
        finally:
            await provider.close()

    page = run(scenario())
    call = client.channel.archived_calls[-1]
    assert isinstance(call["before"], datetime)
    assert call["before"] == datetime(2026, 3, 1, tzinfo=UTC)
    assert page["threads"][0]["id"] == "5"
    assert page["page"]["cursorKind"] == "ARCHIVE_TIMESTAMP"
    assert page["page"]["nextBeforeArchiveTimestamp"] == "2026-02-01T00:00:00+00:00"
    assert page["page"]["nextBeforeThreadId"] is None
    assert page["page"]["hasMore"] is None


def test_archived_thread_page_uses_thread_id_for_joined_private_mode():
    client = FakeClient()
    provider = DiscordUserProvider("token", client=client)

    async def scenario():
        await provider.open()
        try:
            return await provider.fetch_archived_threads_page(
                2,
                limit=1,
                before_thread_id=300,
                private=True,
                joined=True,
            )
        finally:
            await provider.close()

    page = run(scenario())
    call = client.channel.archived_calls[-1]
    assert call["before"].id == 300
    assert page["page"]["cursorKind"] == "THREAD_ID"
    assert page["page"]["nextBeforeThreadId"] == "5"
    assert page["page"]["nextBeforeArchiveTimestamp"] is None


def test_archived_thread_cursor_modes_reject_ambiguous_or_wrong_cursor_types():
    provider = DiscordUserProvider("token", client=FakeClient())

    async def scenario():
        await provider.open()
        try:
            with pytest.raises(DiscordUserProviderError, match="before_archive_timestamp"):
                await provider.fetch_archived_threads_page(2, before_thread_id=300)
            with pytest.raises(DiscordUserProviderError, match="before_thread_id"):
                await provider.fetch_archived_threads_page(
                    2,
                    before_archive_timestamp="2026-02-01T00:00:00+00:00",
                    private=True,
                    joined=True,
                )
            with pytest.raises(DiscordUserProviderError, match="private=True"):
                await provider.fetch_archived_threads_page(
                    2,
                    before_thread_id=300,
                    joined=True,
                )
            with pytest.raises(DiscordUserProviderError, match="archive timestamp"):
                await provider.fetch_archived_threads_page(2, before=300)
        finally:
            await provider.close()

    run(scenario())


def test_provider_constructs_library_client_with_scoped_proxy(monkeypatch):
    captured = {}

    class FakeDiscordModule:
        @staticmethod
        def Client(**kwargs):
            captured.update(kwargs)
            return FakeClient()

    monkeypatch.setattr(provider_module, "_discord", FakeDiscordModule)
    provider = DiscordUserProvider(
        "token",
        proxy="http://127.0.0.1:19981",
    )

    assert isinstance(provider._client, FakeClient)
    assert captured == {"proxy": "http://127.0.0.1:19981"}


def test_provider_without_proxy_preserves_library_default(monkeypatch):
    captured = {}

    class FakeDiscordModule:
        @staticmethod
        def Client(**kwargs):
            captured.update(kwargs)
            return FakeClient()

    monkeypatch.setattr(provider_module, "_discord", FakeDiscordModule)
    DiscordUserProvider("token")

    assert captured == {}
