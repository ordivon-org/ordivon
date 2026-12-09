"""Native PostgreSQL replacement for the materialization effect ledger.

The candidate is not selected by production carriers until the existing owner
has qualified the old-writer drain and source seal. Staged history is PENDING,
not an active writer. No provider operation runs inside a database transaction.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager, closing
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if __package__:
    from .conversation_relay_carrier import (
        CarrierConflict, CarrierMaterializationReceipt, CarrierMaterializationRequest,
        ConversationMaterializationTarget, MaterializationStanding,
        TargetMaterializationObservation, TargetPreEffectFailure,
    )
else:
    from conversation_relay_carrier import (
        CarrierConflict, CarrierMaterializationReceipt, CarrierMaterializationRequest,
        ConversationMaterializationTarget, MaterializationStanding,
        TargetMaterializationObservation, TargetPreEffectFailure,
    )


class PostgresConversationMaterializer:
    """One native PG ledger; callers require an independently activated cutover."""

    _LOCK_KEY = 57163519194020
    _COLUMNS = (
        "request_id", "request_digest", "request_json", "standing",
        "provider_coordinate", "evidence_digest", "detail", "effect_generation",
        "created_at_ms", "updated_at_ms",
    )

    def __init__(self, dsn: str, target: ConversationMaterializationTarget) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("PostgreSQL materialization authority requires a DSN")
        self.dsn = dsn
        self.target = target
        with psycopg.connect(dsn) as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (self._LOCK_KEY,))
            db.execute("CREATE SCHEMA IF NOT EXISTS ordivon_harness")
            db.execute("""
                CREATE TABLE IF NOT EXISTS ordivon_harness.materialization_requests (
                    request_id TEXT PRIMARY KEY,
                    request_digest TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    standing TEXT NOT NULL,
                    provider_coordinate TEXT,
                    evidence_digest TEXT,
                    detail TEXT,
                    effect_generation BIGINT NOT NULL DEFAULT 0 CHECK(effect_generation >= 0),
                    created_at_ms BIGINT NOT NULL CHECK(created_at_ms >= 0),
                    updated_at_ms BIGINT NOT NULL CHECK(updated_at_ms >= 0)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS ordivon_harness.materialization_cutover (
                    cutover_id TEXT PRIMARY KEY CHECK(cutover_id='legacy'),
                    state TEXT NOT NULL CHECK(state IN ('PENDING','ACTIVE')),
                    source_digest TEXT,
                    source_path TEXT
                )
            """)

    @contextmanager
    def _transaction(self, request_id: str | None = None):
        with psycopg.connect(self.dsn, row_factory=dict_row) as db:
            db.execute("SELECT pg_advisory_xact_lock_shared(%s)", (self._LOCK_KEY,))
            marker = db.execute(
                "SELECT state FROM ordivon_harness.materialization_cutover WHERE cutover_id='legacy'"
            ).fetchone()
            if marker is None or marker["state"] != "ACTIVE":
                raise CarrierConflict("PG materialization cutover PENDING or not certified")
            if request_id is not None:
                # The absent-row case must also serialize. Native PG advisory
                # lock is scoped to this transaction and exact request identity.
                db.execute("SELECT pg_advisory_xact_lock(57163, hashtext(%s))",
                           (request_id,))
            yield db

    def activate_empty_fresh(self, legacy_source: Path) -> None:
        if os.path.lexists(legacy_source):
            raise CarrierConflict("legacy source exists: explicit cutover not certified")
        with psycopg.connect(self.dsn) as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (self._LOCK_KEY,))
            if db.execute("SELECT 1 FROM ordivon_harness.materialization_requests LIMIT 1").fetchone():
                raise CarrierConflict("PG materialization already contains history")
            db.execute("""
                INSERT INTO ordivon_harness.materialization_cutover
                (cutover_id,state,source_digest) VALUES('legacy','ACTIVE',NULL)
                ON CONFLICT(cutover_id) DO NOTHING
            """)
            if db.execute("""
                SELECT state,source_digest FROM ordivon_harness.materialization_cutover
                WHERE cutover_id='legacy'
            """).fetchone() != ("ACTIVE", None):
                raise CarrierConflict("PG materialization cutover already staged")

    @classmethod
    def _validated_legacy_row(cls, row):
        value = dict(zip(cls._COLUMNS, row, strict=True))
        try:
            raw = json.loads(value["request_json"])
            request = CarrierMaterializationRequest(
                request_id=raw["requestId"], preparation_digest=raw["preparationDigest"],
                bootstrap_prompt=raw["bootstrapPrompt"],
            )
            if (value["request_id"] != request.request_id
                or value["request_digest"] != request.request_digest
                or value["request_json"] != cls._request_json(request)):
                raise ValueError("legacy exact request identity mismatch")
            cls._receipt(value)
            if any(type(value[k]) is not int or value[k] < 0
                   for k in ("effect_generation", "created_at_ms", "updated_at_ms")):
                raise ValueError("legacy generation/timestamp invalid")
        except (ValueError, TypeError, KeyError) as error:
            raise CarrierConflict("invalid legacy materialization row") from error
        return tuple(value[k] for k in cls._COLUMNS)

    @classmethod
    def _legacy_rows(cls, db):
        return [cls._validated_legacy_row(row) for row in db.execute(
            "SELECT " + ",".join(cls._COLUMNS) + " FROM requests ORDER BY request_id"
        )]

    @staticmethod
    def _source_digest(rows):
        return "sha256:" + hashlib.sha256(
            json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()

    @staticmethod
    def _retirement_sql(op):
        return (
            f"CREATE TRIGGER materialization_pg_retired_{op.lower()} "
            f"BEFORE {op} ON requests BEGIN "
            "SELECT RAISE(ABORT, 'materialization authority retired to PostgreSQL'); END"
        )

    @classmethod
    def _source_sealed(cls, db):
        observed = dict(db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='trigger'"
        ).fetchall())
        names = [f"materialization_pg_retired_{op.lower()}" for op in ("INSERT", "UPDATE", "DELETE")]
        valid = [observed.get(name) == cls._retirement_sql(op)
                 for name, op in zip(names, ("INSERT", "UPDATE", "DELETE"))]
        if any(name in observed and not ok for name, ok in zip(names, valid)):
            raise CarrierConflict("legacy materialization retirement barrier drifted")
        if any(valid) and not all(valid):
            raise CarrierConflict("legacy materialization source has partial retirement barrier")
        return all(valid)

    def stage_legacy(self, source: Path) -> dict[str, int | str]:
        """Read-only migration input. This deliberately cannot activate PG."""
        import sqlite3

        source = Path(source)
        if source.is_symlink() or not source.is_file():
            raise CarrierConflict("exact legacy materialization source missing")
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as legacy:
            rows = self._legacy_rows(legacy)
        digest = self._source_digest(rows)
        source_path = str(source.resolve())
        with psycopg.connect(self.dsn) as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (self._LOCK_KEY,))
            marker = db.execute("""
                SELECT state,source_digest,source_path FROM ordivon_harness.materialization_cutover
                WHERE cutover_id='legacy'
            """).fetchone()
            if marker is None:
                if db.execute("SELECT 1 FROM ordivon_harness.materialization_requests LIMIT 1").fetchone():
                    raise CarrierConflict("unbound PG history")
            elif marker[0] != "PENDING" or marker[2] != source_path:
                raise CarrierConflict("materialization staging identity changed or already active")
            if marker is None or marker[1] != digest:
                # A PENDING store cannot admit effects. Refresh the same source
                # snapshot if it changed before the owner finished draining.
                db.execute("DELETE FROM ordivon_harness.materialization_requests")
                for row in rows:
                    db.execute(
                        "INSERT INTO ordivon_harness.materialization_requests (" +
                        ",".join(self._COLUMNS) + ") VALUES (" + ",".join(["%s"] * len(row)) + ")",
                        row,
                    )
                db.execute("""
                    INSERT INTO ordivon_harness.materialization_cutover
                    (cutover_id,state,source_digest,source_path)
                    VALUES('legacy','PENDING',%s,%s)
                    ON CONFLICT(cutover_id) DO UPDATE SET source_digest=EXCLUDED.source_digest
                """, (digest, source_path))
            actual = db.execute(
                "SELECT " + ",".join(self._COLUMNS) +
                " FROM ordivon_harness.materialization_requests ORDER BY request_id"
            ).fetchall()
            if actual != rows:
                raise CarrierConflict("PG staged materialization differs from source")
        return {"standing": "PENDING", "rows": len(rows), "sourceDigest": digest}

    def activate_staged_legacy(
        self, source: Path, *, old_writers_quiesced: bool = False
    ) -> dict[str, int | str]:
        """Owner-only cutover following independently qualified worker drain.

        The caller's declaration is not independent drain evidence. This
        operation binds the exact staged path and rows and seals old writes
        before PG activation. A failure after SQLite COMMIT leaves PENDING
        safely replayable, rather than opening both writers.
        """
        import sqlite3

        if not old_writers_quiesced:
            raise CarrierConflict("old materialization writers must be quiesced before cutover")
        source = Path(source)
        if source.is_symlink() or not source.is_file():
            raise CarrierConflict("exact legacy materialization source missing")
        source_path = str(source.resolve())
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=rw", uri=True,
                                     isolation_level=None)) as legacy:
            legacy.execute("BEGIN IMMEDIATE")
            try:
                rows = self._legacy_rows(legacy)
                digest = self._source_digest(rows)
                sealed = self._source_sealed(legacy)
                with psycopg.connect(self.dsn) as db:
                    db.execute("SELECT pg_advisory_xact_lock(%s)", (self._LOCK_KEY,))
                    marker = db.execute("""
                        SELECT state,source_digest,source_path
                        FROM ordivon_harness.materialization_cutover WHERE cutover_id='legacy'
                    """).fetchone()
                    if marker not in (("PENDING", digest, source_path), ("ACTIVE", digest, source_path)):
                        raise CarrierConflict("staged materialization source changed or was not staged")
                    if marker[0] == "ACTIVE":
                        if not sealed:
                            raise CarrierConflict("ACTIVE PG materialization lacks exact source seal")
                        legacy.execute("COMMIT")
                        return {"standing": "ACTIVE", "rows": len(rows), "sourceDigest": digest}
                    actual = db.execute(
                        "SELECT " + ",".join(self._COLUMNS) +
                        " FROM ordivon_harness.materialization_requests ORDER BY request_id"
                    ).fetchall()
                    if actual != rows:
                        raise CarrierConflict("PG staged materialization differs from source")
                    if not sealed:
                        for op in ("INSERT", "UPDATE", "DELETE"):
                            legacy.execute(self._retirement_sql(op))
                    legacy.execute("COMMIT")
                    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as readback:
                        if not self._source_sealed(readback) or self._legacy_rows(readback) != rows:
                            raise CarrierConflict("legacy materialization retirement not durable")
                    db.execute("""
                        UPDATE ordivon_harness.materialization_cutover SET state='ACTIVE'
                        WHERE cutover_id='legacy' AND state='PENDING'
                    """)
                return {"standing": "ACTIVE", "rows": len(rows), "sourceDigest": digest}
            finally:
                if legacy.in_transaction:
                    legacy.execute("ROLLBACK")

    @classmethod
    def _verified_receipt(cls, row: dict | None) -> CarrierMaterializationReceipt:
        if row is None:
            raise CarrierConflict("materialization receipt missing before commit")
        try:
            return cls._receipt(row)
        except (ValueError, TypeError, KeyError) as error:
            raise CarrierConflict("materialization receipt invalid before commit") from error


    @staticmethod
    def _request_json(request: CarrierMaterializationRequest) -> str:
        value = {
            "requestId": request.request_id,
            "requestDigest": request.request_digest,
            "preparationDigest": request.preparation_digest,
            "bootstrapPrompt": request.bootstrap_prompt,
        }
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def _load(self, request_id: str) -> dict | None:
        with self._transaction(request_id) as db:
            return db.execute("SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request_id,)).fetchone()

    @staticmethod
    def _receipt(row: dict) -> CarrierMaterializationReceipt:
        return CarrierMaterializationReceipt(
            request_id=row["request_id"],
            request_digest=row["request_digest"],
            standing=MaterializationStanding(row["standing"]),
            provider_conversation_coordinate=row["provider_coordinate"],
            evidence_digest=row["evidence_digest"],
            detail=row["detail"],
        )

    def _record_intent(self, request: CarrierMaterializationRequest, *, now_ms: int) -> dict:
        payload = self._request_json(request)
        with self._transaction(request.request_id) as db:
            row = db.execute(
                "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
            ).fetchone()
            if row is None:
                db.execute(
                    """
                    INSERT INTO ordivon_harness.materialization_requests(
                        request_id,request_digest,request_json,standing,created_at_ms,updated_at_ms
                    ) VALUES(%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        request.request_id,
                        request.request_digest,
                        payload,
                        MaterializationStanding.PREPARED.value,
                        now_ms,
                        now_ms,
                    ),
                )
                row = db.execute(
                    "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
                ).fetchone()
            else:
                if (
                    row["request_digest"] != request.request_digest
                    or row["request_json"] != payload
                ):
                    raise CarrierConflict("same durable materialization identity changed request")
            self._verified_receipt(row)
            return row

    def _apply(
        self,
        request: CarrierMaterializationRequest,
        observation: TargetMaterializationObservation,
        *,
        now_ms: int,
        expected_generation: int,
    ) -> CarrierMaterializationReceipt:
        with self._transaction(request.request_id) as db:
            row = db.execute(
                "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
            ).fetchone()
            if row is None:
                raise CarrierConflict("materialization request has no durable intent")
            if row["request_digest"] != request.request_digest:
                raise CarrierConflict("materialization request digest differs from durable intent")
            # Observations bind to the exact attempt generation captured before I/O.
            # A delayed response must not classify a later admitted attempt.
            if row["effect_generation"] != expected_generation:
                return self._verified_receipt(row)
            current = MaterializationStanding(row["standing"])
            terminal = {
                MaterializationStanding.BOUND,
                MaterializationStanding.READY_CONFIRMED,
            }
            if current in terminal:
                # Terminal standing is immutable; process replacement reads it rather than replacing it.
                return self._verified_receipt(row)
            if (
                current is MaterializationStanding.SUBMIT_OBSERVED
                and observation.standing is MaterializationStanding.PRE_EFFECT_FAILED
            ):
                raise CarrierConflict("observed effect cannot regress to pre-effect failure")
            db.execute(
                """
                UPDATE ordivon_harness.materialization_requests
                SET standing=%s,provider_coordinate=%s,evidence_digest=%s,detail=%s,
                    updated_at_ms=%s
                WHERE request_id=%s
                """,
                (
                    observation.standing.value,
                    observation.provider_conversation_coordinate,
                    observation.evidence_digest,
                    observation.detail,
                    now_ms,
                    request.request_id,
                ),
            )
            updated = db.execute(
                "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
            ).fetchone()
            return self._verified_receipt(updated)

    def _claim_effect_attempt(
        self, request: CarrierMaterializationRequest, *, now_ms: int
    ) -> tuple[bool, CarrierMaterializationReceipt, int]:
        """Atomically move one PREPARED request across the effect-ambiguous boundary.

        The boolean is true for exactly one concurrent caller. Every other caller observes the
        durable standing and must return/reconcile rather than invoke the target again.
        """
        with self._transaction(request.request_id) as db:
            row = db.execute(
                "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
            ).fetchone()
            if row is None:
                raise CarrierConflict("materialization request has no durable intent")
            if row["request_digest"] != request.request_digest:
                raise CarrierConflict("materialization request digest differs from durable intent")
            current = MaterializationStanding(row["standing"])
            # PRE_EFFECT_FAILED is the one standing that proves the target did not cross SEND.
            # It may therefore re-enter the same effect identity for a bounded retry. UNKNOWN and
            # SUBMIT_OBSERVED remain non-retryable because their provider outcome is ambiguous.
            if current not in {
                MaterializationStanding.PREPARED,
                MaterializationStanding.PRE_EFFECT_FAILED,
            }:
                return False, self._verified_receipt(row), row["effect_generation"]
            changed = db.execute(
                """
                UPDATE ordivon_harness.materialization_requests
                SET standing=%s,detail=%s,effect_generation=effect_generation+1,updated_at_ms=%s
                WHERE request_id=%s AND standing=%s
                """,
                (
                    MaterializationStanding.UNKNOWN.value,
                    (
                        "safe pre-effect retry admitted; reconcile if caller disappears"
                        if current is MaterializationStanding.PRE_EFFECT_FAILED
                        else "external materialization attempt admitted; reconcile if caller disappears"
                    ),
                    now_ms,
                    request.request_id,
                    current.value,
                ),
            )
            if changed.rowcount != 1:
                raise CarrierConflict("materialization effect claim lost transactional race")
            claimed = db.execute(
                "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
            ).fetchone()
            return True, self._verified_receipt(claimed), claimed["effect_generation"]

    def materialize(
        self, request: CarrierMaterializationRequest, *, now_ms: int | None = None
    ) -> CarrierMaterializationReceipt:
        now = int(time.time() * 1000) if now_ms is None else now_ms
        self._record_intent(request, now_ms=now)
        claimed, retained, generation = self._claim_effect_attempt(request, now_ms=now)
        if not claimed:
            return retained
        try:
            observation = self.target.materialize(request)
        except TargetPreEffectFailure as error:
            observation = TargetMaterializationObservation(
                standing=MaterializationStanding.PRE_EFFECT_FAILED,
                evidence_digest=error.evidence_digest,
                detail=error.detail,
            )
        except Exception as error:
            observation = TargetMaterializationObservation(
                standing=MaterializationStanding.UNKNOWN,
                detail=f"{type(error).__name__}: {str(error)[:1800]}",
            )
        return self._apply(request, observation, now_ms=now, expected_generation=generation)

    def _claim_human_resume(
        self, request: CarrierMaterializationRequest, *, now_ms: int
    ) -> tuple[bool, CarrierMaterializationReceipt, int]:
        """Atomically admit one human-verified resume against the same provider-effect identity.

        HUMAN_REQUIRED proves the prompt SEND has not occurred. Exactly one caller may move that
        request back to UNKNOWN and cross the SEND boundary after revalidation. If that caller
        disappears, replacement processes reconcile UNKNOWN rather than blind-resend.
        """
        with self._transaction(request.request_id) as db:
            row = db.execute(
                "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
            ).fetchone()
            if row is None:
                raise CarrierConflict("human resume has no durable materialization intent")
            if row["request_digest"] != request.request_digest:
                raise CarrierConflict("human resume request digest differs from durable intent")
            if (
                MaterializationStanding(row["standing"])
                is not MaterializationStanding.HUMAN_REQUIRED
            ):
                return False, self._verified_receipt(row), row["effect_generation"]
            changed = db.execute(
                """
                UPDATE ordivon_harness.materialization_requests
                SET standing=%s,detail=%s,effect_generation=effect_generation+1,updated_at_ms=%s
                WHERE request_id=%s AND standing=%s
                """,
                (
                    MaterializationStanding.UNKNOWN.value,
                    "human verification revalidation/SEND attempt admitted; reconcile if caller disappears",
                    now_ms,
                    request.request_id,
                    MaterializationStanding.HUMAN_REQUIRED.value,
                ),
            )
            if changed.rowcount != 1:
                raise CarrierConflict("human resume claim lost transactional race")
            claimed = db.execute(
                "SELECT * FROM ordivon_harness.materialization_requests WHERE request_id=%s", (request.request_id,)
            ).fetchone()
            return True, self._verified_receipt(claimed), claimed["effect_generation"]

    def resume_human(
        self, request: CarrierMaterializationRequest, *, now_ms: int | None = None
    ) -> CarrierMaterializationReceipt:
        now = int(time.time() * 1000) if now_ms is None else now_ms
        claimed, retained, generation = self._claim_human_resume(request, now_ms=now)
        if not claimed:
            return retained
        try:
            observation = self.target.resume_after_human(request)
        except Exception as error:
            observation = TargetMaterializationObservation(
                standing=MaterializationStanding.UNKNOWN,
                detail=f"{type(error).__name__}: {str(error)[:1800]}",
            )
        return self._apply(request, observation, now_ms=now, expected_generation=generation)

    def reconcile(
        self, request: CarrierMaterializationRequest, *, now_ms: int | None = None
    ) -> CarrierMaterializationReceipt:
        now = int(time.time() * 1000) if now_ms is None else now_ms
        row = self._load(request.request_id)
        if row is None:
            raise CarrierConflict("cannot reconcile materialization without durable intent")
        retained = self._receipt(row)
        if retained.request_digest != request.request_digest:
            raise CarrierConflict("reconcile request digest differs from durable intent")
        if retained.standing in {
            MaterializationStanding.BOUND,
            MaterializationStanding.READY_CONFIRMED,
            MaterializationStanding.PRE_EFFECT_FAILED,
            MaterializationStanding.HUMAN_REQUIRED,
        }:
            return retained
        try:
            observation = self.target.reconcile(request)
        except Exception as error:
            observation = TargetMaterializationObservation(
                standing=MaterializationStanding.UNKNOWN,
                detail=f"{type(error).__name__}: {str(error)[:1800]}",
            )
        return self._apply(request, observation, now_ms=now, expected_generation=row["effect_generation"])

    def doctor(self) -> dict[str, int | bool]:
        with self._transaction(None) as db:
            rows = db.execute(
                "SELECT standing,COUNT(*) AS n FROM ordivon_harness.materialization_requests GROUP BY standing"
            ).fetchall()
            counts = {row["standing"]: int(row["n"]) for row in rows}
            total = sum(counts.values())
            unresolved = sum(
                counts.get(value.value, 0)
                for value in (
                    MaterializationStanding.PREPARED,
                    MaterializationStanding.SUBMIT_OBSERVED,
                    MaterializationStanding.HUMAN_REQUIRED,
                    MaterializationStanding.UNKNOWN,
                )
            )
            ambiguous = counts.get(MaterializationStanding.SUBMIT_OBSERVED.value, 0) + counts.get(
                MaterializationStanding.UNKNOWN.value, 0
            )
            return {
                "healthy": True,
                "requests": total,
                # Compatibility aggregate: this is a truth-preserving backlog count, not a health
                # failure count and never implies permission to retry an ambiguous provider effect.
                "unresolved": unresolved,
                "standingCounts": counts,
                "effectOutcomeAmbiguous": ambiguous,
                "humanRequired": counts.get(MaterializationStanding.HUMAN_REQUIRED.value, 0),
                "prepared": counts.get(MaterializationStanding.PREPARED.value, 0),
                "unresolvedAffectsHealth": False,
            }
