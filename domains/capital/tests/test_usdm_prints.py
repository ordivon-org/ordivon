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
