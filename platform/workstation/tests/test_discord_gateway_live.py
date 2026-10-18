from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import workstation.discord_gateway_live as gateway_module
from workstation.discord_gateway_live import (
    DiscordGatewayLiveAdapter,
    DiscordGatewayLiveError,
)


class FakeGatewayClient:
    def __init__(self):
        self.listeners = {}
        self.ready_event = asyncio.Event()
        self.closed_event = asyncio.Event()
        self.ws = SimpleNamespace(sequence=0, session_id="session-1")
        self.user = SimpleNamespace(id=7)
        self.started_token = None
        self.reconnect = None
        self.closed = False

    async def dispatch(self, name, *args):
        callback = getattr(self, name, None)
        if callable(callback):
            result = callback(*args)
            if asyncio.iscoroutine(result):
                await result

    async def start(self, token, *, reconnect=True):
        self.started_token = token
        self.reconnect = reconnect
        await self.dispatch("on_connect")
        self.ready_event.set()
        await self.dispatch("on_ready")
        await self.closed_event.wait()

    async def wait_until_ready(self):
        await self.ready_event.wait()

    def is_ready(self):
        return self.ready_event.is_set() and not self.closed

    async def close(self):
        self.closed = True
        self.closed_event.set()


def fake_message(message_id=100):
    guild = SimpleNamespace(id=1)
    channel = SimpleNamespace(id=2, guild=guild)
    return SimpleNamespace(
        id=message_id,
        guild=guild,
        channel=channel,
        author=SimpleNamespace(
            id=3,
            name="alice",
            display_name="Alice",
            global_name="Alice",
            bot=False,
        ),
        content="hello",
        created_at=datetime(2026, 10, 9, 12, 0, tzinfo=UTC),
        edited_at=None,
        type=SimpleNamespace(name="default"),
        pinned=False,
        attachments=[],
        embeds=[],
        reactions=[],
        mentions=[],
        reference=None,
    )


def fake_raw(**kwargs):
    values = {
        "guild_id": 1,
        "channel_id": 2,
        "message_id": 100,
        "user_id": 3,
        "emoji": "👍",
        "event_type": "REACTION_ADD",
        "cached_message": None,
        "data": {"provider": "raw"},
    }
    values.update(kwargs)
    return SimpleNamespace(**values)


def fake_thread(thread_id=10, *, name="post"):
    guild = SimpleNamespace(id=1)
    parent = SimpleNamespace(id=5)
    return SimpleNamespace(
        id=thread_id,
        guild=guild,
        parent=parent,
        parent_id=5,
        name=name,
        type=SimpleNamespace(name="public_thread"),
        archived=False,
        locked=False,
        invitable=True,
        auto_archive_duration=1440,
        applied_tags=[],
    )


def run(awaitable):
    return asyncio.run(awaitable)


def test_on_demand_gateway_lifecycle_and_core_event_mapping(tmp_path: Path):
    async def scenario():
        client = FakeGatewayClient()
        checkpoint = tmp_path / "gateway-checkpoint.json"
        adapter = DiscordGatewayLiveAdapter(
            "secret-token",
            client=client,
            checkpoint_path=checkpoint,
        )
        await adapter.open(ready_timeout=1)

        client.ws.sequence = 10
        await client.dispatch("on_message", fake_message())

        client.ws.sequence = 11
        await client.dispatch("on_raw_message_edit", fake_raw(data={"content": "edited"}))

        client.ws.sequence = 12
        await client.dispatch("on_raw_message_delete", fake_raw())

        client.ws.sequence = 13
        await client.dispatch("on_raw_reaction_add", fake_raw())

        client.ws.sequence = 14
        await client.dispatch("on_thread_create", fake_thread())

        client.ws.sequence = 15
        await client.dispatch("on_disconnect")
        client.ws.sequence = 16
        await client.dispatch("on_resumed")

        events = await adapter.collect(max_events=20, timeout=0.05)
        status = adapter.status()
        persisted = json.loads(checkpoint.read_text())
        await adapter.close()
        return client, events, status, persisted

    client, events, status, persisted = run(scenario())
    types = [item["eventType"] for item in events]

    assert client.started_token == "secret-token"
    assert client.reconnect is True
    assert {
        "gateway.connect",
        "gateway.ready",
        "message.create",
        "message.update",
        "message.delete",
        "reaction.add",
        "thread.create",
        "gateway.disconnect",
        "gateway.resumed",
    }.issubset(types)
    assert status["checkpoint"]["resume_count"] == 1
    assert status["checkpoint"]["disconnect_count"] == 1
    assert persisted["last_gateway_sequence"] == 16
    assert "secret-token" not in json.dumps([events, status, persisted])


