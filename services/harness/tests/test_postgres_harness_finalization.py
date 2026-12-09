"""Real PostgreSQL Harness Store consumer and CAS equivalence tests.

Supply HARNESS_PG_TEST_DSN pointing to an isolated test database.  These tests
create and drop only uniquely named schemas; they never modify Host/Runtime
schemas or rely on an SQLite fallback.
"""
from __future__ import annotations

from dataclasses import replace

from anc_canonical import canonical_digest
import tests.test_r3_supported_agent_run as supported_run_fixture
from ordivon_harness.agent_run import HarnessAgentRun
from ordivon_harness.ordivon.model import ScriptedTurnAdapter

from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.store_errors import (
    HarnessEventConflict, HarnessRevisionConflict,
    HarnessTerminalConflict,
)
from ordivon_harness.protocol import (
    HarnessRecoveryConsequence, HarnessToolStepIntent, HarnessToolStepReceipt,
    HarnessToolStepStatus,
)
import tests.run_fixtures as tool_fixture
from ordivon_harness.store import (
    HarnessEventAdmission, HarnessEventWrite,
)
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from tests.run_fixtures import (
    MutableClock, provider_contract as contract, provider_state as state,
)
from tests.pg_test_support import PostgresHarnessStoreCase


class PostgresHarnessFinalizationTests(PostgresHarnessStoreCase):
    def test_finalization_projection_does_not_claim_external_delivery(self) -> None:
        """An original PAUSED Run holds the source; a terminal Run is not a NativeClose receipt."""
        clock = supported_run_fixture.FixedClock()
        run = supported_run_fixture.contract("pg-finalizer-source")
        active = HarnessAgentRun.create(
            self.dsn, self.schema, run,
            lambda _value: ScriptedTurnAdapter((supported_run_fixture.needs_input(),)),
            clock_ms=clock, monotonic_ms=clock,
        )
        paused = active.run(({"role": "user", "content": "finalizer source"},))
        self.assertTrue(paused.paused)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as opened:
            read = EventSourcedRunContinuity.open(
                opened, run.harness_run_id, clock_ms=clock
            ).inspect_finalization_source()
        self.assertEqual(read["sourceStanding"], "blocked")
        self.assertIn("run_not_terminal", read["blockers"])
        resumed = HarnessAgentRun.open(
            self.dsn, self.schema, run.harness_run_id,
            lambda _value: ScriptedTurnAdapter((supported_run_fixture.completed(),)),
            clock_ms=clock, monotonic_ms=clock,
        )
        result = resumed.resume(additional_messages=({"role": "user", "content": "continue"},))
        self.assertEqual(result.loop_result.stop_code.value, "candidate_completed")
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            done = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            ).inspect_finalization_source()
        self.assertEqual(done["sourceStanding"], "source-settled")
        self.assertEqual(done["contractDigest"], run.digest)
        self.assertEqual(done["toolGrantDigest"], run.tool_grant_digest)
        self.assertIsInstance(done["runReceiptDigest"], str)
        self.assertEqual(done["blockers"], [])
        self.assertEqual(done["externalDeliveryStanding"], "unknown")
        self.assertEqual(done["runtimeClaimStanding"], "unknown")
        self.assertIsNotNone(done["terminalEventId"])

    def test_nonterminal_finalizer_reports_actual_pending_tool_sources(self) -> None:
        """PAUSED/nonterminal is blocked, but its original PG pending Tool
        identity must remain visible for a future authenticated Owner lookup.
        """
        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-nonterminal-inspection",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-nonterminal-inspection",
            tool_call_id="tool-call:pg-nonterminal-inspection",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"call": "pg-nonterminal-inspection"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-nonterminal-inspection",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            resumed = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            source = resumed.inspect_finalization_source()
            self.assertEqual(source["sourceStanding"], "blocked")
            self.assertIn("run_not_terminal", source["blockers"])
            self.assertIn("tool_unsettled", source["blockers"])
            self.assertEqual(source["unsettledProviderCallIds"], [])
            self.assertEqual(source["unsettledToolIntentDigests"], [intent.digest])
            self.assertEqual(source["runtimeClaimStanding"], "unknown")
            self.assertEqual(source["externalDeliveryStanding"], "unknown")

    def test_nonterminal_finalizer_reports_actual_pending_provider_sources(self) -> None:
        """A model provider CLAIMED before completion must be part of the
        same full-history diagnostic even when Run is not terminal.
        """
        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        claimed = continuity.claim_provider_call(
            source=continuity.assignment_provider_source(),
            turn_id="turn:pg-nonterminal-provider",
            turn_sequence=1,
            request_digest=canonical_digest({"provider": "pending-before-finalizer"}),
            provider_request_digest=canonical_digest({"wire": "pending-before-finalizer"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:pg-nonterminal-provider",
            ttl_ms=10000,
        )
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            resumed = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            source = resumed.inspect_finalization_source()
            self.assertEqual(source["sourceStanding"], "blocked")
            self.assertIn("run_not_terminal", source["blockers"])
            self.assertIn("provider_unsettled", source["blockers"])
            self.assertEqual(
                source["unsettledProviderCallIds"],
                [claimed.record.provider_call_id],
            )
            self.assertEqual(source["unsettledToolIntentDigests"], [])
            self.assertEqual(source["runtimeClaimStanding"], "unknown")
            self.assertEqual(source["externalDeliveryStanding"], "unknown")

    def test_nonterminal_finalizer_rejects_intervening_pg_writer(self) -> None:
        """An original PG writer that appends after the first Source read
        must force the diagnostic to reject its mixed-version projection.
        """
        from unittest.mock import patch

        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        original = self.store.list_run_events
        once = False

        def interleaved_events(run_id: str):
            nonlocal once
            events = original(run_id)
            if not once:
                once = True
                with PostgresHarnessStore(self.dsn, schema=self.schema) as rival:
                    now = events[-1].recorded_at_ms + 2
                    lease = rival.acquire_run_lease(
                        run_id,
                        owner_id="worker:interleaved-finalizer",
                        ttl_ms=10_000,
                        now_ms=now,
                    )
                    rival.append_events(
                        harness_run_id=run_id,
                        events=(
                            HarnessEventWrite(
                                event_id="event:pg-interleaved-after-source-read",
                                event_kind="harness.trace-recorded",
                                data={"trace": canonical_digest({"interleaved": True})},
                                recorded_at_ms=now + 1,
                            ),
                        ),
                        expected_revision=lease.run_revision,
                        lease=lease,
                        lease_checked_at_ms=now,
                    )
            return events

        with patch.object(
            self.store, "list_run_events", side_effect=interleaved_events
        ):
            with self.assertRaises(HarnessRevisionConflict):
                continuity.inspect_finalization_source()
        self.assertEqual(
            self.store.load_run(run.harness_run_id).revision,
            len(self.store.list_run_events(run.harness_run_id)),
        )

    def test_unknown_stop_is_terminal_but_not_release_safe(self) -> None:
        """A STOPPED projection must not erase an epistemically UNKNOWN outcome."""
        from ordivon_harness.independent_result import IndependentRunRecorder
        from ordivon_harness.ordivon.events import HarnessRunEvent, HarnessTrace
        from ordivon_harness.ordivon.run_contract import AgentLoopResult, RunStopCode

        run = supported_run_fixture.contract("unknown-stop-finalizer")
        self.store.create_run(run)
        clock = supported_run_fixture.FixedClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        trace = HarnessTrace(
            run.harness_run_id,
            (
                HarnessRunEvent(
                    sequence=1,
                    kind="run_stopped",
                    occurred_at_ms=run.created_at_ms + 1,
                    payload={"reason": "provider response lost"},
                ),
            ),
        )
        unknown = AgentLoopResult(
            harness_run_id=run.harness_run_id,
            stop_code=RunStopCode.PROVIDER_STATE_UNKNOWN,
            trace=trace,
            conclusion=None,
            messages=(),
            observations=(),
            model_calls=0,
            tool_calls=0,
            observation_bytes=0,
            usage={},
        )
        recorder = IndependentRunRecorder(
            self.store, run, continuity.binding, clock_ms=clock
        )
        recorder.record_result(
            unknown,
            started_at_ms=run.created_at_ms,
            finished_at_ms=run.created_at_ms + 2,
        )
        self.assertEqual(self.store.load_run(run.harness_run_id).status.value, "stopped")
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            assessment = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            ).inspect_finalization_source()
        self.assertEqual(assessment["sourceStanding"], "blocked")
        self.assertIn("unknown_run_stop", assessment["blockers"])
        self.assertEqual(assessment["externalDeliveryStanding"], "unknown")

    def test_original_pg_terminal_blocks_new_event_and_preserves_exact_old_replay(self) -> None:
        """PG terminal row serializes new Event admission; no extra SealStore.
        This Store-only Event test does not constitute a qualified RunReceipt
        or authorize external Runtime Claim release.
        """
        run = contract()
        self.store.create_run(run)
        first_lease = self.store.acquire_run_lease(
            run.harness_run_id,
            owner_id="worker:terminal-original-trace",
            ttl_ms=10_000,
            now_ms=run.created_at_ms,
        )
        before_terminal = HarnessEventWrite(
            event_id="event:pg-before-terminal-exact-replay",
            event_kind="harness.trace-recorded",
            data={"trace": canonical_digest({"original": "before-terminal"})},
            recorded_at_ms=run.created_at_ms + 1,
        )
        self.assertEqual(
            self.store.append_events(
                harness_run_id=run.harness_run_id,
                events=(before_terminal,),
                expected_revision=first_lease.run_revision,
                lease=first_lease,
                lease_checked_at_ms=run.created_at_ms,
            ),
            HarnessEventAdmission.CREATED,
        )
        terminal_lease = self.store.acquire_run_lease(
            run.harness_run_id,
            owner_id="worker:terminal-event",
            ttl_ms=10_000,
            now_ms=run.created_at_ms + 2,
        )
        stopped_event = HarnessEventWrite(
            event_id="event:pg-terminal-run-stopped",
            event_kind="harness.run-stopped",
            data={"stopReason": "unknown"},
            recorded_at_ms=run.created_at_ms + 3,
        )
        self.assertEqual(
            self.store.append_events(
                harness_run_id=run.harness_run_id,
                events=(stopped_event,),
                expected_revision=terminal_lease.run_revision,
                lease=terminal_lease,
                lease_checked_at_ms=run.created_at_ms + 2,
            ),
            HarnessEventAdmission.CREATED,
        )
        terminal = self.store.load_run(run.harness_run_id)
        self.assertTrue(terminal.status.terminal)
        events = self.store.list_run_events(run.harness_run_id)
        self.assertEqual(len(events), terminal.revision)
        self.assertEqual(events[-1].event_id, terminal.terminal_event_id)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            with self.assertRaises(HarnessTerminalConflict):
                reopened.acquire_run_lease(
                    run.harness_run_id,
                    owner_id="worker:post-terminal",
                    ttl_ms=10_000,
                    now_ms=run.created_at_ms + 4,
                )
            with self.assertRaises(HarnessTerminalConflict):
                reopened.append_events(
                    harness_run_id=run.harness_run_id,
                    events=(
                        replace(
                            before_terminal,
                            event_id="event:pg-after-terminal-must-reject",
                            recorded_at_ms=run.created_at_ms + 4,
                        ),
                    ),
                    expected_revision=terminal.revision,
                    lease=terminal_lease,
                    lease_checked_at_ms=run.created_at_ms + 4,
                )
            with self.assertRaises(HarnessEventConflict):
                reopened.append_events(
                    harness_run_id=run.harness_run_id,
                    events=(replace(before_terminal, data={"trace": "forged"}),),
                    expected_revision=first_lease.run_revision,
                    lease=first_lease,
                    lease_checked_at_ms=run.created_at_ms + 4,
                )
            # Same old Event identity and immutable bytes after response loss:
            # source replay succeeds with no event, lease, or revision added.
            self.assertEqual(
                reopened.append_events(
                    harness_run_id=run.harness_run_id,
                    events=(before_terminal,),
                    expected_revision=first_lease.run_revision,
                    lease=first_lease,
                    lease_checked_at_ms=run.created_at_ms + 4,
                ),
                HarnessEventAdmission.EXISTING,
            )
            self.assertEqual(reopened.load_run(run.harness_run_id).revision, terminal.revision)
            self.assertEqual(reopened.list_run_events(run.harness_run_id), events)
            reopened.validate_run_history(run.harness_run_id)

    def test_terminal_unknown_with_pending_tool_requires_original_owner(self) -> None:
        """Terminal is only a Run Event fence, not evidence that a previously
        prepared physical Tool completed or that its Workspace may close.
        """
        from ordivon_harness.independent_result import IndependentRunRecorder
        from ordivon_harness.ordivon.events import HarnessRunEvent, HarnessTrace
        from ordivon_harness.ordivon.run_contract import AgentLoopResult, RunStopCode

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:stopped-unknown-owner",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:stopped-unknown-owner",
            tool_call_id="tool-call:stopped-unknown-owner",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"call": "stopped-unknown-owner"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"path": "README.md"}),
            client_request_id="request:stopped-unknown-owner",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        clock.advance(3)
        unknown = AgentLoopResult(
            harness_run_id=run.harness_run_id,
            stop_code=RunStopCode.PROVIDER_STATE_UNKNOWN,
            trace=HarnessTrace(
                run.harness_run_id,
                (
                    HarnessRunEvent(
                        sequence=1,
                        kind="run_stopped",
                        occurred_at_ms=run.created_at_ms + 2,
                        payload={"reason": "an unresolved Tool must not be released"},
                    ),
                ),
            ),
            conclusion=None,
            messages=(),
            observations=(),
            model_calls=0,
            tool_calls=0,
            observation_bytes=0,
            usage={},
        )
        IndependentRunRecorder(
            self.store, run, continuity.binding, clock_ms=clock
        ).record_result(
            unknown,
            started_at_ms=run.created_at_ms,
            finished_at_ms=run.created_at_ms + 3,
        )
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            projection = reopened.load_run(run.harness_run_id)
            self.assertTrue(projection.status.terminal)
            resumed = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            standing = resumed.inspect_finalization_source()
            self.assertEqual(standing["sourceStanding"], "blocked")
            self.assertIn("tool_unsettled", standing["blockers"])
            self.assertIn("unknown_run_stop", standing["blockers"])
            self.assertEqual(standing["unsettledToolIntentDigests"], [intent.digest])
            self.assertEqual(standing["runtimeClaimStanding"], "unknown")
            self.assertEqual(standing["externalDeliveryStanding"], "unknown")
            # This is the exact liveness cost of immutable Terminal PG.
            # Even a later real Owner observation cannot become a new Run
            # Receipt Event: OriginalPG is terminal, so Release stays HOLD
            # unless a separate, explicitly reviewed recovery policy exists.
            observation = {"schemaVersion": 1, "kind": "pg.late-tool", "status": "observed"}
            receipt = HarnessToolStepReceipt(
                receipt_id="harness-tool-step-receipt:late-after-terminal",
                intent_digest=intent.digest,
                harness_run_id=run.harness_run_id,
                tool_call_id=intent.tool_call_id,
                status=HarnessToolStepStatus.OBSERVED,
                runtime_job_ref="runtime-job:late-after-terminal",
                observation_digest=canonical_digest(observation),
                reconciled=True,
                created_at_ms=clock(),
            )
            with self.assertRaises(HarnessTerminalConflict):
                resumed.record_tool_step_receipt(receipt, observation)
            self.assertEqual(reopened.load_run(run.harness_run_id).revision, projection.revision)
            self.assertEqual(
                EventSourcedRunContinuity.open(
                    reopened, run.harness_run_id, clock_ms=clock
                ).inspect_finalization_source()["sourceStanding"],
                "blocked",
            )

    def test_original_pg_terminal_writer_accepts_clean_run_and_exact_replay(self) -> None:
        """Nonvacuous positive: clean Run may terminal, old exact readback
        after response loss creates no second Event or revision.
        """
        run = contract()
        self.store.create_run(run)
        before = self.store.load_run(run.harness_run_id)
        now = before.updated_at_ms + 1
        lease = self.store.acquire_run_lease(
            run.harness_run_id, owner_id="worker:terminal-clean",
            ttl_ms=10_000, now_ms=now,
        )
        terminal = HarnessEventWrite(
            event_id="event:pg-clean-original-terminal",
            event_kind="harness.run-completed",
            data={"stopReason": "completed"},
            recorded_at_ms=now + 1,
        )
        self.assertEqual(
            self.store.append_events(
                harness_run_id=run.harness_run_id, events=(terminal,),
                expected_revision=lease.run_revision, lease=lease,
                lease_checked_at_ms=now,
            ),
            HarnessEventAdmission.CREATED,
        )
        after = self.store.load_run(run.harness_run_id)
        self.assertTrue(after.status.terminal)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            self.assertEqual(
                reopened.append_events(
                    harness_run_id=run.harness_run_id, events=(terminal,),
                    expected_revision=lease.run_revision, lease=lease,
                    lease_checked_at_ms=now + 2,
                ),
                HarnessEventAdmission.EXISTING,
            )
            self.assertEqual(reopened.load_run(run.harness_run_id).revision, after.revision)
            reopened.validate_run_history(run.harness_run_id)

    def test_original_pg_terminal_writer_rejects_pending_provider(self) -> None:
        """A model Provider CLAIMED is a real unresolved external effect."""
        from ordivon_harness.store_errors import HarnessTerminalConflict

        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        claimed = continuity.claim_provider_call(
            source=continuity.assignment_provider_source(),
            turn_id="turn:pg-terminal-claimed-provider",
            turn_sequence=1,
            request_digest=canonical_digest({"request": "pending-provider"}),
            provider_request_digest=canonical_digest({"wire": "pending-provider"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:terminal-pending-provider",
            ttl_ms=10_000,
        )
        before = self.store.load_run(run.harness_run_id)
        now = before.updated_at_ms + 1
        lease = self.store.acquire_run_lease(
            run.harness_run_id, owner_id="worker:terminal-pending-provider",
            ttl_ms=10_000, now_ms=now,
        )
        with self.assertRaises(HarnessTerminalConflict):
            self.store.append_events(
                harness_run_id=run.harness_run_id,
                events=(HarnessEventWrite(
                    event_id="event:pg-terminal-while-provider-pending",
                    event_kind="harness.run-failed",
                    data={"stopReason": "failed"},
                    recorded_at_ms=now + 1,
                ),),
                expected_revision=lease.run_revision,
                lease=lease,
                lease_checked_at_ms=now,
            )
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, before.revision)
        self.assertFalse(self.store.load_run(run.harness_run_id).status.terminal)
        self.assertEqual(
            continuity.load_current_provider_call().record.provider_call_id,
            claimed.record.provider_call_id,
        )
        self.assertTrue(self.store.release_run_lease(lease))

    def test_original_pg_terminal_writer_rejects_pending_tool_without_consuming_lease(self) -> None:
        """Original PG Store, not pre-read Continuity, must refuse completion
        while the real immutable Tool Intent remains unsettled.
        """
        from ordivon_harness.store_errors import HarnessTerminalConflict

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-terminal-prepared",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-terminal-prepared",
            tool_call_id="tool-call:pg-terminal-prepared",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"tool": "pg-terminal-prepared"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-terminal-prepared",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        before = self.store.load_run(run.harness_run_id)
        now = before.updated_at_ms + 1
        lease = self.store.acquire_run_lease(
            run.harness_run_id,
            owner_id="worker:pg-terminal-pending-tool",
            ttl_ms=10_000,
            now_ms=now,
        )
        terminal = HarnessEventWrite(
            event_id="event:pg-terminal-while-tool-pending",
            event_kind="harness.run-completed",
            data={"stopReason": "completed"},
            recorded_at_ms=now + 1,
        )
        with self.assertRaises(HarnessTerminalConflict):
            self.store.append_events(
                harness_run_id=run.harness_run_id,
                events=(terminal,),
                expected_revision=lease.run_revision,
                lease=lease,
                lease_checked_at_ms=now,
            )
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, before.revision)
        self.assertFalse(self.store.load_run(run.harness_run_id).status.terminal)
        self.assertEqual(self.store.doctor()["leases"], 1)
        self.assertEqual(
            continuity.inspect_unsettled_tool_sources()["unsettledIntents"][0]["intentDigest"],
            intent.digest,
        )
        self.assertTrue(self.store.release_run_lease(lease))
        # A separate experimental Writer might bypass the Python admission
        # and commit a structurally contiguous completed Run. Doctor must use
        # the same typed full-history scanner and reject the still-prepared Tool.
        from ordivon_harness.store_errors import HarnessJournalCorruption

        event_id = "event:pg-doctor-foreign-completed-over-tool"
        at = self.store.load_run(run.harness_run_id).updated_at_ms + 1
        payload = self.store.put_object({
            "schemaVersion": 1,
            "kind": "ordivon.harness-run-event-payload",
            "eventKind": "harness.run-completed",
            "data": {"stopReason": "completed"},
        }, kind="ordivon.harness-run-event-payload")
        with self.store.connection.transaction():
            self.store.connection.execute(
                "INSERT INTO run_events(event_id,harness_run_id,run_revision,"
                "event_kind,payload_digest,recorded_at_ms) "
                "VALUES(%s,%s,%s,%s,%s,%s)",
                (event_id, run.harness_run_id, before.revision + 1,
                 "harness.run-completed", payload.digest, at),
            )
            self.store.connection.execute(
                "INSERT INTO run_object_refs(harness_run_id,event_id,digest,role) "
                "VALUES(%s,%s,%s,'payload')",
                (run.harness_run_id, event_id, payload.digest),
            )
            self.store.connection.execute(
                "UPDATE runs SET status='completed',revision=%s,updated_at_ms=%s,"
                "terminal_event_id=%s WHERE harness_run_id=%s",
                (before.revision + 1, at, event_id, run.harness_run_id),
            )
        with self.assertRaises(HarnessJournalCorruption):
            self.store.doctor()

    def test_original_recorder_cannot_claim_completed_with_pending_tool(self) -> None:
        """A candidate_completed answer is rejected, never emitted as a
        terminal receipt while the original Tool may still have an effect.
        """
        from ordivon_harness.independent_result import IndependentRunRecorder
        from ordivon_harness.ordivon.events import HarnessRunEvent, HarnessTrace
        from ordivon_harness.ordivon.run_contract import AgentLoopResult, RunStopCode
        from ordivon_harness.ordivon.model import AgentRunConclusion
        from ordivon_harness.store_errors import HarnessTerminalConflict

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:false-terminal-completed",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:false-terminal-completed",
            tool_call_id="tool-call:false-terminal-completed",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "false-terminal-completed"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:false-terminal-completed",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        trace = HarnessTrace(
            run.harness_run_id,
            (HarnessRunEvent(
                sequence=1,
                kind="run_stopped",
                occurred_at_ms=run.created_at_ms + 1,
                payload={"reason": "unverified candidate"},
            ),),
        )
        result = AgentLoopResult(
            harness_run_id=run.harness_run_id,
            stop_code=RunStopCode.CANDIDATE_COMPLETED,
            trace=trace,
            conclusion=AgentRunConclusion(
                status="candidate_completed",
                summary="This is not proof the original Tool completed.",
            ),
            messages=(), observations=(),
            model_calls=0, tool_calls=0, observation_bytes=0, usage={},
        )
        recorder = IndependentRunRecorder(
            self.store, run, continuity.binding, clock_ms=clock
        )
        with self.assertRaises(HarnessTerminalConflict):
            recorder.record_result(
                result,
                started_at_ms=run.created_at_ms,
                finished_at_ms=run.created_at_ms + 3,
            )
        self.assertFalse(self.store.load_run(run.harness_run_id).status.terminal)
        self.assertEqual(
            continuity.inspect_unsettled_tool_sources()["unsettledIntents"][0]["intentDigest"],
            intent.digest,
        )

    def test_original_recorder_nonterminal_hold_preserves_unreceipted_tool(self) -> None:
        """A failed Run after a pre-dispatch Tool Intent must remain PAUSED,
        with its same original Intent and recoverable snapshot, not terminal.
        """
        from ordivon_harness.independent_result import IndependentRunRecorder
        from ordivon_harness.ordivon.events import HarnessRunEvent, HarnessTrace
        from ordivon_harness.ordivon.run_contract import AgentLoopResult, RunStopCode

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:failed-hold",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:failed-hold",
            tool_call_id="tool-call:failed-hold",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "failed-hold"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:failed-hold",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        result = AgentLoopResult(
            harness_run_id=run.harness_run_id,
            stop_code=RunStopCode.HARNESS_FAILED,
            trace=HarnessTrace(
                run.harness_run_id,
                (HarnessRunEvent(
                    sequence=1,
                    kind="run_stopped",
                    occurred_at_ms=run.created_at_ms + 1,
                    payload={"reason": "effect handoff not independently observed"},
                ),),
            ),
            conclusion=None,
            messages=(), observations=(),
            model_calls=0, tool_calls=0, observation_bytes=0, usage={},
        )
        recorder = IndependentRunRecorder(
            self.store, run, continuity.binding, clock_ms=clock
        )
        self.assertIsNone(recorder.record_result(
            result, started_at_ms=run.created_at_ms,
            finished_at_ms=run.created_at_ms + 3,
        ))
        self.assertEqual(
            self.store.load_run(run.harness_run_id).status.value, "paused"
        )
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            resumed = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            self.assertEqual(resumed.load_current_tool_step().intent.digest, intent.digest)
            self.assertEqual(
                resumed.load_current_snapshot().snapshot.active_tool_step_intent_digests,
                (intent.digest,),
            )
            self.assertEqual(
                resumed.inspect_unsettled_tool_sources()["unsettledIntents"][0]["intentDigest"],
                intent.digest,
            )

    def test_unknown_fault_terminal_is_quarantined_not_source_settled(self) -> None:
        """Unlike NORMAL completion, an explicit UNKNOWN STOPPED Run may
        remain immutable audit evidence with old pending Tool; never Release.
        """
        from ordivon_harness.independent_result import IndependentRunRecorder
        from ordivon_harness.ordivon.events import HarnessRunEvent, HarnessTrace
        from ordivon_harness.ordivon.run_contract import AgentLoopResult, RunStopCode
        from ordivon_harness.store_errors import HarnessTerminalConflict

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-quarantine-unknown",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-quarantine-unknown",
            tool_call_id="tool-call:pg-quarantine-unknown",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"tool": "pg-quarantine-unknown"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"path": "README.md"}),
            client_request_id="request:pg-quarantine-unknown",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        unknown = AgentLoopResult(
            harness_run_id=run.harness_run_id,
            stop_code=RunStopCode.PROVIDER_STATE_UNKNOWN,
            trace=HarnessTrace(
                run.harness_run_id,
                (HarnessRunEvent(
                    sequence=1,
                    kind="run_stopped",
                    occurred_at_ms=run.created_at_ms + 2,
                    payload={"reason": "lost result with unresolved Tool"},
                ),),
            ),
            conclusion=None,
            messages=(), observations=(),
            model_calls=0, tool_calls=0, observation_bytes=0, usage={},
        )
        recorder = IndependentRunRecorder(self.store, run, continuity.binding, clock_ms=clock)
        outcome = recorder.record_result(
            unknown, started_at_ms=run.created_at_ms,
            finished_at_ms=run.created_at_ms + 3,
        )
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.receipt.stop_reason, "unknown")
        self.assertEqual(self.store.load_run(run.harness_run_id).status.value, "stopped")
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            observer = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            assessment = observer.inspect_finalization_source()
            self.assertEqual(assessment["sourceStanding"], "blocked")
            self.assertIn("unknown_run_stop", assessment["blockers"])
            self.assertIn("tool_unsettled", assessment["blockers"])
            self.assertEqual(assessment["unsettledToolIntentDigests"], [intent.digest])
            self.assertEqual(assessment["runtimeClaimStanding"], "unknown")
            self.assertEqual(assessment["externalDeliveryStanding"], "unknown")
            pending_observation = {"schemaVersion": 1, "kind": "pg.late", "status": "observed"}
            late_receipt = HarnessToolStepReceipt(
                receipt_id="harness-tool-step-receipt:pg-quarantine-late",
                intent_digest=intent.digest,
                harness_run_id=run.harness_run_id,
                tool_call_id=intent.tool_call_id,
                status=HarnessToolStepStatus.OBSERVED,
                runtime_job_ref="runtime-job:pg-quarantine-late",
                observation_digest=canonical_digest(pending_observation),
                reconciled=True,
                created_at_ms=clock(),
            )
            with self.assertRaises(HarnessTerminalConflict):
                observer.record_tool_step_receipt(late_receipt, pending_observation)
            self.assertEqual(observer.inspect_finalization_source()["sourceStanding"], "blocked")
            self.store.validate_run_history(run.harness_run_id)
            self.assertTrue(self.store.doctor()["healthy"])

            # Foreign-Writer/DB operator tampering can remove just the
            # original terminal Event->Receipt edge while the CAS bytes and
            # Run projection still look perfectly valid. Structural checks
            # alone previously certified this as healthy.
            from ordivon_harness.store_errors import HarnessJournalCorruption

            terminal_event_id = self.store.load_run(run.harness_run_id).terminal_event_id
            typed_refs = self.store.connection.execute(
                "SELECT ref.digest FROM run_object_refs ref "
                "JOIN objects obj ON obj.digest=ref.digest "
                "WHERE ref.event_id=%s AND ref.role='reference' "
                "AND obj.kind='independent-harness-run-receipt'",
                (terminal_event_id,),
            ).fetchall()
            self.assertEqual(len(typed_refs), 1)
            typed_digest = typed_refs[0]["digest"]
            self.assertIsInstance(
                self.store.get_object(
                    typed_digest, expected_kind="independent-harness-run-receipt"
                ), dict
            )
            with self.store.connection.transaction():
                deleted = self.store.connection.execute(
                    "DELETE FROM run_object_refs WHERE event_id=%s "
                    "AND digest=%s AND role='reference'",
                    (terminal_event_id, typed_digest),
                ).rowcount
                self.assertEqual(deleted, 1)
            self.assertEqual(
                self.store.load_run(run.harness_run_id).status.value, "stopped"
            )
            with self.assertRaises(HarnessJournalCorruption):
                self.store.validate_run_history(run.harness_run_id)
            with self.assertRaises(HarnessJournalCorruption):
                self.store.doctor()

    def test_pg_history_doctor_rejects_structurally_valid_foreign_unknown_without_original_receipt(self) -> None:
        """A foreign writer can persist a structurally valid STOPPED event but
        cannot turn an ungrounded UNKNOWN stopCode into trusted history.
        """
        from ordivon_harness.store_errors import HarnessJournalCorruption

        run = contract()
        self.assertEqual(self.store.create_run(run), HarnessEventAdmission.CREATED)
        before = self.store.load_run(run.harness_run_id)
        event_id = "event:pg-doctor-unqualified-foreign-unknown"
        at = before.updated_at_ms + 1
        payload = self.store.put_object({
            "schemaVersion": 1,
            "kind": "ordivon.harness-run-event-payload",
            "eventKind": "harness.run-stopped",
            "data": {"stopCode": "runtime_unknown"},
        }, kind="ordivon.harness-run-event-payload")
        # Operator-only test injection models an external Rust writer
        # bypassing Python append_events; no business code can call this path.
        with self.store.connection.transaction():
            self.store.connection.execute(
                "INSERT INTO run_events(event_id,harness_run_id,run_revision,"
                "event_kind,payload_digest,recorded_at_ms) "
                "VALUES(%s,%s,%s,%s,%s,%s)",
                (event_id, run.harness_run_id, before.revision + 1,
                 "harness.run-stopped", payload.digest, at),
            )
            self.store.connection.execute(
                "INSERT INTO run_object_refs(harness_run_id,event_id,digest,role) "
                "VALUES(%s,%s,%s,'payload')",
                (run.harness_run_id, event_id, payload.digest),
            )
            self.store.connection.execute(
                "UPDATE runs SET status='stopped',revision=%s,updated_at_ms=%s,"
                "terminal_event_id=%s WHERE harness_run_id=%s",
                (before.revision + 1, at, event_id, run.harness_run_id),
            )
        self.assertEqual(self.store.load_run(run.harness_run_id).status.value, "stopped")
        with self.assertRaises(HarnessJournalCorruption):
            self.store.validate_run_history(run.harness_run_id)
        with self.assertRaises(HarnessJournalCorruption):
            self.store.doctor()

    def test_pg_doctor_rejects_foreign_completed_over_unsettled_original_provider(self) -> None:
        """A structurally valid foreign terminal cannot hide a real Provider
        CLAIMED in the immutable original Journal from Doctor consumers.
        """
        from ordivon_harness.store_errors import HarnessJournalCorruption

        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        continuity.claim_provider_call(
            source=continuity.assignment_provider_source(),
            turn_id="turn:pg-foreign-completed-pending-provider",
            turn_sequence=1,
            request_digest=canonical_digest({"request": "foreign-pending-provider"}),
            provider_request_digest=canonical_digest({"wire": "foreign-pending-provider"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:foreign-pending-provider",
            ttl_ms=10_000,
        )
        before = self.store.load_run(run.harness_run_id)
        self.assertFalse(before.status.terminal)
        at = before.updated_at_ms + 1
        event_id = "event:pg-doctor-foreign-completed-over-provider"
        payload = self.store.put_object({
            "schemaVersion": 1,
            "kind": "ordivon.harness-run-event-payload",
            "eventKind": "harness.run-completed",
            "data": {"stopReason": "completed"},
        }, kind="ordivon.harness-run-event-payload")
        with self.store.connection.transaction():
            self.store.connection.execute(
                "INSERT INTO run_events(event_id,harness_run_id,run_revision,"
                "event_kind,payload_digest,recorded_at_ms) "
                "VALUES(%s,%s,%s,%s,%s,%s)",
                (event_id, run.harness_run_id, before.revision + 1,
                 "harness.run-completed", payload.digest, at),
            )
            self.store.connection.execute(
                "INSERT INTO run_object_refs(harness_run_id,event_id,digest,role) "
                "VALUES(%s,%s,%s,'payload')",
                (run.harness_run_id, event_id, payload.digest),
            )
            self.store.connection.execute(
                "UPDATE runs SET status='completed',revision=%s,updated_at_ms=%s,"
                "terminal_event_id=%s WHERE harness_run_id=%s",
                (before.revision + 1, at, event_id, run.harness_run_id),
            )
        self.assertEqual(
            self.store.load_run(run.harness_run_id).status.value, "completed"
        )
        # This is a Doctor semantic qualification: structural history alone
        # is not a certified normal terminal with old pending Provider effects.
        with self.assertRaises(HarnessJournalCorruption):
            self.store.doctor()

    def test_unqualified_unknown_fault_cannot_bypass_pg_terminal_guard(self) -> None:
        """A raw Event with a hand-written stopCode cannot spoof a qualified
        immutable UNKNOWN fault receipt to bypass normal Finalization.
        """
        from ordivon_harness.store_errors import HarnessTerminalConflict

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:spoofed-unknown",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:spoofed-unknown",
            tool_call_id="tool-call:spoofed-unknown",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"tool": "spoofed-unknown"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"path": "README.md"}),
            client_request_id="request:spoofed-unknown",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        current = self.store.load_run(run.harness_run_id)
        now = current.updated_at_ms + 1
        lease = self.store.acquire_run_lease(
            run.harness_run_id,
            owner_id="worker:forged-unknown",
            ttl_ms=10_000, now_ms=now,
        )
        with self.assertRaises(HarnessTerminalConflict):
            self.store.append_events(
                harness_run_id=run.harness_run_id,
                events=(HarnessEventWrite(
                    event_id="event:unqualified-unknown-fault",
                    event_kind="harness.run-stopped",
                    data={"stopCode": "provider_state_unknown"},
                    recorded_at_ms=now + 1,
                ),),
                expected_revision=lease.run_revision,
                lease=lease,
                lease_checked_at_ms=now,
            )
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, current.revision)
        self.assertTrue(self.store.release_run_lease(lease))

    def test_finalization_detects_pending_tool_across_pg_reopen_and_settlement(self) -> None:
        """A persisted Intent is a consumer even with no active Runtime Job."""
        from ordivon_harness.ordivon.continuity_guards import (
            inspect_all_unsettled_effect_sources,
        )

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:finalization-001",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:finalization-001",
            tool_call_id="tool-call:finalization-001",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "finalization-001"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:finalization-001",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            replayed = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            provider_ids, tool_ids = inspect_all_unsettled_effect_sources(
                reopened.list_run_events(run.harness_run_id),
                store=reopened,
                harness_run_id=run.harness_run_id,
                binding=replayed.binding,
                allow_tool_content=run.privacy.allow_tool_content,
                provider_record_reader=replayed._load_provider_from_event,
            )
            self.assertEqual(provider_ids, ())
            self.assertEqual(tool_ids, (intent.digest,))
        observation = {
            "schemaVersion": 1,
            "kind": "pg.test-observation",
            "status": "observed",
        }
        clock.advance()
        receipt = HarnessToolStepReceipt(
            receipt_id="harness-tool-step-receipt:finalization-001",
            intent_digest=intent.digest, harness_run_id=run.harness_run_id,
            tool_call_id=intent.tool_call_id,
            status=HarnessToolStepStatus.OBSERVED,
            runtime_job_ref="runtime-job:finalization-001",
            observation_digest=canonical_digest(observation),
            reconciled=False, created_at_ms=clock(),
        )
        continuity.record_tool_step_receipt(receipt, observation)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            provider_ids, tool_ids = inspect_all_unsettled_effect_sources(
                reopened.list_run_events(run.harness_run_id),
                store=reopened,
                harness_run_id=run.harness_run_id,
                binding=continuity.binding,
                allow_tool_content=run.privacy.allow_tool_content,
                provider_record_reader=continuity._load_provider_from_event,
            )
            self.assertEqual(provider_ids, ())
            self.assertEqual(tool_ids, ())
