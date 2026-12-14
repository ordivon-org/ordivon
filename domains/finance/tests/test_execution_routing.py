import os
import time
from contextlib import closing
from decimal import Decimal as D
from uuid import uuid4

import psycopg
import pytest
from test_flow_window import END, MS, START, SYMBOL, raw

from ordivon_capital.applications import (
    finance_p0 as p0,
)
from ordivon_capital.applications import (
    flow_loop as loop,
)
from ordivon_capital.applications import (
    opportunity_ledger as ledger,
)
from ordivon_capital.markets import flow_window as fw
from ordivon_capital.markets import usdm_tape as tape


@pytest.mark.parametrize("fault", ["NONE", "EPOCH", "TRADE", "AGG", "TIME", "BOOK", "MISSING"])
def test_sparse_proof(tmp_path, fault):
    from hashlib import sha256

    depth = fault == "BOOK"
    rows = list(raw(depth))
    if fault == "EPOCH":
        rows[2][-1]["_epoch"] = "b"
    if fault == "TRADE":
        rows[2][-1]["data"]["f"] += 1
    if fault == "AGG":
        rows[2][-1]["data"]["a"] += 1
    if fault == "TIME":
        rows[2][-1]["data"]["T"] += 500
    if fault == "MISSING":
        rows[2][-1]["data"].pop("l")
    with closing(tape.writer(tmp_path)) as db:
        tape.commit(db, "public" if depth else "market", "a", rows)

    def read():
        return list(
            fw._events(
                tmp_path,
                SYMBOL,
                fw.DEPTH if depth else fw.AGG,
                START * MS,
                END * MS,
                400 * MS,
                sha256(),
            )
        )

    if fault == "NONE":
        assert [t["update_id"] for t in read()] == [1, 2, 3]
    else:
        with pytest.raises(ValueError):
            read()


