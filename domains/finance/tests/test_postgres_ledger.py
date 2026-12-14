"""Physical PostgreSQL-first accounting contract against a dedicated disposable cluster."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from ordivon_capital.accounting.durable import (
    CapitalAccountNamespace,
    CapitalAccountRole,
    binding_for_namespace,
)
from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.accounting.substrate import (
    AccountingAccount,
    AccountingOperation,
    LedgerApplyStatus,
    reservation_instruction,
    resolution_instruction,
    stable_accounting_id,
)


def test_pg_reserve_void_post_restart_and_exact_replay(disposable_pg_dsn):
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        ns = CapitalAccountNamespace("owner:test", "parcel:usd:test")
        fund = AccountingAccount(stable_accounting_id("test", "fund"))
        available = ns.account(CapitalAccountRole.AVAILABLE)
        encumbrance = ns.account(CapitalAccountRole.ENCUMBRANCE)
        for account in (fund, available, encumbrance):
            assert ledger.create_account(account) == LedgerApplyStatus.CREATED
        assert ledger.apply_immediate_transfer(
            transfer_id=stable_accounting_id("test", "funding"),
            debit_account_id=fund.account_id,
            credit_account_id=available.account_id,
            amount=1000,
        ) == LedgerApplyStatus.CREATED
        first = binding_for_namespace(
            namespace=ns, reservation_ref="reservation:first", amount=700
        )
        assert ledger.apply_instruction(reservation_instruction(first)) == LedgerApplyStatus.CREATED
        over = binding_for_namespace(
            namespace=ns, reservation_ref="reservation:over", amount=400
        )
        assert ledger.apply_instruction(reservation_instruction(over)) == LedgerApplyStatus.EXCEEDS_CREDITS
        release = resolution_instruction(
            binding=first, operation=AccountingOperation.VOID_PENDING_TRANSFER,
            resolution_ref="effect:release",
        )
        assert ledger.apply_instruction(release) == LedgerApplyStatus.CREATED
        second = binding_for_namespace(
            namespace=ns, reservation_ref="reservation:second", amount=600
        )
        assert ledger.apply_instruction(reservation_instruction(second)) == LedgerApplyStatus.CREATED
        consume = resolution_instruction(
            binding=second, operation=AccountingOperation.POST_PENDING_TRANSFER,
            resolution_ref="effect:consume",
        )
        assert ledger.apply_instruction(consume) == LedgerApplyStatus.CREATED
    with PostgresAccountingLedger(disposable_pg_dsn) as reopened:
        assert reopened.apply_instruction(consume) == LedgerApplyStatus.EXISTS
        assert reopened.account(ns.available_account_id).debits_pending == 0
        assert reopened.account(ns.available_account_id).debits_posted == 600
        assert reopened.account(ns.encumbrance_account_id).credits_posted == 600
        late = resolution_instruction(
            binding=second, operation=AccountingOperation.VOID_PENDING_TRANSFER,
            resolution_ref="effect:late-release",
        )
        assert reopened.apply_instruction(late) == LedgerApplyStatus.PENDING_TRANSFER_ALREADY_POSTED


@pytest.mark.parametrize("same_amount", [True, False])
def test_pg_concurrent_transfer_identity_and_balance_are_one_commit(disposable_pg_dsn, same_amount):
    with PostgresAccountingLedger(disposable_pg_dsn) as store:
        for n in (101, 202):
            assert store.create_account(AccountingAccount(n)) == LedgerApplyStatus.CREATED
    gate = Barrier(12)
    amounts = [7] * 12 if same_amount else [7 if i % 2 else 9 for i in range(12)]
    def operation(amount):
        gate.wait(timeout=25)
        with PostgresAccountingLedger(disposable_pg_dsn) as store:
            return store.apply_immediate_transfer(
                transfer_id=303, debit_account_id=101, credit_account_id=202,
                amount=amount,
            )
    with ThreadPoolExecutor(max_workers=12) as pool:
        states = list(pool.map(operation, amounts))
    assert states.count(LedgerApplyStatus.CREATED) == 1
    assert set(states) <= {LedgerApplyStatus.CREATED, LedgerApplyStatus.EXISTS, LedgerApplyStatus.ID_CONFLICT}
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        item = ledger.transfer(303)
        assert item is not None
        assert ledger.account(101).debits_posted == item.amount
        assert ledger.account(202).credits_posted == item.amount


def test_pg_concurrent_account_identity(disposable_pg_dsn):
    gate = Barrier(10)
    def operation(_):
        gate.wait(timeout=25)
        with PostgresAccountingLedger(disposable_pg_dsn) as store:
            return store.create_account(AccountingAccount(505, True))
    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(operation, range(10)))
    assert statuses.count(LedgerApplyStatus.CREATED) == 1
    assert statuses.count(LedgerApplyStatus.EXISTS) == 9
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        assert ledger.create_account(AccountingAccount(505, False)) == LedgerApplyStatus.ID_CONFLICT




def test_pg_concurrent_scarcity_is_one_serializable_balance(disposable_pg_dsn):
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        assert ledger.create_account(AccountingAccount(701)) == LedgerApplyStatus.CREATED
        assert ledger.create_account(AccountingAccount(702, True)) == LedgerApplyStatus.CREATED
        assert ledger.create_account(AccountingAccount(703)) == LedgerApplyStatus.CREATED
        assert ledger.apply_immediate_transfer(
            transfer_id=711, debit_account_id=701, credit_account_id=702, amount=1000,
        ) == LedgerApplyStatus.CREATED
    gate=Barrier(2)
    def reserve(identity):
        gate.wait(timeout=15)
        with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
            return ledger.apply_immediate_transfer(
                transfer_id=identity, debit_account_id=702, credit_account_id=703,
                amount=700,
            )
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes=list(pool.map(reserve,(712,713)))
    assert sorted(outcomes)==sorted((
        LedgerApplyStatus.CREATED, LedgerApplyStatus.EXCEEDS_CREDITS
    ))
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        assert ledger.account(702).debits_posted == 700
        assert ledger.account(703).credits_posted == 700


def test_pg_twelve_concurrent_cold_schema_admissions_have_one_authority(disposable_pg_dsn):
    import psycopg
    with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
        db.execute("DROP SCHEMA IF EXISTS ordivon_capital CASCADE")
    gate=Barrier(12)
    def bootstrap(_):
        gate.wait(timeout=20)
        return PostgresAccountingLedger(disposable_pg_dsn)
    with ThreadPoolExecutor(max_workers=12) as pool:
        stores=list(pool.map(bootstrap, range(12)))
    assert len(stores)==12
    with psycopg.connect(disposable_pg_dsn) as db:
        assert db.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='ordivon_capital'"
        ).fetchone()[0]==2







def test_pg_rejects_counterfeit_existing_accounts_schema(disposable_pg_dsn):
    """A same-name table is not proof of the authoritative accounting contract."""
    import psycopg

    with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
        db.execute("DROP SCHEMA IF EXISTS ordivon_capital CASCADE")
        db.execute("CREATE SCHEMA ordivon_capital")
        db.execute(
            "CREATE TABLE ordivon_capital.accounts(id TEXT PRIMARY KEY)"
        )
    try:
        with pytest.raises(RuntimeError, match="schema"):
            PostgresAccountingLedger(disposable_pg_dsn)
    finally:
        with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
            db.execute("DROP SCHEMA IF EXISTS ordivon_capital CASCADE")
        # Reestablish a canonical empty schema for other tests.
        PostgresAccountingLedger(disposable_pg_dsn)

def test_pg_rejects_counterfeit_existing_balance_check(disposable_pg_dsn):
    """Matching column types and CHECK count do not imply negative-balance safety."""
    import psycopg

    PostgresAccountingLedger(disposable_pg_dsn).close()
    with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
        db.execute(
            "ALTER TABLE ordivon_capital.accounts "
            "DROP CONSTRAINT accounts_debits_pending_check"
        )
        db.execute(
            "ALTER TABLE ordivon_capital.accounts "
            "ADD CONSTRAINT counterfeit_check CHECK (debits_pending > -100)"
        )
    try:
        with pytest.raises(RuntimeError, match="schema"):
            PostgresAccountingLedger(disposable_pg_dsn)
    finally:
        with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
            db.execute("DROP SCHEMA IF EXISTS ordivon_capital CASCADE")
        PostgresAccountingLedger(disposable_pg_dsn)

def test_pg_rejects_unlogged_accounting_authority(disposable_pg_dsn):
    """An unlogged table cannot supply crash-durable accounting receipts."""
    import psycopg

    PostgresAccountingLedger(disposable_pg_dsn).close()
    with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
        db.execute("ALTER TABLE ordivon_capital.transfers SET UNLOGGED")
    try:
        with pytest.raises(RuntimeError, match="schema"):
            PostgresAccountingLedger(disposable_pg_dsn)
    finally:
        with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
            db.execute("DROP SCHEMA IF EXISTS ordivon_capital CASCADE")
        PostgresAccountingLedger(disposable_pg_dsn)


def test_pg_partial_post_is_one_atomic_resolution_and_releases_remainder(disposable_pg_dsn):
    ns = CapitalAccountNamespace("owner:partial", "parcel:usd:partial")
    fund = AccountingAccount(stable_accounting_id("test-partial", "fund"))
    b = binding_for_namespace(namespace=ns, reservation_ref="partial:700", amount=700)
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        for account in (fund, ns.account(CapitalAccountRole.AVAILABLE),
                        ns.account(CapitalAccountRole.ENCUMBRANCE)):
            assert ledger.create_account(account) is LedgerApplyStatus.CREATED
        assert ledger.apply_immediate_transfer(
            transfer_id=stable_accounting_id("test-partial", "funding"),
            debit_account_id=fund.account_id, credit_account_id=ns.available_account_id,
            amount=1000,
        ) is LedgerApplyStatus.CREATED
        assert ledger.apply_instruction(reservation_instruction(b)) is LedgerApplyStatus.CREATED
        consumed = resolution_instruction(
            binding=b, operation=AccountingOperation.POST_PENDING_TRANSFER,
            resolution_ref="effect:partial-terminal", posted_amount=240,
        )
        assert consumed is not None
        assert ledger.apply_instruction(consumed) is LedgerApplyStatus.CREATED
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        assert ledger.apply_instruction(consumed) is LedgerApplyStatus.EXISTS
        available = ledger.account(ns.available_account_id)
        encumbrance = ledger.account(ns.encumbrance_account_id)
        assert available.debits_pending == 0
        assert available.debits_posted == 240
        assert available.credits_posted == 1000
        assert encumbrance.credits_pending == 0
        assert encumbrance.credits_posted == 240
        assert ledger.transfer(b.pending_transfer_id).status == "POSTED"
        assert ledger.transfer(consumed.transfer_id).amount == 240
        assert ledger.apply_instruction(
            resolution_instruction(
                binding=b, operation=AccountingOperation.POST_PENDING_TRANSFER,
                resolution_ref="effect:another-post", posted_amount=100,
            )
        ) is LedgerApplyStatus.PENDING_TRANSFER_ALREADY_POSTED
        later = binding_for_namespace(
            namespace=ns, reservation_ref="partial:remaining-available", amount=760,
        )
        assert ledger.apply_instruction(reservation_instruction(later)) is LedgerApplyStatus.CREATED


def test_pg_rejects_overposting_without_mutating_pending_balance(disposable_pg_dsn):
    ns = CapitalAccountNamespace("owner:partial", "parcel:usd:bounds")
    b = binding_for_namespace(namespace=ns, reservation_ref="partial:300", amount=300)
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        for acct in (ns.account(CapitalAccountRole.AVAILABLE),
                     ns.account(CapitalAccountRole.ENCUMBRANCE)):
            assert ledger.create_account(acct) is LedgerApplyStatus.CREATED
        ledger.apply_immediate_transfer(
            transfer_id=stable_accounting_id("test-partial", "seed"),
            debit_account_id=ns.encumbrance_account_id,
            credit_account_id=ns.available_account_id, amount=300,
        )
        assert ledger.apply_instruction(reservation_instruction(b)) is LedgerApplyStatus.CREATED
        from ordivon_capital.accounting.substrate import AccountingInstruction
        over = AccountingInstruction(
            operation=AccountingOperation.POST_PENDING_TRANSFER,
            transfer_id=stable_accounting_id("test-partial", "over"),
            debit_account_id=b.source_account_id,
            credit_account_id=b.encumbrance_account_id,
            amount=301, pending_id=b.pending_transfer_id,
        )
        assert ledger.apply_instruction(over) is LedgerApplyStatus.PENDING_TRANSFER_AMOUNT_MISMATCH
        assert ledger.account(b.source_account_id).debits_pending == 300
        assert ledger.account(b.encumbrance_account_id).credits_pending == 300
        assert ledger.transfer(over.transfer_id) is None



@pytest.mark.parametrize("posted", [1, 77, 699, 700])
def test_pg_partial_post_accounting_identity_at_boundary_values(disposable_pg_dsn, posted: int):
    ns = CapitalAccountNamespace("owner:partial", "parcel:usd:boundary")
    fund = AccountingAccount(stable_accounting_id("test-partial-bound", "fund"))
    b = binding_for_namespace(namespace=ns, reservation_ref="partial:bound", amount=700)
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        for account in (fund, ns.account(CapitalAccountRole.AVAILABLE),
                        ns.account(CapitalAccountRole.ENCUMBRANCE)):
            assert ledger.create_account(account) == LedgerApplyStatus.CREATED
        assert ledger.apply_immediate_transfer(
            transfer_id=stable_accounting_id("test-partial-bound", "funding"),
            debit_account_id=fund.account_id, credit_account_id=ns.available_account_id,
            amount=1000,
        ) == LedgerApplyStatus.CREATED
        assert ledger.apply_instruction(reservation_instruction(b)) == LedgerApplyStatus.CREATED
        resolution = resolution_instruction(
            binding=b, operation=AccountingOperation.POST_PENDING_TRANSFER,
            resolution_ref="partial:bound:effect", posted_amount=posted,
        )
        assert ledger.apply_instruction(resolution) == LedgerApplyStatus.CREATED
        available = ledger.account(ns.available_account_id)
        held = ledger.account(ns.encumbrance_account_id)
        assert available.debits_pending == 0
        assert available.debits_posted == posted
        assert available.credits_posted - available.debits_posted == 1000 - posted
        assert held.credits_pending == 0
        assert held.credits_posted == posted
        assert ledger.transfer(resolution.transfer_id).amount == posted


def test_pg_partial_resolve_competing_once(disposable_pg_dsn):
    ns = CapitalAccountNamespace("owner:partial", "parcel:usd:race")
    fund = AccountingAccount(stable_accounting_id("partial-race", "fund"))
    b = binding_for_namespace(namespace=ns, reservation_ref="partial:race", amount=700)
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        for account in (fund, ns.account(CapitalAccountRole.AVAILABLE),
                        ns.account(CapitalAccountRole.ENCUMBRANCE)):
            assert ledger.create_account(account) == LedgerApplyStatus.CREATED
        assert ledger.apply_immediate_transfer(
            transfer_id=stable_accounting_id("partial-race", "funding"),
            debit_account_id=fund.account_id, credit_account_id=ns.available_account_id,
            amount=1000,
        ) == LedgerApplyStatus.CREATED
        assert ledger.apply_instruction(reservation_instruction(b)) == LedgerApplyStatus.CREATED
    gate = Barrier(2)
    def resolve(value: int):
        resolution = resolution_instruction(
            binding=b, operation=AccountingOperation.POST_PENDING_TRANSFER,
            resolution_ref=f"partial:race:{value}", posted_amount=value,
        )
        gate.wait(timeout=15)
        with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
            return ledger.apply_instruction(resolution)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(resolve, (240, 310)))
    assert results.count(LedgerApplyStatus.CREATED) == 1
    assert results.count(LedgerApplyStatus.PENDING_TRANSFER_ALREADY_POSTED) == 1
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        actual = ledger.account(ns.available_account_id)
        assert actual.debits_pending == 0
        assert actual.debits_posted in (240, 310)
        assert ledger.account(ns.encumbrance_account_id).credits_posted == actual.debits_posted



def test_pg_partial_post_readback_refines_history_including_status(disposable_pg_dsn):
    from ordivon_capital.accounting.durable import (
        DurableReservationHistory,
        LedgerReconciliationStanding,
        LedgerTransferObservation,
        ReservationStanding,
        reconcile_durable_history,
    )
    ns = CapitalAccountNamespace("owner:partial", "parcel:usd:durable-refinement")
    fund = AccountingAccount(stable_accounting_id("partial-refinement", "fund"))
    b = binding_for_namespace(namespace=ns, reservation_ref="partial:refinement", amount=700)
    resolution = resolution_instruction(
        binding=b, operation=AccountingOperation.POST_PENDING_TRANSFER,
        resolution_ref="partial:refinement:post", posted_amount=240,
    )
    assert resolution is not None
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        for account in (fund, ns.account(CapitalAccountRole.AVAILABLE),
                        ns.account(CapitalAccountRole.ENCUMBRANCE)):
            assert ledger.create_account(account) is LedgerApplyStatus.CREATED
        assert ledger.apply_immediate_transfer(
            transfer_id=stable_accounting_id("partial-refinement", "funding"),
            debit_account_id=fund.account_id, credit_account_id=ns.available_account_id,
            amount=1000,
        ) is LedgerApplyStatus.CREATED
        assert ledger.apply_instruction(reservation_instruction(b)) is LedgerApplyStatus.CREATED
        assert ledger.apply_instruction(resolution) is LedgerApplyStatus.CREATED
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        p = ledger.transfer(b.pending_transfer_id)
        r = ledger.transfer(resolution.transfer_id)
        assert p is not None and r is not None
        assert p.status == "POSTED" and r.status == "POSTED"
        pending = LedgerTransferObservation(
            p.transfer_id, AccountingOperation.PENDING, p.amount, 0, status=p.status
        )
        terminal = LedgerTransferObservation(
            r.transfer_id, AccountingOperation.POST_PENDING_TRANSFER,
            r.amount, r.pending_id, status=r.status,
        )
        history = DurableReservationHistory(
            b, ReservationStanding.CONSUMED, "partial:refinement:post", posted_amount=240
        )
        verified = reconcile_durable_history(
            history=history, pending=pending, resolution=terminal
        )
        assert verified.standing is LedgerReconciliationStanding.MATCH
        forged = LedgerTransferObservation(
            p.transfer_id, AccountingOperation.PENDING, p.amount, 0, status="PENDING"
        )
        assert reconcile_durable_history(
            history=history, pending=forged, resolution=terminal
        ).standing is LedgerReconciliationStanding.CONTRADICTION_NO_REPAIR


def _seed_paper_account(db, order):
    ns = order.namespace
    fund = AccountingAccount(stable_accounting_id("test-fund", order.account))
    for account in (fund, ns.account(CapitalAccountRole.AVAILABLE),
                    ns.account(CapitalAccountRole.ENCUMBRANCE)):
        assert db.create_account(account) == LedgerApplyStatus.CREATED
    assert db.apply_immediate_transfer(
        transfer_id=stable_accounting_id("seed", order.account),
        debit_account_id=fund.account_id, credit_account_id=ns.available_account_id,
        amount=3000000000,
    ) == LedgerApplyStatus.CREATED


def test_pg_binance_paper_one_claim_partial_terminal_and_account_budget(disposable_pg_dsn):
    from dataclasses import replace
    from uuid import uuid4

    from ordivon_capital.applications.paper_order_reservation import PaperOrder, PaperReservations
    account="paper-"+uuid4().hex
    order=PaperOrder(account,"qqq-1","QQQUSDT","SELL","SHORT","0.04",2500000000)
    ns=order.namespace
    with PostgresAccountingLedger(disposable_pg_dsn) as db:
        _seed_paper_account(db, order)
        store=PaperReservations(db)
        assert store.stage(order)=="STAGED"
        with pytest.raises(ValueError):
            store.stage(replace(order,side="BUY"))
        second=replace(order,client_id="spy-1",symbol="SPYUSDT")
        with pytest.raises(ValueError,match="EXCEEDS_CREDITS"):
            store.stage(second)
        assert store.inspect(second) is None
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert sum(pool.map(store.claim_once,[order]*4))==1
    with PostgresAccountingLedger(disposable_pg_dsn) as db:
        store=PaperReservations(db)
        assert store.stage(order)=="EFFECT_UNKNOWN" and not store.claim_once(order)
        row=dict(clientOrderId=order.client_id,venueOrderId="42",instrumentId=order.symbol,side="SELL",positionSide="SHORT")
        reality=dict(accountRef=account,venue="BINANCE",readAuthorityStanding="READ_ATTESTED",
            externalFinancialWriteAttempted=False,orderHistory=[],fills=[],coverage={"fillsComplete":False})
        assert store.resolve(order,reality)=="EFFECT_UNKNOWN"
        reality["orderHistory"]=[dict(row,status="CANCELED",originalQty="0.04",executedQty="0.01")]
        reality["fills"]=[dict(row,venueTradeId="7",qty="0.01",price="600.00")]
        assert store.resolve(order,reality)=="EFFECT_UNKNOWN"
        reality["coverage"]["fillsComplete"]=True
        assert store.resolve(order,dict(reality,accountRef="foreign"))=="EFFECT_UNKNOWN"
        for bad in (
            dict(reality, fills=[dict(reality["fills"][0], clientOrderId="foreign")]),
            dict(reality, orderHistory=[dict(reality["orderHistory"][0], status="PENDING_CANCEL")]),
            dict(reality, fills=[dict(reality["fills"][0], venueOrderId=None)]),
        ):
            assert store.resolve(order, bad) == "EFFECT_UNKNOWN"
        assert db.account(ns.available_account_id).debits_pending==2500000000
        assert store.resolve(order,reality)=="POSTED"
        assert store.resolve(order,reality)=="POSTED"
        assert db.account(ns.available_account_id).debits_pending==0
        assert db.account(ns.available_account_id).debits_posted==600000000
        reality["fills"][0]["price"]="610"
        with pytest.raises(ValueError,match="conflict"):
            store.resolve(order,reality)
        smaller=replace(second,cap_minor=2400000000)
        assert store.stage(smaller)=="STAGED"
        assert store.claim_once(smaller)
        reality.update(orderHistory=[dict(row,clientOrderId="spy-1",venueOrderId="51",instrumentId="SPYUSDT",status="EXPIRED",originalQty="0.04",executedQty="0")],fills=[])
        assert store.resolve(smaller,reality)=="VOIDED"
        assert db.account(ns.available_account_id).debits_pending==0


@pytest.mark.parametrize("status", ["FILLED", "CANCELED"])
def test_pg_terminal_owner_is_unique_per_account_symbol_and_venue_order(disposable_pg_dsn, status):
    from dataclasses import replace

    from ordivon_capital.applications.paper_order_reservation import (
        ACCOUNT,
        PaperOrder,
        PaperReservations,
        budget_view,
    )

    unit = 10**8
    first = PaperOrder(ACCOUNT, "first", "QQQUSDT", "SELL", "SHORT", "1", unit)
    second = replace(first, client_id="second")
    other_symbol = replace(first, client_id="third", symbol="SPYUSDT")

    def receipt(o, oid, outcome=status):
        # Synthetic normalized account trades carry order ID, not necessarily client ID.
        key = dict(venueOrderId=oid, instrumentId=o.symbol, side=o.side, positionSide=o.leg)
        filled = outcome == "FILLED"
        return dict(
            accountRef=o.account, venue="BINANCE", readAuthorityStanding="READ_ATTESTED",
            externalFinancialWriteAttempted=False, coverage={"fillsComplete": True},
            orderHistory=[dict(key, clientOrderId=o.client_id, status=outcome,
                               originalQty="1", executedQty="1" if filled else "0")],
            fills=[dict(key, venueTradeId="7", qty="1", price="1")] if filled else [],
        )

    terminal = "POSTED" if status == "FILLED" else "VOIDED"
    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        store = PaperReservations(ledger)
        store.initialize_budget()
        for o in (first, second, other_symbol):
            assert store.stage(o) == "STAGED" and store.claim_once(o)
        race = Barrier(2)

        def resolve(o):
            race.wait(timeout=10)
            try:
                return store.resolve(o, receipt(o, "42"))
            except ValueError as exc:
                assert "venue order" in str(exc)
                return "CONFLICT"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(resolve, [first, second]))
        assert sorted(results) == ["CONFLICT", terminal]
        winner, loser = (first, second) if results[0] == terminal else (second, first)

    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        store = PaperReservations(ledger)
        before = ledger._atomic(budget_view)
        assert before["pending_minor"] == 2 * unit
        assert before["used_minor"] == (unit if status == "FILLED" else 0)
        assert store.inspect(loser) == "EFFECT_UNKNOWN" and not store.claim_once(loser)
        assert store.resolve(winner, receipt(winner, "42")) == terminal
        with pytest.raises(ValueError, match="invalid Paper venue order"):
            store.resolve(loser, receipt(loser, "042"))
        with pytest.raises(ValueError, match="already bound"):
            store.resolve(loser, receipt(loser, 42))
        assert store.inspect(loser) == "EFFECT_UNKNOWN"
        late = receipt(winner, "42", "CANCELED" if status == "FILLED" else "FILLED")
        with pytest.raises(ValueError, match="terminal evidence conflict"):
            store.resolve(winner, late)
        assert ledger._atomic(budget_view) == before
        other_account = replace(winner, account="independent-paper-account")
        _seed_paper_account(ledger, other_account)
        assert store.stage(other_account) == "STAGED" and store.claim_once(other_account)
        assert store.resolve(other_account, receipt(other_account, "42")) == terminal
        assert ledger._atomic(budget_view) == before
        # Same order and trade numbers on two symbols in one account snapshot.
        mixed = receipt(other_symbol, "42")
        foreign = receipt(winner, "42", "FILLED")
        mixed["orderHistory"].extend(foreign["orderHistory"])
        mixed["fills"].extend(foreign["fills"])
        assert store.resolve(other_symbol, mixed) == terminal
        assert store.resolve(other_symbol, receipt(other_symbol, "42")) == terminal
        assert ledger._atomic(budget_view)["used_minor"] == (2 * unit if status == "FILLED" else 0)
        assert store.resolve(loser, receipt(loser, "43")) == terminal
        assert ledger._atomic(budget_view)["pending_minor"] == 0


@pytest.mark.parametrize("account,terms,lifecycle,diagnostic", [
    ("paper", {"symbol": "QQQUSDT"}, {"venueOrderId": "42"}, "duplicate"),
    ("paper", {}, {"venueOrderId": "42"}, "invalid"),
    ("paper", {"symbol": None}, {"venueOrderId": "42"}, "invalid"),
    ("paper", {"symbol": " QQQUSDT"}, {"venueOrderId": "42"}, "invalid"),
    (" ", {"symbol": "QQQUSDT"}, {"venueOrderId": "42"}, "invalid"),
    ("paper", {"symbol": "QQQUSDT"}, None, "invalid"),
    ("paper", {"symbol": "QQQUSDT"}, {}, "invalid"),
    ("paper", {"symbol": "QQQUSDT"}, {"venueOrderId": None}, "invalid"),
    ("paper", {"symbol": "QQQUSDT"}, {"venueOrderId": ""}, "invalid"),
    ("paper", {"symbol": "QQQUSDT"}, {"venueOrderId": "042"}, "invalid"),
])
def test_pg_legacy_receipt_conflicts_block_migration_without_rewriting_history(
    disposable_pg_dsn, account, terms, lifecycle, diagnostic,
):
    from psycopg.types.json import Jsonb

    from ordivon_capital.applications.paper_order_reservation import PaperReservations

    with PostgresAccountingLedger(disposable_pg_dsn) as ledger:
        PaperReservations(ledger)
        ids = ["a", "b"] if diagnostic == "duplicate" else ["a"]

        def legacy_rows(db):
            # Only this test's disposable DB: reproduce the pre-index table.
            db.execute("DROP INDEX IF EXISTS ordivon_capital.paper_symbol_order")
            db.execute("""ALTER TABLE ordivon_capital.paper_order_reservations
                DROP CONSTRAINT IF EXISTS paper_venue_identity""")
            for client in ids:
                db.execute("""
                    INSERT INTO ordivon_capital.paper_order_reservations
                        (account_ref, client_id, terms, state, resolution)
                    VALUES (%s, %s, %s, 'VOIDED', %s)
                """, (account, client, Jsonb(terms), Jsonb({"lifecycle": lifecycle})))

        def snapshot(db):
            return [db.execute(f"SELECT * FROM ordivon_capital.{table} ORDER BY 1, 2").fetchall()
                    for table in ("paper_order_reservations", "accounts", "transfers")]

        ledger._atomic(legacy_rows)
        before = ledger._atomic(snapshot)
        assert len(before[0]) == len(ids)
        with pytest.raises(ValueError, match=f"{diagnostic} Paper venue order; reconcile"):
            PaperReservations(ledger)
        assert ledger._atomic(snapshot) == before
