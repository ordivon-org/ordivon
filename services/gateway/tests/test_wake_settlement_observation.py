"""Replay observed final SQL reply faults without repeating a real callback or database mutation."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from psycopg import OperationalError, errors
from test_mcp_events import ROW, SUB, Receiver, SourceAuthZenStub, build

from ordivon_gateway.transport import wake_transport

UNKNOWN = "wake transport: http_ack_observed settlement_reply_unknown connection_degraded"
DIAGNOSTIC_ONLY = "fixture raw driver payload, not for logs"


async def _bridge(tmp_path):
    receiver = Receiver()
    bridge = build(tmp_path, Fernet.generate_key(), receiver).bind(SourceAuthZenStub())
    request = SimpleNamespace(
        scope={
            "state": {
                "ordivon_access_principal": "fixture:principal",
                "ordivon_access_issuer": "https://fixture-issuer.invalid",
            }
        },
    )
    context = SimpleNamespace(method="events/subscribe", request_id=1, request=request, params=SUB)

    async def unexpected_forward(_context):
        pytest.fail("fixture subscription did not enter the bridge")

    assert (await bridge(context, unexpected_forward))["id"].startswith("sub_")
    receiver.calls.clear()
    return bridge, receiver


class _Reply:
    def __init__(self, row):
        self.row = row

    async def fetchone(self):
        return self.row


class _SettlementBoundary:
    def __init__(self, final, *, current=True, send_started=True, empty=False):
        self.final = final
        self.current = current
        self.send_started = send_started
        self.empty = empty
        self.calls = []
        self.closed = False

    async def execute(self, query, params=()):
        binding = ROW["event_id"], ROW["lease_token"]
        if query == "SELECT * FROM wake_pilot_claim(2)":
            assert not params
            self.calls.append("claim")
            return _Reply(None if self.empty else ROW)
        if query == "SELECT wake_pilot_current(%s,%s) AS ok":
            assert params == binding
            self.calls.append("current")
            return _Reply({"ok": self.current})
        assert query == "SELECT wake_pilot_finish(%s,%s,%s) AS ok"
        assert params[:2] == binding
        self.calls.append(params[-1])
        if params[-1] == "send_started":
            if isinstance(self.send_started, Exception):
                raise self.send_started
            return _Reply({"ok": self.send_started})
        assert params[-1] == "accepted"
        if isinstance(self.final, Exception):
            raise self.final
        return _Reply({"ok": self.final})

    async def close(self):
        self.closed = True


@pytest.mark.parametrize("fault", [errors.AdminShutdown, OperationalError, TimeoutError])
def test_real_bridge_after_204_retains_ack_and_reports_unknown_finish(tmp_path, caplog, fault):
    async def main():
        bridge, receiver = await _bridge(tmp_path)
        failure = fault(DIAGNOSTIC_ONLY)
        db = _SettlementBoundary(failure)
        with pytest.raises(fault) as caught, caplog.at_level(logging.WARNING):
            await wake_transport.dispatch(bridge, db)
        assert caught.value is failure
        assert db.calls == ["claim", "current", "send_started", "accepted"]
        assert len(receiver.calls) == 1
        assert ROW["event_id"] in bridge._load().accepted
        assert [r.getMessage() for r in caplog.records] == [UNKNOWN]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("stage", "expected", "calls", "posts"),
    [
        ("fenced", "fenced", ["claim", "current"], 0),
        ("begin_error", None, ["claim", "current", "send_started"], 0),
        ("ack_true", "accepted", ["claim", "current", "send_started", "accepted"], 1),
        (
            "ack_false",
            "transport_ack_unsettled",
            ["claim", "current", "send_started", "accepted"],
            1,
        ),
        ("nontransport_sql", None, ["claim", "current", "send_started", "accepted"], 1),
    ],
)
def test_other_dispatch_outcomes_dont_emit_unknown_settlement(
    tmp_path, caplog, stage, expected, calls, posts
):
    async def main():
        bridge, receiver = await _bridge(tmp_path)
        begin_error = OperationalError(DIAGNOSTIC_ONLY) if stage == "begin_error" else True
        final = (
            errors.SerializationFailure(DIAGNOSTIC_ONLY)
            if stage == "nontransport_sql"
            else stage != "ack_false"
        )
        db = _SettlementBoundary(final, current=stage != "fenced", send_started=begin_error)
        with caplog.at_level(logging.WARNING):
            if stage == "begin_error":
                with pytest.raises(OperationalError) as caught:
                    await wake_transport.dispatch(bridge, db)
                assert caught.value is begin_error
            elif stage == "nontransport_sql":
                with pytest.raises(errors.SerializationFailure) as caught:
                    await wake_transport.dispatch(bridge, db)
                assert caught.value is final
            else:
                assert await wake_transport.dispatch(bridge, db) == expected
        assert db.calls == calls
        assert len(receiver.calls) == posts
        assert [r.getMessage() for r in caplog.records] == []

    asyncio.run(main())


def test_throwing_warning_sink_cannot_interrupt_worker_backoff(tmp_path, monkeypatch):
    async def main():
        bridge, receiver = await _bridge(tmp_path)
        db = _SettlementBoundary(OperationalError(DIAGNOSTIC_ONLY))
        second = _SettlementBoundary(True, empty=True)
        reconnect = asyncio.Event()
        sleeps = []
        opened = []

        async def dial(_config):
            opened.append(1)
            if len(opened) == 1:
                return db
            assert db.closed and len(opened) == 2
            reconnect.set()
            return second

        async def pause(delay):
            sleeps.append(delay)
            if delay == 5:
                assert db.closed
                return
            assert delay == 1
            await asyncio.Event().wait()

        def broken_sink(*_args, **_kwargs):
            raise RuntimeError("test sink unavailable")

        monkeypatch.setattr(wake_transport, "connect", dial)
        monkeypatch.setattr(wake_transport._log, "warning", broken_sink)
        monkeypatch.setattr(
            wake_transport,
            "asyncio",
            SimpleNamespace(TaskGroup=asyncio.TaskGroup, timeout=asyncio.timeout, sleep=pause),
        )
        async with wake_transport.worker(bridge, ("unused", 5432, "unused", "unused"), tmp_path):
            await asyncio.wait_for(reconnect.wait(), 2)
        assert db.closed and second.closed
        assert len(receiver.calls) == 1
        assert db.calls == ["claim", "current", "send_started", "accepted"]
        assert second.calls == ["claim"]
        assert sleeps == [5, 1]

    asyncio.run(main())
