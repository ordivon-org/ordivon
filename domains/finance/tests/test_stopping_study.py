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
        from ordivon_capital.applications.flow_holdout import logged

        report = logged(
            db, experiment=eid, trainBeforeMs=1790000010000, endExclusiveMs=now[0], folds=3
        )
        reference = check["holdoutEntry"]
        assert reference["effects"] == ["READ"] and reference["tool"] == "finance_flow_holdout"
        tail = logged(db, **reference["args"]["query"])
        assert tail["result"]["observations"] == 25
        assert "LOGGED_STOPPING" in tail["result"]["methods"]
        assert "PREQUENTIAL" not in tail["result"]["methods"]
        assert report["sourceReceipt"] == check["receipt"]
        assert report["timing"] == "POSTHOC_PARTITION"
        assert not report["financialWrites"] and not report["submissionAllowed"]
        assert report["result"]["entered"] == log["entered"]
        cash = report["result"]["methods"]["POLICY"]
        assert cash["priced"] == 50
        assert D(cash["completeNetUSDT"]) == D(log["netUSDT"])
        assert D(cash["feesUSDT"]) == D(log["feesUSDT"])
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


KEY = "SPLIT_WINDOW/BALANCED/LONG"


def _arm(symbol, at=4_000_000):
    split = dict(
        earlyFrames=2,
        lateFrames=2,
        depthRetentionBps="10000",
        earlyMoveBps="0",
        lateMoveBps="0",
        earlyVarianceBps2="0",
        lateVarianceBps2="0",
        lateNetBps="0",
        lateShiftBps="0",
    )
    return dict(
        candidate=dict(symbol=symbol, side="LONG", reasons=[]),
        window=dict(
            symbol=symbol, startMs=at, endMs=at + 10000, frames=4, split=split, digest="a" * 64
        ),
    )


def _profitable_history():
    rows = []
    for n in range(1, 37):
        p = path(n, values=(2, 3, -8 if n % 4 == 0 else 77), key=KEY)
        p["riskUSDT"] = "0.025"
        for point in p["points"]:
            for field in ("grossUSDT", "feesUSDT", "netUSDT", "stressUSDT"):
                point[field] = str(D(point[field]) / 1000)
        fit = stop.fit([r["path"] for r in rows], KEY, GRID, n * 60000 - 15000, stop.DEFAULT)
        rows.append(
            dict(
                path=p,
                trained=fit["trained"],
                receipt=stop.settle(fit, p),
                baseline=1,
                action="OBSERVE",
                funding={"state": "OBSERVED"},
            )
        )
    return rows


def test_cannot_borrow_another_instruments_stopping_admission():
    rows = _profitable_history()
    cold, hot = _arm("BTCUSDT"), _arm("SOLUSDT")
    cfg = normalize({})
    for arms in ([cold, hot], [hot, cold]):
        d = s.decide(arms, rows, cfg, 4010000, True, 1)
        a = d["allocation"]
        assert d["action"] == "ENTER"
        assert a["arms"][a["index"]]["symbol"] == "SOLUSDT"
        assert [x["symbol"] for x in a["arms"] if x["qualified"]] == ["SOLUSDT"]
        assert d["validation"]["symbol"] == "SOLUSDT"
    unseen = s.decide([cold], rows, cfg, 4010000, True, 1)
    assert unseen["action"] == "OBSERVE"
    assert unseen["validation"]["tested"] == 0
    assert "NO_ARM_SUPPORT" in unseen["validation"]["reasons"]
    assert unseen["validation"]["pooled"]["state"] == "QUALIFIED"
    # One mature hit cannot stand in for a sample of 24.
    rows[-1]["path"]["symbol"] = "BTCUSDT"
    sparse = s.decide([cold], rows, cfg, 4010000, True, 1)
    assert sparse["action"] == "OBSERVE"
    assert sparse["validation"]["tested"] == 1
    assert sparse["validation"]["armOrdinal"] == 2


@pytest.mark.parametrize("k,v", [("maxTailLossBps", 0), ("tailMassBps", 10_000)])
def test_reject_unreachable_asymmetry_before_any_sampling(k, v):
    adaptive = normalize({})["adaptive"]
    with pytest.raises(ValueError, match="INVALID_EDGE_POLICY"):
        normalize(dict(adaptive=adaptive | dict(edge=adaptive["edge"] | {k: v})))


def test_unsettled_entries_never_become_qualified_by_omission():
    cfg = normalize({})
    rows = _profitable_history()
    for row in rows:
        row["action"] = "ENTER"

    def ledger_rows():
        return {i: dict(study=r) for i, r in enumerate(rows)}

    assert s.actual(ledger_rows(), 1, cfg)["state"] == "PAPER_ONLY"
    last = rows[-1]
    last["receipt"].update(state="CENSORED", point=None)
    last["executionStates"] = ["CLOSED", "CLOSED", "OPEN"]
    assert s.actual(ledger_rows(), 1, cfg)["state"] != "PAPER_ONLY"
    nxt = s.decide([_arm("SOLUSDT")], rows, cfg, 4010000, True, 1)
    assert "UNSETTLED_ENTRY" in nxt["validation"]["reasons"]


