from __future__ import annotations

import os
from decimal import Decimal as D
from itertools import combinations, product
from uuid import uuid4

import psycopg
import pytest

from ordivon_capital.applications import opportunity_ledger as store
from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research.execution_realism import BookFrame, replay_ioc
from ordivon_capital.research.opportunity import Trip, components, distribution, page
from ordivon_capital.research.opportunity_replay import reconstruct
from ordivon_capital.research.perp_experiment import (
    DAY,
    HOUR_MS,
    UNIVERSE,
    Hypothesis,
    digest,
    evaluate,
)

SYM = UNIVERSE[0]
CUT = 20500 * DAY


def trip(key, a, b, profit=1, symbol=SYM, side=1):
    return Trip(
        str(key), symbol, a, b, D(side), D(100), D(100 + side * profit), D(0), D(0), D(0), "FLAT"
    )


def test_components_against_transitive_closure_all_small_intervals():
    intervals = list(combinations(range(1, 5), 2))
    for chosen in product([False, True], repeat=len(intervals)):
        rows = [trip(i, x, y) for i, (x, y) in enumerate(intervals) if chosen[i]]
        edges = {
            (a.source, b.source)
            for a, b in product(rows, repeat=2)
            if max(a.start_ns, b.start_ns) < min(a.end_ns, b.end_ns)
        }
        for node in rows:
            edges |= {(a, d) for a, b in edges for c, d in edges if b == node.source == c}
        actual = components(rows)
        assert actual == components(rows[::-1])
        assert {
            (a["source"], b["source"]) for g in actual for a, b in product(g["trades"], repeat=2)
        } == edges
        assert sum(D(g["netUSDT"]) for g in actual) == len(rows)
    with pytest.raises(ValueError, match="DUPLICATE_ATTRIBUTION"):
        components([trip("same", 1, 2), trip("same", 2, 3)])


def test_whole_group_filter_and_insufficient_history():
    groups = components(
        [trip("x", 1, 4, 2), trip("y", 3, 5, -1, UNIVERSE[1], -1), trip("z", 5, 6, -3)]
    )
    summary = page(groups, SYM, "LONG", 1, 0)
    assert summary["nextOffset"] == 1 and summary["distribution"]["netUSDT"] == "-2"
    assert summary["distribution"]["expectedShortfall95USDT"] is None
    assert summary["groups"][0]["netUSDT"] == "1"
    assert page(groups, SYM, "SHORT", 5, 0)["distribution"]["groupCount"] == 0
    assert page(groups, UNIVERSE[1], "SHORT", 1, 0)["distribution"]["tradeCount"] == 2
    loss = distribution(components([trip(n, n + 1, n + 2, n - 10) for n in range(20)]))
    assert D(loss["expectedShortfall95USDT"]) == 10
    assert D(loss["quantilesUSDT"]["p50"]) == -1


def candles(start, days):
    def bars():
        for i in range(days * 24):
            t = start + i * HOUR_MS
            price = "102" if i % 24 == 11 else "98" if i % 24 == 17 else "100"
            yield [t, "100", price, [t + 1, "0.0001", "100"] if i % 8 == 0 else None]

    return {s: list(bars()) for s in UNIVERSE}


def test_conserved_realized_and_funding_and_reversed_legs():
    spec = lab.proposal(Hypothesis.REVERT, CUT, "a" * 40)
    panel = candles(CUT, 14)
    record = evaluate(panel, spec["contract"]["configs"], Hypothesis.REVERT, {}, 8, 14)
    groups = reconstruct(spec, panel, record, {}, "t")
    assert any(t["exitReason"] == "REVERSE" for g in groups for t in g["trades"])
    assert any(D(t["fundingUSDT"]) for g in groups for t in g["trades"])
    assert sum(D(g["netUSDT"]) for g in groups) == D(record["candidate"]["netUSDT"])
    record["candidate"]["tradeDigest"] = "forged"
    with pytest.raises(ValueError, match="TRADE_DIGEST_MISMATCH"):
        reconstruct(spec, panel, record, {}, "t")