def test_message_delete_and_reaction_work_without_cache():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        await adapter.open(ready_timeout=1)
        client.ws.sequence = 20
        await client.dispatch("on_raw_message_delete", fake_raw(cached_message=None))
        client.ws.sequence = 21
        await client.dispatch("on_raw_reaction_remove", fake_raw(event_type="REACTION_REMOVE"))
        events = await adapter.collect(max_events=10, timeout=0.05)
        await adapter.close()
        return events

    events = run(scenario())
    by_type = {item["eventType"]: item for item in events}
    assert by_type["message.delete"]["messageId"] == "100"
    assert by_type["reaction.remove"]["userId"] == "3"


def test_thread_update_preserves_before_and_after_shapes():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        await adapter.open(ready_timeout=1)
        client.ws.sequence = 30
        await client.dispatch(
            "on_thread_update",
            fake_thread(name="before"),
            fake_thread(name="after"),
        )
        events = await adapter.collect(max_events=10, timeout=0.05)
        await adapter.close()
        return events

    event = next(item for item in run(scenario()) if item["eventType"] == "thread.update")
    assert event["payload"]["before"]["name"] == "before"
    assert event["payload"]["after"]["name"] == "after"


def test_raw_gateway_dispatch_is_opt_in_and_dispatch_only():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter(
            "token",
            client=client,
            capture_raw_gateway=True,
        )
        await adapter.open(ready_timeout=1)
        await client.dispatch(
            "on_socket_raw_receive",
            {"op": 0, "s": 44, "t": "FUTURE_EVENT", "d": {"future": True}},
        )
        await client.dispatch(
            "on_socket_raw_receive",
            {"op": 11, "s": None, "t": None, "d": None},
        )
        events = await adapter.collect(max_events=10, timeout=0.05)
        await adapter.close()
        return events

    raw = [
        item
        for item in run(scenario())
        if item["eventType"] == "gateway.raw_dispatch"
    ]
    assert len(raw) == 1
    assert raw[0]["gatewaySequence"] == 44
    assert raw[0]["payload"]["dispatchType"] == "FUTURE_EVENT"
    assert raw[0]["raw"]["d"]["future"] is True


def test_duplicate_gateway_sequence_event_is_deduplicated_within_session():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        await adapter.open(ready_timeout=1)
        client.ws.sequence = 50
        await client.dispatch("on_raw_message_delete", fake_raw(message_id=500))
        await client.dispatch("on_raw_message_delete", fake_raw(message_id=500))
        events = await adapter.collect(max_events=10, timeout=0.05)
        await adapter.close()
        return events

    events = [
        item
        for item in run(scenario())
        if item["eventType"] == "message.delete"
    ]
    assert len(events) == 1


def test_queue_pressure_keeps_recent_events_instead_of_blocking_gateway():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client, queue_limit=2)
        await adapter.open(ready_timeout=1)
        for sequence in range(60, 65):
            client.ws.sequence = sequence
            await client.dispatch(
                "on_raw_message_delete",
                fake_raw(message_id=sequence),
            )
        events = await adapter.collect(max_events=10, timeout=0.05)
        status = adapter.status()
        await adapter.close()
        return events, status

    events, status = run(scenario())
    assert [item["messageId"] for item in events] == ["63", "64"]
    assert status["checkpoint"]["event_count"] >= 5
    assert status["checkpoint"]["dropped_event_count"] >= 3