@pytest.mark.parametrize("legacy", [True, False])
def test_censored_rows_remain_in_coverage_and_never_impute_zero_cash(legacy):
    rows = _profitable_history()[-4:]
    labels = {}
    panels = {}
    for n, (r, state) in enumerate(
        zip(rows, ("OPEN", "INCOMPLETE", "CLOSED", "REJECTED"), strict=True)
    ):
        r["action"] = "ENTER" if n < 2 else "OBSERVE"
        r["receipt"].update(state="CENSORED", point=None)
        if not legacy:
            r["executionStates"] = [state] * 3
        labels[n] = dict(study=r, outcomes=[dict(state=state)] * 3)
        panels[n] = ("", dict(study=dict(action=r["action"], digest="a" * 64)))
    x = s.ledger(panels, labels)
    assert x["censored"] == 4
    risk = x["coverage"]["ENTER"]
    assert risk["open"] == risk["incomplete"] == 1
    assert D(risk["plannedRiskUSDT"]) == D("0.05")
    assert risk["completeNetUSDT"] is None
    assert x["coverage"]["OBSERVE"]["unpriced"] == x["coverage"]["OBSERVE"]["rejected"] == 1
    pending = s.ledger(panels, {})["coverage"]["ENTER"]
    assert pending["pending"] == 2 and pending["completeNetUSDT"] is None


def test_each_label_binds_its_own_funding_window_before_append(monkeypatch):
    from test_execution_realism import MS, T0, sim
    from test_optimal_stopping import trained
    from test_stopping_cost import proof, sample

    spec, _ = sample(limit="100")
    plans = [spec | dict(exit_ms=T0 + h) for h in GRID]
    evidence = [
        sim(entry_limit="100", exit_ns=(T0 + h) * MS) | dict(tapeDigest="a" * 64) for h in GRID
    ]
    d = dict(model=trained(), digest="b" * 64, action="OBSERVE")
    monkeypatch.setattr(s.cash, "mark_at", lambda _, p, e: s.cash.visible(p, e))
    end = plans[-1]["exit_ms"] + spec["max_gap_ms"] + spec["latency_ms"]
    due = end + funding.LAG_MS
    window = dict(startMs=T0, endMs=end, asOfMs=due)

    def issue(at, **changes):
        return s.label(
            d, plans, evidence, proof(**(window | changes)), at, normalize({}), root=None
        )

    accepted = issue(due)
    assert s.reconcile(accepted, d)
    outcomes = [dict(state=e["state"]) for e in evidence]
    assert s.reconcile(accepted, d, outcomes)
    assert not s.reconcile(accepted, d, [dict(state="OPEN"), *outcomes[1:]])
    for report_at, changes in (
        (due + 10000, dict(startMs=T0 - 5000, endMs=end + 5000, asOfMs=due + 5000)),
        (due, dict(startMs=T0 - 1)),
        (due, dict(startMs=T0 + 1)),
        (due, dict(endMs=end - 1)),
        (due, dict(asOfMs=due + 1)),
        (due, dict(asOfMs=due - 1)),
        (due - 1, dict(asOfMs=due - 1)),
        (due, dict(symbol="ETHUSDT")),
    ):
        with pytest.raises(ValueError, match="STOP_FUNDING_WINDOW"):
            issue(report_at, **changes)


def test_arm_budget_is_disjoint_and_depends_on_first_observation_order_only():
    history = _profitable_history()
    history[17]["path"]["symbol"] = "BTCUSDT"
    history[-1]["path"]["symbol"] = "ETHUSDT"

    def decide(rows):
        return s.decide([_arm("BTCUSDT")], rows, normalize({}), 4010000, True, 1)

    d = decide(history)
    assert d == decide(list(reversed(history)))
    assert d["validation"]["armOrdinal"] == 2
    assert d == decide([dict(path=dict(atMs=4_010_000)), *history])
    indices = set()
    for family in range(1, 9):
        for batch in range(16):
            for ordinal in range(17):
                idx = s.trial_budget(family, ordinal, batch)
                old = 10 * ((family + batch - 1) * (family + batch) // 2 + batch + 1)
                assert idx >= old and idx % 10 == 0 and idx not in indices
                indices.add(idx)


def test_typed_legacy_readback_and_qualified_arm_binding():
    cfg = normalize({})
    d = s.decide([_arm("SOLUSDT")], _profitable_history(), cfg, 4010000, True, 1)
    allowed = ["PUBLIC_CAPTURE", "RESEARCH_PG"]
    plans = [
        dict(symbol="SOLUSDT", side="LONG", entry_ms=4011000, exit_ms=4011000 + h) for h in GRID
    ]

    def verify(value):
        signed = value | dict(digest=digest(value | dict(digest="")))
        s.validate(signed, plans, cfg, 4010000, allowed)

    verify(d)
    for change in (
        dict(armOrdinal=None),
        dict(symbol="BTCUSDT"),
        dict(censored=1),
        dict(pooled=None),
    ):
        with pytest.raises(ValueError, match="STOP_ARM_BINDING"):
            verify(d | dict(validation=d["validation"] | change))
    pooled_only = {
        k: v for k, v in d["validation"].items() if k not in ("symbol", "pooled", "armOrdinal")
    }
    old_model = {k: v for k, v in d["model"].items() if k != "estimator"}
    old_model["digest"] = digest(old_model | dict(digest=""))
    verify(d | dict(model=old_model, validation=pooled_only))
