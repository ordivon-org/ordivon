import os
import time
from uuid import uuid4

import psycopg
import pytest

from ordivon_capital.applications import (
    finance_p0 as p0,
)
from ordivon_capital.applications import (
    flow_loop as loop,
)
from ordivon_capital.applications import (
    opportunity_ledger as ledger,
)
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import adaptive_paper as ap
from ordivon_capital.research.flow_contract import normalize


def test_counterexamples():
    args = [True, True, True, True, False, True, False, True]
    assert ap.choice(*args).name == "PROBE"
    for k, expected in enumerate(
        ["SKIP", "SKIP", "INVALID", "SKIP", "INVALID", "SKIP", "RECOVER", "SKIP"]
    ):
        other = args.copy()
        other[k] = not args[k]
        assert ap.choice(*other).name == expected
    assert ap.choice(True, True, True, False, True, False, False, True).name == "SELECT"
    with pytest.raises(ValueError):
        ap.choice(1, *args[1:])
    for patch in [
        dict(probeRounds=True),
        dict(holdsMs=[1000]),
        dict(holdsMs=[9999] * 2),
        dict(live=True),
        dict(holdsMs=[True]),
    ]:
        with pytest.raises(ValueError):
            normalize(dict(adaptive=ap.DEFAULT | patch))
    assert (
        normalize(dict(adaptive=ap.DEFAULT | dict(probeRounds=0)))["adaptive"]["probeRounds"] == 0
    )


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
def test_prospective_abstention_restart(tmp_path, monkeypatch):
    from flow_market import deliver, prepare

    now = [1790000000000]
    monkeypatch.setattr(p0, "owner_running", lambda _: True)
    monkeypatch.setattr(tape, "capacity", lambda _: True)
    monkeypatch.setattr(ledger, "_clock", lambda _: now[0])
    monkeypatch.setattr(time, "time_ns", lambda: now[0] * 1000000)
    rev = uuid4().hex + "8" * 8
    cfg = dict(cycles=2, adaptive=ap.DEFAULT | dict(probeRounds=0))
    prepare(tmp_path, now[0])
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        q = loop.query(
            db, tmp_path, dict(config=cfg, allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"]), rev
        )
        assert q["market"]["ranked"] and q["preview"]["mode"] == "SKIP"
        x = loop.apply(db, tmp_path, q["call"]["args"], rev)
        assert x["outcomes"] == {} and x["last"]["action"] == "SAMPLE"
        assert x["last"]["adaptive"]["mode"] == "SKIP"
        assert x["learning"]["pending"] == 1 and x["learning"]["closed"] == 0
        eid = x["experiment"]
        panels = x["last"]["adaptive"]["trials"]
        assert [row["holdMs"] for row in panels] == [5000, 10000, 20000]
        spec = panels[-1]["plan"]
        deliver(tmp_path, spec)
        now[0] = spec["exit_ms"] - 1
        assert loop.tick(db, tmp_path, eid, rev) == "WAIT"
        assert (
            loop.query(db, tmp_path, x["resume"]["args"]["query"], rev)["learning"]["closed"] == 0
        )

    with psycopg.connect(dsn, autocommit=True) as db:
        now[0] = x["nextMs"]
        prepare(tmp_path, now[0])
        assert loop.tick(db, tmp_path, eid, rev) == "SAMPLE"
        assert loop.tick(db, tmp_path, eid, rev) == "RECOVER"
        y = loop.query(db, tmp_path, x["historyEntry"]["args"]["query"], rev)
        assert y["learning"]["closed"] == 3 and y["learning"]["pending"] == 1
        assert y["history"]["labels"]["decisionReceipt"] == x["receipt"]
        assert all(t["edge"]["count"] == 1 for t in y["last"]["adaptive"]["trials"])
        assert y["outcomes"] == {} and y["executionLedger"] is None
        assert y["pendingWork"] == ["SHADOW_REPLAY"] and y["step"] == "RECOVER"
        from psycopg.types.json import Jsonb

        from ordivon_capital.research.perp_experiment import digest

        rewritten = y["history"]["labels"]
        rewritten["outcomes"][0]["sample"]["netBps"] = "9999"
        db.execute(
            "UPDATE public.research_flow_labels SET receipt=%s,body=%s WHERE experiment=%s",
            (digest(rewritten), Jsonb(rewritten), eid),
        )
        with pytest.raises(ValueError, match="FLOW_LABEL_REWRITE"):
            loop.query(db, tmp_path, x["resume"]["args"]["query"], rev)
        db.execute(
            "UPDATE public.research_flow_labels SET receipt=%s WHERE experiment=%s", ("0" * 64, eid)
        )
        with pytest.raises(ValueError, match="LABEL_MISMATCH"):
            loop.query(db, tmp_path, x["resume"]["args"]["query"], rev)


def test_past_horizons_select_with_veto_and_expiry():
    from ordivon_capital.research import conditional_edge as ce

    cfg = normalize({})
    rows = []
    c = dict(symbol="SOLUSDT", side="LONG", pressureBps="4700", spreadBps="1", reasons=[])
    w = dict(symbol="SOLUSDT", startMs=3000000, endMs=3010000, digest="1" * 64)
    candidates = [dict(candidate=c, window=w)]
    bucket = ce.assess(c, w, [], 3100000)["bucket"]
    for i in range(24):
        outcomes = []
        for h in (5000, 10000, 20000):
            value = ("-1" if i % 4 == 0 else "5") if h == 20000 else "-2"
            sample = dict(
                symbol="SOLUSDT",
                side="LONG",
                pressureBps="4700",
                spreadBps="1",
                startMs=60000 * i,
                endMs=60000 * i + h,
                netBps=value,
                stressedBps=value,
            )
            outcomes.append(dict(bucket=bucket, holdMs=h, sample=sample, state="CLOSED"))
        rows.append(dict(ordinal=i + 1, atMs=60000 * i + 30000, outcomes=outcomes))

    def result(hist, allow=True, n=25):
        return ap.evaluate(candidates, cfg, n, hist, 3100000, True, allow)[0]

    assert result(rows)["mode"] == "SELECT" and result(rows)["holdMs"] == 20000
    assert result(rows, False)["mode"] == "SKIP"
    assert result(rows[:-1] + [rows[-1] | dict(atMs=3100001)])["mode"] == "SKIP"
    miss = dict(
        ordinal=25,
        atMs=1600000,
        outcomes=[dict(bucket=bucket, holdMs=20000, sample=None, state="OPEN")],
    )
    assert "CENSORED_OUTCOMES" in result(rows + [miss], n=26)["reasons"]
    assert result(rows, n=26 + cfg["adaptive"]["lookbackRounds"])["mode"] == "SKIP"


def test_residual_must_be_separate_from_the_signal():
    assert ap.reduction(True, True, True, True, "READY", 0, 3) == "PLAN"
    assert ap.reduction(True, True, True, True, "DUE", 5, 3) == "SETTLE"
    assert ap.reduction(True, True, True, True, "READY", 6, 3) == "REVIEW"
    for j in range(4):
        flags = [True] * 4
        flags[j] = False
        assert ap.reduction(*flags, "READY", 0, 3) == "REVIEW"
    for state in ("WAIT", "COMPENSATED", "BLOCKED"):
        assert ap.reduction(True, True, True, True, state, 0, 3) == "REVIEW"


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
def test_drain_after_last_round_without_amendment(tmp_path, monkeypatch):
    import flow_market as market

    from ordivon_capital.applications import flow_exit as exits

    now = [1790000000000]
    monkeypatch.setattr(p0, "owner_running", lambda _: True)
    monkeypatch.setattr(tape, "capacity", lambda _: True)
    monkeypatch.setattr(ledger, "_clock", lambda _: now[0])
    monkeypatch.setattr(time, "time_ns", lambda: now[0] * 1000000)
    rev = uuid4().hex + "9" * 8
    market.prepare(tmp_path, now[0])
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(ledger.DDL)
        db.execute(exits.DDL)
        q = loop.query(
            db,
            tmp_path,
            dict(config=dict(cycles=1), allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"]),
            rev,
        )
        x = loop.apply(db, tmp_path, q["call"]["args"], rev)
        eid = x["experiment"]
        spec = x["last"]["plan"]
        assert spec["side"] == "LONG"
        make = market._event

        def lower(at, uid, kind):
            result = make(at, uid, kind)
            if at >= spec["exit_ms"] - 500:
                book = result[-1]["data"]
                book["b"] = [[f"98.{99 - i}", "10"] for i in range(20)]
                book["a"] = [[f"99.{i:02}", "10"] for i in range(20)]
            return result

        monkeypatch.setattr(market, "_event", lower)
        longest = x["last"]["adaptive"]["trials"][-1]["plan"]
        market.deliver(tmp_path, longest)
        now[0] = longest["exit_ms"] + 9000
        before = ledger.settle(db, x["last"]["opportunity"], lambda p: p0.replay(p, tmp_path))
        assert before["state"] == "OPEN"
        loop.tick(db, tmp_path, eid, rev)
        view = loop.query(db, tmp_path, x["resume"]["args"]["query"], rev)
        assert view["residuals"][0]["state"] == "WAIT" and view["serviceEffects"]
        applied = exits.execute(db, tmp_path, view["residuals"][0]["resume"]["args"])
        ms = applied["plan"]["decisionMs"]
        market.deliver(
            tmp_path, dict(symbol=spec["symbol"], entry_ms=ms, exit_ms=ms, latency_ms=400)
        )
    with psycopg.connect(dsn, autocommit=True) as db:
        now[0] = applied["readyMs"]
        loop.tick(db, tmp_path, eid, rev)
        loop.tick(db, tmp_path, eid, rev)
        recovered = loop.query(db, tmp_path, x["resume"]["args"]["query"], rev)
        (residual,) = recovered["residuals"]
        assert residual["state"] == "COMPENSATED" and residual["remaining"] == "0"
        assert recovered["learning"]["outcomes"]["OPEN"] >= 2 and not recovered["serviceEffects"]
        assert recovered["eligibility"] == "INCOMPLETE"
        assert ledger.inspect_registration(db, x["last"]["opportunity"]) == before
