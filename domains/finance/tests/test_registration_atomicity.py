"""Failure injection at the Paper IOC ledger / acquisition slot boundary."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from os import getenv
from threading import Barrier, Event
from uuid import uuid4

import psycopg
import pytest
from test_finance_next import TERMS, query
from test_finance_next import warm as warm
from test_usdm_selection import fixture as fixture
from test_usdm_universe import NOW

from ordivon_capital.applications import finance_next
from ordivon_capital.applications import finance_p0 as p0
from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.applications import registration_claims as claims
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research.opportunity_resume import ready_ms
from ordivon_capital.research.registration_protocol import identity


@pytest.fixture
def market(warm, monkeypatch):
    dsn = getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    with psycopg.connect(dsn) as db:
        db.execute(ledger.DDL)
    # BUSDT is ranked and can be displaced. AUSDT already owns the other slot.
    with closing(tape.writer(warm)) as db:
        tape.health(db, "public:BUSDT", "RECEIVING", "joined")
        row = dict(
            e="depthUpdate",
            s="BUSDT",
            E=NOW,
            T=NOW,
            U=11,
            u=12,
            pu=10,
            b=[["100", "10"]],
            a=[["100.01", "7"]],
        )
        packet = dict(stream="busdt@depth20@100ms", data=row, _epoch="joined")
        tape.commit(db, "public", "session", [[NOW * p0.MS + 2, 2, packet]])
    monkeypatch.setattr(ledger, "_clock", lambda db: NOW)
    return dsn, warm, TERMS | dict(symbol="BUSDT", experiment=uuid4().hex + uuid4().hex)


def register(dsn, root, spec):
    with psycopg.connect(dsn, autocommit=True) as db:
        return p0.register(db, root, **spec)


def leases(root):
    with closing(tape.reader(root)) as db:
        return selection.leases(db, NOW)


def abort(monkeypatch, dsn, root, spec, failure):
    with monkeypatch.context() as injection:
        if failure == "cutoff":
            injection.setattr(ledger, "_clock", lambda db: spec["entry_ms"])
            with pytest.raises(ValueError, match="PAST_DECISION"):
                register(dsn, root, spec)
        else:
            original = ledger._event

            def abort_after_insert(db, *args, **kwargs):
                receipt = original(db, *args, **kwargs)
                if failure == "pg_abort":
                    db.execute("SELECT 1/0")
                # Both inserts succeed. PostgreSQL rejects the actual COMMIT.
                db.execute(
                    "CREATE TEMP TABLE reject_commit(i int UNIQUE DEFERRABLE INITIALLY DEFERRED)"
                )
                db.execute("INSERT INTO reject_commit VALUES (1),(1)")
                return receipt

            injection.setattr(ledger, "_event", abort_after_insert)
            error = (
                psycopg.errors.DivisionByZero
                if failure == "pg_abort"
                else psycopg.errors.UniqueViolation
            )
            with pytest.raises(error):
                register(dsn, root, spec)


@pytest.mark.parametrize("failure", ["cutoff", "pg_abort", "deferred_commit"])
def test_rejected_registration_does_not_consume_a_slot(market, monkeypatch, failure):
    dsn, root, spec = market
    assert query("DEPTH", "CUSDT")["state"] == "FOCUS_REQUIRED"
    abort(monkeypatch, dsn, root, spec, failure)
    with psycopg.connect(dsn) as db:
        assert ledger._heads(db, eid=spec["experiment"]) == []
    assert (leases(root), query("DEPTH", "CUSDT")["state"]) == ({}, "FOCUS_REQUIRED")
    assert selection.focus(root, "CUSDT", 1, NOW)["state"] == "REQUESTED"


def test_restart_and_duplicate_return_the_same_receipt_and_reservation(market):
    dsn, root, spec = market
    initial = register(dsn, root, spec)
    assert initial["state"] == "REGISTERED"
    assert register(dsn, root, spec) == initial
    with psycopg.connect(dsn) as db:
        assert ledger._heads(db, eid=spec["experiment"]) == [initial]
        page = finance_next.recovery(
            db, dict(goal="RECOVER", experiment=spec["experiment"], pending_only=True)
        )
        assert page["matched"] == 1
        assert page["entries"][0]["call"]["args"]["opportunity"] == initial["opportunity"]
    assert leases(root) == {"BUSDT": ready_ms(spec)}
    assert selection.focus(root, "CUSDT", 1, NOW)["state"] == "CAPACITY"


@pytest.mark.parametrize("failure", ["cutoff", "pg_abort", "deferred_commit"])
def test_failed_overlap_neither_extends_nor_cancels_the_previous_hold(market, monkeypatch, failure):
    dsn, root, spec = market
    first = register(dsn, root, spec)
    second = spec | dict(entry_ms=spec["entry_ms"] + 1, exit_ms=spec["exit_ms"] + 60000)
    abort(monkeypatch, dsn, root, second, failure)
    with psycopg.connect(dsn) as db:
        assert ledger._heads(db, eid=spec["experiment"]) == [first]
    assert leases(root) == {"BUSDT": ready_ms(spec)}
    assert selection.focus(root, "CUSDT", 1, ready_ms(spec))["state"] == "REQUESTED"


def phases(root):
    with closing(tape.reader(root)) as db:
        return dict(db.execute("SELECT opportunity,phase FROM capture_claims"))


class Interrupted(BaseException):
    pass


@pytest.mark.parametrize("committed", [False, True])
def test_crash_reconciliation_after_reopening_both_databases(market, monkeypatch, committed):
    dsn, root, spec = market
    oid = identity(spec)
    point = "register" if committed else "_event"
    original = getattr(ledger, point)

    def interrupt(*args, **kwargs):
        original(*args, **kwargs)
        raise Interrupted()

    with monkeypatch.context() as fault:
        fault.setattr(ledger, point, interrupt)
        with pytest.raises(Interrupted):
            register(dsn, root, spec)
    # The caller saw no receipt in either trace. Only the exact PG owner can distinguish them.
    assert phases(root) == {oid: "PENDING"}
    assert selection.focus(root, "CUSDT", 1, NOW)["state"] == "CAPACITY"
    with psycopg.connect(dsn, autocommit=True) as db:
        rows = ledger._heads(db, oid=oid)
        assert len(rows) == int(committed)
        claims.reconcile_pending(db, root)
        claims.reconcile_pending(db, root)
    assert phases(root) == ({oid: "CONFIRMED"} if committed else {})
    if committed:
        assert register(dsn, root, spec) == rows[0]
        assert leases(root) == {"BUSDT": ready_ms(spec)}
    else:
        assert leases(root) == {}
        assert selection.focus(root, "CUSDT", 1, NOW)["state"] == "REQUESTED"


def test_racing_duplicate_and_conflicting_delivery_preserve_the_winner(market):
    dsn, root, spec = market
    race = Barrier(2)

    def submit():
        race.wait(timeout=10)
        return register(dsn, root, spec)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        first, duplicate = (f.result(timeout=15) for f in futures)
    assert first == duplicate
    changed = spec | dict(exit_ms=spec["exit_ms"] + 60000)
    with pytest.raises(ValueError, match="REGISTRATION_CONFLICT"):
        register(dsn, root, changed)
    with psycopg.connect(dsn) as db:
        assert ledger._heads(db, eid=spec["experiment"]) == [first]
    assert phases(root) == {first["opportunity"]: "CONFIRMED"}
    assert leases(root) == {"BUSDT": ready_ms(spec)}


def test_reconciliation_cannot_release_an_inflight_claim(market, monkeypatch):
    dsn, root, spec = market
    oid = identity(spec)
    inserted, finish = Event(), Event()
    original = ledger._event

    def pause(*args, **kwargs):
        receipt = original(*args, **kwargs)
        inserted.set()
        assert finish.wait(timeout=15)
        return receipt

    monkeypatch.setattr(ledger, "_event", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(register, dsn, root, spec)
        try:
            assert inserted.wait(timeout=10)
            with psycopg.connect(dsn, autocommit=True) as db:
                assert ledger._heads(db, oid=oid) == []
                db.execute("SET lock_timeout='300ms'")
                # A lock timeout or a structured unresolved result must both preserve the claim.
                with suppress(psycopg.errors.LockNotAvailable):
                    claims.reconcile(db, root, oid)
            assert phases(root) == {oid: "PENDING"}
            assert selection.focus(root, "CUSDT", 1, NOW)["state"] == "CAPACITY"
        finally:
            finish.set()
        assert future.result(timeout=10)["state"] == "REGISTERED"
    assert phases(root) == {oid: "CONFIRMED"}
    assert leases(root) == {"BUSDT": ready_ms(spec)}


def test_readback_with_different_terms_cannot_confirm_or_clear_a_claim(market):
    dsn, root, spec = market
    first = register(dsn, root, spec)
    oid = first["opportunity"]
    with closing(tape.writer(root)) as db, db:
        db.execute(
            "UPDATE capture_claims SET phase='PENDING',spec_digest=? WHERE opportunity=?",
            ("f" * 64, oid),
        )
    with psycopg.connect(dsn, autocommit=True) as db:
        assert claims.reconcile(db, root, oid) == "REVIEW"
        assert claims.reconcile_pending(db, root) == [
            dict(opportunity=oid, error="REGISTRATION_EFFECT_CONFLICT")
        ]
        assert ledger._heads(db, oid=oid) == [first]
    assert phases(root) == {oid: "PENDING"}
    assert leases(root) == {"BUSDT": ready_ms(spec)}


def test_lost_connection_after_commit_preserves_pending_until_fenced_readback(market, monkeypatch):
    dsn, root, spec = market
    oid = identity(spec)
    calls = []
    original = ledger.register

    def disconnect(db, **kwargs):
        calls.append(original(db, **kwargs))
        db.close()
        raise psycopg.OperationalError("lost acknowledgement")

    with monkeypatch.context() as fault:
        fault.setattr(ledger, "register", disconnect)
        with pytest.raises(ValueError, match="REGISTRATION_UNRESOLVED_CHECK_EFFECTS"):
            register(dsn, root, spec)
    assert len(calls) == 1
    assert phases(root) == {oid: "PENDING"}
    with psycopg.connect(dsn, autocommit=True) as db:
        assert ledger._heads(db, oid=oid) == calls
        claims.reconcile_pending(db, root)
    assert phases(root) == {oid: "CONFIRMED"}


def test_uncommitted_caller_transaction_cannot_create_capture_effects(market):
    dsn, root, spec = market
    with psycopg.connect(dsn, autocommit=True) as db, db.transaction():
        with pytest.raises(ValueError, match="INDEPENDENT_TRANSACTION_REQUIRED"):
            p0.register(db, root, **spec)
        assert ledger._heads(db, eid=spec["experiment"]) == []
    assert not leases(root)


@pytest.mark.parametrize("committed", [False, True])
def test_effects_read_path_never_claims_absence_or_dispatches_repairs(
    market, monkeypatch, committed
):
    dsn, root, spec = market
    oid = identity(spec)
    point = "register" if committed else "_event"
    original = getattr(ledger, point)

    def interrupt(*args, **kwargs):
        original(*args, **kwargs)
        raise Interrupted()

    with monkeypatch.context() as fault:
        fault.setattr(ledger, point, interrupt)
        with pytest.raises(Interrupted):
            register(dsn, root, spec)
    snapshot = finance_next.market(root, dict(goal="OVERVIEW"), True)
    assert snapshot["pendingCapture"] == 1
    assert any(c["args"]["query"]["goal"] == "EFFECTS" for c in snapshot["calls"])
    with psycopg.connect(dsn, autocommit=True, options="-c default_transaction_read_only=on") as db:
        r = finance_next.recovery(db, dict(goal="RECOVER", opportunity=oid, pending_only=True))
        expected = "CONFIRM_REQUIRED" if committed else "PENDING_RECHECK"
        assert r["capture"]["counts"] == {expected: 1}
        page = finance_next.recovery(db, r["capture"]["inspect"]["args"]["query"])
        assert page["automaticRetryAdmissible"] is False
        claim = page["entries"][0]
        assert claim["ledger"] == ("COMMITTED" if committed else "UNOBSERVED")
        assert claim["nextAction"] == "WAIT_FOR_SWEEP"
        assert claim["state"] == expected
        assert sum(v is None for v in claim["witness"]["observed"].values()) == (
            1 if committed else 2
        )
    assert phases(root) == {oid: "PENDING"}
    with psycopg.connect(dsn, autocommit=True) as db:
        claims.reconcile_pending(db, root)
        after = finance_next.recovery(db, dict(goal="EFFECTS", opportunity=oid))
        if committed:
            c = after["entries"][0]
            assert c["state"] == "CONFIRMED"
            assert c["witness"]["effects"] == c["witness"]["observed"]
        else:
            assert after["reason"] == "NO_REGISTRATIONS"


def test_legacy_and_independent_reservations_survive_explicit_compensation(market, monkeypatch):
    dsn, root, spec = market
    with closing(tape.writer(root)) as db, db:
        db.execute("INSERT INTO holds VALUES (?,?)", ("BUSDT", NOW + 5000))
    abort(monkeypatch, dsn, root, spec, "pg_abort")
    assert leases(root) == {"BUSDT": NOW + 5000}
    receipt = register(dsn, root, spec)
    with psycopg.connect(dsn, autocommit=True) as db:
        args = dict(goal="EFFECTS", opportunity=receipt["opportunity"])
        initial = finance_next.recovery(db, args)
        assert initial["legacyActive"] == 1
        with closing(tape.writer(root)) as local, local:
            local.execute(
                "DELETE FROM capture_claims WHERE opportunity=?", (receipt["opportunity"],)
            )
        retry = finance_next.recovery(db, args | dict(revision=initial["revision"]))
        assert retry["reason"] == "REVISION_CHANGED"
        missing = finance_next.recovery(db, retry["restart"]["args"]["query"])
        assert missing["counts"] == {"MISSING_CAPTURE": 1}
        assert missing["entries"][0]["nextAction"] == "REVIEW_BINDING"
        assert not phases(root)


def test_ack_lost_with_available_authoritative_read_returns_original_without_resubmission(
    market, monkeypatch
):
    dsn, root, spec = market
    actual = ledger.register
    saved = []

    def lose_ack(*args, **kwargs):
        saved.append(actual(*args, **kwargs))
        raise TimeoutError()

    monkeypatch.setattr(ledger, "register", lose_ack)
    result = register(dsn, root, spec)
    assert saved == [result]
    assert phases(root) == {identity(spec): "CONFIRMED"}
