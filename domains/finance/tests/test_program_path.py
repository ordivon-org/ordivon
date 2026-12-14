import copy
import os
from itertools import product
from uuid import uuid4

import psycopg
import pytest
from test_research_lab import CUT, fixture

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.applications import research_lab as lab
from ordivon_capital.applications.finance_goal import project
from ordivon_capital.research.perp_experiment import DAY, digest

PROGRAM = dict(
    version=1,
    rebalanceHours=6,
    conflict="FLAT",
    neutral="FLAT",
    long=[dict(op="ABOVE", hours=24), dict(op="ABOVE", hours=168), dict(op="AND")],
    short=[dict(op="BELOW", hours=24), dict(op="BELOW", hours=168), dict(op="AND")],
)
FAMILY = "PROGRAM_V1"
REV = "9" * 40


def test_immutable_identity_and_no_downgrade():
    program = copy.deepcopy(PROGRAM)
    draft = lab.proposal(FAMILY, CUT, REV, program=program)
    identity = digest(draft)
    program["short"][0]["hours"] = 12
    assert identity == digest(draft) != digest(lab.proposal(FAMILY, CUT, REV, program=program))
    assert draft["programDigest"] == digest(PROGRAM)
    with pytest.raises(ValueError):
        lab.proposal("RIDGE_6H", CUT, REV, program=program)
    with pytest.raises(ValueError):
        lab.proposal(FAMILY, CUT, REV)
    with pytest.raises(ValueError):
        lab.proposal(FAMILY, CUT, REV, program=program | {"future": 1})


def test_admission_is_total():
    from ordivon_capital.research.signal_admission import decide

    for bits in product((False, True), repeat=8):
        exists, same, paper, verified, ready, depth, pg, lease = bits
        act = decide(*bits)
        if exists:
            assert act.name == ("RECOVER" if same else "BLOCKED")
        elif paper and verified and ready and depth:
            assert act.name == ("REGISTER" if pg and lease else "INSPECT")
        else:
            assert act.name == "BLOCKED"


@pytest.fixture
def experiment(monkeypatch):
    dsn = os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    rev = uuid4().hex + "1" * 8
    clock = [CUT + 1000]
    monkeypatch.setattr(lab, "now_ms", lambda: clock[0])
    monkeypatch.setattr(lab, "capture", fixture)
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(lab.DDL)
        db.execute(ledger.DDL)
        q = dict(
            target="PAPER_LEDGER",
            hypothesis=FAMILY,
            program=PROGRAM,
            allowedEffects=["RESEARCH_PG", "PUBLIC_READ"],
        )
        answer = project(db, q, rev)
        assert answer["intent"]["signal"]["program"] == PROGRAM
        for step in ("PROPOSE", "FREEZE", "VALIDATE", "TEST", "ADMIT_PAPER"):
            assert answer["step"] == step
            call = answer["call"]
            with db.transaction():
                lab.execute(db, call["tool"].removeprefix("finance_lab_"), call["args"], rev)
            answer = project(db, answer["resume"]["args"]["query"], rev)
        assert answer["step"] == "SYNC" and answer["independent"]["scope"] == "FULL"
        # A missed historical sync cannot displace a now-due forward observation.
        assert answer["missingLedgers"] == ["validation", "historicalOOS"]
        assert set(answer["independent"]["windows"]) == {"validation", "historicalOOS"}
        eid = answer["experiment"]
        assert project(db, dict(experiment=eid, target="PAPER"), rev)["state"] == "SATISFIED"
        with pytest.raises(ValueError, match="PROGRAM_MISMATCH"):
            project(db, q | dict(experiment=eid, program=PROGRAM | dict(neutral="HOLD")), rev)
        clock[0] = CUT + 2 * DAY + 1000
        query = answer["resume"]["args"]["query"]
        with db.transaction():
            lab.execute(db, "advance", project(db, query, rev)["call"]["args"], rev)
        sync = project(db, query, rev)
        assert sync["step"] == "SYNC"
        ledger.sync(db, **sync["call"]["args"])
        done = project(db, query, rev)
        assert done["state"] == "SATISFIED" and done["independent"]["matched"]
        assert "forwardPaper" in done["independent"]["windows"]
        assert done["ledgerDigest"] == ledger.query(db, eid, window="forwardPaper")["ledgerDigest"]
        yield db, rev, done, clock


