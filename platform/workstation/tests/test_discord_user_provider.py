from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from workstation.discord_user_provider import (
    DiscordUserProvider,
    DiscordUserProviderError,
    load_user_token,
)


@dataclass
class FakeType:
    name: str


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
        self._messages = list(messages)
        self.history_calls = []

    def history(self, **kwargs):
        self.history_calls.append(kwargs)
        return FakeAsyncItems(self._messages)

    async def pins(self):
        return self._messages[:1]


class FakeGuild:
    def __init__(self, guild_id=1, name="Guild"):
        self.id = guild_id
        self.name = name
        self.owner = False
        self.owner_id = 99
        self.member_count = 3
        self.approximate_presence_count = 2
        self.features = ["COMMUNITY"]
        self.unavailable = False
        self.threads = []
        self.channels = []

    async def fetch_channels(self):
        return self.channels

    async def fetch_active_threads(self):
        return self.threads

    def fetch_members(self, *, limit=None):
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
        return FakeAsyncItems(values[:limit])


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
        attachments=[
            SimpleNamespace(
                id=31,
                filename="note.txt",
                size=5,
                url="https://cdn.invalid/note.txt",
                proxy_url="https://proxy.invalid/note.txt",
                content_type="text/plain",
                description=None,
                height=None,
                width=None,
                ephemeral=False,
            )
        ],
        embeds=[],
        reactions=[SimpleNamespace(emoji="👍", count=2, me=False)],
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
        self.guild.threads = [FakeChannel(3, guild=self.guild, name="thread")]
        self.private = [FakeChannel(4, guild=None, name="dm")]

    async def login(self, token):
        self.logged_token = token

    async def close(self):
        self.closed = True

    async def fetch_guilds(self, *, with_counts=True):
        assert with_counts is True
        return [self.guild]

    async def fetch_guild(self, guild_id):
        assert guild_id == self.guild.id
        return self.guild

    async def fetch_channel(self, channel_id):
        if channel_id == self.channel.id:
            return self.channel
        raise LookupError(channel_id)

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
        guilds = await provider.list_guilds()
        channels = await provider.list_channels(1)
        threads = await provider.list_active_threads(1)
        private_channels = await provider.list_private_channels()
        members = await provider.list_members(1, limit=2)
        messages = await provider.fetch_messages(2, limit=1, before=200, after=50)
        pins = await provider.list_pins(2)
        await provider.close()
        return status, guilds, channels, threads, private_channels, members, messages, pins

    status, guilds, channels, threads, private_channels, members, messages, pins = run(
        scenario()
    )

    assert client.logged_token == "secret-token"
    assert client.closed is True
    assert status["providerId"] == "provider/discord/discord-py-self-v1"
    assert status["currentUser"]["id"] == "7"
    assert guilds[0]["id"] == "1"
    assert channels[0]["id"] == "2"
    assert threads[0]["id"] == "3"
    assert private_channels[0]["id"] == "4"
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

    # Credential is an input to the provider, never part of ordinary structured output.
    assert "secret-token" not in repr(
        [status, guilds, channels, threads, private_channels, members, messages, pins]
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
