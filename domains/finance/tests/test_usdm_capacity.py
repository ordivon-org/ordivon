from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from itertools import product

import pytest
from test_usdm_universe import BASE, NOW, book, instrument, ticker

from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.usdm_universe import screen

A, B, C, D = NAMES = ("AUSDT", "BUSDT", "CUSDT", "DUSDT")


def snapshot(at, missing=()):
    symbols = [s for s in NAMES if s not in missing]
    return screen(
        [instrument(s) for s in symbols],
        [ticker(s, closeTime=at) for s in symbols],
        [book(s, time=at) for s in symbols],
        at,
        replace(BASE, slots=2, continuity=[A]),
    )


@pytest.fixture
def archive(tmp_path):
    with closing(tape.writer(tmp_path)) as db:
        db.executescript(selection.DDL)
        selection.publish(db, NOW * 10**6, *snapshot(NOW))
        yield db, tmp_path


def test_temporary_vacancy_accepts_ranked_data_but_cannot_be_promised(archive):
    db, root = archive
    assert selection.focus(root, B, 30, NOW)["state"] == "REQUESTED"
    for i, absent in enumerate(([A], [B], []), start=1):
        ts = NOW + i
        view, records = snapshot(ts, absent)
        selection.publish(db, ts * 10**6, view, records)
        denied = selection.focus(root, C, 1, ts)
        assert denied["state"] == "CAPACITY"
        assert denied["reasons"] == ["FOCUS_CAPACITY"]
        assert denied["untilMs"] is None
        if absent:
            assert denied["selected"][C] == "RANKED"
        else:
            assert denied["selected"] == {A: "CONTINUITY", B: "FOCUS"}
    assert selection.can_reserve(view, selection.leases(db, ts), B, ts)
    assert selection.focus(root, B, 60, ts)["untilMs"] == ts + 3_600_000
    end = ts + 3_600_000
    selection.publish(db, end * 10**6, *snapshot(end))
    assert selection.focus(root, C, 1, end)["state"] == "REQUESTED"


def test_old_overload_preserves_experiments_and_release_remains_available(archive):
    db, root = archive
    with db:
        db.executemany("INSERT INTO focus VALUES(?,?)", [(B, NOW + 1000), (D, NOW + 1000)])
        db.executemany("INSERT INTO holds VALUES(?,?)", [(B, NOW + 10), (C, NOW + 20)])
    before = selection.latest(db, NOW)
    untouched = deepcopy(before)
    assert selection.active(db, before, NOW) == {B: "FOCUS", C: "FOCUS"}
    assert before == untouched
    assert selection.focus(root, D, 5, NOW)["state"] == "CAPACITY"
    release = selection.focus(root, B, 0, NOW)
    assert release["state"] == "RELEASED" and release["untilMs"] == NOW + 10
    assert release["selected"] == {B: "FOCUS", C: "FOCUS"}
    with closing(tape.reader(root)) as reopened:
        assert selection.active(reopened, before, NOW + 10) == {A: "CONTINUITY", C: "FOCUS"}
        assert selection.active(reopened, before, NOW + 20) == {A: "CONTINUITY", D: "FOCUS"}
    assert selection.focus(root, D, 0, NOW + 21)["state"] == "RELEASED"
    assert selection.focus(root, C, 1, NOW + 22)["state"] == "REQUESTED"


def test_drop_optional_subscription_with_stale_or_missing_listing(archive):
    db, root = archive
    assert selection.focus(root, B, 30, NOW)["state"] == "REQUESTED"
    selection.publish(db, (NOW + 1) * 10**6, *snapshot(NOW + 1, [B]))
    stale = NOW + 1 + BASE.maxAgeSec * 1000
    with pytest.raises(ValueError, match="SCREEN_UNAVAILABLE"):
        selection.focus(root, C, 1, stale)
    assert selection.focus(root, B, 0, stale)["state"] == "RELEASED"
    assert B not in selection.leases(db, stale)


def test_every_reappearance_and_expiry_respects_capacity_and_preserves_active_holds(archive):
    db, _ = archive
    for i, row in enumerate((D, B, C)):
        with db:
            db.execute("INSERT INTO holds VALUES(?,?)", (row, NOW + 3 - i))
    for mask in product((True, False), repeat=len(NAMES)):
        if not any(mask):
            continue
        missing = {s for s, ok in zip(NAMES, mask) if not ok}
        view, _ = snapshot(NOW, missing)
        for now in range(NOW, NOW + 4):
            active = selection.active(db, view, now)
            assert len(active) <= 2 and missing.isdisjoint(active)
            due = [
                s for i, s in enumerate((C, B, D), start=1) if s not in missing and now < NOW + i
            ]
            assert set(due[:2]) <= set(active)
            for s in NAMES:
                expected = (
                    len({A, s} | {h for i, h in enumerate((C, B, D), start=1) if now < NOW + i})
                    <= 2
                )
                assert (
                    selection.can_reserve(view, {C: NOW + 1, B: NOW + 2, D: NOW + 3}, s, now)
                    is expected
                )