def test_route_and_cadence():
    from ordivon_capital.research.execution_routing import route
    from ordivon_capital.research.flow_contract import normalize

    assert normalize({"intervalSec": 10})["intervalSec"] == 10
    assert route(True, True, True, True, True, True, True, False, False).name == "MAKER"
    assert route(True, True, True, True, False, False, False, False, True).name == "MAKER"
    assert not route(True, True, False, True, True, True, False, False, False)
    assert not route(True, True, True, True, False, True, True, True, True)
    assert not route(True, True, True, True, True, True, True, True, False)
    for routes in [[], ["LIVE"], [True], ["TAKER", "AUTO"]]:
        with pytest.raises(ValueError):
            normalize({"probeRoutes": routes})


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
@pytest.mark.parametrize(
    "agg,outcome", [("ALL", "FILLED"), ("NONE", "NO_FILL"), ("MISSING", "UNAVAILABLE")]
)
def test_queue_restart_separate_ledger(tmp_path, monkeypatch, agg, outcome):
    import flow_market as market

    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    now = [1790000000000]
    monkeypatch.setattr(p0, "owner_running", lambda _: True)
    monkeypatch.setattr(tape, "capacity", lambda _: True)
    monkeypatch.setattr(ledger, "_clock", lambda _: now[0])
    monkeypatch.setattr(time, "time_ns", lambda: now[0] * MS)
    market.prepare(tmp_path, now[0])
    rev = uuid4().hex + "e" * 8
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        q = loop.query(
            db,
            tmp_path,
            dict(
                config=dict(cycles=1, intervalSec=5, holdMs=20000, probeRoutes=["MAKER"]),
                allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"],
            ),
            rev,
        )
        s = loop.apply(db, tmp_path, q["call"]["args"], rev)
        assert s["last"]["action"] == "QUEUE" and s["last"]["adaptive"]["route"] == "MAKER"
        assert s["last"]["opportunity"] is None and s["last"]["plan"] is None
        assert s["queueLedger"]["pending"] == 1 and not s["executionLedger"]
        assert s["last"]["nextMs"] >= s["learning"]["readyMs"]
        eid = s["experiment"]
        spec = s["last"]["adaptive"]["trials"][-1]["plan"]
        market.deliver(tmp_path, spec)
        if agg != "MISSING":
            with closing(tape.writer(tmp_path)) as stream:
                ts, uid, epoch = stream.execute(
                    "SELECT received_ns,update_id,epoch FROM streams WHERE name=?",
                    (market.SYMBOL.lower() + "@aggTrade",),
                ).fetchone()
                ticks = []
                for n, at in enumerate(range(ts // MS + 100, spec["exit_ms"] + 501, 100), uid + 1):
                    x = market._event(at, n, market.TRADE)
                    if agg == "NONE":
                        x[-1]["data"]["m"] = False
                    ticks.append(x)
                tape.commit(stream, "market", epoch, ticks)
        pause = loop.query(
            db, tmp_path, dict(goal="PAUSE", experiment=eid, allowedEffects=["RESEARCH_PG"]), rev
        )
        loop.apply(db, tmp_path, pause["call"]["args"], rev)
        assert loop.tick(db, tmp_path, eid, rev) == "PAUSED"
        resume = loop.query(
            db,
            tmp_path,
            dict(goal="RESUME", experiment=eid, allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"]),
            rev,
        )
        assert resume["call"] and "CYCLE_LIMIT" not in resume["reasons"]
        loop.apply(db, tmp_path, resume["call"]["args"], rev)
        now[0] = s["learning"]["readyMs"]
    with psycopg.connect(dsn, autocommit=True) as db:
        for _ in range(2):
            loop.tick(db, tmp_path, eid, rev)
        end = loop.query(db, tmp_path, s["historyEntry"]["args"]["query"], rev)
        assert end["queueLedger"]["outcomes"] == {outcome: 1}
        assert not end["executionLedger"] and not ledger._heads(db, eid=eid)
        assert end["strategyCredibility"]["sampleCount"] == 0
        assert end["history"]["queue"]["state"] == outcome
        assert end["evidenceComplete"] == (agg != "MISSING")
        assert end["eligibilityBasis"] == "STOP_ENTER_ONLY"
        assert end["eligibility"] == "INSUFFICIENT"
        if agg == "ALL":
            x = end["queueLedger"]
            assert (
                x["fillCount"] == 2
                and D(x["feesUSDT"]) > 0
                and D(x["netUSDT"]) == D(x["grossUSDT"]) - D(x["feesUSDT"])
            )


def test_selected_orders_include_missed_quantity():
    from types import SimpleNamespace

    spec = dict(
        entry_ms=2000,
        exit_ms=5000,
        latency_ms=0,
        max_gap_ms=100,
        planned_risk_usdt="1",
        quantity="3",
    )
    panel = dict(trials=[dict(plan=spec, holdMs=3000)])
    run = SimpleNamespace(panels={1: ("r", panel)}, config={"joint": {"missPenaltyBps": 1}})
    labels = {
        1: dict(
            outcomes=[dict(holdMs=3000, basisUSDT="300", passive=dict(adverseSelectionUSDT="0"))]
        )
    }
    for status, filled, stress in [("PARTIAL", "1", "-0.02"), ("NO_FILL", "0", "-0.03")]:
        rows = {
            1: dict(
                mode="SELECT",
                state=status,
                filled=filled,
                requested="3",
                netUSDT="0",
                feesUSDT="0",
                holdMs=3000,
            )
        }
        report = loop.evidence([], 1, loop.cred.DEFAULT, {}, (run, labels, rows))
        assert report["sampleCount"] == 1 and D(report["stressedNetUSDT"]) == D(stress)
    evidence = dict(entry=dict(filled="0", decisionMid="100"), netUSDT=None)
    miss = dict(opportunity="1", state="NO_ENTRY", spec=spec, evidence=evidence)
    report = loop.evidence([miss], 1, loop.cred.DEFAULT, {"1": spec}, (run, labels, {}))
    assert report["sampleCount"] == 1 and D(report["stressedNetUSDT"]) == D("-0.03")
