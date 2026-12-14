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


def test_shared_paper_budget_rollback_partial_fill_and_reductions(monkeypatch):
    import psycopg

    from ordivon_capital.applications.equity_perp_paper_ledger import Execution
    from ordivon_capital.applications.equity_perp_paper_product import SEED, Plan, RunConfig
    from ordivon_capital.applications.paper_execution_journal import Journal
    from ordivon_capital.applications.paper_hourly_history import latest_complete_close
    from ordivon_capital.applications.paper_order_reservation import BudgetExceeded, budget_view
    from ordivon_capital.markets.equity_perp_product import Book, Rules
    now=1_800_000_010_000
    close=latest_complete_close(now)
    def trader(symbol):
        cfg=RunConfig(symbol,"finance-"+symbol.lower()+"-usd-m-hourly-v2","0.01","0.0004","hourly-directional-v2",clip_lots=2)
        ex=Execution(Journal(DSN,cfg.stream+":execution",ledger),cfg)
        return ex,ex.load({},now=now,due=now+100000)
    def intent(ex,state,target,depth="1",price="300000"):
        sym=ex.config.symbol
        rules=Rules(sym,sym[:-4],".01",".01",".01",".01","10","5")
        book=Book(now+1+len(state.fills),price,price,depth,depth)
        plan=Plan.towards(ex.config,state.lots,close,target,book,price,rules)
        return ex.commit(state,f"intent:{len(state.fills)+1}",{"kind":"intent","plan":plan.document()})
    def fill(ex,state):
        return ex.commit(state,f"fill:intent:{len(state.fills)+1}",{"kind":"fill","observed":state.pending.expected_fill(ex.config)})
    def check(used,pending):
        with psycopg.connect(DSN) as db:
            assert budget_view(db)==dict(limit_minor=SEED, used_minor=used, pending_minor=pending, available_minor=SEED-used-pending)
    with PostgresAccountingLedger(DSN,paper_events=True) as ledger:
        # Unique streams allow repeated runs on the same disposable database.
        prefix=uuid4().hex[:6].upper()
        a,s=trader(prefix+"QQQUSDT")
        b,t=trader(prefix+"SPYUSDT")
        check(0,0)
        s=intent(a,s,2,"0.01")
        check(0,SEED*6//10)
        with pytest.raises(BudgetExceeded):
            intent(b,t,-2)
        assert b.journal.cursor==(1,"seed")
        original=ledger.apply_instruction_in_transaction
        def interrupt(*args):
            original(*args)
            raise RuntimeError("interrupt")
        with monkeypatch.context() as m:
            m.setattr(ledger,"apply_instruction_in_transaction",interrupt)
            with pytest.raises(RuntimeError,match="interrupt"):
                fill(a,s)
        assert a.journal.cursor==(2,"intent:1") and a.journal.balance()==SEED
        check(0,SEED*6//10)
        s=fill(a,s)
        check(SEED*3//10,0)
        t=fill(b,intent(b,t,-2,price="350000"))
        check(SEED,0)
        s=fill(a,intent(a,s,0,price="290000"))
        check(SEED*7//10,0)
        t=fill(b,intent(b,t,0,price="360000"))
        check(0,0)
        assert s.lots==t.lots==0
