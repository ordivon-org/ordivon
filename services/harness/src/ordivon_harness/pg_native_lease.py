"""Explicit native lease realization of the existing Store port.

Never retry or fall back to a different implementation after a selected
native operation fails. A lease COMMIT response can be lost.
"""
from __future__ import annotations

import json
from anc_canonical import canonical_bytes
import os
from pathlib import Path
import subprocess
from psycopg.pq import TransactionStatus
from .store_errors import (
    HarnessStoreError, HarnessLeaseHeld, HarnessRevisionConflict,
    HarnessTerminalConflict, HarnessJournalCorruption, HarnessEventConflict, HarnessObjectCorrupt, HarnessLeaseConflict,
)


def native_lease(store, request: dict):
    return native_store_operation(
        store, request, binary=store._native_lease_binary, dsn=store._native_lease_dsn,
    )


def native_store_operation(store, request: dict, *, binary: str, dsn: str):
    if not Path(binary).is_absolute():
        raise HarnessStoreError("native Store executable must be absolute")
    if store.connection.info.transaction_status != TransactionStatus.IDLE:
        raise HarnessStoreError("native Store requires an idle original Store connection")
    origin = store.connection.execute(
        "SELECT json_build_array(current_database(),current_user,"
        "extract(epoch from pg_postmaster_start_time())::text,"
        "coalesce(inet_server_addr()::text,''),coalesce(inet_server_port(),0)) AS origin"
    ).fetchone()["origin"]
    try:
        result = subprocess.run(
            [binary], input=canonical_bytes({"origin": origin, "request": request}),
            capture_output=True, timeout=30, check=False,
            env={**os.environ, "ORDIVON_HARNESS_PG_DSN": dsn,
                 "ORDIVON_HARNESS_PG_SCHEMA": store.schema},
        )
        response = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise HarnessStoreError("native Store outcome unknown; reconcile original PG") from error
    if not isinstance(response, dict):
        raise HarnessStoreError("native Store response invalid; reconcile original PG")
    if result.returncode == 0 and response.get("ok") is True:
        return response.get("value")
    error = response.get("error")
    errors = {
        "OBJECT_CORRUPT": HarnessObjectCorrupt,
        "EVENT_CONFLICT": HarnessEventConflict,
        "JOURNAL_CORRUPTION": HarnessJournalCorruption,
        "LEASE_CONFLICT": HarnessLeaseConflict,
        "LEASE_HELD": HarnessLeaseHeld,
        "REVISION_CONFLICT": HarnessRevisionConflict,
        "TERMINAL_CONFLICT": HarnessTerminalConflict,
        "RUN_NOT_FOUND": KeyError,
        "INVALID_ARGUMENT": ValueError,
        "JOURNAL_UNQUALIFIED": HarnessJournalCorruption,
    }
    if result.returncode == 1 and response.get("ok") is False and isinstance(error, str) and error in errors:
        raise errors[error]("native Store rejected: " + error)
    raise HarnessStoreError("native Store outcome unknown or unqualified; reconcile original PG")