@pytest.fixture
def connect():
    dsn = os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    with psycopg.connect(dsn) as db:
        db.execute(lab.DDL)
        db.execute(store.DDL)
    return lambda: psycopg.connect(dsn)


def test_reconstruct_idempotent_then_reject_corrupt_pg(monkeypatch, connect):
    monkeypatch.setattr(lab, "now_ms", lambda: CUT + 100)
    monkeypatch.setattr(lab, "capture", candles)
    rev = uuid4().hex + "1" * 8
    with connect() as db:
        head = lab.execute(db, "propose", {"hypothesis": "REVERSAL_24H"}, rev)
        eid = head["experiment"]
        for act in ["FREEZE", "VALIDATE", "TEST"]:
            head = lab.execute(
                db, "advance", dict(experiment=eid, expected=head["receipt"], action=act), rev
            )
        initial = store.sync(db, eid)
    with connect() as db:
        assert store.sync(db, eid) == initial
        assert (
            db.execute(
                "SELECT count(*) FROM public.research_opportunities WHERE experiment=%s", (eid,)
            ).fetchone()[0]
            == 2
        )
        view = store.query(db, eid, limit=1)
        assert view["sourceReceipt"] == head["receipt"]
        assert view["distribution"]["netUSDT"] == head["historicalOOS"]["candidate"]["netUSDT"]
        assert (
            view["distribution"]["groupCount"] == initial["windows"]["historicalOOS"]["groupCount"]
        )
        db.execute(
            "UPDATE public.research_opportunities SET body=body-'groups' WHERE experiment=%s",
            (eid,),
        )
        with pytest.raises(ValueError, match="CORRUPT_OPPORTUNITY_LEDGER"):
            store.query(db, eid)
        db.rollback()
    with connect() as db:
        db.execute(
            "UPDATE public.research_events SET body=body-'data' WHERE experiment=%s AND seq=2",
            (eid,),
        )
        with pytest.raises(ValueError, match="CORRUPT_CHAIN"):
            store.query(db, eid)
        db.rollback()


def simulate(spec, action="CLOSED"):
    t, u = spec["entry_ms"], spec["exit_ms"]
    symbol = spec["symbol"]
    rules = dict(
        symbol=symbol,
        status="TRADING",
        contractType="TRADIFI_PERPETUAL" if symbol in UNIVERSE else "PERPETUAL",
        underlyingType="EQUITY" if symbol in UNIVERSE else "COIN",
        marginAsset="USDT",
        quoteAsset="USDT",
        timeInForce=["IOC"],
        orderTypes=["LIMIT"],
        filters=[
            dict(filterType="LOT_SIZE", minQty="0.01", stepSize="0.01", maxQty="100"),
            dict(filterType="PRICE_FILTER", minPrice="0.01", tickSize="0.01", maxPrice="20000"),
            dict(filterType="MIN_NOTIONAL", notional="5"),
        ],
    )
    frames = [
        BookFrame(symbol, t, t * 1000000, "A", 1, [["99", "1"]], [["100", "1"]]),
        BookFrame(symbol, u, u * 1000000, "A", 2, [["101", "1"]], [["102", "1"]]),
    ]
    if action == "INCOMPLETE":
        frames = []
    r = replay_ioc(
        frames,
        symbol=symbol,
        leg="LONG",
        quantity=spec["quantity"],
        decision_ns=t * 1000000,
        entry_limit=spec["entry_limit"],
        exit_ns=u * 1000000,
        exit_limit=spec["exit_limit"],
        planned_risk_usdt="1",
        rules=rules,
        taker_fee="0.0004",
    )
    assert r["state"] == action, r
    r["tapeDigest"] = digest([t, u, action])
    return r


