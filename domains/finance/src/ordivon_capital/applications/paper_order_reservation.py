"""Paper-only account-wide gross exposure limits and atomic order reconciliation."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from functools import partial
from typing import Literal

from psycopg.errors import CheckViolation, UniqueViolation
from psycopg.types.json import Jsonb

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
from ordivon_capital.applications.equity_perp_paper_product import (
    SCALE,
    SEED,
    Plan,
    minor,
    number,
    require,
)
from ordivon_capital.trading.execution_reconciliation import (
    reconcile_fix_intent,
    venue_order_fills,
)


class BudgetExceeded(ValueError):
    pass


def namespace(account):
    return CapitalAccountNamespace(account, "paper:binance:usdm:gross-usdt:8")


ACCOUNT = "paper:equity-usdm:hourly-v2"
LIMIT = namespace(ACCOUNT)


def budget_view(db):
    lookup = PostgresAccountingLedger._account_in_transaction
    free = lookup(db, LIMIT.available_account_id)
    held = lookup(db, LIMIT.encumbrance_account_id)
    used = held.credits_posted - held.debits_posted
    available = free.credits_posted - free.debits_posted - free.debits_pending
    require(
        used >= 0
        and available >= 0
        and free.debits_pending == held.credits_pending
        and used + available + free.debits_pending == SEED,
        "Paper account exposure mismatch",
    )
    return dict(
        limit_minor=SEED,
        used_minor=used,
        pending_minor=free.debits_pending,
        available_minor=available,
    )


@dataclass(frozen=True)
class PaperOrder:
    account: str
    client_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    leg: Literal["LONG", "SHORT"]
    quantity: str
    cap_minor: int

    def __post_init__(self):
        require(
            bool(self.account) and self.account == self.account.strip()
            and bool(re.fullmatch(r"[A-Za-z0-9_:-]{1,36}", self.client_id)),
            "invalid order identity",
        )
        require(bool(re.fullmatch("[A-Z0-9]+USDT", self.symbol)), "invalid USD-M symbol")
        require(self.side in ("BUY", "SELL") and self.leg in ("LONG", "SHORT"), "invalid hedge leg")
        require(
            number(self.quantity) > 0 and type(self.cap_minor) is int and self.cap_minor > 0,
            "invalid budget",
        )

    @property
    def namespace(self):
        return namespace(self.account)

    @property
    def binding(self):
        return binding_for_namespace(
            namespace=self.namespace,
            reservation_ref=json.dumps([self.account, self.client_id]),
            amount=self.cap_minor,
        )

    @property
    def fix(self):
        return dict(
            protocol="FIX.4.4",
            msgType="D",
            exDestination="BINANCE",
            accountRef=self.account,
            clOrdId=self.client_id,
            symbol=self.symbol,
            side=self.side,
            positionSide=self.leg,
            orderQty=self.quantity,
        )


class PaperReservations:
    """No network effects. Uncertain claims can only be reconciled, never reclaimed."""

    def __init__(self, ledger: PostgresAccountingLedger):
        self.ledger = ledger
        ledger._atomic(self._initialize)

    @staticmethod
    def _initialize(db):
        # USD-M order IDs are scoped to a symbol. Local simulator paper_fill
        # receipts have no venue lifecycle and keep their own event identity.
        try:
            db.execute("""
                CREATE TABLE IF NOT EXISTS ordivon_capital.paper_order_reservations(
                    account_ref text NOT NULL, client_id text NOT NULL, terms jsonb NOT NULL,
                    state text NOT NULL CHECK (state IN ('STAGED','EFFECT_UNKNOWN','POSTED','VOIDED')),
                    resolution jsonb,
                    PRIMARY KEY(account_ref,client_id),
                    CHECK ((state IN ('POSTED','VOIDED'))=(resolution IS NOT NULL))
                );
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_catalog.pg_constraint
                        WHERE conrelid='ordivon_capital.paper_order_reservations'::regclass
                          AND conname='paper_venue_identity'
                    ) THEN
                        ALTER TABLE ordivon_capital.paper_order_reservations
                        ADD CONSTRAINT paper_venue_identity CHECK ((
                            resolution IS NULL
                            OR (jsonb_typeof(resolution->'paper_fill')='object'
                                AND NOT resolution ? 'lifecycle')
                            OR (jsonb_typeof(resolution->'lifecycle')='object'
                                AND NOT resolution ? 'paper_fill'
                                AND account_ref <> '' AND account_ref !~ '^[[:space:]]|[[:space:]]$'
                                AND jsonb_typeof(terms->'symbol')='string'
                                AND terms->>'symbol' ~ '^[A-Z0-9]+USDT$'
                                AND jsonb_typeof(resolution#>'{lifecycle,venueOrderId}') IN ('string','number')
                                AND resolution#>>'{lifecycle,venueOrderId}' ~ '^[1-9][0-9]*$')
                        ) IS TRUE);
                    END IF;
                END $$;
                CREATE UNIQUE INDEX IF NOT EXISTS paper_symbol_order
                    ON ordivon_capital.paper_order_reservations
                    (account_ref, (terms->>'symbol'), (resolution#>>'{lifecycle,venueOrderId}'))
                    WHERE resolution ? 'lifecycle'
            """)
        except CheckViolation as exc:
            raise ValueError("invalid Paper venue order; reconcile existing receipts first") from exc
        except UniqueViolation as exc:
            raise ValueError("duplicate Paper venue order; reconcile existing receipts first") from exc

    @staticmethod
    def _row(db, order):
        row = db.execute(
            """SELECT terms,state,resolution FROM ordivon_capital.paper_order_reservations
            WHERE account_ref=%s AND client_id=%s FOR UPDATE""",
            (order.account, order.client_id),
        ).fetchone()
        if row:
            require(row[0] == asdict(order), "order identity conflict")
        return row

    def inspect(self, order: PaperOrder):
        def read(db):
            row = self._row(db, order)
            return row[1] if row else None

        return self.ledger._atomic(read)

    def _apply(self, db, instruction):
        result = self.ledger.apply_instruction_in_transaction(db, instruction)
        if result == LedgerApplyStatus.EXCEEDS_CREDITS:
            raise BudgetExceeded(f"reservation rejected: {result}")
        require(result == LedgerApplyStatus.CREATED, f"reservation rejected: {result}")

    def _stage(self, db, order):
        row = self._row(db, order)
        if row:
            return row[1]
        db.execute(
            """INSERT INTO ordivon_capital.paper_order_reservations
            (account_ref,client_id,terms,state) VALUES (%s,%s,%s,'STAGED')""",
            (order.account, order.client_id, Jsonb(asdict(order))),
        )
        self._apply(db, reservation_instruction(order.binding))
        return "STAGED"

    def stage(self, order: PaperOrder):
        return self.ledger._atomic(lambda db: self._stage(db, order))

    def _claim(self, db, order):
        return (
            db.execute(
                """UPDATE ordivon_capital.paper_order_reservations SET state='EFFECT_UNKNOWN'
            WHERE account_ref=%s AND client_id=%s AND terms=%s AND state='STAGED'""",
                (order.account, order.client_id, Jsonb(asdict(order))),
            ).rowcount
            == 1
        )

    def claim_once(self, order: PaperOrder):
        return self.ledger._atomic(lambda db: self._claim(db, order))

    def resolve(self, order: PaperOrder, reality: dict):
        def settle(db):
            row = self._row(db, order)
            require(row is not None and row[1] != "STAGED", "no claimed intent")
            result = reconcile_fix_intent(intent=order.fix, reality=reality)
            if (
                reality.get("accountRef") != order.account
                or (reality.get("coverage") or {}).get("fillsComplete") is not True
                or result["reservationResolution"] == "NO_MUTATION"
            ):
                return row[1]

            life = result["fixLifecycle"]
            oid = str(life["venueOrderId"])
            trades = []
            gross = Decimal(0)
            for item in venue_order_fills(reality.get("fills") or [], order.fix, oid):
                price = number(item["price"])
                require(price > 0, "missing execution price")
                gross += price * number(item["qty"])
                trades.append([item["venueTradeId"], item["price"], item["qty"]])
            scaled = gross * SCALE
            require(scaled == scaled.to_integral_value(), "non-exact USDT turnover")
            post = result["standing"] in ("POSITIVE_EXECUTION", "RECONCILED_PARTIAL_TERMINAL")
            require(
                (post and scaled > 0)
                or (result["standing"] == "RECONCILED_ZERO_FILL_TERMINAL" and not trades),
                "unresolved terminal evidence",
            )
            resolution = {"lifecycle": life, "trades": sorted(trades), "gross_minor": int(scaled)}
            return self._finish(db, order, row, oid, resolution)

        return self.ledger._atomic(settle)

    def _finish(self, db, order, row, oid, resolution):
        scaled = resolution["gross_minor"]
        post = scaled > 0
        state = "POSTED" if post else "VOIDED"
        if row[2] is not None:
            require(row[2] == resolution and row[1] == state, "terminal evidence conflict")
            return state
        instruction = resolution_instruction(
            binding=order.binding,
            operation=AccountingOperation.POST_PENDING_TRANSFER
            if post
            else AccountingOperation.VOID_PENDING_TRANSFER,
            resolution_ref="paper-order:" + oid,
            posted_amount=int(scaled) if post else None,
        )
        # Fence a reused venue receipt before changing balances in this same transaction.
        try:
            db.execute(
                """UPDATE ordivon_capital.paper_order_reservations SET state=%s,resolution=%s
                WHERE account_ref=%s AND client_id=%s""",
                (state, Jsonb(resolution), order.account, order.client_id),
            )
        except CheckViolation as exc:
            if exc.diag.constraint_name != "paper_venue_identity":
                raise
            raise ValueError("invalid Paper venue order identity") from exc
        except UniqueViolation as exc:
            if exc.diag.constraint_name != "paper_symbol_order":
                raise
            raise ValueError("Paper venue order already bound to another intent") from exc
        self._apply(db, instruction)
        return state

    def initialize_budget(self):
        fund = AccountingAccount(stable_accounting_id("paper:shared-seed", ACCOUNT))
        ok = {LedgerApplyStatus.CREATED, LedgerApplyStatus.EXISTS}
        for account in (
            fund,
            LIMIT.account(CapitalAccountRole.AVAILABLE),
            LIMIT.account(CapitalAccountRole.ENCUMBRANCE),
        ):
            require(self.ledger.create_account(account) in ok, "shared Paper account conflict")
        result = self.ledger.apply_immediate_transfer(
            transfer_id=stable_accounting_id("paper:shared-limit", ACCOUNT),
            debit_account_id=fund.account_id,
            credit_account_id=LIMIT.available_account_id,
            amount=SEED,
        )
        require(result in ok, "shared Paper limit conflict")

    def _reserve_and_claim(self, order, db):
        require(
            self._stage(db, order) == "STAGED" and self._claim(db, order), "duplicate Paper opening"
        )

    def _post(self, order, fill, amount, db):
        row = self._row(db, order)
        require(row and row[1] == "EFFECT_UNKNOWN", "missing pending opening")
        self._finish(db, order, row, order.client_id, {"paper_fill": fill, "gross_minor": amount})

    def _release(self, client_id, amount, db):
        require(amount > 0, "invalid release")
        result = self.ledger._apply_in_transaction(
            db,
            transfer_id=stable_accounting_id("paper:release", ACCOUNT, client_id),
            debit_account_id=LIMIT.encumbrance_account_id,
            credit_account_id=LIMIT.available_account_id,
            amount=amount,
            operation="IMMEDIATE",
            pending_id=0,
        )
        require(result == LedgerApplyStatus.CREATED, "exposure release failed")
        budget_view(db)

    def effect(self, config, before, after, doc):
        if doc["kind"] not in ("intent", "fill"):
            return None
        opening_intent = doc["kind"] == "intent"
        plan = after.pending if opening_intent else before.pending
        client_id = f"v2:{config.symbol}:{len(before.fills) + 1}"
        if plan.side != plan.position_side:
            if opening_intent:
                return None
            return partial(
                self._release,
                client_id,
                before.exposure_minor(config) - after.exposure_minor(config),
            )
        order = opening_order(config, plan, client_id)
        if opening_intent:
            return partial(self._reserve_and_claim, order)
        posted = after.exposure_minor(config) - before.exposure_minor(config)
        require(0 < posted <= order.cap_minor, "invalid Paper exposure")
        return partial(self._post, order, doc["observed"], posted)


def opening_order(config, plan, client_id):
    qty = number(config.lot) * plan.requested_lots
    price = number(plan.book.ask if plan.side == 1 else plan.book.bid)
    cap = price * qty * SCALE
    require(cap == cap.to_integral_value(), "inexact Paper opening")
    return PaperOrder(
        ACCOUNT,
        client_id,
        config.symbol,
        "BUY" if plan.side == 1 else "SELL",
        "LONG" if plan.position_side == 1 else "SHORT",
        str(qty),
        int(cap),
    )


def verify_budget(db, config, state, rows):
    view = budget_view(db)
    require(view["used_minor"] >= state.exposure_minor(config), "unbacked Paper position")
    expected = {}
    active = None
    for _, event, _, body, _ in rows:
        if event.startswith("intent:"):
            plan = Plan.parse(json.loads(body)["plan"])
            if plan.side == plan.position_side:
                active = f"v2:{config.symbol}:{event.split(':')[-1]}"
                order = opening_order(config, plan, active)
                expected[active] = (asdict(order), "EFFECT_UNKNOWN", None)
        elif event.startswith("fill:") and active:
            fill = json.loads(body)["observed"]
            amount = minor(number(fill["price"]) * number(fill["quantity"]))
            expected[active] = (
                expected[active][0],
                "POSTED",
                {"paper_fill": fill, "gross_minor": amount},
            )
            active = None
    actual = {
        key: (terms, status, resolution)
        for key, terms, status, resolution in db.execute(
            """
        SELECT client_id,terms,state,resolution FROM ordivon_capital.paper_order_reservations
        WHERE account_ref=%s AND terms->>'symbol'=%s""",
            (ACCOUNT, config.symbol),
        )
    }
    require(actual == expected, "Paper reservation replay mismatch")
    if active:
        require(view["pending_minor"] >= expected[active][0]["cap_minor"], "unbacked Paper opening")
    return view
