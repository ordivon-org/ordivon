import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from decimal import Decimal as D
from uuid import uuid4

import flow_market
import psycopg
import pytest
from flow_market import SYMBOL, deliver, prepare
from test_usdm_universe import NOW, instrument

from ordivon_capital.applications import flow_exit as app
from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.research import flow_exit as exit
from ordivon_capital.research.execution_realism import replay_ioc
from ordivon_capital.research.opportunity_execution import evidence_trip, plan
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.registration_protocol import identity

MS = 1_000_000
SYM = "ATUSDT"


def book(ms, uid, symbol=SYM, **patch):
    return (
        dict(
            symbol=symbol,
            received_ns=ms * MS,
            event_ms=ms - 10,
            epoch="e",
            update_id=uid,
            previous_update_id=uid - 1,
            bids=[["100", "26"]],
            asks=[["101", "26"]],
        )
        | patch
    )


def source(side="LONG", symbol=SYM, incomplete=False, quantity="76"):
    eid = uuid4().hex * 2
    terms = ("101", "110") if side == "LONG" else ("100", "90")
    s = plan(eid, symbol, side, quantity, NOW - 7000, NOW - 6000, *terms, "1", 0, "1", 2000)
    entry = book(
        s["entry_ms"],
        1,
        symbol,
        bids=[["100", "100"]],
        asks=[["101", "0.01" if incomplete else "100"]],
    )
    rows = [entry]
    if not incomplete:
        rows.append(book(s["exit_ms"], 2, symbol))
    r = replay_ioc(
        rows,
        symbol=symbol,
        leg=side,
        quantity=quantity,
        decision_ns=s["entry_ms"] * MS,
        exit_ns=s["exit_ms"] * MS,
        entry_limit=terms[0],
        exit_limit=terms[1],
        planned_risk_usdt="1",
        rules=instrument(symbol),
        taker_fee="0.0005",
    ) | dict(tapeDigest=digest(rows))
    evidence_trip(identity(s), s, r)
    return dict(
        opportunity=identity(s),
        experiment=eid,
        receipt=digest(r),
        spec=s,
        evidence=r,
        state=r["state"],
        settledMs=NOW - 100,
    )


def contract():
    return dict(
        digest="c" * 64,
        receivedNs=NOW * MS,
        feeObservedMs=NOW,
        instrument=instrument(SYM),
        takerFee="0.0005",
    )


def attempt(h, events, at, size="26", fault=None):
    before = exit.project(h, events, at)
    registration = exit.propose(h, before, at, contract())
    events.append(registration)
    wait = exit.project(h, events, at)
    assert wait["state"] == "WAIT" and wait["call"] is None
    now = wait["readyMs"]
    due = exit.project(h, events, now)
    t = due["plan"]["decisionMs"]
    rows = [book(t, 10), book(t + 100, 11, bids=[["100", size]], asks=[["101", size]])]
    if fault:
        fault(rows)
    events.append(exit.complete(due, now, rows, contract()))
    return exit.project(h, events, now)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_immutable_fifo_partial_remaining_fee_recovery(side):
    h = source(side)
    original = deepcopy(h)
    events = []
    partial = attempt(h, events, NOW)
    assert partial["remaining"] == "50" and partial["lastLeg"]["status"] == "PARTIAL"
    assert D(partial["syntheticCashFlowUSDT"]) + D(partial["signedBasisUSDT"]) == D(
        partial["realizedNetUSDT"]
    )
    after = attempt(h, events, NOW + 40000, "70")
    assert after == exit.project(h, deepcopy(events), NOW + 90000)
    assert after["remaining"] == "0" and after["state"] == "COMPENSATED"
    assert after["signedBasisUSDT"] == "0" and after["call"] is None
    assert after["original"]["standing"] == "OPEN" and h == original
    assert after["feesUSDT"] == "7.638" and after["realizedNetUSDT"] == "-83.638"
    assert after["lastLeg"]["requested"] == "50" and after["financialWrites"] is False
    assert after["fundingIncluded"] is False
    with pytest.raises(ValueError):
        exit.propose(h, after, NOW + 90001, contract())


def test_waits_for_final_source_and_reduce_only_below_minimum():
    h = source(quantity="0.1", incomplete=True)
    assert h["state"] == "INCOMPLETE"
    blocked = exit.project(h, [], NOW)
    assert blocked["state"] == "BLOCKED" and blocked["call"] is None
    after = attempt(h, [], NOW + 320000)
    assert after["original"]["standing"] == "INCOMPLETE" and after["state"] == "COMPENSATED"


@pytest.mark.parametrize(
    "fault",
    [
        lambda rows: rows.clear(),
        lambda rows: rows[-1].update(epoch="b"),
        lambda rows: rows[-1].update(previous_update_id=1),
        lambda rows: rows[0].update(received_ns=(NOW - 500) * MS, event_ms=NOW - 600),
        lambda rows: rows[-1].update(symbol="BADUSDT"),
    ],
)
def test_missing_or_old_tape_never_converts_to_a_fill(fault):
    h = source()
    after = attempt(h, [], NOW, fault=fault)
    assert after["remaining"] == "76" and after["lastLeg"] is None
    assert after["state"] == "READY" and after["reasons"] and after["feesUSDT"] == "3.838"


