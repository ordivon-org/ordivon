"""Actual PostgreSQL paper cursor and cash settlement contract."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.accounting.substrate import LedgerApplyStatus as S

DSN = os.environ.get("ORDIVON_CAPITAL_PG_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="disposable PostgreSQL DSN required")


def event(ledger, stream, ident, prev, delta=0, kind="quote"):
    return ledger.commit_paper_event(
        stream_id=stream, event_id=ident, predecessor=prev,
        document={"kind": kind, "id": ident}, cash_delta_minor=delta,
    )


def balance(ledger, stream):
    wallet, counterparty = ledger.paper_account_ids(stream)
    w, c = ledger.account(wallet), ledger.account(counterparty)
    assert w.credits_posted == c.debits_posted
    assert w.debits_posted == c.credits_posted
    assert w.debits_pending == w.credits_pending == c.debits_pending == c.credits_pending == 0
    return w.credits_posted - w.debits_posted


def test_paper_cursor_reopen_duplicate_conflict_gap_and_zero_cash():
    stream = str(uuid4())
    assert DSN
    with PostgresAccountingLedger(DSN, paper_events=True) as ledger:
        assert ledger.paper_event_cursor(stream) is None
        assert event(ledger, stream, "seed", None, 1000, "seed") == (S.CREATED, 1)
        assert event(ledger, stream, "quote:1", "seed") == (S.CREATED, 2)
        assert event(ledger, stream, "funding:1", "quote:1", -7, "funding") == (S.CREATED, 3)
    with PostgresAccountingLedger(DSN, paper_events=True) as ledger:
        assert ledger.paper_event_cursor(stream) == (3, "funding:1")
        assert event(ledger, stream, "seed", None, 1000, "seed") == (S.EXISTS, 1)
        assert event(ledger, stream, "funding:1", "quote:1", -8, "funding") == (S.ID_CONFLICT, 3)
        with pytest.raises(ValueError, match="predecessor"):
            event(ledger, stream, "late", "seed", 50)
        assert ledger.paper_event_cursor(stream) == (3, "funding:1")
        assert balance(ledger, stream) == 993
        assert event(ledger, stream, "fill:1", "funding:1", 12, "fill") == (S.CREATED, 4)
        assert balance(ledger, stream) == 1005


def test_cash_and_cursor_rollback_same_transaction(monkeypatch):
    stream = str(uuid4())
    assert DSN
    with PostgresAccountingLedger(DSN, paper_events=True) as ledger:
        assert event(ledger, stream, "seed", None, 1000, "seed") == (S.CREATED, 1)
        original = ledger._apply_in_transaction
        def fail_after_cash(db, **kwargs):
            assert original(db, **kwargs) == S.CREATED
            raise RuntimeError("injected failure after native cash write")
        with monkeypatch.context() as m:
            m.setattr(ledger, "_apply_in_transaction", fail_after_cash)
            with pytest.raises(RuntimeError, match="injected failure"):
                event(ledger, stream, "fill", "seed", -20, "fill")
        assert ledger.paper_event_cursor(stream) == (1, "seed")
        assert balance(ledger, stream) == 1000
        assert event(ledger, stream, "fill", "seed", -20, "fill") == (S.CREATED, 2)
        assert balance(ledger, stream) == 980


def test_two_consumers_cannot_fork_same_predecessor():
    stream = str(uuid4())
    assert DSN
    with PostgresAccountingLedger(DSN, paper_events=True) as ledger:
        assert event(ledger, stream, "seed", None, 1000, "seed") == (S.CREATED, 1)
        gate = Barrier(2)
        def worker(ident):
            gate.wait(timeout=10)
            try:
                return event(ledger, stream, ident, "seed", -10)
            except ValueError as exc:
                assert "predecessor" in str(exc)
                return "GAP"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, ("a", "b")))
        assert results.count((S.CREATED, 2)) == 1
        assert results.count("GAP") == 1
        assert ledger.paper_event_cursor(stream)[0] == 2
        assert balance(ledger, stream) == 990


def test_old_session_cannot_commit_after_owner_handoff():
    import psycopg
    from ordivon_capital.applications.paper_execution_journal import Journal, lock_key
    stream=str(uuid4())
    key=lock_key(stream)
    with PostgresAccountingLedger(DSN,paper_events=True) as ledger, psycopg.connect(DSN,autocommit=True) as first, psycopg.connect(DSN,autocommit=True) as second:
        assert first.execute("SELECT pg_try_advisory_lock(%s)",(key,)).fetchone()[0]
        old=Journal(DSN,stream,ledger,owner=(first,key))
        old.append("seed",{"kind":"seed"},100)
        assert first.execute("SELECT pg_advisory_unlock(%s)",(key,)).fetchone()[0]
        assert second.execute("SELECT pg_try_advisory_lock(%s)",(key,)).fetchone()[0]
        new=Journal(DSN,stream,ledger,owner=(second,key))
        with pytest.raises(RuntimeError,match="owner lost"):
            old.append("late",{"kind":"fill"},-99)
        new.append("next",{"kind":"fill"},-5)
        assert new.balance()==95 and new.cursor==(2,"next")
