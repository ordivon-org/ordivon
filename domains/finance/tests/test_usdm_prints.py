import time
from contextlib import closing

import pytest

from ordivon_capital.markets import usdm_prints as m

S = "QQQUSDT"


def trade(i):
    return dict(
        id=i,
        time=1_800_000_000_000 + i,
        price="699.02",
        qty="0.01",
        quoteQty="6.9902",
        isBuyerMaker=False,
        isRPITrade=True,
    )


def test_recovery_overlap_backfill_and_conflict(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_space", lambda _: True)
    now = time.time_ns()
    assert m.status(tmp_path)[S]["state"] == "UNINITIALIZED"
    assert m.read(tmp_path, S, 1, now, 1) == []
    assert not (tmp_path / "prints.sqlite").exists()
    with closing(m._open(tmp_path)) as db:
        m._store(db, S, [trade(10), trade(11)], now, 10)
        m._store(db, S, [trade(11), trade(14)], now + 1, 15)
        assert m.status(tmp_path)[S]["gaps"] == 2
        assert m.status(tmp_path)[S]["state"] == "ID_GAP"
    with closing(m._open(tmp_path)) as db:
        m._store(db, S, [trade(11), trade(12), trade(13), trade(14), trade(15)], now + 2, 20)
        assert m.status(tmp_path)[S]["gaps"] == 0
        rows = m.read(tmp_path, S, now + 1, now + 3, 4)
        assert [x["id"] for x in rows] == [14, 12, 13, 15]
        assert [x["origin"] for x in rows] == ["BACKFILL", "BACKFILL", "BACKFILL", "POLL"]
        assert m.read(tmp_path, S, now, now + 1, 1) == [
            dict(trade(10), symbol=S, received_ns=now, origin="BOOTSTRAP")
        ]
        with pytest.raises(ValueError, match="ID_CONFLICT"):
            m._store(db, S, [trade(16), dict(trade(14), price="725")], now + 3, 25)
        assert m.status(tmp_path)[S]["lastId"] == 15
        assert m.status(tmp_path)[S]["count"] == 6
    monkeypatch.setattr(m, "_space", lambda _: False)
    assert m.status(tmp_path)[S]["state"] == "DISK_RESERVE"


def test_global_rate_limit_persists(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_space", lambda _: True)
    with closing(m._open(tmp_path)) as db:
        now = time.time_ns()
        m._failure(db, S, "RATE_LIMITED", now, 180, 2380)
    assert all(
        row["state"] == "RATE_LIMITED" and row["nextPollNs"] >= now + 180 * 10**9
        for row in m.status(tmp_path).values()
    )
    with pytest.raises(ValueError):
        m.read(tmp_path, "XYZ", 0, now, 1)


@pytest.mark.parametrize(("code", "state"), [(429, "RATE_LIMITED"), (418, "IP_BANNED")])
def test_retry_after_blocks_all_symbols_on_restart(tmp_path, monkeypatch, code, state):
    monkeypatch.setattr(m, "_space", lambda _: True)
    monkeypatch.setattr(
        m, "_fetch", lambda _: (code, {"retry-after": "123", "x-mbx-used-weight-1m": "2362"}, b"{}")
    )
    now = time.time_ns()
    with closing(m._open(tmp_path)) as db:
        m._poll(db, S, tmp_path)
    assert all(
        r["state"] == state and r["nextPollNs"] >= now + 123 * m.N
        for r in m.status(tmp_path).values()
    )
    assert m.status(tmp_path)[S]["weight1m"] == 2362


def test_unavailable_protected_and_late_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_space", lambda _: True)
    with closing(m._open(tmp_path)) as db:
        now = time.time_ns() - 30 * m.N
        m._store(db, S, [trade(1)], now, 160)
        assert m.status(tmp_path)[S]["state"] == "STALE"
        monkeypatch.setattr(m, "_fetch", lambda _: (200, {}, b"[]"))
        m._poll(db, S, tmp_path)
        assert m.status(tmp_path)[S]["state"] == "INVALID_RESPONSE"
        assert m.status(tmp_path)[S]["lastPollNs"] == now
        m._store(db, S, [trade(2)], time.time_ns(), 2010)
        assert all(r["state"] == "WEIGHT_BACKOFF" for r in m.status(tmp_path).values())
        assert m.read(tmp_path, S, now + 1, time.time_ns() + 1, 1)[0]["origin"] == "BACKFILL"
        monkeypatch.setattr(m, "_fetch", lambda _: (200, {}, b"{}"))
        monkeypatch.setattr(m, "_space", lambda _: False)
        m._poll(db, S, tmp_path)
        assert m.status(tmp_path)[S]["count"] == 2


def test_id_sets_and_interrupted_overlap_recover_exactly(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_space", lambda _: True)
    pages = [[3, 2, 2, 1], [9, 11], [4, 8, 7], [8, 6, 5], [10, 11, 12]]
    seen = set()
    start = time.time_ns() - 10 * m.N
    for n, page in enumerate(pages):
        with closing(m._open(tmp_path)) as db:
            m._store(db, S, [trade(i) for i in page], start + n * m.N, 0)
        seen.update(page)
        state = m.status(tmp_path)[S]
        assert state["gaps"] == len(set(range(min(seen), max(seen) + 1)) - seen)
        assert state["count"] == len(seen)
        assert state["lastId"] == max(seen)
        assert {r["id"] for r in m.read(tmp_path, S, start, time.time_ns(), 100)} == seen


def test_page_inside_batch_and_across_late_ids(tmp_path):
    now = time.time_ns()
    with closing(m._open(tmp_path)) as db:
        m._store(db, S, [trade(0), trade(4), trade(5)], now, 10)
        m._store(db, S, [trade(2), trade(3)], now + 1, 15)
    first = m.read(tmp_path, S, now, now + 2, 2)
    rest = m.read(tmp_path, S, first[-1]["received_ns"], now + 2, 3, after_id=first[-1]["id"])
    assert [r["id"] for r in first + rest] == [0, 4, 5, 2, 3]
    assert m.read(tmp_path, S, now + 1, now + 2, 2, 3) == []
    with pytest.raises(ValueError):
        m.read(tmp_path, S, now, now + 2, 1, True)


class Clock:
    def __init__(self, monkeypatch, duration=10):
        self.start = 1_800_000_000_000 * m.N // 1000
        self.now = self.start
        self.until = self.start + duration * m.N
        monkeypatch.setattr(m, "time", self)
        monkeypatch.setattr(m, "_space", lambda _: True)

    def time_ns(self):
        return self.now

    def monotonic(self):
        return (self.now - self.start) / m.N

    def is_set(self):
        return self.now >= self.until

    def wait(self, seconds):
        self.now += round(seconds * m.N)


def test_collector_changes_scope_without_losing_prior_trades(tmp_path, monkeypatch):
    clock = Clock(monkeypatch, 7)
    calls = []

    def active():
        t = clock.monotonic()
        if t < 0.5 or t >= 4:
            return frozenset({"BTCUSDT"})
        if t < 2:
            return frozenset({"SOLUSDT", "ETHUSDT"})
        return frozenset()

    def fetch(s):
        assert s in active()
        calls.append((clock.monotonic(), s))
        return 200, {}, m.json.dumps([trade(1)]).encode()

    monkeypatch.setattr(m, "_fetch", fetch)
    m.collect(tmp_path, clock, active)
    assert calls == [(0, "BTCUSDT"), (0.5, "ETHUSDT"), (1, "SOLUSDT"), (5, "BTCUSDT")]
    assert set(m.status(tmp_path)) == {"BTCUSDT", "ETHUSDT", "SOLUSDT"}
    assert set(m.status(tmp_path, active())) == {"BTCUSDT"}
    assert m.status(tmp_path, []) == {}
    assert m.status(tmp_path, ["ZECUSDT"])["ZECUSDT"]["state"] == "UNINITIALIZED"
    assert m.status(tmp_path)["BTCUSDT"]["count"] == 1
    assert m.read(tmp_path, "SOLUSDT", clock.start, clock.now, 1)[0]["id"] == 1
    with closing(m._open(tmp_path, active())) as db:
        m._store(db, "BTCUSDT", [trade(1), trade(2)], clock.now, 10)
    assert m.status(tmp_path)["BTCUSDT"]["count"] == 2
    assert [r["origin"] for r in m.read(tmp_path, "BTCUSDT", clock.start, clock.now + 1, 2)] == [
        "BOOTSTRAP",
        "POLL",
    ]


def test_ten_streams_two_per_second_and_unchanged_pages(tmp_path, monkeypatch):
    clock = Clock(monkeypatch, 15)
    active = frozenset(f"T{i}USDT" for i in range(10))
    calls = []
    body = m.json.dumps([trade(i) for i in range(1000)]).encode()

    def fetch(s):
        calls.append((clock.monotonic(), s))
        return 200, {}, body

    stored = []
    store = m._store

    def count(db, s, *args, **kw):
        stored.append(s)
        return store(db, s, *args, **kw)

    monkeypatch.setattr(m, "_fetch", fetch)
    monkeypatch.setattr(m, "_store", count)
    m.collect(tmp_path, clock, lambda: active)
    assert calls == [(i / 2, f"T{i % 10}USDT") for i in range(30)]
    assert stored == sorted(active)
    assert all(
        r["count"] == 1000 and r["gaps"] == 0 and r["lastPollNs"] >= clock.start + 10 * m.N
        for r in m.status(tmp_path).values()
    )


def test_global_spacing_and_backoff_survive_churn_and_restart(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    with closing(m._open(tmp_path, {S})) as db:
        assert m._reserve(db, frozenset({S})) == (S, 0)
    incoming = frozenset({"ETHUSDT"})
    with closing(m._open(tmp_path, incoming)) as db:
        assert m._reserve(db, incoming) == (None, 0.5)
        clock.wait(0.5)
        assert m._reserve(db, incoming) == ("ETHUSDT", 0)
        m._failure(db, "ETHUSDT", "RATE_LIMITED", clock.now, 180)
    incoming = frozenset({"BTCUSDT"})
    with closing(m._open(tmp_path, incoming)) as db:
        assert m.status(tmp_path, incoming)["BTCUSDT"]["state"] == "RATE_LIMITED"
        clock.wait(179)
        assert m._reserve(db, incoming) == (None, 1)
        clock.wait(1)
        assert m._reserve(db, incoming) == ("BTCUSDT", 0)


def test_legacy_gate_migration_and_exchange_weight_on_duplicate_page(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    seen = {}
    weights = iter(["10", "2300"])
    monkeypatch.setattr(
        m,
        "_fetch",
        lambda _: (
            200,
            {"x-mbx-used-weight-1m": next(weights)},
            m.json.dumps([trade(12)]).encode(),
        ),
    )
    with closing(m._open(tmp_path)) as db:
        m._poll(db, S, tmp_path, seen)
        clock.wait(5)
        m._poll(db, S, tmp_path, seen)
        db.execute("DROP TABLE poll_gate")
        db.execute("DROP TABLE print_metrics")
        assert m.status(tmp_path)[S]["lastCrossPageKind"] is None
    with closing(m._open(tmp_path, {"1000SHIBUSDT"})) as db:
        assert m._reserve(db, frozenset({"1000SHIBUSDT"})) == (None, 1)
        assert m.status(tmp_path)["1000SHIBUSDT"]["state"] == "WEIGHT_BACKOFF"
        assert m.status(tmp_path)[S]["count"] == 1


def test_non_ascii_symbol_is_encoded_and_unknown_inputs_rejected(monkeypatch):
    from types import SimpleNamespace

    calls = []
    monkeypatch.setattr(
        m,
        "load_public_binding",
        lambda *args: {"authorities": {m.AUTHORITY[0]: {"proxy": "http://localhost"}}},
    )

    def curl(cmd, **kwargs):
        calls.append(cmd[-1])
        return SimpleNamespace(stdout=b"HTTP/2 200\r\n\r\n[]")

    monkeypatch.setattr(m.subprocess, "run", curl)
    assert m._fetch("测试USDT") == (200, {}, b"[]")
    with pytest.raises(ValueError, match="INVALID_SYMBOL"):
        m._fetch("QQQUSDT&limit=1")
    assert calls == [
        "https://fapi.binance.com/fapi/v1/trades?symbol=%E6%B5%8B%E8%AF%95USDT&limit=1000"
    ]


def test_thousand_trade_page_does_not_mask_overrun_on_reselection(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    sym = "BTCUSDT"
    with closing(m._open(tmp_path, {sym})) as db:
        m._store(db, sym, [trade(i) for i in range(1000)], clock.now, 5)
    clock.wait(5)
    with closing(m._open(tmp_path, {sym})) as db:
        m._store(db, sym, [trade(i) for i in range(1123, 2123)], clock.now, 10)
    r = m.status(tmp_path, {sym})[sym]
    assert (r["state"], r["gaps"], r["count"]) == ("ID_GAP", 123, 2000)
    assert r["lastCrossPageKind"] == "FULL_PAGE" and r["crossPageGapCount"] == 1
    assert (r["lastCrossPageFirstId"], r["lastCrossPageLastId"]) == (1000, 1122)
    assert r["lastPageInternalMissingIds"] == 0 and r["lastPollIntervalMs"] == 5000
    assert m.read(tmp_path, sym, clock.now, clock.now + 1, 1)[0]["origin"] == "BACKFILL"


def test_rate_response_arriving_during_disk_reserve_is_retained(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    monkeypatch.setattr(m, "_space", lambda _: False)
    monkeypatch.setattr(m, "_fetch", lambda _: (429, {"retry-after": "123"}, b"{}"))
    with closing(m._open(tmp_path, {S})) as db:
        m._poll(db, S, tmp_path)
    monkeypatch.setattr(m, "_space", lambda _: True)
    with closing(m._open(tmp_path, {"XRPUSDT"})) as db:
        clock.wait(122)
        assert m._reserve(db, frozenset({"XRPUSDT"})) == (None, 1)
        assert m.status(tmp_path)["XRPUSDT"]["state"] == "RATE_LIMITED"


def test_last_page_id_holes_are_distinct_from_window_overrun(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    seen = {}
    page = m.json.dumps([trade(i) for i in (3, 1, 3, 4)]).encode()
    monkeypatch.setattr(m, "_fetch", lambda _: (200, {}, page))
    with closing(m._open(tmp_path, {S})) as db:
        m._poll(db, S, tmp_path, seen)
        assert m.status(tmp_path)[S]["lastPollIntervalMs"] is None
        clock.wait(6.25)
        m._poll(db, S, tmp_path, seen)
        r = m.status(tmp_path)[S]
        assert r["lastPollIntervalMs"] == 6250
        assert r["lastPageInternalMissingIds"] == 1
        assert r["crossPageGapCount"] == 0
        assert r["lastCrossPageKind"] is None
        clock.wait(5)
        m._store(db, S, [trade(2), trade(3), trade(4)], clock.now, 10)
        r = m.status(tmp_path)[S]
        assert r["lastPageInternalMissingIds"] == r["gaps"] == 0


def test_pause_and_reentry_survives_cold_restart(tmp_path, monkeypatch):
    clock = Clock(monkeypatch, 1)
    pages = iter([1, 8, 9, 12])
    monkeypatch.setattr(
        m, "_fetch", lambda _: (200, {}, m.json.dumps([trade(next(pages))]).encode())
    )
    active = lambda: frozenset({S})
    m.collect(tmp_path, clock, active)
    clock.until = clock.now + 5 * m.N
    m.collect(tmp_path, clock, frozenset)
    clock.until = clock.now + m.N
    m.collect(tmp_path, clock, active)
    r = m.status(tmp_path)[S]
    assert r["lastPageResumed"] and r["resumeCount"] == 1
    assert r["lastCrossPageKind"] == "RESUMED"
    assert (r["lastCrossPageFirstId"], r["lastCrossPageLastId"]) == (2, 7)
    assert r["crossPageGapCount"] == 1
    clock.until = clock.now + 5 * m.N
    m.collect(tmp_path, clock, active)
    r = m.status(tmp_path)[S]
    assert not r["lastPageResumed"] and r["resumeCount"] == 1
    assert r["lastCrossPageKind"] == "RESUMED"
    clock.until = clock.now + 5 * m.N
    m.collect(tmp_path, clock, active)
    r = m.status(tmp_path)[S]
    assert r["lastCrossPageKind"] == "SHORT_PAGE"
    assert r["crossPageGapCount"] == 2
    assert (r["lastCrossPageFirstId"], r["lastCrossPageLastId"]) == (10, 11)


def test_parallel_transport_spaced_and_late_success_cannot_reset_provider_hold(
    tmp_path, monkeypatch
):
    from threading import Event, Thread

    stop, release, second = Event(), Event(), Event()
    monkeypatch.setattr(m, "_space", lambda _: True)
    starts = {}

    def fetch(s):
        starts[s] = time.monotonic()
        if s == "AUSDT":
            if not release.wait(5):
                raise TimeoutError()
            return 200, {}, m.json.dumps([trade(1)]).encode()
        second.set()
        return 429, {"retry-after": "300"}, b""

    monkeypatch.setattr(m, "_fetch", fetch)
    job = Thread(target=m.collect, args=(tmp_path, stop, lambda: frozenset({"AUSDT", "BUSDT"}), 3))
    job.start()
    try:
        assert second.wait(4)
        assert starts["BUSDT"] - starts["AUSDT"] >= 0.4
        for _ in range(100):
            if m.status(tmp_path)["BUSDT"]["state"] == "RATE_LIMITED":
                break
            time.sleep(0.02)
        assert m.status(tmp_path)["BUSDT"]["state"] == "RATE_LIMITED"
    finally:
        stop.set()
        release.set()
        job.join(5)
    assert not job.is_alive()
    stats = m.status(tmp_path)
    assert stats["AUSDT"]["count"] == 1
    assert all(item["state"] == "RATE_LIMITED" for item in stats.values())
    with closing(m._open(tmp_path, {"NEXTUSDT"})) as db:
        assert m._reserve(db, frozenset({"NEXTUSDT"}))[0] is None
