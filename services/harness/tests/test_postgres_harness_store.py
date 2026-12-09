"""Real PostgreSQL Harness Store consumer and CAS equivalence tests.

Supply HARNESS_PG_TEST_DSN pointing to an isolated test database.  These tests
create and drop only uniquely named schemas; they never modify Host/Runtime
schemas or rely on an SQLite fallback.
"""
from __future__ import annotations

from dataclasses import replace
import os
import unittest
import uuid

from anc_canonical import canonical_digest
from ordivon_harness.working_view import AgentWorkingSetTransitionProposal, compile_working_view
import tests.working_set_fixtures as pc13_fixture
import tests.test_r3_supported_agent_run as supported_run_fixture
from ordivon_harness.agent_run import HarnessAgentRun
from ordivon_harness.ordivon.model import ScriptedTurnAdapter
import psycopg
from psycopg import sql

from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.store_errors import (
    HarnessEventConflict, HarnessLeaseHeld, HarnessObjectCorrupt, HarnessRevisionConflict,
)
from ordivon_harness.protocol import (
    HarnessRecoveryConsequence, HarnessToolStepIntent, HarnessToolStepReceipt,
    HarnessToolStepStatus,
)
from ordivon_harness.ordivon.run_store_port import HarnessSuperseded
import tests.run_fixtures as tool_fixture
from ordivon_harness.store import (
    HarnessEventAdmission, HarnessEventWrite, HarnessStore,
)
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from tests.run_fixtures import (
    MutableClock, provider_contract as contract, provider_state as state,
)
from tests.pg_test_support import PostgresHarnessStoreCase


