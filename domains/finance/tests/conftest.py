import os
from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest


@pytest.fixture
def disposable_pg_dsn() -> Iterator[str]:
    base = os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not base:
        pytest.skip("disposable PostgreSQL")
    # Sweeps read every experiment. Accounting fault tests also reset the ledger
    # used by Paper, so each case needs its own database across real reconnects.
    name = "ordivon_capital_test_" + uuid4().hex
    ident = psycopg.sql.Identifier(name)
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(psycopg.sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(ident))
        try:
            yield psycopg.conninfo.make_conninfo(base, dbname=name)
        finally:
            admin.execute(psycopg.sql.SQL("DROP DATABASE {}").format(ident))
