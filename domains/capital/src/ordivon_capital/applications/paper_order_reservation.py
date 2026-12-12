"""Paper-only account-wide gross turnover limits and atomic order reconciliation."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Literal

from psycopg.types.json import Jsonb

from ordivon_capital.accounting.durable import CapitalAccountNamespace, binding_for_namespace
from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.accounting.substrate import (
    AccountingOperation,
    LedgerApplyStatus,
    reservation_instruction,
    resolution_instruction,
)
from ordivon_capital.applications.equity_perp_paper_product import SCALE, number, require
from ordivon_capital.trading.execution_reconciliation import reconcile_fix_intent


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
            bool(self.account.strip())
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
        return CapitalAccountNamespace(self.account, "paper:binance:usdm:gross-usdt:8")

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
        ledger._atomic(
            lambda db: db.execute("""
            CREATE TABLE IF NOT EXISTS ordivon_capital.paper_order_reservations(
                account_ref text NOT NULL, client_id text NOT NULL, terms jsonb NOT NULL,
                state text NOT NULL CHECK (state IN ('STAGED','EFFECT_UNKNOWN','POSTED','VOIDED')),
                resolution jsonb,
                PRIMARY KEY(account_ref,client_id),
                CHECK ((state IN ('POSTED','VOIDED'))=(resolution IS NOT NULL))
            )
        """)
        )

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
        require(result == LedgerApplyStatus.CREATED, f"reservation rejected: {result}")

    def stage(self, order: PaperOrder):
        def reserve(db):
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

        return self.ledger._atomic(reserve)

    def claim_once(self, order: PaperOrder):
        return self.ledger._atomic(
            lambda db: (
                db.execute(
                    """
            UPDATE ordivon_capital.paper_order_reservations SET state='EFFECT_UNKNOWN'
            WHERE account_ref=%s AND client_id=%s AND terms=%s AND state='STAGED'
            """,
                    (order.account, order.client_id, Jsonb(asdict(order))),
                ).rowcount
                == 1
            )
        )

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
            for item in reality.get("fills") or []:
                if str(item.get("venueOrderId")) != oid:
                    continue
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
            state = "POSTED" if post else "VOIDED"
            resolution = {"lifecycle": life, "trades": sorted(trades), "gross_minor": int(scaled)}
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
            self._apply(db, instruction)
            db.execute(
                """UPDATE ordivon_capital.paper_order_reservations SET state=%s,resolution=%s
                WHERE account_ref=%s AND client_id=%s""",
                (state, Jsonb(resolution), order.account, order.client_id),
            )
            return state

        return self.ledger._atomic(settle)