@pytest.mark.parametrize(
    "key,bad",
    [
        ("side", "BUY"),
        ("requested", "77"),
        ("filled", "77"),
        ("feeUSDT", "0"),
        ("notionalUSDT", "1"),
        ("receivedNs", NOW * MS),
    ],
)
def test_rehashed_forgery_fails_economic_replay(key, bad):
    h = source()
    events = []
    attempt(h, events, NOW)
    altered = events[-1]
    altered["leg"][key] = bad
    altered.pop("receipt")
    altered["receipt"] = digest(altered)
    with pytest.raises(ValueError):
        exit.project(h, events, NOW + 50000)


def test_wrong_source_receipt_replayed_events_and_early_settlement_rejected():
    h = source()
    events = []
    attempt(h, events, NOW)
    for altered in [events[1:], events + events, events[::-1]]:
        with pytest.raises(ValueError):
            exit.project(h, altered, NOW + 40000)
    with pytest.raises(ValueError):
        exit.project(h | dict(receipt="b" * 64), events, NOW + 40000)
    with pytest.raises(ValueError):
        exit.complete(exit.project(h, events[:1], NOW), NOW, [], contract())


@pytest.mark.parametrize("sym", [SYMBOL, SYM])
def test_pg_round_trip_after_restart(tmp_path, monkeypatch, sym):
    dsn = os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    if sym == SYM:
        monkeypatch.setattr(flow_market, "SYMBOL", sym)
        book_fn = flow_market.book

        def thin(s, **k):
            return book_fn(s, **(k | dict(bidQty="0.001", askQty="0.001")))

        monkeypatch.setattr(flow_market, "book", thin)
    prepare(tmp_path, NOW)
    if sym == SYM:
        with closing(app.tape.reader(tmp_path)) as market:
            row = app.selection.latest(market, NOW)["products"][0]
            assert not row["eligible"] and "THIN_BOOK" in row["reasons"] and row["productValid"]
    h = source(symbol=sym)
    s = h["spec"]
    clock = [NOW - 8000]
    monkeypatch.setattr(ledger, "_clock", lambda _: clock[0])

    def run(q):
        with psycopg.connect(dsn, autocommit=True) as db:
            return app.execute(db, tmp_path, q)

    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        db.execute(app.DDL)
        ledger.register(db, **s)
        clock[0] = NOW
        original = ledger.settle(db, h["opportunity"], lambda _: h["evidence"])
    query = dict(experiment=s["experiment"])
    ready = run(query)
    assert ready["state"] == "READY" and ready["original"]["receipt"] == original["receipt"]
    with psycopg.connect(dsn) as db:
        db.execute("SET TRANSACTION READ ONLY")
        assert app.execute(db, tmp_path, query) == ready
        blocked = app.execute(db, tmp_path / "missing", query)
        assert blocked["state"] == "BLOCKED" and blocked["call"] is None and blocked["reasons"]
    commit = ready["call"]["args"]
    for patch in [
        dict(allowedEffects=[]),
        dict(expected="d" * 64),
        dict(quantity="77"),
        dict(allowedEffects=["LIVE"]),
    ]:
        with pytest.raises(ValueError):
            run(commit | patch)
    with ThreadPoolExecutor(2) as pool:
        writes = [pool.submit(run, commit) for _ in (1, 2)]
        denied = [f for f in writes if type(f.exception()) is ValueError]
        assert len(denied) == 1
        wait = next(f.result() for f in writes if f not in denied)
    with closing(app.tape.reader(tmp_path)) as market:
        assert app.selection.leases(market, NOW)[sym] >= wait["readyMs"]
    assert wait == run(wait["resume"]["args"])
    with pytest.raises(ValueError):
        run(commit)
    deliver(
        tmp_path,
        dict(
            symbol=sym,
            entry_ms=wait["plan"]["decisionMs"],
            exit_ms=wait["plan"]["decisionMs"],
            latency_ms=wait["plan"]["latencyMs"] + 100,
        ),
    )
    clock[0] = wait["readyMs"]
    due = run(query)
    assert due["state"] == "DUE"
    done = run(due["call"]["args"])
    assert done["state"] == "COMPENSATED" and done == run(query)
    with pytest.raises(ValueError):
        run(due["call"]["args"])
    with psycopg.connect(dsn, autocommit=True) as db:
        assert ledger.inspect_registration(db, h["opportunity"]) == original


def test_no_decision_book_with_future_exchange_event():
    report = attempt(
        source(),
        [],
        NOW,
        fault=lambda rows: rows[0].update(event_ms=rows[0]["received_ns"] // MS + 1),
    )
    assert report["lastLeg"] is None and report["remaining"] == "76"


def test_recovery_rejects_bool_as_sequence_even_if_dict_equality_would_pass():
    h = source()
    events = []
    attempt(h, events, NOW)
    events[1]["sequence"] = True
    with pytest.raises(ValueError):
        exit.project(h, events, NOW + 50000)


def test_listing_expires_before_planned_decision():
    h = source()
    near_expiry = contract()
    near_expiry["instrument"]["deliveryDate"] = NOW + 1
    with pytest.raises(ValueError):
        exit.propose(h, exit.project(h, [], NOW), NOW, near_expiry)