def test_roundtrip_and_oracle_refusal(experiment, monkeypatch):
    from ordivon_capital.research import strategy_oracle

    db, rev, answer, _ = experiment
    replay = lab.execute(db, "replay", dict(experiment=answer["experiment"]), rev)
    assert replay["independentReproduction"] is True
    assert replay["independent"] == answer["independent"]
    assert replay["independent"]["scope"] == "FULL"

    def invalid(*a, **kwargs):
        raise ValueError("INDEPENDENT_DIVERGENCE")

    monkeypatch.setattr(strategy_oracle, "verify", invalid)
    with pytest.raises(ValueError, match="INDEPENDENT_DIVERGENCE"):
        project(db, answer["resume"]["args"]["query"], rev)


def test_signal_paper_fence_recovery_and_cash(experiment, tmp_path, monkeypatch):
    from signal_market import complete, prepare, terms

    from ordivon_capital.applications import finance_p0 as p0
    from ordivon_capital.applications import signal_bridge as bridge
    from ordivon_capital.markets import usdm_tape as tape

    db, rev, done, clock = experiment
    end = CUT + 2 * DAY
    config = terms(end)
    req = dict(
        experiment=done["experiment"],
        config=config,
        allowedEffects=["PUBLIC_CAPTURE", "RESEARCH_PG"],
    )
    monkeypatch.setattr(p0.time, "time_ns", lambda: clock[0] * p0.MS + 300)
    monkeypatch.setattr(ledger, "_clock", lambda db: clock[0])
    monkeypatch.setattr(p0, "owner_running", lambda root: True)
    monkeypatch.setattr(tape, "capacity", lambda root: True)
    prepare(tmp_path, clock[0])

    def read(q):
        return bridge.preview(db, tmp_path, q, rev)

    def register(params):
        return bridge.commit(db, tmp_path, params, rev)

    view = read(dict(experiment=done["experiment"]))
    assert view["targets"]["UVXYUSDT"] == -1
    assert view["source"] == "UNATTESTED" and view["state"] == "CONFIG_REQUIRED"
    for effects in ([], ["RESEARCH_PG"], ["PUBLIC_CAPTURE"]):
        denied = read(req | {"allowedEffects": effects})
        assert not denied["call"] and denied["state"] == "INSPECT"
    assert read(req | dict(config=config | dict(entry_ms=end + 2000)))["state"] == "BLOCKED"
    offered = read(req)
    assert offered["state"] == "REGISTER" and offered["plan"]["quantity"] == "1"
    assert offered["call"]["effects"] == ["PUBLIC_CAPTURE", "RESEARCH_PG"]
    params = offered["call"]["args"]
    for change in [
        dict(expected="0" * 64),
        dict(binding="0" * 64),
        dict(config=config | dict(depth_fraction="0.5")),
        dict(allowedEffects=["RESEARCH_PG"]),
    ]:
        with pytest.raises(ValueError):
            register(params | change)
    assert not ledger._heads(db, eid=done["experiment"])
    with monkeypatch.context() as race:
        original = ledger._lock

        def advance_on_lock(tx, key):
            original(tx, key)
            if key == done["experiment"]:
                tx.execute(
                    "DELETE FROM public.research_events WHERE experiment=%s AND seq=5", (key,)
                )

        race.setattr(ledger, "_lock", advance_on_lock)
        with pytest.raises(ValueError, match="STALE_RECEIPT"):
            register(params)
    assert not ledger._heads(db, eid=done["experiment"])
    result = register(params)
    oid = result["opportunity"]
    assert result["signalProof"]["binding"] == offered["binding"]
    assert register(params) == result
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        register(params | dict(config=config | dict(entry_limit="97")))
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        register(params | dict(expected="0" * 64))
    complete(tmp_path, config)
    clock[0] = config["exit_ms"] + 10000
    with psycopg.connect(os.environ["ORDIVON_CAPITAL_PG_TEST_DSN"], autocommit=True) as fresh:
        assert bridge.preview(fresh, tmp_path, req, rev)["state"] == "RECOVER"
        row = ledger.settle(fresh, oid, lambda spec: p0.replay(spec, tmp_path))
        assert row["state"] == "CLOSED" and row["signalProof"] == result["signalProof"]
        assert bridge.commit(fresh, tmp_path, params, rev) == row
        projection = ledger.query(fresh, done["experiment"], window="executionPaper")
        assert projection["executionLedger"]["orderCount"] == 2
        assert projection["executionLedger"]["unresolvedCount"] == 0
        assert projection["executionLedger"]["feesUSDT"] == row["evidence"]["feesUSDT"]
        assert len(ledger._heads(fresh, eid=done["experiment"])) == 1