def test_open_failure_is_typed_and_removes_listeners():
    class BrokenClient(FakeGatewayClient):
        async def start(self, token, *, reconnect=True):
            raise RuntimeError("synthetic connect failure")

    async def scenario():
        client = BrokenClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        with pytest.raises(DiscordGatewayLiveError, match="before ready"):
            await adapter.open(ready_timeout=0.2)
        assert not any(name.startswith("on_") for name in client.__dict__)

    run(scenario())


def test_invalid_configuration_fails_before_gateway_effect():
    client = FakeGatewayClient()
    with pytest.raises(DiscordGatewayLiveError, match="queue_limit"):
        DiscordGatewayLiveAdapter("token", client=client, queue_limit=0)


def test_existing_client_event_handler_is_chained_and_restored():
    class ClientWithHandler(FakeGatewayClient):
        def __init__(self):
            super().__init__()
            self.original_calls = 0

            async def original_message(message):
                self.original_calls += 1

            self.on_message = original_message

    async def scenario():
        client = ClientWithHandler()
        original = client.on_message
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        await adapter.open(ready_timeout=1)
        client.ws.sequence = 70
        await client.dispatch("on_message", fake_message())
        assert client.original_calls == 1
        await adapter.close()
        return client, original

    client, original = run(scenario())
    assert client.on_message is original


def test_existing_checkpoint_is_loaded_for_diagnostics_but_not_treated_as_ready(tmp_path: Path):
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "kind": "ordivon.discord.gateway-checkpoint",
                "run_count": 2,
                "connection_count": 3,
                "resume_count": 1,
                "disconnect_count": 2,
                "event_count": 44,
                "dropped_event_count": 5,
                "last_gateway_sequence": 99,
                "last_session_digest": "sha256:" + "a" * 64,
                "last_event_id": "old-event",
                "last_event_type": "message.create",
                "last_event_at": "2026-10-09T12:00:00+00:00",
                "ready": True,
                "opened_at": "2026-10-09T11:00:00+00:00",
                "closed_at": None,
            }
        ),
        encoding="utf-8",
    )

    client = FakeGatewayClient()
    adapter = DiscordGatewayLiveAdapter(
        "token",
        client=client,
        checkpoint_path=checkpoint_path,
    )
    status = adapter.status()
    assert status["checkpointLoaded"] is True
    assert status["checkpointLoadError"] is None
    assert status["checkpoint"]["event_count"] == 44
    assert status["checkpoint"]["dropped_event_count"] == 5
    assert status["checkpoint"]["last_gateway_sequence"] == 99
    assert status["checkpoint"]["ready"] is False


def test_real_client_constructor_prefers_fast_ready_with_guild_event_subscriptions(monkeypatch):
    observed = {}

    class FakeDiscordModule:
        @staticmethod
        def Client(**kwargs):
            observed.update(kwargs)
            return FakeGatewayClient()

    monkeypatch.setattr(gateway_module, "_discord", FakeDiscordModule())
    DiscordGatewayLiveAdapter(
        "token",
        cache_messages=321,
        capture_raw_gateway=True,
    )

    assert observed == {
        "max_messages": 321,
        "enable_debug_events": True,
        "guild_subscriptions": True,
        "chunk_guilds_at_startup": False,
    }


def test_provider_attached_mode_reuses_primary_provider_gateway_without_duplicate_login():
    class FakeProvider:
        def __init__(self):
            self._client = FakeGatewayClient()
            self._gateway_active = False
            self.open_gateway_calls = 0

        async def open_gateway(self, *, timeout=30.0):
            assert timeout == 1
            self.open_gateway_calls += 1
            self._client.ready_event.set()
            self._gateway_active = True
            await self._client.dispatch("on_ready")

    async def scenario():
        provider = FakeProvider()
        adapter = DiscordGatewayLiveAdapter(provider=provider)
        await adapter.open(ready_timeout=1)

        provider._client.ws.sequence = 80
        await provider._client.dispatch("on_message", fake_message(800))
        event = await adapter.next_event(timeout=0.1)
        while event["eventType"] != "message.create":
            event = await adapter.next_event(timeout=0.1)

        status = adapter.status()
        await adapter.close()
        return provider, event, status

    provider, event, status = run(scenario())
    assert provider.open_gateway_calls == 1
    assert provider._client.started_token is None
    assert provider._client.closed is False
    assert provider._gateway_active is True
    assert event["messageId"] == "800"
    assert status["lifecycleMode"] == "provider-attached"
    assert status["running"] is True