def test_pg_precommit_no_backdating_pending_recovery_and_unfilled(monkeypatch, connect):
    eid = digest(uuid4().hex)
    spec = dict(
        experiment=eid,
        symbol=SYM,
        side="LONG",
        quantity="0.10",
        entry_ms=CUT,
        exit_ms=CUT + 1000,
        entry_limit="100",
        exit_limit="101",
        planned_risk_usdt="1",
    )
    now = CUT
    monkeypatch.setattr(store, "_clock", lambda db: now)
    with connect() as db:
        with pytest.raises(ValueError, match="PAST_DECISION"):
            store.register(db, **spec)
        now = CUT - 100
        initial = store.register(db, **spec)
        empty = store.query(db, eid)
        assert empty["window"] == "executionPaper" and empty["unresolved"] == 1
        assert empty["distribution"]["netUSDT"] is None
        with pytest.raises(ValueError, match="UNKNOWN_EXECUTION_EXPERIMENT"):
            store.query(db, digest("not-an-experiment"), "executionPaper")
        oid = initial["opportunity"]
        with pytest.raises(ValueError, match="REGISTRATION_CONFLICT"):
            store.register(db, **{**spec, "quantity": "2"})
        with pytest.raises(ValueError, match="WAIT_FOR_EXIT_WINDOW"):
            store.settle(db, oid, simulate)
        others = []
        for i, (a, b) in enumerate([("99", "101"), ("100", "102")], start=1):
            row = store.register(
                db,
                **{
                    **spec,
                    "entry_ms": CUT + i,
                    "exit_ms": CUT + 1000 + i,
                    "entry_limit": a,
                    "exit_limit": b,
                },
            )
            others.append(row["opportunity"])
        assert oid not in store.pending(db, CUT + 5999)
        assert oid in store.pending(db, CUT + 6000)
        assert initial["readyMs"] == CUT + 6000
        now = CUT + 5999
        with pytest.raises(ValueError, match="WAIT_FOR_EXIT_WINDOW"):
            store.settle(db, oid, lambda _: pytest.fail("early tape was read"))
        now = CUT + 6000

    now = CUT + 10000
    with connect() as db:
        assert store.register(db, **spec) == initial

        def forged(plan):
            return {**simulate(plan), "netUSDT": "1000"}

        with pytest.raises(ValueError, match="IOC_CASH_MISMATCH"):
            store.settle(db, oid, forged)
        wait = store.settle(db, oid, lambda p: simulate(p, "INCOMPLETE"))
        assert store.settle(db, oid, lambda p: simulate(p, "INCOMPLETE")) == wait
        assert oid not in store.pending(db, now)
        assert oid in store.pending(db, now + 30000)
        assert oid not in store.pending(db, now + 310000)
    with connect() as db:
        assert store.inspect_registration(db, oid) == wait
        receipt = store.settle(db, oid, simulate)
        assert receipt["previous"] == wait["receipt"]
        assert store.settle(db, oid, lambda p: pytest.fail("duplicate effect")) == receipt
        store.settle(db, others[0], lambda p: simulate(p, "NO_ENTRY"))
        store.settle(db, others[1], lambda p: simulate(p, "OPEN"))
    with connect() as db:
        view = store.query(db, eid, "executionPaper")
        assert store.query(db, eid) == view
        assert view["executionCounts"] == {"OPEN": 1, "CLOSED": 1, "NO_ENTRY": 1}
        assert view["unresolved"] == 1 and not view["fundingIncluded"]
        assert view["distribution"]["groupCount"] == 1
        assert D(view["distribution"]["netUSDT"]) == D("0.09196")
        assert store.list_registrations(db, eid, limit=1)["nextOffset"] == 1
        db.execute(
            "UPDATE public.research_ioc_events SET body=body-'state' WHERE opportunity=%s AND seq=0",
            (oid,),
        )
        with pytest.raises(ValueError, match="CORRUPT_IOC_RECEIPT"):
            store.inspect_registration(db, oid)
        db.rollback()


def test_parallel_settlement_executes_reader_once(monkeypatch, connect):
    from concurrent.futures import ThreadPoolExecutor

    eid = digest(uuid4().hex)
    now = CUT - 1
    monkeypatch.setattr(store, "_clock", lambda db: now)
    with connect() as db:
        oid = store.register(db, eid, SYM, "LONG", "0.1", CUT, CUT + 1000, "100", "101", "1")[
            "opportunity"
        ]
    calls = []
    now = CUT + 6000

    def reader(spec):
        calls.append(oid)
        return simulate(spec)

    def settle(_):
        with connect() as db:
            return store.settle(db, oid, reader)["receipt"]

    with ThreadPoolExecutor(max_workers=4) as workers:
        assert len(set(workers.map(settle, range(4)))) == 1
    assert calls == [oid]


