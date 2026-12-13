import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from test_usdm_universe import BASE, NOW, book, instrument, ticker

from ordivon_capital.applications import finance_p0 as p0
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.usdm_universe import screen

NAMES = ["AUSDT", "BUSDT", "CUSDT", "DUSDT"]


def sample(at=NOW):
    return screen(
        [instrument(s) for s in NAMES],
        [ticker(s, count=1 if s == "DUSDT" else 9999) for s in NAMES],
        [book(s) for s in NAMES],
        at,
        replace(BASE, slots=2, continuity=["AUSDT"]),
    )


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(p0.time, "time_ns", lambda: NOW * p0.MS + 300)
    with closing(tape.writer(tmp_path)) as db:
        db.executescript(selection.DDL)
        selection.publish(db, NOW * p0.MS, *sample())
    return tmp_path


def test_snapshot_history_and_reservations_survive_restart(fixture):
    root = fixture
    assert p0.universe(root, limit=1)["nextOffset"] == 1
    assert p0.universe(root, eligible=True)["matched"] == 3
    assert p0.universe(root, at_ms=NOW)["entries"][0]["nextAction"] == "HISTORICAL"
    with pytest.raises(ValueError, match="NO_SCREEN"):
        p0.universe(root, at_ms=NOW - 1)
    assert selection.focus(root, "DUSDT", 2, NOW)["state"] == "EXCLUDED"
    r = selection.focus(root, "CUSDT", 2, NOW)
    assert r["selected"] == {"AUSDT": "CONTINUITY", "CUSDT": "FOCUS"}
    assert selection.focus(root, "BUSDT", 2, NOW)["state"] == "CAPACITY"
    with closing(tape.writer(root)) as db:
        snap = selection.latest(db, NOW)
        assert selection.active(db, snap, NOW) == r["selected"]
        assert selection.active(db, snap, NOW + 120000) == {
            "AUSDT": "CONTINUITY",
            "BUSDT": "RANKED",
        }
    with pytest.raises(ValueError, match="SCREEN_UNAVAILABLE"):
        selection.focus(root, "BUSDT", 2, NOW + 900000)
    assert selection.focus(root, "CUSDT", 0, NOW)["state"] == "RELEASED"


def test_archive_cannot_bind_wrong_contract_or_partial_commit(fixture):
    root = fixture
    with closing(tape.writer(root)) as db:
        with pytest.raises(ValueError, match="NO_POINT_IN_TIME_CONTRACT"):
            tape.contract_at(root, "OTHERUSDT", NOW * p0.MS)
        assert tape.contract_at(root, "BUSDT", NOW * p0.MS)["takerFee"] == "0.0005"
        db.execute(
            "CREATE TRIGGER inject BEFORE INSERT ON screens BEGIN SELECT RAISE(ABORT,'stop'); END"
        )
        with pytest.raises(sqlite3.IntegrityError):
            selection.publish(db, (NOW + 100) * p0.MS, *sample(NOW + 100))
        assert db.execute("select count(*) from contracts").fetchone() == (1,)
        with db:
            db.execute("update screens set payload=x'0001'")
        with pytest.raises(ValueError, match="SCREEN_CORRUPT"):
            selection.latest(db, NOW)


def test_only_admit_qualified_warm_symbols_and_preserve_registered_windows(fixture, monkeypatch):
    root = fixture
    monkeypatch.setattr(p0, "owner_running", lambda p: True)
    monkeypatch.setattr(tape, "capacity", lambda p: True)
    spec = dict(
        experiment="a" * 64,
        planned_risk_usdt="1",
        depth_fraction="1",
        symbol="CUSDT",
        entry_ms=NOW + 500,
        exit_ms=NOW + 300000,
        side="SHORT",
        quantity="0.1",
        entry_limit="99.99",
        exit_limit="100.02",
        max_gap_ms=3000,
        latency_ms=100,
    )
    with pytest.raises(ValueError, match="EXCLUDED_BY_SCREEN"):
        p0.reserve(root, spec | dict(symbol="DUSDT"))
    with pytest.raises(ValueError, match="REQUEST_FOCUS_FIRST"):
        p0.reserve(root, spec)
    assert selection.focus(root, "CUSDT", 1, NOW)["state"] == "REQUESTED"
    with pytest.raises(ValueError, match="WAIT_FOR_FRESH_DEPTH"):
        p0.reserve(root, spec)
    with closing(tape.writer(root)) as db:
        tape.health(db, "public", "RECEIVING", "session")
        tape.health(db, "public:CUSDT", "RECEIVING", "joined")
        row = dict(
            e="depthUpdate",
            s="CUSDT",
            E=NOW,
            T=NOW,
            U=11,
            u=12,
            pu=10,
            b=[["100", "10"]],
            a=[["100.01", "7"]],
        )
        packet = dict(stream="cusdt@depth20@100ms", data=row, _epoch="joined")
        tape.commit(db, "public", "session", [[NOW * p0.MS, 1, packet]])
    assert p0.universe(root, symbol="CUSDT")["entries"][0]["nextAction"] == "PAPER_IOC"
    with pytest.raises(ValueError, match="BELOW_VENUE_MINIMUM"):
        p0.reserve(root, spec | dict(quantity="0.001"))
    p0.reserve(root, spec)
    released = selection.focus(root, "CUSDT", 0, NOW)
    assert released["untilMs"] == spec["exit_ms"] + 6100
    assert released["selected"]["CUSDT"] == "FOCUS"
    assert selection.focus(root, "BUSDT", 2, NOW + 100000)["state"] == "CAPACITY"
    assert selection.focus(root, "BUSDT", 2, NOW + 306100)["state"] == "REQUESTED"
    assert (
        next(tape.scan(root, "CUSDT", "depth20@100ms", NOW * p0.MS, NOW * p0.MS + 1))["epoch"]
        == "joined"
    )
