"""Real PostgreSQL Harness Store consumer and CAS equivalence tests.

Supply HARNESS_PG_TEST_DSN pointing to an isolated test database.  These tests
create and drop only uniquely named schemas; they never modify Host/Runtime
schemas or rely on an SQLite fallback.
"""
from __future__ import annotations

from dataclasses import replace
import os

from anc_canonical import canonical_digest
from ordivon_harness.agent_run import HarnessAgentRun

from ordivon_harness.postgres_store import PostgresHarnessStore
from ordivon_harness.protocol import (
    HarnessRecoveryConsequence, HarnessToolStepIntent, HarnessToolStepReceipt,
    HarnessToolStepStatus,
)
from ordivon_harness.ordivon.run_store_port import HarnessProviderCallRecoveryRequired, HarnessSuperseded
import tests.run_fixtures as tool_fixture
from ordivon_harness.store import (
    HarnessEventWrite,
)
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from tests.run_fixtures import (
    MutableClock, provider_contract as contract, provider_state as state, provider_failure, provider_result,
)
from tests.pg_test_support import PostgresHarnessStoreCase


class PostgresHarnessContinuityTests(PostgresHarnessStoreCase):
    def test_unresolved_tool_cannot_be_replaced_by_new_intent(self) -> None:
        """Original PG must not forget a pending or UNKNOWN physical Tool."""
        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        first = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-unsettled-first",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-unsettled-first",
            tool_call_id="tool-call:pg-unsettled-first",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "first"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-unsettled-first",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(first)
        second = replace(
            first,
            intent_id="harness-tool-step-intent:pg-unsettled-second",
            turn_id="turn:pg-unsettled-second",
            tool_call_id="tool-call:pg-unsettled-second",
            tool_call_digest=canonical_digest({"toolCall": "second"}),
            client_request_id="request:pg-unsettled-second",
            created_at_ms=clock(),
        )
        with self.assertRaisesRegex(HarnessSuperseded, "unresolved Tool"):
            continuity.prepare_tool_step(second)
        observation = {
            "schemaVersion": 1, "kind": "pg.test-observation", "status": "unknown"
        }
        clock.advance()
        unknown = HarnessToolStepReceipt(
            receipt_id="harness-tool-step-receipt:pg-unsettled-unknown",
            intent_digest=first.digest, harness_run_id=run.harness_run_id,
            tool_call_id=first.tool_call_id,
            status=HarnessToolStepStatus.UNKNOWN,
            runtime_job_ref="runtime-job:pg-unsettled",
            observation_digest=canonical_digest(observation),
            reconciled=False, created_at_ms=clock(),
        )
        continuity.record_tool_step_receipt(unknown, observation)
        unknown_source = continuity.inspect_unsettled_tool_sources()
        self.assertEqual(unknown_source["sourceStanding"], "blocked")
        self.assertEqual(len(unknown_source["unsettledIntents"]), 1)
        self.assertEqual(
            unknown_source["unsettledIntents"][0]["lastRecordedStatus"],
            HarnessToolStepStatus.UNKNOWN.value,
        )
        # This is only the Job identity claimed in the Harness Journal.
        # The natural Runtime Owner must independently verify physical Job truth.
        self.assertEqual(
            unknown_source["unsettledIntents"][0]["sourceOwnerJobRef"],
            unknown.runtime_job_ref,
        )
        self.assertFalse(unknown_source["safeToDispatch"])
        with self.assertRaisesRegex(HarnessSuperseded, "unresolved Tool"):
            continuity.prepare_tool_step(second)
        observed = {
            "schemaVersion": 1, "kind": "pg.test-observation", "status": "observed"
        }
        clock.advance()
        successor = replace(
            unknown,
            receipt_id="harness-tool-step-receipt:pg-unsettled-reconciled",
            status=HarnessToolStepStatus.OBSERVED,
            observation_digest=canonical_digest(observed),
            reconciled=True,
            previous_receipt_digest=unknown.digest,
            created_at_ms=clock(),
        )
        continuity.record_tool_step_receipt(successor, observed)
        settled_source = continuity.inspect_unsettled_tool_sources()
        self.assertEqual(settled_source["sourceStanding"], "no-pending-tool-intent")
        self.assertEqual(settled_source["unsettledIntents"], [])
        self.assertFalse(settled_source["safeToDispatch"])
        continuity.prepare_tool_step(second)

        # A physical no-future-spawn ACK cannot enumerate ONLY unsettled Tool
        # heads. The already-observed first Intent is still an issuer-issued
        # identity, and the second prepared Intent has no receipt yet.
        unsettled = continuity.inspect_unsettled_tool_sources()
        self.assertEqual(
            [row["clientRequestId"] for row in unsettled["unsettledIntents"]],
            [second.client_request_id],
        )
        issued = continuity.inspect_issued_tool_sources()
        self.assertEqual(issued["originalRunIssuedCount"], 2)
        self.assertEqual(issued["kind"], "ordivon.harness-issued-tool-sources")
        self.assertEqual(issued["noFutureSpawnAckStanding"], "unknown")
        self.assertFalse(issued["safeToAcknowledgeNoFutureSpawn"])
        self.assertFalse(issued["safeToDispatch"])
        self.assertEqual(
            {row["clientRequestId"] for row in issued["issuedIntents"]},
            {first.client_request_id, second.client_request_id},
        )
        first_source = next(
            row for row in issued["issuedIntents"]
            if row["clientRequestId"] == first.client_request_id
        )
        self.assertEqual(first_source["lastRecordedStatus"], "observed")
        self.assertEqual(first_source["sourceOwnerJobRef"], unknown.runtime_job_ref)
        self.assertEqual(
            next(
                row for row in issued["issuedIntents"]
                if row["clientRequestId"] == second.client_request_id
            )["lastRecordedStatus"],
            None,
        )
        self.assertEqual(continuity.load_current_tool_step().intent, second)

        # Verify the real supported HarnessAgentRun API from a second PG
        # connection, not only an internal EventSourcedRunContinuity object.
        from types import SimpleNamespace
        from ordivon_harness.agent_run import structured_completion_contract_digest

        public_run = HarnessAgentRun.open(
            self.dsn,
            self.schema,
            run.harness_run_id,
            adapter_factory=lambda c: SimpleNamespace(
                adapter_id=c.adapter_id,
                model_id=c.requested_model_id,
                structured_completion_contract_digest=structured_completion_contract_digest(
                    c.completion_contract
                ),
            ),
            tool_bridge=SimpleNamespace(
                catalog_digest=run.tool_catalog_digest,
                grant_digest=run.tool_grant_digest,
            ),
        )
        public_source = public_run.inspect_issued_tool_sources()
        self.assertEqual(public_source["issuedIntents"], issued["issuedIntents"])
        self.assertFalse(public_source["safeToAcknowledgeNoFutureSpawn"])

    def test_issued_epoch_rejects_reused_runtime_client_request_id(self) -> None:
        """A second prepared Intent cannot reuse the first Runtime Job key."""
        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        first = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:duplicate-epoch-a",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:duplicate-epoch-a",
            tool_call_id="tool-call:duplicate-epoch-a",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"call": "a"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"path": "first"}),
            client_request_id="request:duplicate-runtime-epoch",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(first)
        observed = {
            "schemaVersion": 1,
            "kind": "pg.test-observation",
            "status": "observed",
        }
        clock.advance()
        receipt = HarnessToolStepReceipt(
            receipt_id="harness-tool-step-receipt:duplicate-epoch-observed",
            intent_digest=first.digest,
            harness_run_id=run.harness_run_id,
            tool_call_id=first.tool_call_id,
            status=HarnessToolStepStatus.OBSERVED,
            runtime_job_ref="runtime-job:duplicate-epoch",
            observation_digest=canonical_digest(observed),
            reconciled=False,
            created_at_ms=clock(),
        )
        continuity.record_tool_step_receipt(receipt, observed)
        second = replace(
            first,
            intent_id="harness-tool-step-intent:duplicate-epoch-b",
            turn_id="turn:duplicate-epoch-b",
            tool_call_id="tool-call:duplicate-epoch-b",
            tool_call_digest=canonical_digest({"call": "b"}),
            runtime_arguments_digest=canonical_digest({"path": "second"}),
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(second)
        self.assertEqual(
            continuity.inspect_unsettled_tool_sources()["unsettledIntents"][0]["clientRequestId"],
            second.client_request_id,
        )
        with self.assertRaisesRegex(ValueError, "reuse a clientRequestId"):
            continuity.inspect_issued_tool_sources()

    def test_native_provider_claim_replays_original_record_without_fallback(self):
        from unittest.mock import patch
        from ordivon_harness.store_errors import HarnessStoreError

        binary = os.environ.get("HARNESS_NATIVE_STATUS_TEST_BIN")
        if binary is None:
            self.skipTest("isolated native Status executable not configured")
        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        original = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        original.bind_state(state())
        args = dict(
            source=original.assignment_provider_source(),
            turn_id="turn:native-provider-replay",
            turn_sequence=1,
            request_digest=canonical_digest({"provider": "native-claim"}),
            provider_request_digest=canonical_digest({"provider": "native-wire"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:native-provider-replay",
            ttl_ms=10_000,
        )
        claimed = original.claim_provider_call(**args)
        revision = self.store.load_run(run.harness_run_id).revision
        with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_PROVIDER_BIN": "/nonexistent/status"}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as selected:
                replay = EventSourcedRunContinuity.open(selected, run.harness_run_id, clock_ms=clock)
                replay.bind_state(state())
                with self.assertRaisesRegex(HarnessStoreError, "native Provider decision unavailable"):
                    replay.claim_provider_call(**args)
        with patch.dict(os.environ, {"ORDIVON_HARNESS_NATIVE_PROVIDER_BIN": binary}):
            with PostgresHarnessStore(self.dsn, schema=self.schema) as selected:
                replay = EventSourcedRunContinuity.open(selected, run.harness_run_id, clock_ms=clock)
                replay.bind_state(state())
                self.assertEqual(replay.claim_provider_call(**args).record.digest, claimed.record.digest)
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, revision)

    def test_pending_provider_cannot_admit_new_tool_physical_intent(self) -> None:
        """A Provider CLAIMED/UNKNOWN is an unresolved source effect, even
        when no Tool event exists yet. Model and Tool effects cannot cross
        each other while original PG cannot certify the Provider outcome.
        """
        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        claimed = continuity.claim_provider_call(
            source=continuity.assignment_provider_source(),
            turn_id="turn:pg-unsettled-provider",
            turn_sequence=1,
            request_digest=canonical_digest({"provider": "claim"}),
            provider_request_digest=canonical_digest({"provider": "wire"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:pg-unsettled-provider",
            ttl_ms=10_000,
        )
        self.assertEqual(claimed.record.status.value, "claimed")
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-while-provider-unsettled",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-while-provider-unsettled",
            tool_call_id="tool-call:pg-while-provider-unsettled",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "while-provider-unsettled"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-while-provider-unsettled",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        revision = self.store.load_run(run.harness_run_id).revision
        with self.assertRaisesRegex(HarnessSuperseded, "unresolved Provider"):
            continuity.prepare_tool_step(intent)
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, revision)
        dispatching = continuity.mark_provider_call_dispatching(claimed)
        self.assertEqual(dispatching.record.status.value, "dispatching")
        revision = self.store.load_run(run.harness_run_id).revision
        with self.assertRaisesRegex(HarnessSuperseded, "unresolved Provider"):
            continuity.prepare_tool_step(intent)
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, revision)
        ambiguous = provider_failure(
            dispatching.record.provider_call_id,
            dispatching.record.request_digest,
            dispatching.record.provider_request_digest,
            safety="dispatch_ambiguous",
            suffix="pg-provider-before-tool",
        )
        unknown = continuity.fail_provider_call(dispatching, failure=ambiguous)
        self.assertEqual(unknown.record.status.value, "unknown")
        revision = self.store.load_run(run.harness_run_id).revision
        with self.assertRaisesRegex(HarnessSuperseded, "unresolved Provider"):
            continuity.prepare_tool_step(intent)
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, revision)

    def test_settled_provider_does_not_block_normal_tool_admission(self) -> None:
        """A complete Provider is not an unresolved effect; no overblocking."""
        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        claimed = continuity.claim_provider_call(
            source=continuity.assignment_provider_source(),
            turn_id="turn:pg-provider-completed",
            turn_sequence=1,
            request_digest=canonical_digest({"provider": "complete"}),
            provider_request_digest=canonical_digest({"provider": "wire-complete"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:pg-provider-completed",
            ttl_ms=10_000,
        )
        dispatching = continuity.mark_provider_call_dispatching(claimed)
        completed = continuity.complete_provider_call(
            dispatching, provider_result("pg-normal-before-tool")
        )
        self.assertEqual(completed.record.status.value, "completed")
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-after-provider-completed",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-after-provider-completed",
            tool_call_id="tool-call:pg-after-provider-completed",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "after-provider-completed"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-after-provider-completed",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        continuity.prepare_tool_step(intent)
        self.assertEqual(continuity.load_current_tool_step().intent.digest, intent.digest)

    def test_pending_tool_cannot_admit_new_provider_claim(self) -> None:
        """Provider may not dispatch while an older Tool effect is pending."""
        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        continuity = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        continuity.bind_state(state())
        binding = continuity.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:pg-pending-before-provider",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:pg-pending-before-provider",
            tool_call_id="tool-call:pg-pending-before-provider",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "pending-before-provider"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:pg-pending-before-provider",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        pending_snapshot = continuity.prepare_tool_step(intent)
        revision = self.store.load_run(run.harness_run_id).revision
        with self.assertRaisesRegex(
            HarnessProviderCallRecoveryRequired, "unresolved Tool"
        ):
            continuity.claim_provider_call(
                source=continuity.snapshot_provider_source(pending_snapshot),
                turn_id="turn:pg-after-pending-tool",
                turn_sequence=1,
                request_digest=canonical_digest({"request": "after-tool"}),
                provider_request_digest=canonical_digest({"wire": "after-tool"}),
                adapter_id=run.adapter_id,
                requested_model_id=run.requested_model_id,
                holder_id="holder:pg-after-pending-tool",
                ttl_ms=10_000,
            )
        self.assertEqual(self.store.load_run(run.harness_run_id).revision, revision)
        # A real settled original Tool permits the same legitimate Snapshot
        # Provider source; the guard must not turn safe recovery into deadlock.
        observation = {"schemaVersion": 1, "kind": "pg.after-tool", "status": "observed"}
        settled = HarnessToolStepReceipt(
            receipt_id="harness-tool-step-receipt:pg-pending-before-provider-observed",
            intent_digest=intent.digest,
            harness_run_id=run.harness_run_id,
            tool_call_id=intent.tool_call_id,
            status=HarnessToolStepStatus.OBSERVED,
            runtime_job_ref="runtime-job:pg-pending-before-provider-observed",
            observation_digest=canonical_digest(observation),
            reconciled=False,
            created_at_ms=clock(),
        )
        continuity.record_tool_step_receipt(settled, observation)
        claimed = continuity.claim_provider_call(
            source=continuity.snapshot_provider_source(pending_snapshot),
            turn_id="turn:pg-after-pending-tool",
            turn_sequence=1,
            request_digest=canonical_digest({"request": "after-tool"}),
            provider_request_digest=canonical_digest({"wire": "after-tool"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:pg-after-pending-tool",
            ttl_ms=10_000,
        )
        self.assertEqual(claimed.record.status.value, "claimed")

    def test_legacy_pending_tool_allows_exact_provider_readonly_replay(self) -> None:
        """Legacy Tool A pending + Provider B claimed: a read-only claim
        replay of the *same* B must not be blocked as a new physical effect.
        """
        from unittest.mock import patch

        run = contract()
        self.store.create_run(run)
        clock = MutableClock()
        legacy = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        legacy.bind_state(state())
        binding = legacy.binding
        intent = HarnessToolStepIntent(
            intent_id="harness-tool-step-intent:legacy-tool-before-provider",
            harness_run_id=run.harness_run_id,
            assignment_id=binding.assignment_id,
            assignment_generation=binding.assignment_generation,
            assignment_digest=binding.assignment_digest,
            turn_id="turn:legacy-tool-before-provider",
            tool_call_id="tool-call:legacy-tool-before-provider",
            tool_name="workspace.read",
            tool_call_digest=canonical_digest({"toolCall": "legacy-before-provider"}),
            runtime_operation="workspace.read",
            runtime_arguments_digest=canonical_digest({"relativePath": "README.md"}),
            client_request_id="request:legacy-before-provider",
            recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
            created_at_ms=clock(),
        )
        snapshot = legacy.prepare_tool_step(intent)
        claim_args = dict(
            source=legacy.snapshot_provider_source(snapshot),
            turn_id="turn:legacy-provider-after-tool",
            turn_sequence=1,
            request_digest=canonical_digest({"request": "legacy-provider-after-tool"}),
            provider_request_digest=canonical_digest({"wire": "legacy-provider-after-tool"}),
            adapter_id=run.adapter_id,
            requested_model_id=run.requested_model_id,
            holder_id="holder:legacy-provider-after-tool",
            ttl_ms=10_000,
        )
        # Simulate only an old admission policy. The real original PostgreSQL
        # Writer persists the original B claim and A is still unreceipted.
        with patch(
            "ordivon_harness.ordivon.run_continuity.inspect_all_unsettled_effect_sources",
            return_value=((), ()),
        ):
            claimed = legacy.claim_provider_call(**claim_args)
        self.assertEqual(claimed.record.status.value, "claimed")
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            resumed = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            resumed.bind_state(state())
            revision = reopened.load_run(run.harness_run_id).revision
            replay = resumed.claim_provider_call(**claim_args)
            self.assertEqual(replay.record.digest, claimed.record.digest)
            self.assertEqual(reopened.load_run(run.harness_run_id).revision, revision)

    def test_legacy_hidden_pending_tool_still_blocks_next_prepare(self) -> None:
        """Old PG Journal: A prepared, B observed, A remains unresolved.

        Simulate the removed legacy admission guard only while preparing B.
        The actual PG writes and receipts still use the normal Store/Writer.
        A modern reopened consumer must not treat the latest B as global truth.
        """
        from unittest.mock import patch
        from ordivon_harness.ordivon.continuity_guards import (
            inspect_all_unsettled_effect_sources,
        )

        run = tool_fixture.private_tool_contract()
        self.store.create_run(run)
        clock = MutableClock()
        legacy = EventSourcedRunContinuity(self.store, run, clock_ms=clock)
        legacy.bind_state(state())
        binding = legacy.binding

        def intent_for(label: str) -> HarnessToolStepIntent:
            return HarnessToolStepIntent(
                intent_id=f"harness-tool-step-intent:legacy-{label}",
                harness_run_id=run.harness_run_id,
                assignment_id=binding.assignment_id,
                assignment_generation=binding.assignment_generation,
                assignment_digest=binding.assignment_digest,
                turn_id=f"turn:legacy-{label}",
                tool_call_id=f"tool-call:legacy-{label}",
                tool_name="workspace.read",
                tool_call_digest=canonical_digest({"legacyToolCall": label}),
                runtime_operation="workspace.read",
                runtime_arguments_digest=canonical_digest({"relativePath": label}),
                client_request_id=f"request:legacy-{label}",
                recovery_consequence=HarnessRecoveryConsequence.OBSERVATION_ONLY,
                created_at_ms=clock(),
            )

        first = intent_for("A")
        second = intent_for("B")
        third = intent_for("C")
        legacy.prepare_tool_step(first)
        # Legacy admission allowed B despite unresolved A. The real original
        # PostgreSQL Journal persists both effects, including B's receipt.
        with (
            patch.object(legacy, "load_current_tool_step", side_effect=KeyError),
            patch(
                "ordivon_harness.ordivon.run_continuity.inspect_all_unsettled_effect_sources",
                return_value=((), ()),
            ),
        ):
            legacy.prepare_tool_step(second)
        observation = {"schemaVersion": 1, "kind": "pg.legacy-observation", "status": "observed"}
        receipt = HarnessToolStepReceipt(
            receipt_id="harness-tool-step-receipt:legacy-B",
            intent_digest=second.digest,
            harness_run_id=run.harness_run_id,
            tool_call_id=second.tool_call_id,
            status=HarnessToolStepStatus.OBSERVED,
            runtime_job_ref="runtime-job:legacy-B",
            observation_digest=canonical_digest(observation),
            reconciled=False,
            created_at_ms=clock(),
        )
        legacy.record_tool_step_receipt(receipt, observation)
        with PostgresHarnessStore(self.dsn, schema=self.schema) as reopened:
            current = EventSourcedRunContinuity.open(
                reopened, run.harness_run_id, clock_ms=clock
            )
            self.assertEqual(
                current.load_current_tool_step().receipt.status,
                HarnessToolStepStatus.OBSERVED,
            )
            _, unsettled = inspect_all_unsettled_effect_sources(
                reopened.list_run_events(run.harness_run_id),
                store=reopened,
                harness_run_id=run.harness_run_id,
                binding=current.binding,
                allow_tool_content=run.privacy.allow_tool_content,
                provider_record_reader=current._load_provider_from_event,
            )
            self.assertEqual(unsettled, (first.digest,))
            recovery = current.inspect_unsettled_tool_sources()
            self.assertEqual(recovery["sourceStanding"], "blocked")
            self.assertEqual(recovery["runtimeOwnerProofStanding"], "unknown")
            self.assertFalse(recovery["safeToDispatch"])
            self.assertEqual(recovery["runtimeClaimReleaseStanding"], "unknown")
            self.assertEqual(recovery["contractDigest"], run.digest)
            self.assertEqual(recovery["toolGrantDigest"], run.tool_grant_digest)
            self.assertEqual(len(recovery["unsettledIntents"]), 1)
            source = recovery["unsettledIntents"][0]
            self.assertEqual(source["intentDigest"], first.digest)
            self.assertEqual(source["clientRequestId"], first.client_request_id)
            self.assertEqual(source["toolCallId"], first.tool_call_id)
            self.assertEqual(source["runtimeOperation"], first.runtime_operation)
            self.assertEqual(source["runtimeArgumentsDigest"], first.runtime_arguments_digest)
            self.assertIsNone(source["lastRecordedStatus"])
            self.assertIsNone(source["sourceOwnerJobRef"])
            self.assertNotIn("relativePath", str(recovery))
            self.assertNotIn("originalRequest", str(recovery))
            self.assertEqual(recovery["runRevision"], reopened.load_run(run.harness_run_id).revision)
            revision = reopened.load_run(run.harness_run_id).revision
            current.bind_state(state())
            with self.assertRaisesRegex(HarnessSuperseded, "unresolved Tool"):
                current.prepare_tool_step(third)
            self.assertEqual(reopened.load_run(run.harness_run_id).revision, revision)
            # Old Tool A remains unresolved even after Tool B is OBSERVED.
            # The terminal guard scans ALL historical effects, not only B.
            from ordivon_harness.store_errors import HarnessTerminalConflict

            now = reopened.load_run(run.harness_run_id).updated_at_ms + 1
            lease = reopened.acquire_run_lease(
                run.harness_run_id,
                owner_id="worker:legacy-old-A-normal-terminal",
                ttl_ms=10_000,
                now_ms=now,
            )
            with self.assertRaises(HarnessTerminalConflict):
                reopened.append_events(
                    harness_run_id=run.harness_run_id,
                    events=(HarnessEventWrite(
                        event_id="event:legacy-old-A-must-block-normal-terminal",
                        event_kind="harness.run-completed",
                        data={"stopCode": "candidate_completed"},
                        recorded_at_ms=now + 1,
                    ),),
                    expected_revision=lease.run_revision,
                    lease=lease,
                    lease_checked_at_ms=now,
                )
            self.assertEqual(reopened.load_run(run.harness_run_id).revision, revision)
            self.assertFalse(reopened.load_run(run.harness_run_id).status.terminal)
            self.assertTrue(reopened.release_run_lease(lease))
