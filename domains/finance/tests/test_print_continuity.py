import sqlite3
from contextlib import closing

import pytest
from test_usdm_prints import Clock, S, trade

from ordivon_capital.markets import usdm_prints as p
from ordivon_capital.markets.print_continuity import query


def test_poll_history_records_repeated_page_and_rotation(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    seen = {}
    body = p.json.dumps([trade(1)]).encode()
    monkeypatch.setattr(p, "_fetch", lambda _: (200, {}, body))
    with closing(p._open(tmp_path, {S})) as db:
        p._poll(db, S, tmp_path, seen)
        clock.wait(5)
        with db:
            db.execute("UPDATE print_metrics SET paused=1")
        p._poll(db, S, tmp_path, seen)
        clock.wait(5)
        p._store(db, S, [trade(2)], clock.now, None)
        assert [
            tuple(row)
            for row in db.execute("SELECT added,resumed FROM print_polls ORDER BY received")
        ] == [(1, 0), (0, 1), (1, 0)]
    result = query(tmp_path, S, clock.start + 1, clock.now + 1)
    assert result["state"] == "POLL_BREAK" and result["count"] == 1


def test_later_overlap_does_not_rewrite_original_gap(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    with closing(p._open(tmp_path, {S})) as db:
        p._store(db, S, [trade(1)], clock.start, 0)
        clock.wait(5)
        p._store(db, S, [trade(4), trade(6)], clock.now, 0)
    start, end = clock.start + 1, clock.now + 1
    broken = query(tmp_path, S, start, end)
    assert (broken["state"], broken["missingIds"], broken["recovery"]) == (
        "ID_GAP",
        3,
        "UNAVAILABLE",
    )
    with closing(p._open(tmp_path, {S})) as db:
        clock.wait(5)
        p._store(db, S, [trade(i) for i in range(1, 7)], clock.now, 0)
    repaired = query(tmp_path, S, start, end)
    assert (repaired["state"], repaired["missingIds"], repaired["lifetimeMissingIds"]) == (
        "ID_GAP",
        3,
        0,
    )
    assert repaired["recovery"] == "RECOVERED" and repaired["recoveredIds"] == 3
    assert query(tmp_path, S, end, clock.now + 1)["state"] == "OUT_OF_ORDER"


def test_historical_suffix_survives_lifetime_hole_and_stale_head(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    with closing(p._open(tmp_path, {S})) as db:
        p._store(db, S, [trade(2), trade(4)], clock.start, None)
        clock.wait(5)
        p._store(db, S, [trade(5)], clock.now, None)
        start = clock.now
        assert query(tmp_path, S, start, clock.now + 2)["state"] == "OPEN_END"
        clock.wait(5)
        p._store(db, S, [trade(9)], clock.now, None)
        end = clock.now
    clock.wait(p.STALE + 1)
    r = query(tmp_path, S, start, end)
    assert r["state"] == "CONTIGUOUS" and r["headState"] == "STALE"
    assert (r["anchorId"], r["count"], r["firstId"], r["lastId"]) == (4, 1, 5, 5)
    assert (r["lifetimeMissingIds"], r["missingIds"], r["recovery"]) == (4, 0, "NONE")
    assert r["venueCompleteness"] == "UNKNOWN" and r["financialWrites"] is False
    assert query(tmp_path, S, clock.start, end)["state"] == "NO_ANCHOR"
    clock.now = start - 1
    assert query(tmp_path, S, start, end)["state"] == "CLOCK_REGRESSION"


def test_repeated_page_proves_polling_but_never_activity(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    with closing(p._open(tmp_path, {S})) as db:
        for _ in range(6):
            p._store(db, S, [trade(1)], clock.now, None)
            clock.wait(5)
        r = query(tmp_path, S, clock.start + 1, clock.now)
        assert r["state"] == "OPEN_END"
        p._store(db, S, [trade(2)], clock.now, None)
        r = query(tmp_path, S, clock.start + 1, clock.now)
        assert (r["state"], r["count"], r["polls"]) == ("EMPTY", 0, 5)
        assert query(tmp_path, S, clock.start + 1, clock.now + 1)["state"] == "CONTIGUOUS"
        clock.wait(p.STALE + 1)
        p._store(db, S, [trade(2)], clock.now, None)
        clock.wait(5)
        p._store(db, S, [trade(3)], clock.now, None)
        r = query(tmp_path, S, clock.start + 1, clock.now + 1)
        assert r["state"] == "POLL_BREAK" and int(r["maxPollGapNs"]) > p.STALE * p.N


def test_lost_heartbeat_failure_and_old_writer_never_bridge(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    with closing(p._open(tmp_path, {S})) as db:
        p._store(db, S, [trade(1)], clock.now, None)
        p._failure(db, S, "TRANSPORT_ERROR", clock.now)
        clock.wait(5)
        p._store(db, S, [trade(1)], clock.now, None)
        clock.wait(5)
        p._store(db, S, [trade(2)], clock.now, None)
        assert query(tmp_path, S, clock.start + 1, clock.now + 1)["state"] == "POLL_BREAK"
        with db:
            db.execute("DELETE FROM print_polls WHERE received=?", (clock.start + 5 * p.N,))
        assert query(tmp_path, S, clock.start + 1, clock.now + 1)["state"] == "POLL_BREAK"
        with db:
            db.execute("DROP TABLE print_polls")
        assert query(tmp_path, S, clock.start + 1, clock.now + 1)["state"] == "NO_ANCHOR"
    with closing(p._open(tmp_path, {S})) as db:
        clock.wait(5)
        p._store(db, S, [trade(3)], clock.now, None)
        assert query(tmp_path, S, clock.start + 1, clock.now + 1)["state"] == "NO_ANCHOR"


def test_concurrent_cache_revalidates_older_page_and_rolls_back_conflict(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    seen = {}
    body = p.json.dumps([trade(1)]).encode()
    monkeypatch.setattr(p, "_fetch", lambda _: (200, {}, body))
    with closing(p._open(tmp_path, {S})) as db, closing(p._open(tmp_path, {S})) as other:
        p._poll(db, S, tmp_path, seen)
        clock.wait(5)
        p._store(other, S, [trade(2)], clock.now, None)
        clock.wait(5)
        p._poll(db, S, tmp_path, seen)
        assert query(tmp_path, S, clock.start + 1, clock.now + 1)["state"] == "POLL_BREAK"
        clock.wait(5)
        with pytest.raises(ValueError, match="ID_CONFLICT"):
            p._store(db, S, [dict(trade(1), price="900"), trade(3)], clock.now, None)
        assert db.execute("SELECT count(*) FROM print_polls").fetchone()[0] == 3
        assert other.execute("SELECT count(*) FROM ticks").fetchone()[0] == 2
        with db:
            db.execute("""CREATE TRIGGER deny_poll BEFORE INSERT ON print_polls BEGIN
                          SELECT RAISE(ABORT,'broken poll'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="broken poll"):
            p._store(db, S, [trade(3)], clock.now, None)
        assert other.execute("SELECT count(*) FROM ticks").fetchone()[0] == 2


def test_giant_jump_and_arbitrary_history_have_bounded_query_cost(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    high = 10**12
    with closing(p._open(tmp_path, {S})) as db:
        p._store(db, S, [trade(1)], clock.now, None)
        clock.wait(5)
        p._store(db, S, [trade(high)], clock.now, None)
        end = clock.now + 1
        with db:
            db.executemany(
                "INSERT INTO ticks VALUES(?,?,?,?,?)",
                ((S, high + i, end, "POLL", "{}") for i in range(1, 25_001)),
            )
            db.execute(
                "UPDATE stream SET lastId=?,count=count+25000,lastPollNs=?", (high + 25_000, end)
            )
    clock.wait(1)
    reader = p._ro

    def bounded(root):
        db = reader(root)
        db.set_progress_handler(lambda: 1, 10_000)
        return db

    monkeypatch.setattr(p, "_ro", bounded)
    r = query(tmp_path, S, clock.start + 1, end)
    assert r["state"] == "ID_GAP" and r["missingIds"] == high - 2
    assert r["recoveredIds"] == 0


def test_bounds_and_storage_do_not_initialize(tmp_path):
    for a, b in [(True, 2), (1, 1), (-1, 1), (0, 301 * p.N), (2**63 - 1, 2**63)]:
        with pytest.raises(ValueError, match="INVALID_WINDOW"):
            query(tmp_path, S, a, b)
    with pytest.raises(ValueError, match="INVALID_SYMBOL"):
        query(tmp_path, "x", 1, 2)
    assert query(tmp_path, S, 1, 2)["state"] == "UNINITIALIZED"
    assert not (tmp_path / p.DB).exists()
    (tmp_path / p.DB).write_bytes(b"corrupted")
    assert query(tmp_path, S, 1, 2)["state"] == "STORAGE_ERROR"
    assert (tmp_path / p.DB).read_bytes() == b"corrupted"


def test_partial_overlap_restart_can_only_count_real_new_ids(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    pages = iter(([3, 1], [3, 8, 10], [4, 4, 5, 8, 10], [2, 6, 7, 9, 10]))
    monkeypatch.setattr(
        p, "_fetch", lambda _: (200, {}, p.json.dumps([trade(i) for i in next(pages)]).encode())
    )
    start, end = clock.start + 1, clock.start + 5 * p.N + 1
    for overlap in [None, 0, 2, 5]:
        with closing(p._open(tmp_path, {S})) as db:
            p._poll(db, S, tmp_path, {})
        if overlap is not None:
            r = query(tmp_path, S, start, end)
            assert r["missingIds"] == 5 and r["recoveredIds"] == overlap
            assert r["recovery"] == ("RECOVERED" if overlap == 5 else "UNAVAILABLE")
            assert r["state"] == "ID_GAP"
        clock.wait(5)
    assert len(p.read(tmp_path, S, clock.start, clock.now, 100)) == 10


def test_duplicate_receipt_clock_and_bounded_query_refuse_false_certificates(tmp_path, monkeypatch):
    from ordivon_capital.markets import print_continuity as continuity

    clock = Clock(monkeypatch)
    with closing(p._open(tmp_path, {S})) as db:
        p._store(db, S, [trade(1)], clock.now, None)
        clock.wait(5)
        p._store(db, S, [trade(2)], clock.now, None)
        p._store(db, S, [trade(3)], clock.now, None)
        r = query(tmp_path, S, clock.start + 1, clock.now + 1)
        assert r["state"] == "POLL_BREAK" and r["count"] == 2
        clock.wait(5)
        p._store(db, S, [trade(4)], clock.now, None)
        monkeypatch.setattr(continuity, "MAX_POLLS", 1)
        assert query(tmp_path, S, clock.start + 1, clock.now + 1)["state"] == "LIMIT"
        monkeypatch.setattr(continuity, "MAX_ROWS", 1)
        assert query(tmp_path, S, clock.start + 1, clock.now - 5 * p.N + 1)["state"] == "LIMIT"
