import os
from uuid import uuid4

import psycopg
import pytest

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.applications.finance_paper_recovery import recovery
from ordivon_capital.applications.paper_execution_journal import SEED, Journal, load_execution


def test_missing_connection_is_unknown():
    assert recovery(None, "sample")["status"] == "UNKNOWN"


def test_recovery_never_seeds_and_detects_cash_divergence():
    dsn = os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL DSN required")
    stream = str(uuid4())
    key = stream + ":execution"
    with PostgresAccountingLedger(dsn, paper_events=True) as ledger:
        assert recovery(dsn, stream)["status"] == "EMPTY"
        assert ledger.paper_event_cursor(key) is None
        load_execution(Journal(dsn, key, ledger))
        view = recovery(dsn, stream)
        assert view["status"] == "VERIFIED"
        assert view["cashMinor"] == SEED
        assert view["executionCursor"] == {"sequence": 1, "eventId": "seed"}
        with psycopg.connect(dsn) as db:
            db.execute(
                "UPDATE ordivon_capital.accounts SET credits_posted=credits_posted+1 WHERE id=%s",
                (str(ledger.paper_account_ids(key)[0]),),
            )
        assert recovery(dsn, stream)["nextAction"] == "STOP_AND_RECONCILE"
