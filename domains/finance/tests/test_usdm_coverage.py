from contextlib import closing

import pytest

from ordivon_capital.markets import usdm_coverage as c
from ordivon_capital.markets import usdm_prints as ticks

S = "BTCUSDT"
N = ticks.N
T = 1_800_000_000 * N


def put(db, dt, *ids, symbol=S):
    rows = [
        dict(id=i, time=T // 1_000_000 + i, price="10", qty="0.2", quoteQty="2", isBuyerMaker=False)
        for i in ids
    ]
    ticks._store(db, symbol, rows, T + dt, 5)


def test_clean_window_recovers_across_old_gaps_and_includes_final_poll(tmp_path):
    with closing(ticks._open(tmp_path, {S, "ETHUSDT"})) as db:
        put(db, 0, 20, 22)
        put(db, N, 23, 24)
        put(db, 2 * N, 25, 26, 27)
        put(db, N, 34, 39, symbol="ETHUSDT")
        assert c.coverage(tmp_path, S, 3, T + 2 * N)["state"] == "BOOTSTRAP"
        r = c.coverage(tmp_path, S, 2, T + 2 * N)
        assert r["state"] == "CONTIGUOUS" and r["venueCompleteness"] == "UNKNOWN"
        assert (r["anchorId"], r["firstId"], r["lastId"], r["count"], r["missingIds"]) == (
            22,
            23,
            27,
            5,
            0,
        )
        assert (r["startNs"], r["endNs"]) == (str(T + 1), str(T + 2 * N + 1))
        assert r["maxReceiptGapMs"] == 1000
        r = c.coverage(tmp_path, S, 1, T + 3 * N)
        assert (r["anchorId"], r["count"]) == (24, 3)
        assert r["endNs"] == str(T + 2 * N + 1)
        assert c.coverage(tmp_path, "ETHUSDT", 2, T + 2 * N)["state"] == "BOOTSTRAP"


def test_missing_boundary_and_late_backfill_below_pre_window_high(tmp_path):
    with closing(ticks._open(tmp_path, {S})) as db:
        put(db, 0, 1)
        put(db, N, 4, 6)
        broken = c.coverage(tmp_path, S, 1, T + N)
        assert broken["state"] == "ID_GAP"
        assert (broken["missingIds"], broken["backfilled"]) == (3, 2)
        put(db, 2 * N, 2, 3, 5)
        late = c.coverage(tmp_path, S, 1, T + 2 * N)
        assert late["state"] == "OUT_OF_ORDER" and late["outOfOrder"] > 0
        assert (late["anchorId"], late["backfilled"]) == (6, 3)
        put(db, 3 * N, 7)
        # Latest receipt before start is 5, highest known ID is 6.
        fresh = c.coverage(tmp_path, S, 1, T + 3 * N)
        assert (fresh["state"], fresh["anchorId"], fresh["missingIds"]) == ("CONTIGUOUS", 6, 0)
        prior = c.coverage(tmp_path, S, 3, T + 3 * N)
        assert prior["state"] == "OUT_OF_ORDER" and prior["missingIds"] == 0


def test_duplicate_heartbeat_does_not_fake_activity_or_repair_long_pause(tmp_path):
    with closing(ticks._open(tmp_path, {S})) as db:
        put(db, 0, 1)
        put(db, N, 1)
        assert c.coverage(tmp_path, S, 1, T + N)["state"] == "EMPTY"
        put(db, 23 * N, 1)
        put(db, 24 * N, 2)
        r = c.coverage(tmp_path, S, 2, T + 24 * N)
        assert (r["state"], r["maxReceiptGapMs"]) == ("RECEIPT_GAP", 24_000)
        put(db, 46 * N, 3)
        r = c.coverage(tmp_path, S, 1, T + 46 * N)
        assert r["state"] == "BACKFILL" and r["backfilled"] == 1


def test_unknown_unhealthy_clock_and_unanchored_inputs_are_not_eligible(tmp_path):
    assert c.coverage(tmp_path, S, 300, T)["state"] == "UNINITIALIZED"
    assert not (tmp_path / ticks.DB).exists()
    with closing(ticks._open(tmp_path, {S})) as db:
        assert c.coverage(tmp_path, S, 1, T)["state"] == "UNINITIALIZED"
        put(db, 0, 10)
        put(db, 5 * N, 11)
        assert c.coverage(tmp_path, S, 5, T + N)["state"] == "CLOCK_REGRESSION"
        assert c.coverage(tmp_path, S, 5, T + 26 * N)["state"] == "STALE"
        with db:
            db.execute("UPDATE print_metrics SET paused=1")
        assert c.coverage(tmp_path, S, 5, T + 6 * N)["state"] == "POLL_UNHEALTHY"
        with db:
            db.execute("UPDATE print_metrics SET paused=0")
            db.execute("DELETE FROM ticks WHERE id=10")
        assert c.coverage(tmp_path, S, 5, T + 6 * N)["state"] == "NO_ANCHOR"
        put(db, 10 * N, 12)
        with db:
            db.execute("UPDATE stream SET lastId=13")
        assert c.coverage(tmp_path, S, 5, T + 10 * N)["state"] == "HEAD_MISMATCH"
        ticks._failure(db, S, "TRANSPORT_ERROR", T + 11 * N)
        assert c.coverage(tmp_path, S, 5, T + 11 * N)["state"] == "POLL_UNHEALTHY"


@pytest.mark.parametrize(
    "symbol,seconds,now", [(S, True, T), (S, 0, T), (S, 301, T), ("BAD", 5, T), (S, 1, True)]
)
def test_invalid_request_does_not_create_store(tmp_path, symbol, seconds, now):
    with pytest.raises(ValueError):
        c.coverage(tmp_path, symbol, seconds, now)
    assert not (tmp_path / ticks.DB).exists()


def test_corrupt_store_is_not_initialized_by_reader(tmp_path):
    file = tmp_path / ticks.DB
    file.write_bytes(b"not sqlite")
    assert c.coverage(tmp_path, S, 5, T)["state"] == "STORAGE_ERROR"
    assert file.read_bytes() == b"not sqlite"


def test_anchor_lookup_is_bounded_by_window_not_prior_history(tmp_path, monkeypatch):
    with closing(ticks._open(tmp_path, {S})) as db:
        with db:
            db.executemany(
                "INSERT INTO ticks VALUES(?,?,?,?,?)",
                ((S, i, T, "POLL", "{}") for i in range(25_000)),
            )
            db.execute("UPDATE stream SET lastId=24999,lastPollNs=?,count=25000,state='OK'", (T,))
        put(db, 5 * N, 25000)

    def bounded(root):
        db = ticks._ro(root)
        db.set_progress_handler(lambda: 1, 20_000)
        return db

    monkeypatch.setattr(c, "_ro", bounded)
    r = c.coverage(tmp_path, S, 5, T + 5 * N)
    assert (r["state"], r["anchorId"], r["count"]) == ("CONTIGUOUS", 24999, 1)
