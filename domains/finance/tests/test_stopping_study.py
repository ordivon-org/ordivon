import os
import time
from decimal import Decimal as D
from uuid import uuid4

import flow_market as market
import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_optimal_stopping import GRID, path

from ordivon_capital.applications import (
    finance_p0 as p0,
)
from ordivon_capital.applications import (
    flow_loop as loop,
)
from ordivon_capital.applications import (
    opportunity_ledger as ledger,
)
from ordivon_capital.markets import stopping_funding as funding
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import (
    adaptive_paper as ap,
)
from ordivon_capital.research import (
    optimal_stopping as stop,
)
from ordivon_capital.research import (
    stopping_study as s,
)
from ordivon_capital.research.flow_contract import normalize
from ordivon_capital.research.perp_experiment import digest


def test_missing_path_veto_has_independent_recovery_budget():
    key = "SPLIT_WINDOW/BALANCED/LONG"
    cfg = normalize({"stopping": stop.DEFAULT | dict(validationBlocks=1)})
    m = stop.fit([path(i, key=key) for i in range(1, 14)], key, GRID, 1000000, cfg["stopping"])
    rows = []
    for n in range(20, 68):
        p = path(n, values=(2, 3, -1 if n % 4 == 0 else 11), key=key)
        if n == 20:
            p["points"][0] = None
        rows.append(dict(path=p, trained=True, receipt=stop.settle(m, p), baseline=1))
    a = s.review(rows[:24], m, cfg, True, 10)
    b = s.review(rows, m, cfg, True, 10)
    assert a["censored"] == 1 and "CENSORED_OOS" in a["reasons"]
    assert b["censored"] == 0 and b["completedTests"] == 48 and b["tested"] == 24
    assert b["credibility"]["trials"] > a["credibility"]["trials"]
    assert s.review(rows, m, cfg, False, 10)["state"] != "QUALIFIED"
    assert s.review(rows[:-1], m, cfg, True, 10)["state"] != "QUALIFIED"


def test_cannot_consume_same_window_or_future_outcomes():
    c = dict(symbol="SOLUSDT", side="LONG", reasons=[])
    w = dict(symbol="SOLUSDT", startMs=10000, endMs=20000, digest="a" * 64)
    items = [dict(candidate=c, window=w)]
    cfg = normalize({})
    x = s.decide(items, [], cfg, 21000, True, 1)
    hidden = [{"path": {"atMs": at}} for at in [9001, 10000, 21001]]
    assert x == s.decide(items, hidden, cfg, 21000, True, 1)
    assert x["action"] == "OBSERVE"
    assert x["model"]["throughMs"] == 9000
    assert (
        "EFFECT_OUTSIDE_GOAL" in s.decide(items, [], cfg, 21000, False, 1)["validation"]["reasons"]
    )
    for key in ("regime", "stopping", "allocation"):
        with pytest.raises(ValueError):
            normalize({key: cfg[key] | {"extra": 1}})


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
def test_policy_reachable_one_exit_replay_and_chain(tmp_path, monkeypatch):
    now = [1790000010000]
    monkeypatch.setattr(ledger, "_clock", lambda db: now[0])
    monkeypatch.setattr(time, "time_ns", lambda: now[0] * market.MS)
    monkeypatch.setattr(p0, "owner_running", lambda _: True)
    monkeypatch.setattr(tape, "capacity", lambda _: True)
    monkeypatch.setattr(tape, "ROOT", tmp_path)
    monkeypatch.setattr(funding, "_history", lambda *args: [])
    src = market._event
    opened = [0]

    def event(at, uid, kind):
        row = src(at, uid, kind)
        if kind == market.DEPTH and opened[0] and at - opened[0] >= 3000 and n % 4:
            k = at - opened[0]
            bump = D("1.3") if k >= 15000 else D("0.5") if k >= 8000 else D("0.2")
            for side in "ab":
                for level in row[-1]["data"][side]:
                    level[0] = str(D(level[0]) + bump)
        return row

    monkeypatch.setattr(market, "_event", event)
    rev = uuid4().hex + "1" * 8
    market.prepare(tmp_path, now[0])
    cfg = dict(cycles=50, adaptive=ap.DEFAULT | dict(probeRounds=0))
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        denied = loop.query(db, tmp_path, dict(config=cfg), rev)
        assert denied["state"] == "DENIED" and denied["call"] is None
        q = loop.query(
            db, tmp_path, dict(config=cfg, allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"]), rev
        )
        r = loop.apply(db, tmp_path, q["call"]["args"], rev)
        eid = r["experiment"]
        for n in range(1, 51):
            model = r["last"]["adaptive"]["study"]
            assert model["model"]["throughMs"] < model["windowStartMs"]
            spec = r["last"]["adaptive"]["trials"][-1]["plan"]
            opened[0] = spec["entry_ms"]
            market.deliver(tmp_path, spec)
            opened[0] = 0
            now[0] = r["nextMs"] or r["learning"]["readyMs"]
            if n < 50:
                market.prepare(tmp_path, now[0])
            loop.tick(db, tmp_path, eid, rev)
            r = loop.query(db, tmp_path, dict(experiment=eid, goal="RECOVER"), rev)
        log = r["stoppingLedger"]
        assert r["step"] == "COMPLETE" and r["researchComplete"]
        assert log["settledEntries"] == log["entered"] > 0, model["validation"]
        assert r["strategyCredibility"]["sampleCount"] == log["entered"]
        assert r["last"]["action"] == "STOP_POLICY"
        assert r["executionLedger"] is None and r["queueLedger"]["fillCount"] == 0
        assert D(log["grossUSDT"]) - D(log["feesUSDT"]) == D(log["netUSDT"]) > 0

    with psycopg.connect(dsn, autocommit=True) as db:
        assert loop.tick(db, tmp_path, eid, rev) == "COMPLETE"
        check = loop.query(db, tmp_path, r["historyEntry"]["args"]["query"], rev)
        assert check["stoppingLedger"] == log
        row = check["history"]["labels"]
        assert row["study"]["action"] == "ENTER"
        assert s.reconcile(row["study"], check["history"]["round"]["adaptive"]["study"])
        proof = row["study"]["funding"]
        assert not s.reconcile(
            row["study"] | dict(funding=proof | dict(state="UNKNOWN")),
            check["history"]["round"]["adaptive"]["study"],
        )
        row["study"]["receipt"]["holdMs"] = 42
        db.execute(
            "UPDATE public.research_flow_labels SET receipt=%s,body=%s WHERE experiment=%s and ordinal=50",
            (digest(row), Jsonb(row), eid),
        )
        with pytest.raises(ValueError, match="STOP_RECEIPT_MISMATCH"):
            loop.query(db, tmp_path, dict(experiment=eid, goal="RECOVER"), rev)
