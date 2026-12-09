from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import unittest

from ordivon_harness.store_errors import (
    HarnessEventConflict,
    HarnessJournalCorruption,
    HarnessLeaseHeld,
    HarnessObjectMissing,
    HarnessRevisionConflict,
    HarnessTerminalConflict,
)
from ordivon_harness.postgres_store import PostgresHarnessStore
from tests.pg_test_support import isolated_harness_schema
from psycopg.errors import ForeignKeyViolation

from ordivon_harness.store import (
    HarnessEventAdmission,
    HarnessEventWrite,
    HarnessRunStatus,
)

from tests.run_fixtures import (
    run_contract,
)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64
DIGEST_D = "sha256:" + "d" * 64


class PostgresStoreContractTests(unittest.TestCase):
    def test_initialize_create_append_close_and_reopen(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            contract = run_contract()
            with PostgresHarnessStore(dsn, schema=schema) as store:
                self.assertEqual(store.create_run(contract), HarnessEventAdmission.CREATED)
                self.assertEqual(store.create_run(contract), HarnessEventAdmission.EXISTING)
                created = store.load_run(contract.harness_run_id)
                self.assertEqual(created.status, HarnessRunStatus.CREATED)
                self.assertEqual(created.revision, 1)

                lease = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:p0-store",
                    ttl_ms=1_000,
                    now_ms=1_001,
                )
                self.assertEqual(
                    store.append_event(
                        event_id="event:p0-store:started",
                        harness_run_id=contract.harness_run_id,
                        event_kind="harness.snapshot-recorded",
                        data={"phase": "started"},
                        expected_revision=1,
                        recorded_at_ms=1_002,
                        lease=lease,
                        lease_checked_at_ms=1_002,
                    ),
                    HarnessEventAdmission.CREATED,
                )
                # Response loss may repeat the exact Event after its lease was consumed.
                self.assertEqual(
                    store.append_event(
                        event_id="event:p0-store:started",
                        harness_run_id=contract.harness_run_id,
                        event_kind="harness.snapshot-recorded",
                        data={"phase": "started"},
                        expected_revision=1,
                        recorded_at_ms=1_002,
                        lease=lease,
                        lease_checked_at_ms=1_002,
                    ),
                    HarnessEventAdmission.EXISTING,
                )
                evidence = store.put_object(
                    {"receipt": "runtime-job:001"}, kind="runtime-job-reference"
                )
                lease = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:p0-store",
                    ttl_ms=1_000,
                    now_ms=1_003,
                )
                store.append_event(
                    event_id="event:p0-store:completed",
                    harness_run_id=contract.harness_run_id,
                    event_kind="harness.run-completed",
                    data={"proposalRef": "completion-proposal:p0-store-001"},
                    expected_revision=2,
                    recorded_at_ms=1_004,
                    lease=lease,
                    lease_checked_at_ms=1_004,
                    caused_by_event_id="event:p0-store:started",
                    referenced_objects=(evidence,),
                )
                terminal = store.load_run(contract.harness_run_id)
                self.assertEqual(terminal.status, HarnessRunStatus.COMPLETED)
                self.assertEqual(terminal.revision, 3)
                self.assertEqual(terminal.terminal_event_id, "event:p0-store:completed")
                self.assertEqual(len(store.list_run_events(contract.harness_run_id)), 3)
                self.assertTrue(store.doctor()["healthy"])

            with PostgresHarnessStore(dsn, schema=schema) as reopened:
                terminal = reopened.load_run(contract.harness_run_id)
                self.assertEqual(terminal.status, HarnessRunStatus.COMPLETED)
                events = reopened.list_run_events(contract.harness_run_id)
                self.assertEqual(
                    [event.event_kind for event in events],
                    [
                        "harness.run-created",
                        "harness.snapshot-recorded",
                        "harness.run-completed",
                    ],
                )
                with self.assertRaises(HarnessTerminalConflict):
                    reopened.acquire_run_lease(
                        contract.harness_run_id,
                        owner_id="worker:late",
                        ttl_ms=100,
                        now_ms=2_000,
                    )

    def test_atomic_bounded_event_batch_and_exact_replay(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                contract = run_contract(
                    run_id="harness-run:p0-batch-001",
                    caller_ref="trial:p0-batch-001",
                )
                store.create_run(contract)
                evidence = store.put_object(
                    {"receipt": "runtime-job:batch"}, kind="runtime-job-reference"
                )
                lease = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:p0-batch",
                    ttl_ms=1_000,
                    now_ms=1_001,
                )
                events = (
                    HarnessEventWrite(
                        event_id="event:p0-batch:started",
                        event_kind="harness.snapshot-recorded",
                        data={"phase": "started"},
                        recorded_at_ms=1_002,
                    ),
                    HarnessEventWrite(
                        event_id="event:p0-batch:trace",
                        event_kind="harness.trace-recorded",
                        data={"segment": 1},
                        recorded_at_ms=1_003,
                        caused_by_event_id="event:p0-batch:started",
                        referenced_objects=(evidence,),
                    ),
                    HarnessEventWrite(
                        event_id="event:p0-batch:completed",
                        event_kind="harness.run-completed",
                        data={"proposalRef": "completion-proposal:p0-batch-001"},
                        recorded_at_ms=1_004,
                        caused_by_event_id="event:p0-batch:trace",
                    ),
                )
                self.assertEqual(
                    store.append_events(
                        harness_run_id=contract.harness_run_id,
                        events=events,
                        expected_revision=1,
                        lease=lease,
                        lease_checked_at_ms=1_002,
                    ),
                    HarnessEventAdmission.CREATED,
                )
                terminal = store.load_run(contract.harness_run_id)
                self.assertEqual(terminal.revision, 4)
                self.assertEqual(terminal.status, HarnessRunStatus.COMPLETED)
                self.assertEqual(
                    store.append_events(
                        harness_run_id=contract.harness_run_id,
                        events=events,
                        expected_revision=1,
                        lease=lease,
                        lease_checked_at_ms=1_002,
                    ),
                    HarnessEventAdmission.EXISTING,
                )
                with self.assertRaises(HarnessEventConflict):
                    store.append_events(
                        harness_run_id=contract.harness_run_id,
                        events=(
                            events[0],
                            HarnessEventWrite(
                                event_id="event:p0-batch:new",
                                event_kind="harness.trace-recorded",
                                data={"segment": 2},
                                recorded_at_ms=1_005,
                            ),
                        ),
                        expected_revision=1,
                        lease=lease,
                        lease_checked_at_ms=1_002,
                    )

    def test_batch_rejects_events_after_terminal_without_partial_commit(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                contract = run_contract(
                    run_id="harness-run:p0-batch-terminal",
                    caller_ref="trial:p0-batch-terminal",
                )
                store.create_run(contract)
                lease = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:p0-batch-terminal",
                    ttl_ms=1_000,
                    now_ms=1_001,
                )
                with self.assertRaises(HarnessTerminalConflict):
                    store.append_events(
                        harness_run_id=contract.harness_run_id,
                        events=(
                            HarnessEventWrite(
                                event_id="event:p0-batch-terminal:completed",
                                event_kind="harness.run-completed",
                                data={"done": True},
                                recorded_at_ms=1_002,
                            ),
                            HarnessEventWrite(
                                event_id="event:p0-batch-terminal:late",
                                event_kind="harness.trace-recorded",
                                data={"late": True},
                                recorded_at_ms=1_003,
                            ),
                        ),
                        expected_revision=1,
                        lease=lease,
                        lease_checked_at_ms=1_002,
                    )
                projection = store.load_run(contract.harness_run_id)
                self.assertEqual(projection.revision, 1)
                self.assertEqual(
                    len(store.list_run_events(contract.harness_run_id)), 1
                )
                self.assertTrue(store.release_run_lease(lease))

    def test_dead_generic_lifecycle_event_kinds_are_rejected(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                contract = run_contract(
                    run_id="harness-run:p0-dead-lifecycle",
                    caller_ref="trial:p0-dead-lifecycle",
                )
                store.create_run(contract)
                lease = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:p0-dead-lifecycle",
                    ttl_ms=100,
                    now_ms=1_001,
                )
                for event_kind in (
                    "harness.run-started",
                    "harness.run-resumed",
                    "harness.tool-step-dispatched",
                    "harness.completion-proposed",
                ):
                    with self.subTest(event_kind=event_kind):
                        with self.assertRaisesRegex(ValueError, "unsupported Harness store event kind"):
                            store.append_event(
                                event_id=f"event:p0-dead-lifecycle:{event_kind.rsplit('-', 1)[-1]}",
                                harness_run_id=contract.harness_run_id,
                                event_kind=event_kind,
                                data={"legacy": True},
                                expected_revision=1,
                                recorded_at_ms=1_002,
                                lease=lease,
                                lease_checked_at_ms=1_002,
                            )
                self.assertEqual(store.load_run(contract.harness_run_id).revision, 1)
                self.assertTrue(store.release_run_lease(lease))

    def test_event_identity_conflict_and_revision_fencing(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                contract = run_contract()
                store.create_run(contract)
                lease = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:first",
                    ttl_ms=100,
                    now_ms=1_001,
                )
                store.append_event(
                    event_id="event:p0-store:one",
                    harness_run_id=contract.harness_run_id,
                    event_kind="harness.snapshot-recorded",
                    data={"value": 1},
                    expected_revision=1,
                    recorded_at_ms=1_002,
                    lease=lease,
                    lease_checked_at_ms=1_002,
                )
                with self.assertRaises(HarnessEventConflict):
                    store.append_event(
                        event_id="event:p0-store:one",
                        harness_run_id=contract.harness_run_id,
                        event_kind="harness.snapshot-recorded",
                        data={"value": 2},
                        expected_revision=1,
                        recorded_at_ms=1_002,
                        lease=lease,
                        lease_checked_at_ms=1_002,
                    )
                current = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:second",
                    ttl_ms=100,
                    now_ms=1_003,
                )
                with self.assertRaises(HarnessRevisionConflict):
                    store.append_event(
                        event_id="event:p0-store:stale",
                        harness_run_id=contract.harness_run_id,
                        event_kind="harness.snapshot-recorded",
                        data={"snapshot": 1},
                        expected_revision=1,
                        recorded_at_ms=1_004,
                        lease=current,
                        lease_checked_at_ms=1_004,
                    )
                self.assertTrue(store.release_run_lease(current))

    def test_lease_expected_revision_rejects_stale_observation_without_replacing_authority(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                contract = run_contract(
                    run_id="harness-run:p0-stale-lease",
                    caller_ref="trial:p0-stale-lease",
                )
                store.create_run(contract)
                first = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:first",
                    ttl_ms=100,
                    now_ms=1_001,
                    expected_run_revision=1,
                )
                store.append_event(
                    event_id="event:p0-stale-lease-advance",
                    harness_run_id=contract.harness_run_id,
                    event_kind="harness.snapshot-recorded",
                    data={"source": "test"},
                    expected_revision=1,
                    recorded_at_ms=1_002,
                    lease=first,
                    lease_checked_at_ms=1_002,
                )
                with self.assertRaises(HarnessRevisionConflict):
                    store.acquire_run_lease(
                        contract.harness_run_id,
                        owner_id="worker:stale",
                        ttl_ms=100,
                        now_ms=1_003,
                        expected_run_revision=1,
                    )
                current = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:current",
                    ttl_ms=100,
                    now_ms=1_003,
                    expected_run_revision=2,
                )
                self.assertEqual(current.run_revision, 2)
                self.assertTrue(store.release_run_lease(current))

    def test_live_lease_excludes_another_owner_and_expiry_allows_recovery(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                contract = run_contract()
                store.create_run(contract)
                first = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:first",
                    ttl_ms=10,
                    now_ms=1_001,
                )
                with self.assertRaises(HarnessLeaseHeld):
                    store.acquire_run_lease(
                        contract.harness_run_id,
                        owner_id="worker:second",
                        ttl_ms=10,
                        now_ms=1_005,
                    )
                recovered = store.acquire_run_lease(
                    contract.harness_run_id,
                    owner_id="worker:second",
                    ttl_ms=10,
                    now_ms=first.expires_at_ms,
                )
                self.assertGreater(recovered.lease_revision, first.lease_revision)
                self.assertEqual(recovered.run_revision, 1)

    def test_caller_binding_prevents_two_runs_for_one_request(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                store.create_run(run_contract())
                with self.assertRaises(HarnessEventConflict):
                    store.create_run(
                        run_contract(
                            run_id="harness-run:p0-store-002",
                            caller_ref="trial:p0-store-001",
                        )
                    )

    def test_concurrent_store_open_and_unique_run_creation_preserves_journal(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            workers = 24

            def create(worker: int) -> int:
                with PostgresHarnessStore(dsn, schema=schema) as store:
                    store.create_run(
                        run_contract(
                            run_id=f"harness-run:concurrent-open-{worker}",
                            caller_ref=f"trial:concurrent-open-{worker}",
                        )
                    )
                return worker

            with ThreadPoolExecutor(max_workers=workers) as pool:
                self.assertEqual(sorted(pool.map(create, range(workers))), list(range(workers)))

            with PostgresHarnessStore(dsn, schema=schema) as store:
                report = store.doctor(full=True)
                self.assertTrue(report["healthy"] )
                self.assertEqual(report["runs"], workers)



    def test_operational_open_defers_unrelated_history_but_target_run_fails_closed(self) -> None:
        from ordivon_harness.ordivon.run_continuity import (
            EventSourcedRunContinuity,
        )

        with isolated_harness_schema() as (dsn, schema):
            contract_value = run_contract(
                run_id="harness-run:targeted-history",
                caller_ref="trial:targeted-history",
            )
            with PostgresHarnessStore(dsn, schema=schema) as store:
                store.create_run(contract_value)
                store.connection.execute(
                    "UPDATE run_events SET event_kind = 'harness.run-completed' "
                    "WHERE harness_run_id = %s AND run_revision = 1",
                    (contract_value.harness_run_id,),
                )

            with PostgresHarnessStore(dsn, schema=schema) as reopened:
                self.assertEqual(
                    reopened.load_run(contract_value.harness_run_id).status,
                    HarnessRunStatus.CREATED,
                )
                with self.assertRaises(HarnessJournalCorruption):
                    reopened.validate_run_history(contract_value.harness_run_id)
                with self.assertRaises(HarnessJournalCorruption):
                    EventSourcedRunContinuity.open(
                        reopened, contract_value.harness_run_id
                    )
                with self.assertRaises(HarnessJournalCorruption):
                    reopened.doctor(full=True)

    def test_concurrent_same_digest_publish_preserves_one_object_identity(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            workers = 32
            barrier = threading.Barrier(workers)
            payload = {"shared": "immutable", "workerIndependent": True}

            def publish(_worker: int):
                with PostgresHarnessStore(dsn, schema=schema) as store:
                    barrier.wait()
                    return store.put_object(payload, kind="concurrent-cas-object")

            with ThreadPoolExecutor(max_workers=workers) as pool:
                first = list(pool.map(publish, range(workers)))
            self.assertEqual(len({item.digest for item in first}), 1)
            with PostgresHarnessStore(dsn, schema=schema) as store:
                before = store.inspect_object(first[0].digest)
                self.assertEqual(store.get_object(before.digest), payload)
                self.assertEqual(store.connection.execute(
                    "SELECT count(*) AS count FROM objects WHERE digest=%s",
                    (before.digest,),
                ).fetchone()["count"], 1)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                second = list(pool.map(publish, range(workers)))
            with PostgresHarnessStore(dsn, schema=schema) as store:
                self.assertEqual(first[0], before)
                self.assertEqual({item.digest for item in second}, {before.digest})
                self.assertEqual(store.inspect_object(before.digest), before)

    def test_referenced_cas_cannot_be_deleted_and_missing_read_fails_closed(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                contract = run_contract()
                store.create_run(contract)
                projection = store.load_run(contract.harness_run_id)
                with self.assertRaises(ForeignKeyViolation):
                    store.connection.execute(
                        "DELETE FROM objects WHERE digest=%s",
                        (projection.contract_object_digest,),
                    )
                self.assertEqual(
                    store.get_object(projection.contract_object_digest),
                    contract.to_dict(),
                )
                with self.assertRaises(HarnessObjectMissing):
                    store.get_object("sha256:" + "f" * 64)
                self.assertTrue(store.doctor()["healthy"])


if __name__ == "__main__":
    unittest.main()
