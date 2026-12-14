import os
from uuid import uuid4

import psycopg
import pytest

from ordivon_capital.applications import flow_exit, flow_store
from ordivon_capital.applications import flow_scheduler as worker
from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.research.flow_wake import delay_ms
from ordivon_capital.research.opportunity_resume import ready_ms


def test_installed_worker_and_timer():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    unit = (root / "infra/systemd/ordivon-capital-opportunities.service").read_text()
    assert "ordivon_capital.applications.flow_scheduler" in unit
    assert "Restart=on-failure" in unit
    assert (
        "restart ordivon-capital-opportunities.service"
        in (root / "scripts/install-finance-agent").read_text()
    )


def test_timer_phase_and_catchup():
    assert delay_ms(20000, 20000, 56000) == 36000
    assert delay_ms(20000, 56001, 56000) == 0
    assert delay_ms(56001, 56002, 56000) == 1000
    assert delay_ms(56001, 56002, None) == 60000


def test_projection():
    r = flow_store.Run(
        "experiment",
        "v",
        {"cycles": 2, "adaptive": {"reduceAttempts": 1}},
        seq=1,
        enabled=True,
        rounds=1,
        last={"nextMs": 4000},
    )
    spec = dict(exit_ms=1000, latency_ms=10, max_gap_ms=20)
    due = ready_ms(spec)
    head = dict(state="REGISTERED", spec=spec)
    r.panels[1] = ("receipt", {"trials": [dict(plan=spec)]})

    def project(heads=(), labels=None, residuals=(), now=3900, version="v"):
        return worker.schedule(r, heads, labels or {}, residuals, now, version)

    assert project([head]) == dict(
        observedMs=3900, readyMs=due, reasons=["IOC_SETTLEMENT", "SHADOW_REPLAY"], overdueMs=0
    )
    assert project(now=4500)["overdueMs"] == 500
    assert project(version="old")["readyMs"] is None
    assert project([head], version="old")["readyMs"] == due
    retry = dict(
        state="INCOMPLETE",
        spec=spec,
        settledMs=due,
        evidence={"reasons": ["EXIT_MISSING_ARRIVAL_BOOK"]},
    )
    assert project([retry], {1: {}})["readyMs"] == due + 30000
    assert project([retry], {1: {}}, now=due + 300001)["reasons"] == ["ROUND"]
    r.rounds = 2
    assert project()["reasons"] == ["SHADOW_REPLAY"]
    row = dict(state="WAIT", readyMs=7800, nextAction="REVIEW")
    assert project([], {1: {}}, [row])["readyMs"] == 7800
    row.update(state="COMPENSATED")
    assert project([], {1: {}}, [row])["readyMs"] is None
    r.enabled = False
    assert project()["readyMs"] is None
    assert project([head])["reasons"] == ["IOC_SETTLEMENT"]


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
def test_listen_commit_rollback_and_recovery(tmp_path):
    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    rev = uuid4().hex + "0" * 8
    cfg = dict(cycles=1)
    eid = flow_store.key(rev, cfg)
    run = flow_store.Run(eid, rev, cfg, receipt=eid)
    with psycopg.connect(dsn, autocommit=True) as db, psycopg.connect(dsn, autocommit=True) as peer:
        db.execute(ledger.DDL)
        db.execute(flow_exit.DDL)
        db.execute(worker.DDL)
        db.execute(worker.DDL)
        assert worker.listen(db)
        assert not worker.listen(peer)
        with peer.transaction(force_rollback=True):
            peer.execute("NOTIFY ordivon_paper_wake")
        assert not worker.wait(db, 40)
        with peer.transaction():
            run.append(peer, "START")
            assert not worker.wait(db, 40)
        assert worker.wait(db, 1000)
        assert worker.deadline(db, tmp_path, rev) <= run.stamp
        run.append(db, "PAUSE")
        assert not worker.wait(db, 40)
        assert worker.deadline(db, tmp_path, rev) != run.stamp
    with psycopg.connect(dsn, autocommit=True) as db:
        run.append(db, "RESUME")
        assert worker.listen(db)
        assert worker.deadline(db, tmp_path, rev) <= run.stamp
        run.append(db, "PAUSE")


@pytest.mark.skipif(not os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PG")
def test_ioc_notification_exact_ready_and_one_settlement(tmp_path):
    from flow_market import deliver, prepare

    from ordivon_capital.applications import finance_p0
    from ordivon_capital.research.opportunity_execution import plan

    dsn = os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"]
    with psycopg.connect(dsn, autocommit=True) as db, psycopg.connect(dsn, autocommit=True) as peer:
        db.execute(ledger.DDL)
        db.execute(flow_exit.DDL)
        db.execute(worker.DDL)
        assert worker.listen(db)
        now = ledger._clock(db)
        # A historical registration becomes visible just before its due time.
        spec = plan(
            uuid4().hex * 2,
            "SOLUSDT",
            "LONG",
            "1",
            now - 7000,
            now - 3800,
            "100.05",
            "99.95",
            "1",
            100,
            "1",
            1000,
        )
        oid = ledger._id(spec)
        prepare(tmp_path, now - 10000)
        deliver(tmp_path, spec)
        ledger._event(peer, oid, spec, now - 9000)
        assert worker.wait(db, 1000)
        due = ready_ms(spec)
        assert worker.deadline(db, tmp_path, "missing") <= due
        assert oid not in ledger.pending(db, due - 1)
        assert oid in ledger.pending(db, due)
        start = ledger._clock(db)
        assert not worker.wait(db, max(0, due - start))
        assert ledger._clock(db) >= due
        row = ledger.settle(db, oid, lambda p: finance_p0.replay(p, tmp_path))
        assert row["state"] == "CLOSED"
        assert ledger.settle(peer, oid, lambda _: pytest.fail("duplicate")) == row
        assert not worker.wait(db, 20)


def test_unchanged_incomplete_does_not_mask_earlier_work():
    r = flow_store.Run(
        "e", "v", {"cycles": 2}, seq=1, enabled=True, rounds=1, last={"nextMs": 4000}
    )
    spec = dict(exit_ms=1000, latency_ms=10, max_gap_ms=20)
    ready = ready_ms(spec)
    due = ready + 30000
    head = dict(
        state="INCOMPLETE",
        receipt="old",
        spec=spec,
        settledMs=ready,
        evidence={"reasons": ["EXIT_MISSING_ARRIVAL_BOOK"]},
    )
    attempted = frozenset({"old"})
    assert worker.ioc_at(head, due, due, attempted) == due + 30000
    assert worker.ioc_at(head, due, due, frozenset()) == due
    assert worker.ioc_at(head, due, due - 1, attempted) == due
    assert worker.ioc_at(head | dict(receipt="new"), due, due, attempted) == due
    end = ready + 300000
    assert worker.ioc_at(head, end - 1, end - 1, attempted) == end + 1
    assert worker.ioc_at(head, end + 1, end - 1, attempted) is None
    assert worker.schedule(r, [head], {}, [], due, "v", due, attempted)["readyMs"] == due + 30000
    r.panels[1] = ("panel", {"trials": [dict(plan=spec | dict(exit_ms=32000))]})
    assert worker.schedule(r, [head], {}, [], due, "v", due, attempted)["readyMs"] == due + 1000