def test_successive_forward_windows_replace_scope_without_duplication(monkeypatch, connect):
    def declining(start, days):
        panel = candles(start, days)
        for bars in panel.values():
            for r in bars:
                n = (r[0] - CUT) // HOUR_MS
                r[1] = str(D("50") - D(n) / 100)
                r[2] = str(D(r[1]) - D("0.01"))
                if r[3]:
                    r[3][1:] = ["0", r[1]]
        return panel

    at = CUT + 100
    monkeypatch.setattr(lab, "now_ms", lambda: at)
    monkeypatch.setattr(lab, "capture", declining)
    rev = uuid4().hex + "0" * 8
    with connect() as db:
        head = lab.execute(db, "propose", dict(hypothesis=Hypothesis.CURRENT), rev)
        eid = head["experiment"]

        def step(act):
            return lab.execute(
                db, "advance", dict(experiment=eid, expected=head["receipt"], action=act), rev
            )

        for act in ("FREEZE", "VALIDATE", "TEST", "ADMIT_PAPER"):
            head = step(act)
        assert head["phase"] == "PAPER"
        base = store.sync(db, eid)["windows"]
        with pytest.raises(ValueError, match="UNAVAILABLE_WINDOW"):
            store.query(db, eid, "forwardPaper")
        for days in [1, 2]:
            at = CUT + (days + 1) * DAY
            head = step("OBSERVE_PAPER")
            with pytest.raises(ValueError, match="SYNC_OPPORTUNITIES_REQUIRED"):
                store.query(db, eid, "forwardPaper")
            current = store.sync(db, eid)["windows"]
            assert current["historicalOOS"] == base["historicalOOS"]
            assert current["validation"] == base["validation"]
            view = store.query(db, eid, "forwardPaper")
            assert view["sourceReceipt"] == head["receipt"]
            assert D(view["distribution"]["netUSDT"]) == D(
                head["forwardPaper"]["candidate"]["netUSDT"]
            )
        assert (
            db.execute(
                "SELECT count(*) FROM public.research_opportunities WHERE experiment=%s", (eid,)
            ).fetchone()[0]
            == 4
        )


def test_contiguous_deletion_stress_preserves_chronological_dependence():
    from ordivon_capital.research.opportunity import deletion_stress

    for values, expected in [([4, 4, -3, -3], True), ([4, -3, 4, -3], False)]:
        groups = [dict(netUSDT=str(v), startNs=i + 1) for i, v in enumerate(values)]
        row = deletion_stress(groups)[1]
        assert row["windows"] == 3 and row["omitGroups"] == 2
        assert row["spansZero"] is expected
        assert row["mostInfluentialStartNs"] == 1


def test_dynamic_paper_precommit_and_group_filter_survive_reopen(monkeypatch, connect):
    eid = digest(uuid4().hex)
    now = CUT - 100
    monkeypatch.setattr(store, "_clock", lambda db: now)
    symbols = ["BTCUSDT", "龙虾USDT", SYM]
    with connect() as db:
        oids = [
            store.register(db, eid, s, "LONG", "0.1", CUT, CUT + 1000, "100", "101", "1")[
                "opportunity"
            ]
            for s in symbols
        ]
        with pytest.raises(ValueError):
            store.register(db, eid, "X/USDT", "LONG", "0.1", CUT, CUT + 1000, "100", "101", "1")
    now = CUT + 6000
    with connect() as db:
        for oid in oids:
            assert store.settle(db, oid, simulate)["state"] == "CLOSED"
    with connect() as db:
        view = store.query(db, eid, symbol="龙虾USDT")
        assert view["executionCounts"] == {"CLOSED": 3}
        assert view["groups"][0]["symbols"] == sorted(symbols)
        assert view["distribution"]["groupCount"] == 1
        assert D(view["distribution"]["netUSDT"]) == 3 * D("0.09196")
        assert store.query(db, eid, symbol="ETHUSDT")["distribution"]["netUSDT"] is None
