import os
from uuid import uuid4

import psycopg
import pytest

from ordivon_capital.applications import flow_loop as loop
from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.research.flow_lifecycle import advance, validate


def test_recovery_and_permissions():
    known = (True, True, True, False, False, True)
    for pg, capture in [(False, True), (True, False), (False, False)]:
        assert advance(*known, True, True, pg, capture).name == "DENIED"
    assert advance(*known, False, True, True, True).name == "REFRESH"
    assert advance(*known, True, False, True, True).name == "SAMPLE"
    assert advance(*known, True, True, True, True).name == "REGISTER"
    assert advance(True, True, True, True, True, True, True, True, True, True).name == "RECOVER"
    with pytest.raises(ValueError):
        advance(1, *[True] * 9)
    for patch in (
        {"intervalSec": True},
        {"cycles": 0},
        {"latencyMs": 40000},
        {"depthFraction": "0"},
        {"side": "LONG"},
        {"fundingIncluded": True},
    ):
        with pytest.raises(ValueError):
            validate(patch)


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
def test_pg_journal_cas_and_restart(tmp_path, monkeypatch):
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    rev = uuid4().hex + "0" * 8
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)

        def get(**q):
            return loop.query(db, tmp_path, q, rev)

        effects = ["PUBLIC_CAPTURE", "RESEARCH_PG"]
        first = get()
        assert first["step"] == "DENIED"
        assert first["call"] is None and first["missingEffects"] == effects
        call = get(allowedEffects=effects)["call"]["args"]
        with pytest.raises(ValueError):
            loop.apply(db, tmp_path, call | dict(allowedEffects=["RESEARCH_PG"]), rev)
        with pytest.raises(ValueError):
            loop.apply(db, tmp_path, call | dict(config=call["config"] | dict(cycles=10)), rev)
        res = loop.apply(db, tmp_path, call, rev)
        assert res["cycles"] == 1 and res["last"]["action"] == "REFRESH"
        assert loop.apply(db, tmp_path, call, rev)["cycles"] == 1
        eid = res["experiment"]
        pause = get(experiment=eid, goal="PAUSE", allowedEffects=["RESEARCH_PG"])["call"]["args"]
        loop.apply(db, tmp_path, pause, rev)
        assert loop.tick(db, tmp_path, eid, rev) == "PAUSED"
        assert get(experiment=eid)["state"] == "PAUSED"
    with psycopg.connect(dsn, autocommit=True) as db:
        assert get(experiment=eid)["cycles"] == 1
        resume = get(experiment=eid, goal="RESUME", allowedEffects=effects)["call"]["args"]
        loop.apply(db, tmp_path, resume, rev)
        with pytest.raises(ValueError, match="STALE"):
            loop.apply(db, tmp_path, pause, rev)
        assert loop.tick(db, tmp_path, eid, "e" * 40) == "VERSION"
        assert get(experiment=eid)["state"] == "WAIT"


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
@pytest.mark.parametrize("crash", ["NONE", "BEFORE", "AFTER"])
def test_continuous_book_recovery(tmp_path, monkeypatch, crash):
    import time

    from flow_market import deliver, prepare

    from ordivon_capital.applications import finance_p0 as p0
    from ordivon_capital.markets import usdm_tape as tape

    now = [1790000000000]
    monkeypatch.setattr(p0, "owner_running", lambda _: True)
    monkeypatch.setattr(tape, "capacity", lambda _: True)
    monkeypatch.setattr(ledger, "_clock", lambda _: now[0])
    monkeypatch.setattr(time, "time_ns", lambda: now[0] * 1000000)
    rev = uuid4().hex + "2" * 8
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    prepare(tmp_path, now[0])
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        q = dict(
            config={"cycles": 2, "probeRoutes": ["TAKER"]},
            allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"],
        )
        get = lambda q: loop.query(db, tmp_path, q, rev)
        proposal = get(q)
        assert proposal["market"]["ranked"]
        eid = proposal["experiment"]
        params = proposal["call"]["args"]
        if crash == "NONE":
            loop.apply(db, tmp_path, params, rev)
        else:
            with monkeypatch.context() as m:
                register = p0.register

                def fail(*a, **kw):
                    if crash == "AFTER":
                        register(*a, **kw)
                    raise RuntimeError("CUT")

                m.setattr(p0, "register", fail)
                with pytest.raises(RuntimeError, match="CUT"):
                    loop.apply(db, tmp_path, params, rev)

    def settle(state):
        spec = state["last"]["plan"]
        deliver(tmp_path, spec)
        now[0] = spec["exit_ms"] + 8000
        ledger.settle(db, state["last"]["opportunity"], lambda p: p0.replay(p, tmp_path))

    with psycopg.connect(dsn, autocommit=True) as db:
        head = loop.apply(db, tmp_path, params, rev)
        assert head["cycles"] == 1
        spec = head["last"]["plan"]
        with pytest.raises(ValueError, match="FLOW_BINDING_REQUIRED"):
            p0.register(db, tmp_path, **(spec | dict(entry_ms=spec["entry_ms"] + 1)))
        if crash == "BEFORE":
            assert head["unregistered"] == 1 and head["outcomes"] == {}
            deliver(tmp_path, head["last"]["adaptive"]["trials"][-1]["plan"])
        else:
            assert head["state"] == "RECOVER" and loop.tick(db, tmp_path, eid, rev) == "RECOVER"
            settle(head)
        now[0] = head["nextMs"]
        prepare(tmp_path, now[0])
        assert loop.tick(db, tmp_path, eid, rev) == "REGISTER"
        settle(get(head["resume"]["args"]["query"]))
        assert loop.tick(db, tmp_path, eid, rev) == "RECOVER"
        now[0] += 15000
        assert loop.tick(db, tmp_path, eid, rev) == "COMPLETE"
        done = get(head["resume"]["args"]["query"])
        trades = 1 if crash == "BEFORE" else 2
        assert done["outcomes"] == {"CLOSED": trades}
        latest = get(done["historyEntry"]["args"]["query"])["history"]
        assert (
            latest["round"] == done["last"]
            and latest["registered"]["args"]["opportunity"] == done["last"]["opportunity"]
        )
        first = get(latest["previous"]["args"]["query"])["history"]
        assert first["round"] == head["last"] and first["previous"] is None
        assert (first["registered"] is None) == (crash == "BEFORE")
        assert first["decisionReceipt"] != latest["decisionReceipt"]
        with pytest.raises(ValueError, match="UNKNOWN_ROUND"):
            get(dict(goal="RECOVER", experiment=eid, ordinal=3))
        assert done["credibility"]["sampleCount"] == (0 if crash == "BEFORE" else trades)
        assert done["executionLedger"]["fillCount"] == trades * 2
        assert done["evidenceComplete"] == (crash != "BEFORE")
        assert not done["submissionAllowed"]
        assert done["strategyCredibility"]["sampleCount"] == 0 and done["learning"]["modes"] == {
            "PROBE": 2
        }


