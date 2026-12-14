"""Status is the result of a local read, not an assertion of trading availability."""

import json
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest

from ordivon_capital.applications.usdm_session import DDL, owner_key

ROOT = Path(__file__).resolve().parents[1]


def status(dsn=None):
    # Even an accidental libpq fallback must not touch the developer's database.
    env = {"PYTHONPATH": str(ROOT / "src"), "PGHOST": str(ROOT / "absent-pg")}
    if dsn is not None:
        env["ORDIVON_CAPITAL_USDM_PG_DSN"] = dsn
    proc = subprocess.run(
        [sys.executable, "-B", "tools/usdm_account_session.py", "--status"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        timeout=10,
    )
    assert proc.stderr == b""
    return proc.returncode, json.loads(proc.stdout)


@pytest.mark.parametrize("dsn", [None, "", " \t\n"])
def test_missing_dsn_is_not_a_failed_database_read(dsn):
    assert status(dsn) == (2, {"phase": "UNCONFIGURED"})


def test_unavailable_is_nonzero_without_echoing_connection_details(tmp_path):
    assert status(f"host={tmp_path}/absent password=synthetic") == (3, {"phase": "UNAVAILABLE"})


def test_completed_reads_preserve_owner_and_freshness(disposable_pg_dsn):
    assert status(disposable_pg_dsn) == (0, {"phase": "EMPTY"})
    scope = "LIVE:binance-primary"
    with psycopg.connect(disposable_pg_dsn, autocommit=True) as db:
        db.execute("CREATE SCHEMA ordivon_capital")
        db.execute(DDL)
        db.execute(
            "INSERT INTO ordivon_capital.usdm_sessions(scope,origin,cursor_ms,seed,phase) "
            "VALUES (%s,0,0,0,'READY')",
            (scope,),
        )
        code, row = status(disposable_pg_dsn)
        assert (code, row["phase"], row["ownerPresent"]) == (0, "DISCONNECTED", False)
        db.execute("SELECT pg_advisory_lock(%s)", (owner_key(scope),))
        code, row = status(disposable_pg_dsn)
        assert (code, row["phase"], row["reasons"]) == (0, "RECONCILE", ["STALE_CHECKPOINT"])
        db.execute(
            "UPDATE ordivon_capital.usdm_sessions SET cursor_ms = %s WHERE scope = %s",
            (time.time_ns() // 1_000_000, scope),
        )
        code, row = status(disposable_pg_dsn)
        assert (code, row["phase"], row["ownerPresent"]) == (0, "READY", True)
