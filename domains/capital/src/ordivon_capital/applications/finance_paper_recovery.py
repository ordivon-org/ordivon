"""Consistent, side-effect-free view of the two cursors used by the Paper runner."""

import json
import os

import psycopg

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger as Ledger
from ordivon_capital.applications.paper_execution_journal import (
    fold_execution,
    verified_balance,
    verified_rows,
)
from ordivon_capital.applications.paper_hourly_history import replay_policy
from ordivon_capital.research.paper_hourly_policy import HOUR_MS


def recovery(dsn, stream):
    result = {"stream": stream, "status": "UNKNOWN", "nextAction": "CHECK_DATABASE"}
    if not dsn:
        return result
    try:
        with psycopg.connect(
            dsn, connect_timeout=4, options="-c default_transaction_read_only=on"
        ) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            db.execute("SET LOCAL statement_timeout = '5s'")
            policy, execution = stream + ":policy", stream + ":execution"

            def rows(key):
                return verified_rows(db, key, Ledger._paper_event_cursor(db, key))

            bars, events = rows(policy), rows(execution)
            state = replay_policy(bars)
            if not events:
                if bars:
                    raise ValueError("policy history without execution seed")
                return {**result, "status": "EMPTY", "nextAction": "BOOTSTRAP_PAPER"}
            accounts = [
                Ledger._account_in_transaction(db, a) for a in Ledger.paper_account_ids(execution)
            ]
            settled, pending, cash, units = fold_execution(events, verified_balance(*accounts))
            targets = {
                doc["close_ms"]: doc["state"]["target"]
                for *_, raw, _delta in bars
                for doc in [json.loads(raw)]
            }
            for intent in [*settled, *([pending] if pending else [])]:
                if targets.get(intent.close_ms) != intent.target:
                    raise ValueError("execution not anchored to policy")

            def cursor(records):
                return {"sequence": records[-1][0], "eventId": records[-1][1]} if records else None

            return {
                **result,
                "status": "VERIFIED",
                "policyCursor": cursor(bars),
                "executionCursor": cursor(events),
                "pendingIntent": pending.identity if pending else None,
                "settledFills": len(settled),
                "cashMinor": cash,
                "cashScale": 8,
                "positionLots": units,
                "nextCloseMs": state.last_close_ms + HOUR_MS if bars else None,
                "nextAction": "REPLAY_THEN_COMPLETE_FROZEN_INTENT"
                if pending
                else "REPLAY_THEN_REFRESH_POLICY",
            }
    except psycopg.Error:
        return result
    except ValueError, RuntimeError, KeyError, TypeError, ArithmeticError:
        return {**result, "status": "INCONSISTENT", "nextAction": "STOP_AND_RECONCILE"}


if __name__ == "__main__":
    print(
        json.dumps(
            recovery(
                os.getenv("ORDIVON_CAPITAL_PAPER_PG_DSN"),
                os.getenv("ORDIVON_FINANCE_STREAM", "finance-eth-spot-hourly-v1"),
            )
        )
    )