def test_cadence_does_not_drift_or_catch_up():
    assert loop.next_slot(10000, 10900, 60) == 70000
    assert loop.next_slot(10000, 192000, 60) == 250000
    assert loop.next_slot(10000, 190000, 60) == 250000


def test_missing_loss_cannot_turn_into_a_winner(monkeypatch):
    monkeypatch.setattr(ledger, "evidence_trip", lambda *a: None)
    plans = {str(i): None for i in range(60)}
    heads = [
        dict(
            opportunity=str(i),
            state="CLOSED",
            spec=dict(
                entry_ms=1 + 60000 * i,
                exit_ms=2000 + 60000 * i,
                latency_ms=0,
                max_gap_ms=10,
                planned_risk_usdt="1",
            ),
            evidence=dict(
                netUSDT="1.10" if i % 5 else "-0.1",
                feesUSDT="0.1",
                spreadUSDT="0",
                impactUSDT="0",
                timingUSDT="0",
            ),
        )
        for i in range(60)
        if i != 3
    ]
    proof = loop.evidence(heads, 1, loop.cred.DEFAULT, plans)
    assert proof["sampleCount"] == 3 and proof["state"] == "INSUFFICIENT"


def test_sweep_uses_the_same_clock_as_settlement(monkeypatch):
    from unittest.mock import Mock

    from ordivon_capital.applications import finance_p0 as p0

    db = Mock()
    db.execute.return_value.fetchall.return_value = []
    seen = []
    monkeypatch.setattr(ledger, "_clock", lambda db: 1000)
    monkeypatch.setattr(ledger, "pending", lambda db, now: seen.append(now) or [])
    monkeypatch.setattr(p0.claims, "reconcile_pending", lambda *a: [])
    monkeypatch.setattr(loop, "scheduled", lambda *a: [])
    assert p0.sweep(db)["ok"] and seen == [1000]


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
def test_crossing_label_deadline_cannot_commit_a_round_over_a_gap(tmp_path, monkeypatch):
    import time
    from unittest.mock import patch

    from flow_market import deliver, prepare

    from ordivon_capital.applications import finance_p0 as p0
    from ordivon_capital.markets import usdm_tape as tape

    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    rev = uuid4().hex + "a" * 8
    now = 1790000000000
    monkeypatch.setattr(p0, "owner_running", lambda _: True)
    monkeypatch.setattr(tape, "capacity", lambda _: True)
    monkeypatch.setattr(ledger, "_clock", lambda _: now)
    monkeypatch.setattr(time, "time_ns", lambda: now * 1000000)
    prepare(tmp_path, now)
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        query = dict(
            config=dict(intervalSec=1, cycles=2, probeRoutes=["MAKER"]),
            allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"],
        )
        args = loop.query(db, tmp_path, query, rev)["call"]["args"]
        first = loop.apply(db, tmp_path, args, rev)
        assert first["last"]["action"] == "QUEUE"
        eid = first["experiment"]
        deliver(tmp_path, first["last"]["adaptive"]["trials"][-1]["plan"])
        now = first["nextMs"]
        assert now == first["learning"]["readyMs"]
        prepare(tmp_path, now)
        with patch.object(ledger, "_clock", side_effect=[now - 1] + [now] * 50):
            result = loop.tick(db, tmp_path, eid, rev)
        after = loop.query(db, tmp_path, first["resume"]["args"]["query"], rev)
        assert (result, after["cycles"], after["learning"]["pending"]) == ("RECOVER", 1, 1)
        assert after["schedule"]["readyMs"] == now
        assert "SHADOW_REPLAY" in after["schedule"]["reasons"]
        assert not after["researchComplete"]

    with psycopg.connect(dsn, autocommit=True) as db:
        assert loop.tick(db, tmp_path, eid, rev) == "SAMPLE"
        replay = loop.query(db, tmp_path, first["historyEntry"]["args"]["query"], rev)
        assert replay["history"]["labels"]["decisionReceipt"] == first["receipt"]
        assert replay["cycles"] == 2 and replay["learning"]["pending"] == 0
        # Re-preparing the book at the deadline breaks the synthetic depth epoch.
        # Its unresolved queue is not evidence of a finished study.
        assert replay["queueLedger"]["unresolved"] == 1
        assert not replay["researchComplete"]
        assert loop.tick(db, tmp_path, eid, rev) == "COMPLETE"
        pause = dict(goal="PAUSE", experiment=eid, allowedEffects=["RESEARCH_PG"])
        assert loop.query(db, tmp_path, pause, rev)["call"]["args"]["action"] == "PAUSE"
        assert loop.tick(db, tmp_path, eid, rev) == "COMPLETE"

        # Recreate a legacy gap where the second round still names the empty prefix.
        with db.transaction(force_rollback=True):
            run = loop.store.load(db, eid)
            db.execute("DELETE FROM public.research_flow_labels WHERE experiment=%s", (eid,))
            run.panels[2][1]["historyRoot"] = run.panels[1][1]["historyRoot"]
            with pytest.raises(ValueError, match="FLOW_LABEL_REWRITE"):
                loop.learning.read(db, run)


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
@pytest.mark.parametrize("cycles", [1, 2])
def test_discovery_and_refresh_are_not_completed_research(tmp_path, cycles):
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    rev = uuid4().hex + "b" * 8
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        query = dict(config=dict(cycles=cycles), allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"])
        discovery = loop.query(db, tmp_path, query, rev)
        started = loop.apply(db, tmp_path, discovery["call"]["args"], rev)
        assert started["last"]["action"] == "REFRESH" and started["cycles"] == 1
        assert (discovery["researchComplete"], started["researchComplete"]) == (False, False)