def test_provider_and_explicit_client_are_mutually_exclusive():
    with pytest.raises(DiscordGatewayLiveError, match="mutually exclusive"):
        DiscordGatewayLiveAdapter(
            provider=SimpleNamespace(_client=FakeGatewayClient()),
            client=FakeGatewayClient(),
        )


def test_raw_thread_member_remove_accepts_both_provider_signatures():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        await adapter.open(ready_timeout=1)

        client.ws.sequence = 90
        await client.dispatch(
            "on_raw_thread_member_remove",
            SimpleNamespace(
                guild_id=1,
                thread_id=10,
                user_id=20,
                data={"kind": "raw-one"},
            ),
        )

        client.ws.sequence = 91
        await client.dispatch(
            "on_raw_thread_member_remove",
            fake_thread(11),
            21,
        )

        events = await adapter.collect(max_events=10, timeout=0.05)
        await adapter.close()
        return [
            item
            for item in events
            if item["eventType"] == "thread.member_remove"
        ]

    events = run(scenario())
    assert [(item["threadId"], item["userId"]) for item in events] == [
        ("10", "20"),
        ("11", "21"),
    ]
    assert events[1]["guildId"] == "1"
    assert events[1]["channelId"] == "5"


def test_same_gateway_sequence_preserves_distinct_same_type_events():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        await adapter.open(ready_timeout=1)

        client.ws.sequence = 100
        first = SimpleNamespace(thread=None, thread_id=10, user_id=20, member=None)
        second = SimpleNamespace(thread=None, thread_id=10, user_id=21, member=None)

        await client.dispatch("on_thread_member_join", first)
        await client.dispatch("on_thread_member_join", second)
        await client.dispatch("on_thread_member_join", second)

        events = await adapter.collect(max_events=10, timeout=0.05)
        await adapter.close()
        return [
            item
            for item in events
            if item["eventType"] == "thread.member_join"
        ]

    events = run(scenario())
    assert [item["userId"] for item in events] == ["20", "21"]
    assert len({item["eventId"] for item in events}) == 2


def test_repeated_lifecycle_callbacks_at_same_sequence_are_not_deduplicated():
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter("token", client=client)
        client.ws.sequence = 200
        await adapter._on_disconnect()
        await adapter._on_disconnect()
        events = await adapter.collect(max_events=10, timeout=0.05)
        return events, adapter.status()

    events, status = run(scenario())
    disconnects = [
        item for item in events if item["eventType"] == "gateway.disconnect"
    ]
    assert len(disconnects) == 2
    assert len({item["eventId"] for item in disconnects}) == 2
    assert status["checkpoint"]["disconnect_count"] == 2


def test_attached_raw_capture_temporarily_enables_existing_provider_websocket_debug_receive():
    class RawWs:
        def __init__(self):
            self.sequence = 300
            self.session_id = "session-raw"
            self.normal_receive_calls = 0
            self.debug_receive_calls = 0

        def log_receive(self, data):
            self.normal_receive_calls += 1

        def debug_log_receive(self, data):
            self.debug_receive_calls += 1

        def send(self, data):
            return data

        def debug_send(self, data):
            return data

    class ExistingGatewayClient(FakeGatewayClient):
        def __init__(self):
            super().__init__()
            self.ws = RawWs()
            self._enable_debug_events = False
            self.ready_event.set()

    class ExistingProvider:
        def __init__(self):
            self._client = ExistingGatewayClient()
            self._gateway_active = True
            self.open_gateway_calls = 0

        async def open_gateway(self, *, timeout=30.0):
            self.open_gateway_calls += 1

    async def scenario():
        provider = ExistingProvider()
        ws = provider._client.ws
        assert "log_receive" not in ws.__dict__

        adapter = DiscordGatewayLiveAdapter(
            provider=provider,
            capture_raw_gateway=True,
        )
        await adapter.open(ready_timeout=1)

        enabled = provider._client._enable_debug_events
        patched = (
            ws.log_receive.__self__ is ws
            and ws.log_receive.__func__ is ws.debug_log_receive.__func__
        )

        await adapter.close()
        restored = (
            provider._client._enable_debug_events is False
            and "log_receive" not in ws.__dict__
            and ws.log_receive.__func__ is RawWs.log_receive
        )
        return provider, enabled, patched, restored

    provider, enabled, patched, restored = run(scenario())
    assert provider.open_gateway_calls == 1
    assert enabled is True
    assert patched is True
    assert restored is True


