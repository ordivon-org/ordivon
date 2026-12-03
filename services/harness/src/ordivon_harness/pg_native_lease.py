"""Explicit native lease realization of the existing Store port.

Never retry or fall back to a different implementation after a selected
native operation fails. A lease COMMIT response can be lost.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from psycopg.pq import TransactionStatus
from .store_errors import (
    HarnessStoreError, HarnessLeaseHeld, HarnessRevisionConflict,
    HarnessTerminalConflict, HarnessJournalCorruption,
)


def native_lease(store, request: dict):
    binary = store._native_lease_binary
    if not Path(binary).is_absolute():
        raise HarnessStoreError("native lease executable must be absolute")
    if store.connection.info.transaction_status != TransactionStatus.IDLE:
        raise HarnessStoreError("native lease requires an idle original Store connection")
    origin = store.connection.execute(
        "SELECT json_build_array(current_database(),current_user,"
        "extract(epoch from pg_postmaster_start_time())::text,"
        "coalesce(inet_server_addr()::text,''),coalesce(inet_server_port(),0)) AS origin"
    ).fetchone()["origin"]
    try:
        result = subprocess.run(
            [binary], input=json.dumps({"origin": origin, "request": request}),
            capture_output=True, text=True, timeout=30, check=False,
            env={**os.environ, "ORDIVON_HARNESS_PG_DSN": store._native_lease_dsn,
                 "ORDIVON_HARNESS_PG_SCHEMA": store.schema},
        )
        response = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise HarnessStoreError("native lease outcome unknown; reconcile original PG") from error
    if not isinstance(response, dict):
        raise HarnessStoreError("native lease response invalid; reconcile original PG")
    if result.returncode == 0 and response.get("ok") is True:
        return response.get("value")
    error = response.get("error")
    errors = {
        "LEASE_HELD": HarnessLeaseHeld,
        "REVISION_CONFLICT": HarnessRevisionConflict,
        "TERMINAL_CONFLICT": HarnessTerminalConflict,
        "RUN_NOT_FOUND": KeyError,
        "INVALID_ARGUMENT": ValueError,
        "JOURNAL_UNQUALIFIED": HarnessJournalCorruption,
    }
    if result.returncode == 1 and response.get("ok") is False and isinstance(error, str) and error in errors:
        raise errors[error]("native lease rejected: " + error)
    raise HarnessStoreError("native lease outcome unknown or unqualified; reconcile original PG")
