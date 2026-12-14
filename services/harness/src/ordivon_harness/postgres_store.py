"""PostgreSQL-only Harness Journal/CAS persistence, independent of Host truth.

This implements the existing HarnessStore port without dual writes or a new
registry.  A single PostgreSQL transaction admits a contiguous event batch,
its Run projection, and consumes the exact lease.  Content-addressed objects
are immutable BYTEA: no filesystem CAS or SQLite compatibility is involved.

This owner-local Store does not grant Runtime effects or domain completion.
"""

from __future__ import annotations

import re
import json
import os
from pathlib import Path
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from types import TracebackType

from anc_canonical import JsonValue, canonical_bytes, canonical_digest, loads_strict
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.pq import TransactionStatus

from .core_contracts import HarnessRunContract
from .store_errors import (
    HarnessEventConflict,
    HarnessJournalCorruption,
    HarnessLeaseConflict,
    HarnessLeaseHeld,
    HarnessObjectCorrupt,
    HarnessObjectMissing,
    HarnessRevisionConflict,
    HarnessStoreError,
    HarnessTerminalConflict,
    HarnessUnsupportedLegacyRepresentation,
)
from .store import (
    HARNESS_STORE_EVENT_KINDS,
    HarnessEventAdmission,
    HarnessEventWrite,
    HarnessRunEventRecord,
    HarnessRunLease,
    HarnessRunProjection,
    HarnessRunStatus,
    StoredHarnessObject,
    harness_run_status_after_event,
    validate_harness_event_identity,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_info (key text PRIMARY KEY, value text NOT NULL);
INSERT INTO schema_info(key,value) VALUES ('schema_version','1') ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS objects (
 digest text PRIMARY KEY, kind text NOT NULL, byte_length bigint NOT NULL CHECK (byte_length >= 0),
 content bytea NOT NULL, first_seen_at_ms bigint NOT NULL CHECK (first_seen_at_ms >= 0)
);
CREATE TABLE IF NOT EXISTS runs (
 harness_run_id text PRIMARY KEY,
 contract_digest text NOT NULL UNIQUE,
 contract_object_digest text NOT NULL REFERENCES objects(digest),
 caller_id text NOT NULL, caller_run_ref text NOT NULL,
 status text NOT NULL, revision bigint NOT NULL CHECK (revision >= 1),
 created_at_ms bigint NOT NULL CHECK (created_at_ms >= 0),
 updated_at_ms bigint NOT NULL CHECK (updated_at_ms >= created_at_ms),
 terminal_event_id text,
 UNIQUE(caller_id, caller_run_ref)
);
CREATE TABLE IF NOT EXISTS run_events (
 sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 event_id text NOT NULL UNIQUE,
 harness_run_id text NOT NULL REFERENCES runs(harness_run_id) ON DELETE CASCADE,
 run_revision bigint NOT NULL CHECK (run_revision >= 1),
 event_kind text NOT NULL, payload_digest text NOT NULL REFERENCES objects(digest),
 caused_by_event_id text REFERENCES run_events(event_id),
 recorded_at_ms bigint NOT NULL CHECK (recorded_at_ms >= 0),
 UNIQUE(harness_run_id,run_revision)
);
CREATE TABLE IF NOT EXISTS run_object_refs (
 harness_run_id text NOT NULL REFERENCES runs(harness_run_id) ON DELETE CASCADE,
 event_id text NOT NULL REFERENCES run_events(event_id) ON DELETE CASCADE,
 digest text NOT NULL REFERENCES objects(digest),
 role text NOT NULL CHECK (role IN ('payload','reference')),
 PRIMARY KEY(event_id,digest)
);
CREATE UNIQUE INDEX IF NOT EXISTS run_object_refs_one_payload
 ON run_object_refs(event_id) WHERE role='payload';
CREATE TABLE IF NOT EXISTS run_leases (
 harness_run_id text PRIMARY KEY REFERENCES runs(harness_run_id) ON DELETE CASCADE,
 owner_id text NOT NULL, lease_revision bigint NOT NULL CHECK (lease_revision >= 1),
 run_revision bigint NOT NULL CHECK (run_revision >= 1),
 expires_at_ms bigint NOT NULL CHECK (expires_at_ms >= 0)
);
"""
_EVENT_PAYLOAD_KIND = "ordivon.harness-run-event-payload"
_CONTRACT_OBJECT_KIND = "harness-run-contract"
_MAX_EVENT_BATCH = 256
_SCHEMA_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}\Z")


# Issuer-owned PostgreSQL SECURITY DEFINER predicate. It only exports the
# current Tool-prepared Event payload and associated Fence CAS bytes, while
# holding runs FOR SHARE until the caller's Job transaction COMMIT. The
# Runtime service SQL role needs EXECUTE, NOT issuer table SELECT or UPDATE.
_ISSUER_ADMISSION_FUNCTION = """
CREATE OR REPLACE FUNCTION {schema}.harness_current_dispatch_cut(
    p_run_id text, p_revision bigint, p_fence_digest text
)
RETURNS TABLE(
    event_kind text, payload_digest text, payload_kind text,
    payload_len bigint, payload_content bytea,
    fence_kind text, fence_len bigint, fence_content bytea,
    intent_digest text, intent_kind text, intent_len bigint, intent_content bytea
)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $source$
DECLARE
    locked_status text;
    locked_revision bigint;
BEGIN
    SELECT r.status,r.revision INTO locked_status,locked_revision
      FROM {schema}.runs r WHERE r.harness_run_id=p_run_id FOR SHARE;
    IF NOT FOUND OR locked_status != 'active'
       OR locked_revision != p_revision THEN
        RETURN;
    END IF;
    RETURN QUERY
    SELECT e.event_kind,e.payload_digest,p.kind,p.byte_length,p.content,
           f.kind,f.byte_length,f.content,
           i.digest,i.kind,i.byte_length,i.content
      FROM {schema}.run_events e
      JOIN {schema}.objects p ON p.digest=e.payload_digest
      JOIN {schema}.run_object_refs refs
        ON refs.event_id=e.event_id AND refs.role='reference'
      JOIN {schema}.objects f ON f.digest=refs.digest
      JOIN {schema}.objects i ON i.digest=(
        convert_from(p.content,'UTF8')::jsonb
        #>> '{{data,toolStepIntentObjectDigest}}'
      )
     WHERE e.harness_run_id=p_run_id AND e.run_revision=p_revision
       AND e.event_kind='harness.tool-step-prepared'
       AND f.digest=p_fence_digest
       AND f.kind='harness-dispatch-fence'
       AND i.kind='harness-tool-step-intent'
       AND EXISTS (
         SELECT 1 FROM {schema}.run_object_refs link
          WHERE link.event_id=e.event_id AND link.role='reference'
            AND link.digest=i.digest
       );
END
$source$;
REVOKE ALL ON FUNCTION {schema}.harness_current_dispatch_cut(text,bigint,text)
FROM PUBLIC;
"""


def configured_postgres() -> tuple[str, str]:
    """The owner default is PG-only. No SQLite state-root or import fallback."""
    # Preserve the already-published Harness PG CLI authority while retiring
    # SQLite entirely: the explicit marker is advisory and cannot select SQLite.
    dsn = (os.environ.get("ORDIVON_HARNESS_PG_DSN") or os.environ.get("HARNESS_PG_DSN", "")).strip()
    if not dsn:
        raise RuntimeError(
            "HARNESS_PG_DSN required (or ORDIVON_HARNESS_PG_DSN); SQLite fallback prohibited"
        )
    schema = os.environ.get("ORDIVON_HARNESS_PG_SCHEMA") or os.environ.get(
        "HARNESS_PG_SCHEMA", "harness"
    )
    if not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError("HARNESS_PG_SCHEMA must be one plain SQL identifier")
    return dsn, schema


def _projection(harness_run_id: str, row: dict) -> HarnessRunProjection:
    try:
        return HarnessRunProjection(
            harness_run_id=harness_run_id,
            contract_digest=row["contract_digest"],
            contract_object_digest=row["contract_object_digest"],
            caller_id=row["caller_id"],
            caller_run_ref=row["caller_run_ref"],
            status=HarnessRunStatus(row["status"]),
            revision=int(row["revision"]),
            created_at_ms=int(row["created_at_ms"]),
            updated_at_ms=int(row["updated_at_ms"]),
            terminal_event_id=row["terminal_event_id"],
        )
    except (KeyError, TypeError, ValueError) as error:
        raise HarnessJournalCorruption("Harness PostgreSQL Run projection is invalid") from error


class PostgresHarnessStore:
    """PG-backed implementation of the established HarnessStore behavioral port.

    `initialize=True` creates only the explicitly named Harness schema; false
    requires an already-initialized schema.  Production operators must provide
    an explicit DSN/role and schema. Never creates a database or drops data.
    """

    def __init__(self, dsn: str, *, schema: str = "harness", initialize: bool = False):
        if not _SCHEMA_NAME.fullmatch(schema):
            raise ValueError("Harness PostgreSQL schema name must be a plain identifier")
        self.schema = schema
        # Select one implementation for the Store lifetime; do not silently
        # retry a native transaction with an ambiguous commit outcome.
        self._native_lease_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_LEASE_BIN")
        self._native_lease_dsn = dsn if self._native_lease_binary is not None else None
        self._native_birth_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_BIRTH_BIN")
        self._native_cas_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_CAS_BIN")
        self._native_resume_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_STATUS_BIN")
        self._native_resume_dsn = dsn if self._native_resume_binary is not None else None
        self._native_tool_fence_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_TOOL_FENCE_BIN")
        self._native_tool_fence_dsn = dsn if self._native_tool_fence_binary is not None else None
        self._native_issued_tools_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_ISSUED_TOOLS_BIN")
        self._native_issued_tools_dsn = dsn if self._native_issued_tools_binary is not None else None
        self._native_provider_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_PROVIDER_BIN")
        self._native_journal_binary = os.environ.get("ORDIVON_HARNESS_NATIVE_JOURNAL_BIN")
        self._native_store_dsn = dsn if any(binary is not None for binary in (
            self._native_birth_binary, self._native_cas_binary, self._native_journal_binary,
        )) else None
        self.connection = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        try:
            if initialize:
                self.connection.execute(
                    sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema))
                )
            self.connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            if initialize:
                # psycopg executes this multi-command schema seed only from a
                # constant, and the caller controls the owning SQL role.
                with self.connection.transaction():
                    self.connection.execute(_SCHEMA)
                    self.connection.execute(
                        sql.SQL(_ISSUER_ADMISSION_FUNCTION).format(
                            schema=sql.Identifier(schema)
                        )
                    )
            row = self.connection.execute(
                "SELECT value FROM schema_info WHERE key='schema_version'"
            ).fetchone()
            if row is None or row["value"] != "1":
                raise HarnessJournalCorruption("unsupported Harness PostgreSQL schema version")
        except BaseException:
            self.connection.close()
            raise

    def __enter__(self) -> PostgresHarnessStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self.connection.close()


    @contextmanager
    def _history_snapshot(self, *, harness_run_id: str | None = None) -> Iterator[None]:
        """Read one self-consistent original PostgreSQL history without a second Store.

        The normal autocommit Store uses a fresh read-only REPEATABLE READ
        snapshot. If invoked inside an existing caller-owned transaction, it
        cannot silently change the caller's isolation: either the caller already
        has a stable snapshot, or a writable READ COMMITTED transaction fences
        original writers using their existing Run-row FOR UPDATE discipline.
        """
        standalone = self.connection.info.transaction_status is TransactionStatus.IDLE
        with self.connection.transaction():
            if standalone:
                self.connection.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                )
            else:
                level = self.connection.execute(
                    "SHOW transaction_isolation"
                ).fetchone()["transaction_isolation"]
                if level == "read committed":
                    read_only = self.connection.execute(
                        "SHOW transaction_read_only"
                    ).fetchone()["transaction_read_only"]
                    if read_only == "on":
                        raise HarnessJournalCorruption(
                            "read-only caller transaction has no stable history snapshot"
                        )
                    if harness_run_id is None:
                        self.connection.execute(
                            "SELECT harness_run_id FROM runs ORDER BY harness_run_id FOR SHARE"
                        ).fetchall()
                    else:
                        self.connection.execute(
                            "SELECT harness_run_id FROM runs "
                            "WHERE harness_run_id=%s FOR SHARE",
                            (harness_run_id,),
                        ).fetchall()
            yield

    def _object(self, value: JsonValue, kind: str, *, now_ms: int = 0) -> StoredHarnessObject:
        if not isinstance(kind, str) or not kind or kind != kind.strip():
            raise ValueError("Harness object kind must be non-empty and trimmed")
        raw = canonical_bytes(value)
        digest = canonical_digest(value)
        metadata = StoredHarnessObject(digest, len(raw), kind)
        self.connection.execute(
            "INSERT INTO objects(digest,kind,byte_length,content,first_seen_at_ms) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT(digest) DO NOTHING",
            (digest, kind, len(raw), raw, now_ms),
        )
        self._require_object(metadata)
        return metadata

    def _require_object(self, item: StoredHarnessObject) -> None:
        actual = self.inspect_object(item.digest)
        if actual != item:
            raise HarnessObjectCorrupt("Harness object metadata differs from committed digest")

    def put_object(self, value: JsonValue, *, kind: str) -> StoredHarnessObject:
        if self._native_cas_binary is None:
            return self._object(value, kind)
        from .pg_native_lease import native_store_operation

        if not isinstance(kind, str) or not kind or kind != kind.strip():
            raise ValueError("Harness object kind must be non-empty and trimmed")
        raw = canonical_bytes(value)
        expected = StoredHarnessObject(canonical_digest(value), len(raw), kind)
        result = native_store_operation(
            self, {"operation": "put_object", "document": raw.decode("utf-8"), "kind": kind},
            binary=self._native_cas_binary, dsn=self._native_store_dsn,
        )
        if not isinstance(result, dict) or type(result.get("byteLength")) is not int or result != expected.to_dict():
            raise HarnessStoreError("native CAS response invalid; reconcile original PG")
        return expected

    @staticmethod
    def _decode_object_row(
        digest: str, row: dict | None, *, expected_kind: str | None = None
    ) -> JsonValue:
        """Verify one already-fetched CAS object without another SQL round trip."""
        if row is None:
            raise HarnessObjectMissing(f"Harness PostgreSQL object missing: {digest}")
        if expected_kind is not None and row["kind"] != expected_kind:
            raise HarnessObjectCorrupt("Harness PostgreSQL object kind differs")
        raw = bytes(row["content"])
        try:
            value = loads_strict(raw)
        except ValueError as error:
            raise HarnessObjectCorrupt("Harness PostgreSQL object is invalid JSON") from error
        if (
            len(raw) != int(row["byte_length"])
            or canonical_digest(value) != digest
            or canonical_bytes(value) != raw
        ):
            raise HarnessObjectCorrupt("Harness PostgreSQL object hash/size differs")
        return value

    def get_object(self, digest: str, *, expected_kind: str | None = None) -> JsonValue:
        row = self.connection.execute(
            "SELECT kind,byte_length,content FROM objects WHERE digest=%s", (digest,)
        ).fetchone()
        return self._decode_object_row(digest, row, expected_kind=expected_kind)

    def inspect_object(self, digest: str) -> StoredHarnessObject:
        row = self.connection.execute(
            "SELECT kind,byte_length,content FROM objects WHERE digest=%s", (digest,)
        ).fetchone()
        if row is None:
            raise HarnessObjectMissing(f"Harness PostgreSQL object missing: {digest}")
        raw = bytes(row["content"])
        if len(raw) != int(row["byte_length"]):
            raise HarnessObjectCorrupt("Harness PostgreSQL object size differs")
        try:
            value = loads_strict(raw)
            if canonical_digest(value) != digest or canonical_bytes(value) != raw:
                raise HarnessObjectCorrupt("Harness PostgreSQL object hash differs")
        except ValueError as error:
            raise HarnessObjectCorrupt("Harness PostgreSQL object content invalid") from error
        return StoredHarnessObject(digest, int(row["byte_length"]), row["kind"])

    def _payload(self, event_kind: str, data: dict[str, JsonValue]) -> dict[str, JsonValue]:
        if event_kind not in HARNESS_STORE_EVENT_KINDS:
            raise ValueError("unsupported Harness store event kind")
        return {
            "schemaVersion": 1,
            "kind": _EVENT_PAYLOAD_KIND,
            "eventKind": event_kind,
            "data": data,
        }

    def create_run(self, contract: HarnessRunContract) -> HarnessEventAdmission:
        if self._native_birth_binary is not None:
            from .pg_native_lease import native_store_operation

            outcome = native_store_operation(
                self, {"operation": "create_run", "contract": canonical_bytes(contract.to_dict()).decode("utf-8")},
                binary=self._native_birth_binary, dsn=self._native_store_dsn,
            )
            if outcome not in ("created", "existing"):
                raise HarnessStoreError("native birth response invalid; reconcile original PG")
            return HarnessEventAdmission(outcome)
        event_id = (
            "event:harness-run-created:"
            + canonical_digest(
                {"harnessRunId": contract.harness_run_id, "contractDigest": contract.digest}
            )[7:]
        )
        with self.connection.transaction():
            contract_object = self._object(
                contract.to_dict(), _CONTRACT_OBJECT_KIND, now_ms=contract.created_at_ms
            )
            data: dict[str, JsonValue] = {
                "contractDigest": contract.digest,
                "contractObjectDigest": contract_object.digest,
                "callerId": contract.caller_id,
                "callerRunRef": contract.caller_run_ref,
            }
            payload = self._object(
                self._payload("harness.run-created", data),
                _EVENT_PAYLOAD_KIND,
                now_ms=contract.created_at_ms,
            )
            row = self.connection.execute(
                "SELECT * FROM runs WHERE harness_run_id=%s FOR UPDATE", (contract.harness_run_id,)
            ).fetchone()
            if row is not None:
                projection = _projection(contract.harness_run_id, row)
                if (
                    projection.contract_digest,
                    projection.contract_object_digest,
                    projection.caller_id,
                    projection.caller_run_ref,
                    projection.status,
                    projection.revision,
                ) != (
                    contract.digest,
                    contract_object.digest,
                    contract.caller_id,
                    contract.caller_run_ref,
                    HarnessRunStatus.CREATED,
                    1,
                ):
                    raise HarnessEventConflict("Harness Run identity already bound differently")
                self._exact_event(
                    event_id,
                    contract.harness_run_id,
                    1,
                    "harness.run-created",
                    payload,
                    None,
                    contract.created_at_ms,
                    (contract_object,),
                )
                return HarnessEventAdmission.EXISTING
            try:
                with self.connection.transaction():
                    self.connection.execute(
                        "INSERT INTO runs(harness_run_id,contract_digest,contract_object_digest,caller_id,"
                        "caller_run_ref,status,revision,created_at_ms,updated_at_ms) "
                        "VALUES (%s,%s,%s,%s,%s,%s,1,%s,%s)",
                        (
                            contract.harness_run_id,
                            contract.digest,
                            contract_object.digest,
                            contract.caller_id,
                            contract.caller_run_ref,
                            HarnessRunStatus.CREATED.value,
                            contract.created_at_ms,
                            contract.created_at_ms,
                        ),
                    )
            except psycopg.errors.UniqueViolation as error:
                raise HarnessEventConflict("Harness Run/caller identity already bound") from error
            self._insert_event(
                contract.harness_run_id,
                event_id,
                1,
                "harness.run-created",
                payload,
                None,
                contract.created_at_ms,
                (contract_object,),
            )
        return HarnessEventAdmission.CREATED

    def load_run(self, harness_run_id: str) -> HarnessRunProjection:
        row = self.connection.execute(
            "SELECT * FROM runs WHERE harness_run_id=%s", (harness_run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Harness Run does not exist: {harness_run_id}")
        return _projection(harness_run_id, row)

    def list_runs(self) -> tuple[HarnessRunProjection, ...]:
        rows = self.connection.execute(
            "SELECT * FROM runs ORDER BY created_at_ms,harness_run_id"
        ).fetchall()
        return tuple(_projection(row["harness_run_id"], row) for row in rows)

    def append_event(
        self,
        *,
        event_id: str,
        harness_run_id: str,
        event_kind: str,
        data: dict[str, JsonValue],
        expected_revision: int,
        recorded_at_ms: int,
        lease: HarnessRunLease,
        lease_checked_at_ms: int,
        caused_by_event_id: str | None = None,
        referenced_objects: tuple[StoredHarnessObject, ...] = (),
    ) -> HarnessEventAdmission:
        return self.append_events(
            harness_run_id=harness_run_id,
            events=(
                HarnessEventWrite(
                    event_id=event_id,
                    event_kind=event_kind,
                    data=data,
                    recorded_at_ms=recorded_at_ms,
                    caused_by_event_id=caused_by_event_id,
                    referenced_objects=referenced_objects,
                ),
            ),
            expected_revision=expected_revision,
            lease=lease,
            lease_checked_at_ms=lease_checked_at_ms,
        )

    def _require_original_unknown_stop_receipt(
        self,
        *,
        harness_run_id: str,
        contract_digest: str,
        data: dict[str, JsonValue],
        referenced_receipt_digests: set[str],
    ) -> None:
        """One original typed UNKNOWN receipt rule for Writer and Doctor.

        The stopped projection cannot prove this by its stopCode alone.
        Only the original immutable typed receipt with an Event reference and
        exact Contract/Run binding can justify UNKNOWN audit quarantine. It
        never authorizes physical resource release.
        """
        from .independent_result import IndependentHarnessRunReceipt

        receipt_object_digest = data.get("runReceiptObjectDigest")
        receipt_digest = data.get("runReceiptDigest")
        if (
            not isinstance(receipt_object_digest, str)
            or not isinstance(receipt_digest, str)
            or receipt_object_digest not in referenced_receipt_digests
        ):
            raise HarnessTerminalConflict(
                "UNKNOWN fault requires its original typed immutable Run Receipt"
            )
        raw = self.get_object(
            receipt_object_digest,
            expected_kind="independent-harness-run-receipt",
        )
        if not isinstance(raw, dict):
            raise HarnessTerminalConflict("UNKNOWN fault Run Receipt is not an object")
        receipt = IndependentHarnessRunReceipt.from_dict(raw)
        if (
            receipt.digest != receipt_digest
            or receipt.harness_run_id != harness_run_id
            or receipt.contract_digest != contract_digest
            or receipt.termination_code != data.get("stopCode")
            or receipt.stop_reason != "unknown"
        ):
            raise HarnessTerminalConflict(
                "UNKNOWN fault Run Receipt differs from original Run identity"
            )

    def append_events(
        self,
        *,
        harness_run_id: str,
        events: tuple[HarnessEventWrite, ...],
        expected_revision: int,
        lease: HarnessRunLease,
        lease_checked_at_ms: int,
    ) -> HarnessEventAdmission:
        if not events or len(events) > _MAX_EVENT_BATCH:
            raise ValueError("Harness event batch must be 1..256 events")
        if expected_revision < 1 or lease_checked_at_ms < 0:
            raise ValueError("Harness expected revision/time invalid")
        ids = [e.event_id for e in events]
        if len(set(ids)) != len(ids):
            raise ValueError("Harness batch has duplicate event identities")
        if self._native_journal_binary is not None:
            from .pg_native_lease import native_store_operation

            outcome = native_store_operation(
                self,
                {
                    "runId": harness_run_id,
                    "expectedRevision": expected_revision,
                    "lease": lease.to_dict(),
                    "leaseCheckedAtMs": lease_checked_at_ms,
                    "events": [{
                        "eventId": event.event_id,
                        "eventKind": event.event_kind,
                        "data": event.data,
                        "recordedAtMs": event.recorded_at_ms,
                        "causedByEventId": event.caused_by_event_id,
                        "referencedObjects": [ref.to_dict() for ref in event.referenced_objects],
                    } for event in events],
                },
                binary=self._native_journal_binary, dsn=self._native_store_dsn,
            )
            if outcome not in ("created", "existing"):
                raise HarnessStoreError("native Journal response invalid; reconcile original PG")
            return HarnessEventAdmission(outcome)
        with self.connection.transaction():
            prepared: list[tuple[HarnessEventWrite, StoredHarnessObject]] = []
            for e in events:
                validate_harness_event_identity(e.event_id)
                if (
                    e.event_kind not in HARNESS_STORE_EVENT_KINDS
                    or e.event_kind == "harness.run-created"
                ):
                    raise ValueError("unsupported Harness store event kind")
                if e.recorded_at_ms < 0:
                    raise ValueError("negative Harness event time")
                payload = self._object(
                    self._payload(e.event_kind, e.data),
                    _EVENT_PAYLOAD_KIND,
                    now_ms=e.recorded_at_ms,
                )
                for ref in e.referenced_objects:
                    self._require_object(ref)
                prepared.append((e, payload))
            # Row lock serializes all writers, including lease acquisition.
            row = self.connection.execute(
                "SELECT * FROM runs WHERE harness_run_id=%s FOR UPDATE", (harness_run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Harness Run does not exist: {harness_run_id}")
            existing = {
                r["event_id"]
                for r in self.connection.execute(
                    "SELECT event_id FROM run_events WHERE event_id=ANY(%s::text[])", (ids,)
                )
            }
            if existing:
                if existing != set(ids):
                    raise HarnessEventConflict("Harness Event batch partially admitted")
                for offset, (e, payload) in enumerate(prepared, 1):
                    self._exact_event(
                        e.event_id,
                        harness_run_id,
                        expected_revision + offset,
                        e.event_kind,
                        payload,
                        e.caused_by_event_id,
                        e.recorded_at_ms,
                        e.referenced_objects,
                    )
                return HarnessEventAdmission.EXISTING
            current = _projection(harness_run_id, row)
            if current.revision != expected_revision:
                raise HarnessRevisionConflict("Harness Run revision changed")
            if current.status.terminal:
                raise HarnessTerminalConflict("terminal Harness Run cannot accept event")
            self._require_lease(lease, lease_checked_at_ms)
            if lease.harness_run_id != harness_run_id or lease.run_revision != expected_revision:
                raise HarnessLeaseConflict("Harness Run lease is bound to different revision")
            status = current.status
            when = current.updated_at_ms
            terminal_id = None
            preceding: set[str] = set()
            for idx, (e, _) in enumerate(prepared):
                if status.terminal:
                    raise HarnessTerminalConflict("terminal Event followed by another Event")
                if e.recorded_at_ms < when:
                    raise ValueError("Harness Event time regressed")
                if e.caused_by_event_id is not None and e.caused_by_event_id not in preceding:
                    cause = self.connection.execute(
                        "SELECT harness_run_id FROM run_events WHERE event_id=%s",
                        (e.caused_by_event_id,),
                    ).fetchone()
                    if cause is None or cause["harness_run_id"] != harness_run_id:
                        raise HarnessEventConflict(
                            "Harness caused-by identity is absent or from another Run"
                        )
                status = harness_run_status_after_event(e.event_kind, status)
                if status.terminal:
                    terminal_id = e.event_id
                    if idx != len(prepared) - 1:
                        raise HarnessTerminalConflict("terminal Event must be last")
                when = e.recorded_at_ms
                preceding.add(e.event_id)
            unknown_quarantine = False
            if (
                terminal_id is not None
                and status is HarnessRunStatus.STOPPED
                and prepared[-1][0].event_kind == "harness.run-stopped"
                and prepared[-1][0].data.get("stopCode") in {
                    "provider_state_unknown",
                    "runtime_unknown",
                    "cancel_unknown",
                }
            ):
                # Allow a genuine original Run Recorder UNKNOWN terminal as
                # immutable QUARANTINED_HELD audit evidence; NOT a safe
                # physical-effect release. A raw stopCode alone cannot
                # bypass the qualified normal terminal guard.
                fault = prepared[-1][0]
                self._require_original_unknown_stop_receipt(
                    harness_run_id=harness_run_id,
                    contract_digest=current.contract_digest,
                    data=fault.data,
                    referenced_receipt_digests={
                        ref.digest
                        for ref in fault.referenced_objects
                        if ref.kind == "independent-harness-run-receipt"
                    },
                )
                unknown_quarantine = True
            if terminal_id is not None and not unknown_quarantine:
                # All normal and non-UNKNOWN terminal admissions require
                # zero outstanding effects under this same Run row lock.
                # The Run row is still SELECT FOR UPDATE and the original
                # Lease/Revision CAS has already passed. No other Writer can
                # commit a Provider/Tool transition between this scan and the
                # terminal update. Inspect the entire *prospective* Journal,
                # including any earlier effects settled in this very batch.
                original_events = self.list_run_events(harness_run_id)
                proposed_events = tuple(
                    HarnessRunEventRecord(
                        sequence=-(offset),
                        event_id=e.event_id,
                        harness_run_id=harness_run_id,
                        run_revision=expected_revision + offset,
                        event_kind=e.event_kind,
                        payload_digest=payload.digest,
                        data=e.data,
                        caused_by_event_id=e.caused_by_event_id,
                        recorded_at_ms=e.recorded_at_ms,
                    )
                    for offset, (e, payload) in enumerate(prepared, 1)
                )
                prospective = original_events + proposed_events
                if any(
                    event.event_kind.startswith(("harness.provider-call-", "harness.tool-step-"))
                    for event in prospective
                ):
                    # Use the existing verified immutable-CAS continuity
                    # scanner, rather than a parallel Pending table, ledger,
                    # registry, or a check in a separate transaction.
                    from .ordivon.continuity_guards import (
                        inspect_all_unsettled_effect_sources,
                    )
                    from .ordivon.run_continuity import EventSourcedRunContinuity

                    continuity = EventSourcedRunContinuity.open(self, harness_run_id)
                    provider_ids, tool_digests = inspect_all_unsettled_effect_sources(
                        prospective,
                        store=self,
                        harness_run_id=harness_run_id,
                        binding=continuity.binding,
                        allow_tool_content=continuity.contract.privacy.allow_tool_content,
                        provider_record_reader=continuity._load_provider_from_event,
                    )
                    if provider_ids or tool_digests:
                        raise HarnessTerminalConflict(
                            "terminal Run cannot close over unresolved original "
                            "Provider/Tool effects; exact Owner reconciliation "
                            "is required before finalization"
                        )
            final_revision = expected_revision + len(prepared)
            changed = self.connection.execute(
                "UPDATE runs SET status=%s,revision=%s,updated_at_ms=%s,terminal_event_id=%s "
                "WHERE harness_run_id=%s AND revision=%s",
                (
                    status.value,
                    final_revision,
                    when,
                    terminal_id,
                    harness_run_id,
                    expected_revision,
                ),
            ).rowcount
            if changed != 1:
                raise HarnessRevisionConflict("Harness Run revision changed during admission")
            for offset, (e, payload) in enumerate(prepared, 1):
                self._insert_event(
                    harness_run_id,
                    e.event_id,
                    expected_revision + offset,
                    e.event_kind,
                    payload,
                    e.caused_by_event_id,
                    e.recorded_at_ms,
                    e.referenced_objects,
                )
            self._consume_lease(lease)
        return HarnessEventAdmission.CREATED

    def _insert_event(
        self,
        run_id: str,
        event_id: str,
        revision: int,
        kind: str,
        payload: StoredHarnessObject,
        cause: str | None,
        at: int,
        referenced: tuple[StoredHarnessObject, ...],
    ) -> None:
        self.connection.execute(
            "INSERT INTO run_events(event_id,harness_run_id,run_revision,event_kind,"
            "payload_digest,caused_by_event_id,recorded_at_ms) VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (event_id, run_id, revision, kind, payload.digest, cause, at),
        )
        edges = {(payload.digest, "payload")}
        edges.update((x.digest, "reference") for x in referenced)
        for digest, role in sorted(edges):
            self.connection.execute(
                "INSERT INTO run_object_refs(harness_run_id,event_id,digest,role) "
                "VALUES(%s,%s,%s,%s)",
                (run_id, event_id, digest, role),
            )

    def _exact_event(
        self,
        event_id: str,
        run_id: str,
        revision: int,
        kind: str,
        payload: StoredHarnessObject,
        cause: str | None,
        at: int,
        referenced: tuple[StoredHarnessObject, ...],
    ) -> None:
        row = self.connection.execute(
            "SELECT * FROM run_events WHERE event_id=%s", (event_id,)
        ).fetchone()
        if row is None or (
            row["harness_run_id"],
            row["run_revision"],
            row["event_kind"],
            row["payload_digest"],
            row["caused_by_event_id"],
            row["recorded_at_ms"],
        ) != (run_id, revision, kind, payload.digest, cause, at):
            raise HarnessEventConflict("Harness Event identity differs from committed content")
        expected = {(payload.digest, "payload")}
        expected.update((x.digest, "reference") for x in referenced)
        actual = {
            (r["digest"], r["role"])
            for r in self.connection.execute(
                "SELECT digest,role FROM run_object_refs WHERE event_id=%s", (event_id,)
            )
        }
        if expected != actual:
            raise HarnessEventConflict("Harness Event references differ from committed content")

    def list_cold_run_events(self, harness_run_id: str) -> tuple[HarnessRunEventRecord, ...]:
        """Selected native verified cold history, before normal Resume head folding."""
        binary = self._native_resume_binary
        if binary is None:
            return self.list_run_events(harness_run_id)
        output = self._native_pg_read(
            binary, self._native_resume_dsn, "--resume-events", harness_run_id,
            label="resume", missing=f"Harness Run does not exist: {harness_run_id}",
        )
        try:
            response = json.loads(output)
            if (not isinstance(response, dict) or response.get("harnessRunId") != harness_run_id
                or type(response.get("revision")) is not int
                or not isinstance(response.get("events"), list)):
                raise ValueError("invalid native resume identity")
            rows = []
            for event in response["events"]:
                if (not isinstance(event, dict)
                    or any(type(event.get(key)) is not int for key in
                           ("sequence", "runRevision", "recordedAtMs"))
                    or any(type(event.get(key)) is not str for key in
                           ("eventId", "eventKind", "payloadDigest", "payload"))
                    or not (event.get("causedByEventId") is None
                            or isinstance(event["causedByEventId"], str))):
                    raise ValueError("invalid native resume event")
                raw = event["payload"].encode("utf-8")
                rows.append({
                    "sequence": event["sequence"], "event_id": event["eventId"],
                    "harness_run_id": harness_run_id, "run_revision": event["runRevision"],
                    "event_kind": event["eventKind"], "payload_digest": event["payloadDigest"],
                    "caused_by_event_id": event.get("causedByEventId"),
                    "recorded_at_ms": event["recordedAtMs"], "object_content": raw,
                    "object_kind": "ordivon.harness-run-event-payload",
                    "object_byte_length": len(raw),
                })
            events = self._decode_event_rows(rows)
            if (not events or events[-1].run_revision != response["revision"]
                or any(event.run_revision != i for i, event in enumerate(events, 1))
                or len({event.event_id for event in events}) != len(events)
                or any(left.sequence >= right.sequence
                       for left, right in zip(events, events[1:]))):
                raise ValueError("native resume revision chain differs")
            return events
        except (KeyError, ValueError, TypeError, UnicodeError) as error:
            raise HarnessJournalCorruption("native resume response invalid; no fallback") from error

    def load_native_tool_fence(self, harness_run_id: str):
        """Read the original verified Tool head; not a physical dispatch grant."""
        binary = self._native_tool_fence_binary
        if binary is None:
            return None
        output = self._native_pg_read(
            binary, self._native_tool_fence_dsn, "--tool-fence", harness_run_id,
            label="Tool fence", missing="Harness Run has no current Tool Step",
        )
        try:
            head = json.loads(output)
            if (not isinstance(head, dict)
                or head.get("harnessRunId") != harness_run_id
                or type(head.get("runRevision")) is not int
                or type(head.get("preparedRevision")) is not int
                or type(head.get("preparedCurrent")) is not bool
                or any(not isinstance(head.get(key), str) for key in (
                    "intentDigest", "fenceDigest", "fenceId", "clientRequestId", "runtimeOperation"
                ))):
                raise ValueError("native Tool fence readback shape")
        except (TypeError, ValueError) as error:
            raise HarnessJournalCorruption("invalid native Tool fence readback") from error
        return head

    def load_native_issued_tool_sources(self, harness_run_id: str):
        binary = self._native_issued_tools_binary
        if binary is None:
            return None
        output = self._native_pg_read(
            binary, self._native_issued_tools_dsn, "--issued-tool-sources", harness_run_id,
            label="issued Tool sources", missing=f"Harness Run does not exist: {harness_run_id}",
        )
        try:
            cut = json.loads(output)
            if (not isinstance(cut, dict)
                or cut.get("harnessRunId") != harness_run_id
                or type(cut.get("runRevision")) is not int
                or not isinstance(cut.get("contractDigest"), str)
                or not isinstance(cut.get("toolGrantDigest"), str)
                or not isinstance(cut.get("issuedIntents"), list)):
                raise ValueError("invalid source identity")
            rows = cut["issuedIntents"]
            keys = set()
            digests = []
            for row in rows:
                if not isinstance(row, dict) or set(row) != {
                    "intentDigest", "intentObjectDigest", "preparedEventId",
                    "preparedRunRevision", "toolCallId", "clientRequestId",
                    "runtimeOperation", "runtimeArgumentsDigest", "dispatchFenceDigest",
                    "lastRecordedStatus", "sourceOwnerJobRef",
                }:
                    raise ValueError("invalid issued Tool source")
                if (any(not isinstance(row[k], str) or not row[k] for k in (
                    "intentDigest", "intentObjectDigest", "preparedEventId",
                    "toolCallId", "clientRequestId", "runtimeOperation",
                    "runtimeArgumentsDigest", "dispatchFenceDigest",
                )) or row["intentDigest"] != row["intentObjectDigest"]
                    or type(row["preparedRunRevision"]) is not int
                    or not 0 < row["preparedRunRevision"] <= cut["runRevision"]
                    or row["lastRecordedStatus"] not in (
                        None, "observed", "rejected", "unknown", "cancel-requested", "cancelled"
                    ) or not (row["sourceOwnerJobRef"] is None or isinstance(row["sourceOwnerJobRef"], str))
                    or row["clientRequestId"] in keys):
                    raise ValueError("invalid issued Tool source binding")
                keys.add(row["clientRequestId"])
                digests.append(row["intentDigest"])
            if digests != sorted(set(digests)):
                raise ValueError("issued Tool source ordering differs")
        except (TypeError, ValueError, KeyError) as error:
            raise HarnessJournalCorruption("invalid native issued Tool readback") from error
        return cut

    def _native_pg_read(self, binary, dsn, mode, run_id, *, label, missing):
        """One same-origin, idle-connection transport for native PG read consumers."""
        if not Path(binary).is_absolute():
            raise HarnessStoreError(f"native {label} executable must be absolute")
        if self.connection.info.transaction_status != TransactionStatus.IDLE:
            raise HarnessStoreError(f"native {label} requires an idle original Store connection")
        origin = self.connection.execute(
            "SELECT json_build_array(current_database(),current_user,"
            "extract(epoch from pg_postmaster_start_time())::text,"
            "coalesce(inet_server_addr()::text,''),coalesce(inet_server_port(),0)) AS origin"
        ).fetchone()["origin"]
        try:
            result = subprocess.run(
                [binary, mode, run_id], input=json.dumps(origin), capture_output=True,
                text=True, timeout=30, check=False,
                env={**os.environ, "ORDIVON_HARNESS_PG_DSN": dsn,
                     "ORDIVON_HARNESS_PG_SCHEMA": self.schema},
            )
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
            raise HarnessStoreError(f"native {label} read unavailable") from error
        if result.returncode == 3:
            raise KeyError(missing)
        if mode == "--issued-tool-sources" and result.returncode == 4:
            raise ValueError("issued Tool Intents reuse a clientRequestId")
        if result.returncode != 0:
            raise HarnessJournalCorruption(f"native {label} read rejected")
        return result.stdout

    def list_run_events(
        self, harness_run_id: str, *, after_sequence: int = 0
    ) -> tuple[HarnessRunEventRecord, ...]:
        if after_sequence < 0:
            raise ValueError("negative event cursor")
        self.load_run(harness_run_id)
        # Fetch CAS payloads alongside events. A left join preserves the
        # missing-object error; all content digest and kind checks still run.
        rows = self.connection.execute(
            "SELECT e.*, o.kind AS object_kind, o.byte_length AS object_byte_length, "
            "o.content AS object_content FROM run_events e "
            "LEFT JOIN objects o ON o.digest=e.payload_digest "
            "WHERE e.harness_run_id=%s AND e.sequence>%s ORDER BY e.sequence",
            (harness_run_id, after_sequence),
        ).fetchall()
        return self._decode_event_rows(rows)

    def list_committed_working_set_events(
        self, harness_run_id: str, *, before_sequence: int, limit: int
    ) -> tuple[HarnessRunEventRecord, ...]:
        """Latest committed Working Sets in descending order; at most limit+1 rows.

        This is a read-only PG specialization of the existing journal port.
        Content is still decoded and CAS checked by the same event decoder.
        """
        if before_sequence < 0 or limit < 1:
            raise ValueError("invalid Working Set page bounds")
        self.load_run(harness_run_id)
        rows = self.connection.execute(
            "SELECT e.*, o.kind AS object_kind, o.byte_length AS object_byte_length, "
            "o.content AS object_content FROM run_events e "
            "LEFT JOIN objects o ON o.digest=e.payload_digest "
            "WHERE e.harness_run_id=%s AND e.event_kind='harness.working-set-recorded' "
            "AND e.sequence<%s AND "
            # PostgreSQL can reorder OR operands. A CASE forces the CAS
            # integrity guards before UTF8/JSON parsing, allowing a corrupt
            # candidate to reach the original HarnessObjectCorrupt decoder.
            "CASE WHEN o.digest IS NULL THEN true "
            "WHEN o.kind != 'ordivon.harness-run-event-payload' THEN true "
            "WHEN o.byte_length != octet_length(o.content) THEN true "
            "WHEN o.digest != ('sha256:' || encode(sha256(o.content),'hex')) THEN true "
            "ELSE convert_from(o.content,'UTF8')::jsonb "
            "#> '{data,committed}' = 'true'::jsonb END "
            "ORDER BY e.sequence DESC LIMIT %s",
            (harness_run_id, before_sequence, limit + 1),
        ).fetchall()
        return self._decode_event_rows(rows)

    def find_working_set_event_sequence(
        self, harness_run_id: str, *, working_set_digest: str
    ) -> int:
        """Resolve the unique Journal identity without a full Run scan."""
        self.load_run(harness_run_id)
        rows = self.connection.execute(
            "SELECT e.*, o.kind AS object_kind, o.byte_length AS object_byte_length, "
            "o.content AS object_content FROM run_events e "
            "LEFT JOIN objects o ON o.digest=e.payload_digest "
            "WHERE e.harness_run_id=%s AND e.event_kind='harness.working-set-recorded' "
            # The current head identity lookup must share the same CASE
            # guard; otherwise one older corrupt Working Set throws raw PG
            # JSON/encoding errors before the source CAS decoder runs.
            "AND CASE WHEN o.digest IS NULL THEN true "
            "WHEN o.kind != 'ordivon.harness-run-event-payload' THEN true "
            "WHEN o.byte_length != octet_length(o.content) THEN true "
            "WHEN o.digest != ('sha256:' || encode(sha256(o.content),'hex')) THEN true "
            "ELSE convert_from(o.content,'UTF8')::jsonb "
            "#>> '{data,workingSetDigest}'=%s END "
            "ORDER BY e.sequence DESC LIMIT 2",
            (harness_run_id, working_set_digest),
        ).fetchall()
        matches = self._decode_event_rows(rows)
        if len(matches) != 1:
            raise ValueError("Harness Working Set must have exactly one durable Journal event")
        return matches[0].sequence

    def _decode_event_rows(self, rows: list[dict]) -> tuple[HarnessRunEventRecord, ...]:
        result = []
        for row in rows:
            payload = self._decode_object_row(
                row["payload_digest"],
                None
                if row["object_kind"] is None
                else {
                    "kind": row["object_kind"],
                    "byte_length": row["object_byte_length"],
                    "content": row["object_content"],
                },
                expected_kind=_EVENT_PAYLOAD_KIND,
            )
            if (
                not isinstance(payload, dict)
                or set(payload) != {"schemaVersion", "kind", "eventKind", "data"}
                or payload["schemaVersion"] != 1
                or payload["kind"] != _EVENT_PAYLOAD_KIND
                or payload["eventKind"] != row["event_kind"]
                or not isinstance(payload["data"], dict)
            ):
                raise HarnessJournalCorruption("Harness event payload differs from metadata")
            result.append(
                HarnessRunEventRecord(
                    sequence=int(row["sequence"]),
                    event_id=row["event_id"],
                    harness_run_id=row["harness_run_id"],
                    run_revision=int(row["run_revision"]),
                    event_kind=row["event_kind"],
                    payload_digest=row["payload_digest"],
                    data=dict(payload["data"]),
                    caused_by_event_id=row["caused_by_event_id"],
                    recorded_at_ms=int(row["recorded_at_ms"]),
                )
            )
        return tuple(result)

    def acquire_run_lease(
        self,
        harness_run_id: str,
        *,
        owner_id: str,
        ttl_ms: int,
        now_ms: int,
        expected_run_revision: int | None = None,
    ) -> HarnessRunLease:
        if not owner_id or owner_id != owner_id.strip() or ttl_ms < 1 or now_ms < 0:
            raise ValueError("Harness lease identity, TTL or clock is invalid")
        if self._native_lease_binary is not None:
            from .pg_native_lease import native_lease
            from .store_errors import HarnessStoreError
            value = native_lease(self, {
                "operation": "acquire", "runId": harness_run_id, "ownerId": owner_id,
                "ttlMs": ttl_ms, "nowMs": now_ms, "expectedRunRevision": expected_run_revision,
            })
            if (not isinstance(value, dict) or value.get("harnessRunId") != harness_run_id
                or value.get("ownerId") != owner_id
                or any(type(value.get(k)) is not int for k in ("leaseRevision", "runRevision", "expiresAtMs"))):
                raise HarnessStoreError("native lease response identity invalid; reconcile original PG")
            return HarnessRunLease(harness_run_id, owner_id, value["leaseRevision"],
                                   value["runRevision"], value["expiresAtMs"])
        with self.connection.transaction():
            row = self.connection.execute(
                "SELECT * FROM runs WHERE harness_run_id=%s FOR UPDATE", (harness_run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Harness Run does not exist: {harness_run_id}")
            run = _projection(harness_run_id, row)
            if expected_run_revision is not None and run.revision != expected_run_revision:
                raise HarnessRevisionConflict("Run revision changed before lease admission")
            if run.status.terminal:
                raise HarnessTerminalConflict("terminal Run cannot be leased")
            current = self.connection.execute(
                "SELECT * FROM run_leases WHERE harness_run_id=%s FOR UPDATE", (harness_run_id,)
            ).fetchone()
            revision = 1
            if current is not None:
                if current["expires_at_ms"] > now_ms:
                    if current["owner_id"] == owner_id and current["run_revision"] == run.revision:
                        return HarnessRunLease(
                            harness_run_id,
                            owner_id,
                            int(current["lease_revision"]),
                            run.revision,
                            int(current["expires_at_ms"]),
                        )
                    raise HarnessLeaseHeld("Harness Run leased by other execution")
                revision = int(current["lease_revision"]) + 1
            expires = now_ms + ttl_ms
            self.connection.execute(
                "INSERT INTO run_leases(harness_run_id,owner_id,lease_revision,run_revision,expires_at_ms) "
                "VALUES(%s,%s,%s,%s,%s) ON CONFLICT(harness_run_id) DO UPDATE SET "
                "owner_id=EXCLUDED.owner_id,lease_revision=EXCLUDED.lease_revision,"
                "run_revision=EXCLUDED.run_revision,expires_at_ms=EXCLUDED.expires_at_ms",
                (harness_run_id, owner_id, revision, run.revision, expires),
            )
            return HarnessRunLease(harness_run_id, owner_id, revision, run.revision, expires)

    def release_run_lease(self, lease: HarnessRunLease) -> bool:
        if self._native_lease_binary is not None:
            from .pg_native_lease import native_lease
            from .store_errors import HarnessStoreError
            value = native_lease(self, {"operation": "release", "lease": lease.to_dict()})
            if type(value) is not bool:
                raise HarnessStoreError("native release response invalid; reconcile original PG")
            return value
        with self.connection.transaction():
            changed = self.connection.execute(
                "DELETE FROM run_leases WHERE harness_run_id=%s AND owner_id=%s "
                "AND lease_revision=%s AND run_revision=%s AND expires_at_ms=%s",
                (
                    lease.harness_run_id,
                    lease.owner_id,
                    lease.lease_revision,
                    lease.run_revision,
                    lease.expires_at_ms,
                ),
            ).rowcount
        return changed == 1

    def _require_lease(self, lease: HarnessRunLease, at: int) -> None:
        row = self.connection.execute(
            "SELECT * FROM run_leases WHERE harness_run_id=%s FOR UPDATE", (lease.harness_run_id,)
        ).fetchone()
        if (
            row is None
            or (row["owner_id"], row["lease_revision"], row["run_revision"], row["expires_at_ms"])
            != (lease.owner_id, lease.lease_revision, lease.run_revision, lease.expires_at_ms)
            or row["expires_at_ms"] <= at
        ):
            raise HarnessLeaseConflict("Harness Run lease expired or superseded")

    def _consume_lease(self, lease: HarnessRunLease) -> None:
        changed = self.connection.execute(
            "DELETE FROM run_leases WHERE harness_run_id=%s AND owner_id=%s "
            "AND lease_revision=%s AND run_revision=%s AND expires_at_ms=%s",
            (
                lease.harness_run_id,
                lease.owner_id,
                lease.lease_revision,
                lease.run_revision,
                lease.expires_at_ms,
            ),
        ).rowcount
        if changed != 1:
            raise HarnessLeaseConflict("Harness Run lease changed during batch")


    def _validate_event_edges(
        self,
        harness_run_id: str,
        events: tuple[HarnessRunEventRecord, ...],
        *,
        contract_object_digest: str,
    ) -> None:
        """Verify mandatory original Event edges without inventing optional refs.

        The durable Event row is authoritative for its payload digest, and the
        Run projection is authoritative for the creation Contract digest. Other
        optional reference edges may not be reconstructed from an opaque event
        payload; this check does NOT certify their completeness.
        """
        rows = self.connection.execute(
            "SELECT e.event_id, e.payload_digest, e.event_kind, "
            "r.digest AS reference_digest, r.role AS reference_role, "
            "r.harness_run_id AS reference_run_id "
            "FROM run_events e "
            "LEFT JOIN run_object_refs r ON r.event_id=e.event_id "
            "WHERE e.harness_run_id=%s ORDER BY e.run_revision",
            (harness_run_id,),
        ).fetchall()
        refs: dict[str, set[tuple[str, str]]] = {}
        for row in rows:
            event_id = row["event_id"]
            ref_digest = row["reference_digest"]
            if ref_digest is None or row["reference_run_id"] != harness_run_id:
                raise HarnessJournalCorruption(
                    "Original Run Event has missing or foreign-owned object references"
                )
            refs.setdefault(event_id, set()).add(
                (row["reference_role"], ref_digest)
            )
        if set(refs) != {event.event_id for event in events}:
            raise HarnessJournalCorruption("Original Run Event reference graph differs")
        for event in events:
            edges = refs[event.event_id]
            payload_edges = {digest for role, digest in edges if role == "payload"}
            if payload_edges != {event.payload_digest}:
                raise HarnessJournalCorruption(
                    "Original Run Event payload reference differs from Journal"
                )
            if event.event_kind == "harness.run-created":
                expected = {
                    ("payload", event.payload_digest),
                    ("reference", contract_object_digest),
                }
                if edges != expected:
                    raise HarnessJournalCorruption(
                        "Original Run creation Contract reference differs"
                    )

    def validate_run_history(self, harness_run_id: str) -> None:
        with self._history_snapshot(harness_run_id=harness_run_id):
            self._validate_run_history_snapshot(harness_run_id)

    def inspect_legacy_run(
        self, harness_run_id: str
    ) -> tuple[HarnessRunProjection, dict[str, JsonValue]] | None:
        """Read the exact historical Contract without creating executable continuity."""
        with self._history_snapshot(harness_run_id=harness_run_id):
            return self._validate_run_history_snapshot(harness_run_id, legacy_readback=True)

    def _validate_run_history_snapshot(
        self, harness_run_id: str, *, legacy_readback: bool = False
    ) -> tuple[HarnessRunProjection, dict[str, JsonValue]] | None:
        projection = self.load_run(harness_run_id)
        events = self.list_run_events(harness_run_id)
        if not events or events[0].event_kind != "harness.run-created":
            raise HarnessJournalCorruption("Run has no creation Event")
        status = HarnessRunStatus.CREATED
        when = -1
        terminal = None
        for revision, event in enumerate(events, 1):
            if (
                event.run_revision != revision
                or event.recorded_at_ms < when
                or terminal is not None
            ):
                raise HarnessJournalCorruption(
                    "Run Event chain violates revision/time/terminal law"
                )
            status = harness_run_status_after_event(event.event_kind, status)
            if status.terminal:
                terminal = event.event_id
            when = event.recorded_at_ms
        if (
            projection.revision != len(events)
            or projection.status is not status
            or projection.terminal_event_id != terminal
            or projection.updated_at_ms != when
        ):
            raise HarnessJournalCorruption("Run projection diverges from Journal")
        contract = self.get_object(
            projection.contract_object_digest, expected_kind=_CONTRACT_OBJECT_KIND
        )
        if not isinstance(contract, dict):
            raise HarnessObjectCorrupt("Harness Run contract object must be dict")
        self._validate_event_edges(
            harness_run_id, events,
            contract_object_digest=projection.contract_object_digest,
        )
        # Prior Python v1 decoders admitted True == 1 and preserved the
        # original Boolean wire bytes. Validate its exact v1 semantics on a
        # temporary copy; never create a current executable Contract for the
        # original digest or rewrite a committed CAS object.
        legacy_boolean = contract.get("schemaVersion") is True
        try:
            restored = HarnessRunContract.from_dict(
                {**contract, "schemaVersion": 1} if legacy_boolean else contract
            )
            if legacy_boolean and canonical_bytes(
                {**restored.to_dict(), "schemaVersion": True}
            ) != canonical_bytes(contract):
                raise ValueError("historical v1 representation does not round-trip")
        except ValueError as error:
            raise HarnessObjectCorrupt("Harness Run contract object invalid") from error
        if (
            restored.harness_run_id != harness_run_id
            or (canonical_digest(contract) if legacy_boolean else restored.digest)
            != projection.contract_digest
            or restored.caller_id != projection.caller_id
            or restored.caller_run_ref != projection.caller_run_ref
        ):
            raise HarnessJournalCorruption("Run contract metadata differs from Journal")
        if legacy_boolean and any(
            events[0].data.get(key) != expected
            for key, expected in (
                ("contractDigest", projection.contract_digest),
                ("contractObjectDigest", projection.contract_object_digest),
                ("callerId", projection.caller_id),
                ("callerRunRef", projection.caller_run_ref),
            )
        ):
            raise HarnessJournalCorruption("Historical Run creation Event metadata differs")
        if (
            status is HarnessRunStatus.STOPPED
            and events[-1].event_kind == "harness.run-stopped"
            and events[-1].data.get("stopCode") in {
                "provider_state_unknown",
                "runtime_unknown",
                "cancel_unknown",
            }
        ):
            # Legacy/foreign Writers may have bypassed the typed admission
            # fence. Doctor must not certify a raw stopCode as healthy history.
            # Reuse Writer's *same* original receipt rule, not a parallel
            # approximation or another pending-state registry.
            references = {
                row["digest"]
                for row in self.connection.execute(
                    "SELECT digest FROM run_object_refs "
                    "WHERE event_id=%s AND role='reference'",
                    (events[-1].event_id,),
                )
            }
            try:
                self._require_original_unknown_stop_receipt(
                    harness_run_id=harness_run_id,
                    contract_digest=projection.contract_digest,
                    data=events[-1].data,
                    referenced_receipt_digests=references,
                )
            except (HarnessTerminalConflict, HarnessObjectMissing,
                    HarnessObjectCorrupt, ValueError, TypeError) as error:
                raise HarnessJournalCorruption(
                    "UNKNOWN terminal lacks its qualified original Run Receipt"
                ) from error
        if legacy_boolean:
            if legacy_readback:
                return projection, contract
            raise HarnessUnsupportedLegacyRepresentation(
                "Historical Boolean v1 Run Contract requires read-only inspection; "
                "current execution admission is not qualified"
            )
        return None

    def doctor(self, *, full: bool = True) -> dict[str, JsonValue]:
        with self._history_snapshot():
            return self._doctor_consistent(full=full)

    def _doctor_consistent(self, *, full: bool = True) -> dict[str, JsonValue]:
        objects = self.connection.execute("SELECT digest FROM objects").fetchall()
        for row in objects:
            self.inspect_object(row["digest"])
        runs = self.list_runs()
        for run in runs:
            self._validate_run_history_snapshot(run.harness_run_id)
            if not run.status.terminal:
                continue
            history = self.list_run_events(run.harness_run_id)
            if not any(
                event.event_kind.startswith(
                    ("harness.provider-call-", "harness.tool-step-")
                )
                for event in history
            ):
                continue
            if (
                run.status is HarnessRunStatus.STOPPED
                and history[-1].data.get("stopCode") in {
                    "provider_state_unknown",
                    "runtime_unknown",
                    "cancel_unknown",
                }
            ):
                # The original typed UNKNOWN terminal was verified above.
                # Pending external effects belong to QUARANTINED_HELD, not a
                # healthy normal terminal, so do not require them settled.
                continue
            from .ordivon.continuity_guards import inspect_all_unsettled_effect_sources
            from .ordivon.run_continuity import EventSourcedRunContinuity

            # Reuse the Writer's original typed complete-history scanner and
            # CAS Provider reader. This is a pure read; neither a second
            # Pending registry nor a Domain/Runtime release certification.
            try:
                continuity = EventSourcedRunContinuity.open(
                    self, run.harness_run_id
                )
                pending_provider, pending_tool = inspect_all_unsettled_effect_sources(
                    history,
                    store=self,
                    harness_run_id=run.harness_run_id,
                    binding=continuity.binding,
                    allow_tool_content=continuity.contract.privacy.allow_tool_content,
                    provider_record_reader=continuity._load_provider_from_event,
                )
            except (ValueError, TypeError, KeyError) as error:
                raise HarnessJournalCorruption(
                    "terminal Run has invalid original Provider/Tool evidence"
                ) from error
            if pending_provider or pending_tool:
                raise HarnessJournalCorruption(
                    "normal terminal Run retains unsettled original Provider/Tool effects"
                )
        events = self.connection.execute("SELECT count(*) AS n FROM run_events").fetchone()["n"]
        leases = self.connection.execute("SELECT count(*) AS n FROM run_leases").fetchone()["n"]
        return {
            "schemaVersion": 1,
            "kind": "ordivon.harness-store-doctor",
            "healthy": True,
            "full": full,
            "runs": len(runs),
            "events": events,
            "objects": len(objects),
            "leases": leases,
            "storageBackend": "postgresql",
            "integrityChecks": [
                "canonical-object-sha256",
                "contiguous-run-journal",
                "contract-binding",
                "mandatory-event-reference-graph",
                "single-pg-snapshot",
            ],
            "quickCheck": ["not-applicable-postgresql"],
        }