def test_attached_raw_capture_preserves_preexisting_debug_configuration():
    class RawWs:
        def __init__(self):
            self.sequence = 301
            self.session_id = "session-predebug"

        def log_receive(self, data):
            return data

        def debug_log_receive(self, data):
            return data

        def send(self, data):
            return data

        def debug_send(self, data):
            return data

    class DebugClient(FakeGatewayClient):
        def __init__(self):
            super().__init__()
            self.ws = RawWs()
            self._enable_debug_events = True
            self.ready_event.set()

    class DebugProvider:
        def __init__(self):
            self._client = DebugClient()
            self._gateway_active = True

        async def open_gateway(self, *, timeout=30.0):
            return None

    async def scenario():
        provider = DebugProvider()
        ws = provider._client.ws
        original = ws.log_receive
        adapter = DiscordGatewayLiveAdapter(
            provider=provider,
            capture_raw_gateway=True,
        )
        await adapter.open(ready_timeout=1)
        await adapter.close()
        return provider._client._enable_debug_events, ws.log_receive, original

    enabled, current, original = run(scenario())
    assert enabled is True
    assert current == original


@pytest.mark.parametrize(
    "wire",
    [
        json.dumps(
            {
                "op": 0,
                "s": 144,
                "t": "STRING_EVENT",
                "d": {"shape": "str"},
            }
        ),
        json.dumps(
            {
                "op": 0,
                "s": 145,
                "t": "BYTES_EVENT",
                "d": {"shape": "bytes"},
            }
        ).encode("utf-8"),
    ],
)
def test_raw_gateway_dispatch_accepts_real_wire_string_and_bytes(wire):
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter(
            "token",
            client=client,
            capture_raw_gateway=True,
        )
        await adapter.open(ready_timeout=1)
        await client.dispatch("on_socket_raw_receive", wire)
        events = await adapter.collect(max_events=10, timeout=0.05)
        await adapter.close()
        return [
            item
            for item in events
            if item["eventType"] == "gateway.raw_dispatch"
        ]

    rows = run(scenario())
    assert len(rows) == 1
    assert rows[0]["payload"]["dispatchType"] in {"STRING_EVENT", "BYTES_EVENT"}
    assert rows[0]["raw"]["op"] == 0
    assert rows[0]["raw"]["d"]["shape"] in {"str", "bytes"}


@pytest.mark.parametrize(
    "wire",
    [
        "{not-json",
        b"\xff\xfe",
        json.dumps(["not", "an", "object"]),
        json.dumps({"op": 11, "s": None, "t": None, "d": None}),
    ],
)
def test_raw_gateway_debug_ignores_malformed_non_object_and_control_frames(wire):
    async def scenario():
        client = FakeGatewayClient()
        adapter = DiscordGatewayLiveAdapter(
            "token",
            client=client,
            capture_raw_gateway=True,
        )
        await adapter.open(ready_timeout=1)
        await client.dispatch("on_socket_raw_receive", wire)
        rows = await adapter.collect(max_events=10, timeout=0.02)
        await adapter.close()
        return [
            item
            for item in rows
            if item["eventType"] == "gateway.raw_dispatch"
        ]

    assert run(scenario()) == []