class PostgresHarnessStoreTests(PostgresHarnessStoreCase):
    def test_historical_boolean_contract_inspection_is_read_only(self) -> None:
        """Replay the already-qualified old wire representation, not a new admission."""
        import contextlib
        import io
        import json
        from unittest.mock import patch

        from ordivon_harness.cli import main as cli_main
        from ordivon_harness.core_contracts import HarnessRunContract
        from ordivon_harness.store_errors import (
            HarnessJournalCorruption, HarnessUnsupportedLegacyRepresentation,
        )
        from tests.test_p0_core_contracts import contract as core_contract

        raw = core_contract().to_dict()
        raw.update(
            schemaVersion=1,
            correlation={"traceparent": None, "tracestate": None, "links": []},
        )
        # Fixture-only reconstruction of the exact old writer representation.
        # Current constructor and wire decoder must still reject the alias.
        legacy = HarnessRunContract.from_dict(raw)
        object.__setattr__(legacy, "_schema_version", True)
        original = legacy.to_dict()
        original_digest = canonical_digest(original)
        def author_historical_fixture(record):
            # The old wire form is fixture input, not a supported current
            # admission. Recreate it through the original reference writer.
            with patch.dict(os.environ):
                os.environ.pop("ORDIVON_HARNESS_NATIVE_BIRTH_BIN", None)
                with PostgresHarnessStore(self.dsn, schema=self.schema) as original_writer:
                    return original_writer.create_run(record)

        if os.environ.get("ORDIVON_HARNESS_NATIVE_BIRTH_BIN"):
            from ordivon_harness.store_errors import HarnessStoreError
            with self.assertRaisesRegex(HarnessStoreError, "JOURNAL_UNQUALIFIED"):
                self.store.create_run(legacy)
        self.assertEqual(author_historical_fixture(legacy), HarnessEventAdmission.CREATED)
        with self.assertRaises(ValueError):
            HarnessRunContract.from_dict(original)
        with self.assertRaises(HarnessUnsupportedLegacyRepresentation):
            self.store.validate_run_history(legacy.harness_run_id)
        with self.assertRaises(ValueError):
            EventSourcedRunContinuity.open(self.store, legacy.harness_run_id)

        readback = self.store.inspect_legacy_run(legacy.harness_run_id)
        self.assertIsNotNone(readback)
        projection, retained = readback
        self.assertEqual(retained, original)
        self.assertIs(retained["schemaVersion"], True)
        self.assertEqual(projection.contract_digest, original_digest)
        self.assertEqual(projection.revision, 1)

        def invoke(command: str):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main([command, legacy.harness_run_id])
            return code, stdout.getvalue(), stderr.getvalue()

        with patch.dict(os.environ, {
            "ORDIVON_HARNESS_PG_ONLY": "1",
            "ORDIVON_HARNESS_PG_DSN": self.dsn,
            "ORDIVON_HARNESS_PG_SCHEMA": self.schema,
        }), patch(
            "ordivon_harness.independent_cli._adapter",
            side_effect=AssertionError("historical inspection must not create a Provider"),
        ) as adapter:
            code, output, error = invoke("inspect")
            self.assertEqual(code, 0, error)
            inspection = json.loads(output)
            self.assertEqual(inspection["kind"], "ordivon.harness-legacy-run-inspection")
            self.assertFalse(inspection["currentAdmissionValid"])
            self.assertEqual(inspection["historyCompatibility"], "legacy-read-only")
            self.assertEqual(canonical_digest(inspection["contract"]), original_digest)
            code, _, error = invoke("resume")
            self.assertEqual(code, 1, error)
            adapter.assert_not_called()

        self.assertEqual(self.store.load_run(legacy.harness_run_id).revision, 1)
        self.assertEqual(
            canonical_digest(self.store.get_object(original_digest)), original_digest
        )
        # The legacy-only path is not a generic waiver of Contract semantics.
        bad = HarnessRunContract.from_dict({
            **raw, "harnessRunId": "harness-run:historical-malformed",
            "callerRunRef": "trial:historical-malformed",
        })
        object.__setattr__(bad, "_schema_version", True)
        object.__setattr__(bad, "provider_id", "")
        self.assertEqual(author_historical_fixture(bad), HarnessEventAdmission.CREATED)
        with self.assertRaises(HarnessObjectCorrupt):
            self.store.inspect_legacy_run(bad.harness_run_id)
        # Historical status must not conceal a genuine inconsistent projection.
        self.store.connection.execute(
            "UPDATE runs SET revision=revision+1 WHERE harness_run_id=%s",
            (legacy.harness_run_id,),
        )
        with self.assertRaises(HarnessJournalCorruption):
            self.store.inspect_legacy_run(legacy.harness_run_id)

    def test_native_cli_pg_only_run_status_inspect_and_recovery(self) -> None:
        """CLI is a real consumer: no SQLite file can be created in PG-only mode."""
        import contextlib
        import io
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from ordivon_harness.cli import main as cli_main
        from tests.run_fixtures import (
            contract as cli_contract, needs_input_result, completed_result,
        )

        from ordivon_harness.core_contracts import HarnessPrivacyPolicy
        run = replace(
            cli_contract("pg-cli-first-class"),
            privacy=HarnessPrivacyPolicy(
                content_policy="bounded-private-content",
                allow_model_content=True,
                allow_tool_content=False,
            ),
        )
        with tempfile.TemporaryDirectory() as root_dir:
            root = Path(root_dir)
            contract_file = root / "contract.json"
            contract_file.write_text(json.dumps(run.to_dict()), encoding="utf-8")
            def invoke(*args: str):
                output = io.StringIO()
                error = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                    code = cli_main(args)
                return code, json.loads(output.getvalue()) if output.getvalue() else None, error.getvalue()

            with patch.dict(os.environ, {
                "ORDIVON_HARNESS_PG_ONLY": "1",
                "ORDIVON_HARNESS_PG_DSN": self.dsn,
                "ORDIVON_HARNESS_PG_SCHEMA": self.schema,
            }):
                code, initialized, error = invoke("store-init")
                self.assertEqual(code, 0, error)
                self.assertEqual(initialized["backend"], "postgresql")
                with patch(
                    "ordivon_harness.independent_cli._adapter",
                    return_value=ScriptedTurnAdapter((needs_input_result("pg-cli-first-class-pause"),)),
                ):
                    code, paused, error = invoke("run", str(contract_file), "--message", "test")
                self.assertEqual(code, 0, error)
                self.assertEqual(paused["backend"], "postgresql")
                self.assertIsNone(paused["stateRoot"])
                self.assertEqual(paused["run"]["status"], "paused")
                code, status, error = invoke("status", run.harness_run_id)
                self.assertEqual(code, 0, error)
                self.assertEqual(status["run"]["status"], "paused")
                code, inspected, error = invoke("inspect", run.harness_run_id)
                self.assertEqual(code, 0, error)
                self.assertEqual(inspected["contract"]["harnessRunId"], run.harness_run_id)
                with patch(
                    "ordivon_harness.independent_cli._adapter",
                    return_value=ScriptedTurnAdapter((completed_result("pg-cli-first-class-resume"),)),
                ):
                    code, completed, error = invoke(
                        "resume", run.harness_run_id, "--message", "continuation"
                    )
                self.assertEqual(code, 0, error)
                self.assertEqual(completed["run"]["status"], "completed")
                self.assertEqual(completed["backend"], "postgresql")
                code, events, error = invoke("store-events", run.harness_run_id)
                self.assertEqual(code, 0, error)
                self.assertGreater(len(events["events"]), 2)
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["contract.json"])

    def test_pg_only_cli_missing_dsn_fails_closed_before_sqlite(self) -> None:
        import contextlib
        import io
        from unittest.mock import patch
        from ordivon_harness.cli import main as cli_main
        with patch.dict(os.environ, {"ORDIVON_HARNESS_PG_ONLY": "1"}, clear=True):
            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                code = cli_main(["store-init"])
            self.assertEqual(code, 1)
            self.assertIn("SQLite fallback prohibited", error.getvalue())

    def test_exact_contract_and_immutable_cas_object(self) -> None:
        self.assertIsInstance(self.store, HarnessStore)
        run = contract()
        self.assertEqual(self.store.create_run(run), HarnessEventAdmission.CREATED)
        self.assertEqual(self.store.create_run(run), HarnessEventAdmission.EXISTING)
        raw = {"message": "postgres only", "count": 7}
        obj = self.store.put_object(raw, kind="harness-test-data")
        self.assertEqual(self.store.inspect_object(obj.digest), obj)
        self.assertEqual(self.store.get_object(obj.digest, expected_kind="harness-test-data"), raw)
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, 1)
        with self.assertRaises(HarnessEventConflict):
            self.store.create_run(replace(run, caller_run_ref="caller:another"))
        self.assertTrue(self.store.doctor()["healthy"])
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            self.assertEqual(reopened.get_object(obj.digest), raw)
            self.assertEqual(reopened.create_run(run), HarnessEventAdmission.EXISTING)

    def test_event_read_avoids_n_plus_one_queries_without_losing_cas_checks(self) -> None:
        run = contract()
        self.store.create_run(run)
        lease = self.store.acquire_run_lease(
            run.harness_run_id, owner_id="worker:bulk-read", ttl_ms=5000, now_ms=10,
        )
        new_event = HarnessEventWrite(
            event_id="event:pg-bulk-read",
            event_kind="harness.trace-recorded",
            data={"trace": "bulk"},
            recorded_at_ms=run.created_at_ms + 1,
        )
        self.store.append_events(
            harness_run_id=run.harness_run_id,
            events=(new_event,),
            expected_revision=lease.run_revision,
            lease=lease,
            lease_checked_at_ms=11,
        )

        class CountingConnection:
            def __init__(self, connection):
                self.connection = connection
                self.statements = []

            def execute(self, query, params=None):
                self.statements.append(str(query))
                return self.connection.execute(query, params)

        original = self.store.connection
        counted = CountingConnection(original)
        try:
            self.store.connection = counted
            records = self.store.list_run_events(run.harness_run_id)
        finally:
            self.store.connection = original
        self.assertEqual(len(counted.statements), 2)
        self.assertIn("JOIN objects", counted.statements[1])
        self.assertEqual([record.event_id for record in records][-1], new_event.event_id)
        self.assertEqual(
            [record.event_id for record in self.store.list_run_events(
                run.harness_run_id, after_sequence=records[0].sequence,
            )],
            [new_event.event_id],
        )

        # Corruption must still fail closed despite the query optimization.
        original.execute(
            "UPDATE objects SET content=%s WHERE digest=%s",
            (b"{}", records[-1].payload_digest),
        )
        with self.assertRaises(HarnessObjectCorrupt):
            self.store.list_run_events(run.harness_run_id)

    def test_continuity_heads_cache_rechecks_store_revision_after_external_write(self) -> None:
        from unittest.mock import patch

        run = contract()
        self.store.create_run(run)
        with patch.object(self.store, "list_run_events", wraps=self.store.list_run_events) as reads:
            continuity = EventSourcedRunContinuity(self.store, run)
            first = continuity._heads()
            initial_reads = reads.call_count
            self.assertIs(first, continuity._heads())
            self.assertEqual(reads.call_count, initial_reads)

            # The existing continuity object must observe a different Store
            # connection's committed Run revision, not preserve stale heads.
            with PostgresHarnessStore(self.dsn, schema=self.schema) as rival:
                lease = rival.acquire_run_lease(
                    run.harness_run_id, owner_id="worker:external", ttl_ms=5000, now_ms=10,
                )
                rival.append_events(
                    harness_run_id=run.harness_run_id,
                    events=(HarnessEventWrite(
                        event_id="event:cache-revision-change",
                        event_kind="harness.trace-recorded",
                        data={"trace": "new revision"},
                        recorded_at_ms=run.created_at_ms + 1,
                    ),),
                    expected_revision=lease.run_revision,
                    lease=lease,
                    lease_checked_at_ms=11,
                )
            new_heads = continuity._heads()
            self.assertIsNot(first, new_heads)
            self.assertEqual(reads.call_count, initial_reads + 1)
            self.assertIs(new_heads, continuity._heads())
            self.assertEqual(reads.call_count, initial_reads + 1)

    def test_pg_working_set_history_corrupt_older_committed_payload_does_not_disappear(self) -> None:
        """A corrupt CAS payload must not hide a committed earlier selection.

        SQL pushdown may filter a valid immutable uncommitted record, but a
        digest/byte-length/kind-invalid payload must reach the exact CAS decoder
        rather than silently disappearing from the Agent's history catalog.
        """
        import json
        from tests.test_pc15_epistemic_control import private_contract
        from tests.test_pc18_historical_cognition_recall import HistoricalCognitionRecallTests

        run = private_contract(
            "pg-history-corrupt-candidate", max_model_calls=1, max_tool_calls=0
        )
        self.store.create_run(run)
        continuity = EventSourcedRunContinuity(self.store, run)
        HistoricalCognitionRecallTests.seed_history(self.store, continuity)
        before = continuity.inspect_working_set_history(limit=10)
        self.assertGreaterEqual(len(before["selections"]), 2)
        victim = next(
            event
            for event in self.store.list_run_events(run.harness_run_id)
            if event.event_kind == "harness.working-set-recorded"
            and event.data.get("committed") is True
            and event.sequence != before["currentWorkingSetEventSequence"]
        )
        row = self.store.connection.execute(
            "SELECT content FROM objects WHERE digest=%s",
            (victim.payload_digest,),
        ).fetchone()
        document = json.loads(bytes(row["content"]))
        self.assertIs(document["data"]["committed"], True)
        # Physical corruption of the immutable source object, restricted to
        # this test-only PostgreSQL schema. Stored claimed digest unchanged.
        document["data"]["committed"] = False
        modified = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        self.store.connection.execute(
            "UPDATE objects SET content=%s,byte_length=%s WHERE digest=%s",
            (modified, len(modified), victim.payload_digest),
        )
        with self.assertRaises(HarnessObjectCorrupt):
            continuity.inspect_working_set_history(limit=10)

    def test_pg_working_set_history_malformed_older_payload_fails_with_original_cas_error(self) -> None:
        """Invalid UTF-8/JSON must not escape into SQL parser or get silently filtered.

        The current head is intact. Historical CAS payload damage is a Store
        integrity failure, not an agent-visible missing Working Set or a raw
        PostgreSQL JSON/encoding exception.
        """
        from tests.test_pc15_epistemic_control import private_contract
        from tests.test_pc18_historical_cognition_recall import HistoricalCognitionRecallTests

        run = private_contract("pg-history-bad-bytes", max_model_calls=1, max_tool_calls=0)
        self.store.create_run(run)
        continuity = EventSourcedRunContinuity(self.store, run)
        HistoricalCognitionRecallTests.seed_history(self.store, continuity)
        current = continuity.inspect_working_set_history(limit=10)
        victim = next(
            event
            for event in self.store.list_run_events(run.harness_run_id)
            if event.event_kind == "harness.working-set-recorded"
            and event.data.get("committed") is True
            and event.sequence != current["currentWorkingSetEventSequence"]
        )
        row = self.store.connection.execute(
            "SELECT content FROM objects WHERE digest=%s", (victim.payload_digest,)
        ).fetchone()
        original = bytes(row["content"])
        for suffix, malformed in (
            ("not-utf8", b"\xff\xfe"),
            ("not-json", b"{this is not valid JSON"),
        ):
            with self.subTest(suffix=suffix):
                try:
                    self.store.connection.execute(
                        "UPDATE objects SET content=%s,byte_length=%s WHERE digest=%s",
                        (malformed, len(malformed), victim.payload_digest),
                    )
                    with self.assertRaises(HarnessObjectCorrupt):
                        continuity.inspect_working_set_history(limit=10)
                    with self.assertRaises(HarnessObjectCorrupt):
                        self.store.find_working_set_event_sequence(
                            run.harness_run_id,
                            working_set_digest=current["currentWorkingSetDigest"],
                        )
                finally:
                    self.store.connection.execute(
                        "UPDATE objects SET content=%s,byte_length=%s WHERE digest=%s",
                        (original, len(original), victim.payload_digest),
                    )
                self.assertEqual(
                    continuity.inspect_working_set_history(limit=10), current
                )

    def test_pg_working_set_history_bounded_page_matches_legacy_and_concurrent_append(self) -> None:
        """The original PG consumer must not fetch all events for each history page."""
        from unittest.mock import patch
        from tests.test_pc15_epistemic_control import private_contract
        from tests.test_pc18_historical_cognition_recall import HistoricalCognitionRecallTests

        run = private_contract("pg-history-bounded", max_model_calls=1, max_tool_calls=0)
        self.store.create_run(run)
        continuity = EventSourcedRunContinuity(self.store, run)
        HistoricalCognitionRecallTests.seed_history(self.store, continuity)

        with (
            patch.object(self.store, "list_committed_working_set_events", None),
            patch.object(self.store, "find_working_set_event_sequence", None),
        ):
            baseline_one = continuity.inspect_working_set_history(limit=1)
            baseline_two = continuity.inspect_working_set_history(
                limit=1, before_sequence=baseline_one["nextBeforeSequence"]
            )
            baseline_empty = continuity.inspect_working_set_history(limit=10, before_sequence=1)
        with patch.object(
            self.store,
            "list_run_events",
            side_effect=AssertionError("full Journal scan forbidden on warm history page"),
        ):
            one = continuity.inspect_working_set_history(limit=1)
            two = continuity.inspect_working_set_history(
                limit=1, before_sequence=one["nextBeforeSequence"]
            )
            empty = continuity.inspect_working_set_history(limit=10, before_sequence=1)
        self.assertEqual((one, two, empty), (baseline_one, baseline_two, baseline_empty))
        self.assertEqual(len(one["selections"]), 1)
        self.assertEqual(len(two["selections"]), 1)
        self.assertIsNone(two["nextBeforeSequence"])
        self.assertEqual(empty["selections"], [])

        # Another PG process commits a non-Working Set tail. Hot continuity
        # must read only that delta and preserve history/control semantics.
        with PostgresHarnessStore(self.dsn, schema=self.schema) as rival:
            append_at = rival.load_run(run.harness_run_id).updated_at_ms + 1
            lease = rival.acquire_run_lease(
                run.harness_run_id,
                owner_id="worker:history-append",
                ttl_ms=5000,
                now_ms=10,
            )
            rival.append_events(
                harness_run_id=run.harness_run_id,
                events=(
                    HarnessEventWrite(
                        event_id="event:history-concurrent-trace",
                        event_kind="harness.trace-recorded",
                        data={"trace": "committed by another process"},
                        recorded_at_ms=append_at,
                    ),
                ),
                expected_revision=lease.run_revision,
                lease=lease,
                lease_checked_at_ms=11,
            )
        self.assertEqual(continuity.inspect_working_set_history(limit=1), one)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as cold_store:
            cold = EventSourcedRunContinuity.open(cold_store, run.harness_run_id)
            self.assertEqual(cold.inspect_working_set_history(limit=1), one)

    @unittest.skipUnless(os.environ.get("HARNESS_NATIVE_LEASE_TEST_BIN"), "native lease executable required")
    def test_native_lease_consumer_shares_original_pg_cas_and_never_falls_back(self) -> None:
        from unittest.mock import patch
        from ordivon_harness.store_errors import HarnessStoreError
        binary = os.environ["HARNESS_NATIVE_LEASE_TEST_BIN"]
        run = contract()
        self.store.create_run(run)
        with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_LEASE_BIN": binary}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as native:
                first = native.acquire_run_lease(run.harness_run_id, owner_id="native",
                    ttl_ms=10, now_ms=10, expected_run_revision=1)
                self.assertEqual(first, self.store.acquire_run_lease(run.harness_run_id,
                    owner_id="native", ttl_ms=99, now_ms=11))
                with self.assertRaises(HarnessLeaseHeld):
                    self.store.acquire_run_lease(run.harness_run_id, owner_id="rival", ttl_ms=10, now_ms=11)
                later = self.store.acquire_run_lease(run.harness_run_id, owner_id="rival", ttl_ms=10, now_ms=20)
                self.assertFalse(native.release_run_lease(first))
                self.assertTrue(native.release_run_lease(later))
                self.assertFalse(native.release_run_lease(later))
                with self.assertRaises(HarnessRevisionConflict):
                    native.acquire_run_lease(run.harness_run_id, owner_id="native", ttl_ms=10,
                        now_ms=30, expected_run_revision=2)
        with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_LEASE_BIN": binary + ".missing"}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as broken:
                with self.assertRaises(HarnessStoreError):
                    broken.acquire_run_lease(run.harness_run_id, owner_id="must-not-fallback", ttl_ms=10, now_ms=30)
        self.assertEqual(self.store.doctor()["leases"], 0)

    @unittest.skipUnless(os.environ.get("HARNESS_NATIVE_LEASE_TEST_BIN"), "native store binary required")
    def test_native_store_birth_and_cas_match_original_pg_without_fallback(self):
        from unittest.mock import patch
        from ordivon_harness.store_errors import HarnessStoreError

        binary = os.environ["HARNESS_NATIVE_LEASE_TEST_BIN"]
        run = contract()
        value = {"payload": "canonical café", "count": 2**100}
        digest = canonical_digest(value)
        selectors = {
            "ORDIVON_HARNESS_NATIVE_BIRTH_BIN": binary,
            "ORDIVON_HARNESS_NATIVE_CAS_BIN": binary,
        }

        # An opted-in broken executable must not write through the Python store.
        # Check authoritative absence before allowing any valid writes.
        with patch.dict(os.environ, {key: binary + ".missing" for key in selectors}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as broken:
                with self.assertRaises(HarnessStoreError):
                    broken.create_run(run)
                with self.assertRaises(HarnessStoreError):
                    broken.put_object(value, kind="test-object")
        with self.assertRaises(KeyError):
            self.store.load_run(run.harness_run_id)
        self.assertIsNone(
            self.store.connection.execute("SELECT 1 FROM objects WHERE digest=%s", (digest,)).fetchone()
        )

        with patch.dict(os.environ, selectors):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as native:
                # A child transaction must not escape a caller-owned transaction.
                with native.connection.transaction():
                    with self.assertRaises(HarnessStoreError):
                        native.put_object(value, kind="test-object")
                self.assertEqual(native.create_run(run), HarnessEventAdmission.CREATED)
                self.assertEqual(native.create_run(run), HarnessEventAdmission.EXISTING)
                first = native.put_object(value, kind="test-object")
                self.assertEqual(native.put_object(value, kind="test-object"), first)
                with self.assertRaises(HarnessObjectCorrupt):
                    native.put_object(value, kind="different-kind")

        self.assertEqual(self.store.load_run(run.harness_run_id).revision, 1)
        self.assertEqual(self.store.get_object(digest, expected_kind="test-object"), value)
        self.assertEqual(self.store.inspect_object(digest), first)
        self.store.validate_run_history(run.harness_run_id)

    @unittest.skipUnless(os.environ.get("HARNESS_NATIVE_JOURNAL_TEST_BIN"), "native Journal executable required")
    def test_native_journal_lost_reply_keeps_one_original_commit(self):
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from ordivon_harness.store_errors import HarnessStoreError

        binary = os.environ["HARNESS_NATIVE_JOURNAL_TEST_BIN"]
        run = contract()
        self.store.create_run(run)
        now = self.store.load_run(run.harness_run_id).updated_at_ms + 1
        lease = self.store.acquire_run_lease(
            run.harness_run_id, owner_id="native-journal-test", ttl_ms=100, now_ms=now,
        )
        batch = (HarnessEventWrite(event_id="event:native-journal-one-commit",
                                   event_kind="harness.trace-recorded", data={"count": 2**100}, recorded_at_ms=now),)
        options = dict(harness_run_id=run.harness_run_id, events=batch, expected_revision=1,
                       lease=lease, lease_checked_at_ms=now)
        with tempfile.TemporaryDirectory() as scratch:
            wrapper = Path(scratch) / "lost-reply"
            wrapper.write_text(
                f"#!{sys.executable}\n"
                "import subprocess, sys\n"
                f"result = subprocess.run([{binary!r}], input=sys.stdin.buffer.read(), capture_output=True)\n"
                "if result.returncode != 0: sys.exit(result.returncode)\n"
                "sys.exit(12)\n",
                encoding="utf-8",
            )
            wrapper.chmod(0o700)
            with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_JOURNAL_BIN": str(wrapper)}):
                with PostgresHarnessStore(self.dsn, schema=self.schema) as native:
                    with self.assertRaises(HarnessStoreError):
                        native.append_events(**options)

        events = self.store.list_run_events(run.harness_run_id)
        self.assertEqual([e.event_id for e in events[1:]], [batch[0].event_id])
        self.assertEqual(events[-1].data["count"], 2**100)
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, 2)
        self.assertFalse(self.store.release_run_lease(lease))

        # An exact replay of committed bytes is allowed with the consumed lease;
        # a changed replay and a missing selected executable remain errors.
        with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_JOURNAL_BIN": binary}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as native:
                self.assertEqual(native.append_events(**options), HarnessEventAdmission.EXISTING)
                changed = (replace(batch[0], data={"count": 5}),)
                with self.assertRaises(HarnessEventConflict):
                    native.append_events(**{**options, "events": changed})
        self.store.validate_run_history(run.harness_run_id)

    @unittest.skipUnless(os.environ.get("HARNESS_NATIVE_STATUS_TEST_BIN"), "native status binary required")
    def test_native_cold_history_consumes_same_pg_cut_and_refuses_unavailable_reader(self):
        from unittest.mock import patch
        from ordivon_harness.store_errors import HarnessStoreError

        binary = os.environ["HARNESS_NATIVE_STATUS_TEST_BIN"]
        run = contract()
        self.store.create_run(run)
        continuity = EventSourcedRunContinuity.open(self.store, run.harness_run_id)
        continuity.bind_state(state())
        expected = self.store.list_run_events(run.harness_run_id)

        with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_STATUS_BIN": binary + ".missing"}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as selected:
                with self.assertRaises(HarnessStoreError):
                    selected.list_cold_run_events(run.harness_run_id)
        with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_STATUS_BIN": binary}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as selected:
                self.assertEqual(selected.list_cold_run_events(run.harness_run_id), expected)
                with selected.connection.transaction():
                    with self.assertRaises(HarnessStoreError):
                        selected.list_cold_run_events(run.harness_run_id)
                # Real cold continuation consumes the same Run's validated Journal.
                cold = EventSourcedRunContinuity.open(selected, run.harness_run_id)
                self.assertEqual(cold.caller_revision, expected[-1].run_revision)

    def test_two_connections_lease_revision_cas_and_exact_response_loss_replay(self) -> None:
        run = contract()
        self.store.create_run(run)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as rival:
            first = self.store.acquire_run_lease(
                run.harness_run_id, owner_id="worker:one", ttl_ms=5000, now_ms=10,
            )
            with self.assertRaises(HarnessLeaseHeld):
                rival.acquire_run_lease(run.harness_run_id, owner_id="worker:two", ttl_ms=5000, now_ms=11)
            event = HarnessEventWrite(
                event_id="event:pg-consumer-cas", event_kind="harness.trace-recorded",
                data={"trace": canonical_digest({"kind": "PG"})},
                recorded_at_ms=run.created_at_ms+1,
            )
            result = self.store.append_events(
                harness_run_id=run.harness_run_id, events=(event,),
                expected_revision=first.run_revision, lease=first,
                lease_checked_at_ms=11,
            )
            self.assertEqual(result, HarnessEventAdmission.CREATED)
            self.assertEqual(len(rival.list_run_events(run.harness_run_id)), 2)
            # Exact retry after a lost response is admitted even though the
            # original lease was atomically consumed.
            self.assertEqual(rival.append_events(
                harness_run_id=run.harness_run_id, events=(event,),
                expected_revision=first.run_revision, lease=first,
                lease_checked_at_ms=12,
            ), HarnessEventAdmission.EXISTING)
            with self.assertRaises(HarnessEventConflict):
                rival.append_events(
                    harness_run_id=run.harness_run_id,
                    events=(replace(event, data={"trace": "forged"}),),
                    expected_revision=first.run_revision, lease=first,
                    lease_checked_at_ms=12,
                )
            with self.assertRaises(HarnessRevisionConflict):
                rival.acquire_run_lease(
                    run.harness_run_id, owner_id="worker:two", ttl_ms=5000,
                    now_ms=12, expected_run_revision=1,
                )
            self.assertEqual(self.store.load_run(run.harness_run_id).revision, 2)
            self.assertEqual(self.store.doctor()["leases"], 0)
            self.assertTrue(rival.doctor()["healthy"])

    def test_existing_continuity_port_runs_on_postgres_without_sqlite_state(self) -> None:
        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        self.assertTrue(continuity.binding)
        self.assertTrue(self.store.doctor()["healthy"])
        # New connection replays the exact persisted Agent continuity state.
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            resumed = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock,
            )
            self.assertEqual(resumed.binding, continuity.binding)
            self.assertTrue(reopened.doctor()["healthy"])

    def test_agent_working_set_three_revision_cas_replay_after_pg_reopen(self) -> None:
        run = pc13_fixture.cognition_contract("pg-pilot")
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        committed_source, pin_b, *_ = pc13_fixture.prepare_working_set(continuity)
        source_view_digest = compile_working_view(committed_source, self.store).digest
        proposal = AgentWorkingSetTransitionProposal(
            next_attempt_id="working-attempt:pg-h06-b",
            pins=(pin_b,),
            basis="native PostgreSQL replan/select/commit",
        )
        first = continuity.apply_working_set_transition(
            proposal,
            source_working_set_digest=committed_source.digest,
            source_model_view_digest=source_view_digest,
        )
        before = len(self.store.list_run_events(run.harness_run_id))
        self.assertEqual(first.pins, proposal.pins)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            resumed = EventSourcedRunContinuity.open(reopened, run.harness_run_id, clock_ms=clock)
            self.assertEqual(resumed.load_current_working_set(), first)
            self.assertEqual(resumed.apply_working_set_transition(
                proposal,
                source_working_set_digest=committed_source.digest,
                source_model_view_digest=source_view_digest,
            ), first)
            self.assertEqual(len(reopened.list_run_events(run.harness_run_id)), before)
            self.assertTrue(resumed.doctor()["healthy"])

    def test_supported_agent_run_uses_postgres_for_create_pause_reopen_resume(self) -> None:
        """Complete caller surface, including recovery, without a SQLite file."""
        clock = supported_run_fixture.FixedClock()
        run = supported_run_fixture.contract("postgres-real")
        active = HarnessAgentRun.create(
            self.dsn, self.schema, run,
            lambda _value: ScriptedTurnAdapter((supported_run_fixture.needs_input(),)),
            clock_ms=clock, monotonic_ms=clock,
        )
        self.assertFalse(hasattr(active, "state_root"))
        paused = active.run(({"role": "user", "content": "start PG vertical slice"},))
        self.assertTrue(paused.paused)
        self.assertEqual(active.status()["status"], "paused")
        resumed = HarnessAgentRun.open(
            self.dsn, self.schema, run.harness_run_id,
            lambda _value: ScriptedTurnAdapter((supported_run_fixture.completed(),)),
            clock_ms=clock, monotonic_ms=clock,
        )
        done = resumed.resume(additional_messages=({"role": "user", "content": "answer"},))
        self.assertEqual(done.loop_result.stop_code.value, "candidate_completed")
        self.assertTrue(resumed.doctor()["healthy"])
        self.assertTrue(self.store.doctor()["healthy"])

    def test_pg_tool_intent_receipt_fencing_survives_reconnection(self) -> None:
        """H04 native Tool consumer, not just an abstract PG event Store."""
        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-proof-001",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-proof-001",
            tool_call_id="tool-call:pg-proof-001",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "pg-proof"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-proof-001",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        current = continuity.load_current_tool_step()
        self.assertEqual(current.intent, intent)
        fence = current.fence
        assert fence is not None
        continuity.assert_dispatch_fence_current(fence)
        observation = {"schemaVersion": 1, "kind": "pg.test-observation", "status": "observed"}
        clock.advance()
        receipt = HarnessToolStepReceipt(
            receipt_id="harness-tool-step-receipt:pg-proof-001",
            intent_digest=intent.digest, harness_run_id=run.harness_run_id,
            tool_call_id=intent.tool_call_id,
            status=HarnessToolStepStatus.OBSERVED,
            runtime_job_ref="runtime-job:pg-proof-001",
            observation_digest=canonical_digest(observation),
            reconciled=False, created_at_ms=clock(),
        )
        continuity.record_tool_step_receipt(receipt, observation)
        continuity.record_tool_step_receipt(receipt, observation)
        with self.assertRaises(HarnessSuperseded):
            continuity.assert_dispatch_fence_current(fence)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            replayed = EventSourcedRunContinuity.open(reopened, run.harness_run_id, clock_ms=clock)
            self.assertEqual(replayed.load_current_tool_step().receipt, receipt)
            self.assertTrue(replayed.doctor()["healthy"])

    def test_same_pg_issuer_cut_is_admission_only_after_unknown_tool(self) -> None:
        """A real read-only Runtime SQL role gets a current original Run cut.

        Once its transaction ends, OriginalPG can record UNKNOWN while a
        previously issued OS request remains potentially pending. The later
        SQL denial is not NoFutureSpawn or a Domain delivery ACK.
        """
        from psycopg import errors

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-native-cut-r24",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-native-cut-r24",
            tool_call_id="tool-call:pg-native-cut-r24",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "pg-native-cut-r24"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-native-cut-r24",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        fence = continuity.load_current_tool_step().fence
        self.assertIsNotNone(fence)
        assert fence is not None

        # Independently emulate the Native Runtime's least-privileged SQL
        # role against the exact source function, not an Agent-supplied hint.
        role = "rt_cut_" + uuid.uuid4().hex[:12]
        grant = sql.SQL("GRANT EXECUTE ON FUNCTION {}.harness_current_dispatch_cut(text,bigint,text) TO {}").format(
            sql.Identifier(self.schema), sql.Identifier(role)
        )
        query = sql.SQL("SELECT * FROM {}.harness_current_dispatch_cut(%s,%s,%s)").format(
            sql.Identifier(self.schema)
        )
        with psycopg.connect(self.dsn, autocommit=True) as operator:
            operator.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
            try:
                operator.execute(
                    sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                        sql.Identifier(self.schema), sql.Identifier(role)
                    )
                )
                operator.execute(grant)
                with psycopg.connect(self.dsn, autocommit=True) as runtime:
                    runtime.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
                    # Runtime must not read Harness private rows as its own role.
                    with self.assertRaises(errors.InsufficientPrivilege):
                        runtime.execute(
                            sql.SQL("SELECT * FROM {}.runs").format(sql.Identifier(self.schema))
                        )
                    with runtime.transaction():
                        qualified = runtime.execute(
                            query,
                            (run.harness_run_id, fence.run_revision, fence.digest),
                        ).fetchall()
                        self.assertEqual(len(qualified), 1)
                        self.assertEqual(qualified[0][0], "harness.tool-step-prepared")
                        self.assertEqual(qualified[0][1], self.store.list_run_events(run.harness_run_id)[-1].payload_digest)
                        self.assertEqual(qualified[0][8], continuity.load_current_tool_step().intent_object.digest)
                    self.assertEqual(
                        runtime.execute(
                            query,
                            (run.harness_run_id, fence.run_revision + 1, fence.digest),
                        ).fetchall(),
                        [],
                    )
                    self.assertEqual(
                        runtime.execute(
                            query,
                            (run.harness_run_id, fence.run_revision, "sha256:" + "0" * 64),
                        ).fetchall(),
                        [],
                    )

                    # The admission transaction has committed here. An
                    # issued, delayed native launch is NOT fenced by this
                    # past result. Preserve explicit UNKNOWN on source.
                    clock.advance()
                    unknown_observation = {
                        "schemaVersion": 1,
                        "kind": "pg.native-receiver-unknown",
                        "status": "unknown",
                    }
                    unknown = HarnessToolStepReceipt(
                        receipt_id="harness-tool-step-receipt:pg-native-cut-unknown",
                        intent_digest=intent.digest,
                        harness_run_id=run.harness_run_id,
                        tool_call_id=intent.tool_call_id,
                        status=HarnessToolStepStatus.UNKNOWN,
                        runtime_job_ref="runtime-job:pg-native-cut-issued",
                        observation_digest=canonical_digest(unknown_observation),
                        reconciled=False,
                        created_at_ms=clock(),
                    )
                    continuity.record_tool_step_receipt(unknown, unknown_observation)
                    self.assertEqual(
                        runtime.execute(
                            query,
                            (run.harness_run_id, fence.run_revision, fence.digest),
                        ).fetchall(),
                        [],
                    )
                    source = EventSourcedRunContinuity.open(
                        self.store, run.harness_run_id, clock_ms=clock
                    ).inspect_finalization_source()
                    self.assertEqual(source["sourceStanding"], "blocked")
                    self.assertIn("tool_unsettled", source["blockers"])
                    self.assertEqual(source["unsettledToolIntentDigests"], [intent.digest])
                    self.assertEqual(source["runtimeClaimStanding"], "unknown")
                    self.assertEqual(source["externalDeliveryStanding"], "unknown")
            finally:
                operator.execute(
                    sql.SQL("REVOKE ALL ON SCHEMA {} FROM {}").format(
                        sql.Identifier(self.schema), sql.Identifier(role)
                    )
                )
                operator.execute(
                    sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role))
                )
                operator.execute(
                    sql.SQL("DROP ROLE {}").format(sql.Identifier(role))
                )
