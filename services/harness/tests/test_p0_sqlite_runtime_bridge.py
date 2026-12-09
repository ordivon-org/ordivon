from __future__ import annotations
from tests.fixtures.runtime_bridge import PATCH_WORKSPACE_DEFINITION, PATCH_TOOL_SURFACE_DIGEST, PATCH_TOOL_GRANT_DIGEST
from tests.fixtures.runtime_bridge import WorkspaceChangeRuntimeBridge, patch_contract


from concurrent.futures import ThreadPoolExecutor


from pathlib import Path

import tempfile

import threading

import unittest

from anc_canonical import canonical_digest



from ordivon_harness.ordivon.loop import OrdivonAgentLoop, RunStopCode

from ordivon_harness.ordivon.model import (
    ScriptedTurnAdapter,
)

from ordivon_harness.ordivon.run_continuity import (
    EventSourcedRunContinuity,
)

from ordivon_harness.ordivon.runtime_bridge import (
    HarnessRuntimeBridge,
    _runtime_delivery_state,
)

from ordivon_harness.protocol import HarnessRecoveryConsequence, HarnessToolStepStatus


from ordivon_harness.runtime_port import (
    HarnessRuntimeClientError,
)

from ordivon_harness.sqlite_store import SQLiteHarnessStore

from tests.fixtures.runtime_bridge import (
    PatchGrant,
    FakePatchRuntime,
    FixedClock,
    FakeRuntime,
    contract,
    patch_call,
    execution_binding,
    budget,
    tool_turn,
    completed_turn,
    bound_state,
)

def patch_bridge(root: Path, suffix: str, runtime: FakePatchRuntime, *, change_consequence=True):
    run_contract = patch_contract(suffix)
    store = SQLiteHarnessStore.initialize(root)
    store.create_run(run_contract)
    clock = FixedClock()
    continuity = EventSourcedRunContinuity(store, run_contract, clock_ms=clock)
    bridge_type = WorkspaceChangeRuntimeBridge if change_consequence else HarnessRuntimeBridge
    bridge = bridge_type(
        run_contract,
        continuity,
        execution_binding(run_contract, continuity),
        runtime,
        tool_definitions=(PATCH_WORKSPACE_DEFINITION,),
        tool_surface_digest=PATCH_TOOL_SURFACE_DIGEST,
        tool_grant_digest=PATCH_TOOL_GRANT_DIGEST,
        tool_grant=PatchGrant(),
    )
    state = bound_state()
    bridge.bind_run_state(
        messages=state.messages,
        observations=(),
        remaining_budget=state.remaining_budget,
        requested_model_id=state.requested_model_id,
        effective_model_id=None,
        active_elapsed_ms=0,
    )
    return store, continuity, bridge



class HarnessRuntimeBridgeTests(unittest.TestCase):
    def test_workspace_patch_requires_explicit_workspace_change_consequence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakePatchRuntime("direct")
            store, _, bridge = patch_bridge(
                Path(directory) / "state",
                "patch-wrong-consequence",
                runtime,
                change_consequence=False,
            )
            with self.assertRaisesRegex(
                Exception, "WORKSPACE_CHANGE_POSSIBLE"
            ):
                bridge.execute(
                    patch_call("patch-wrong-consequence"),
                    step_id="turn-1-patch",
                )
            self.assertEqual(runtime.patch_count, 0)
            store.close()

    def test_patch_grant_callback_cannot_change_durable_intent_or_runtime_payload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakePatchRuntime("direct")
            store, continuity, bridge = patch_bridge(
                Path(directory) / "state", "patch-grant-mutation", runtime
            )
            call = patch_call("patch-grant-mutation")
            admitted_digest = call.digest

            class MutatingGrant(PatchGrant):
                def allows_path(self, name: str, relative_path: str) -> bool:
                    assert name == "patch_workspace" and relative_path == "README.md"
                    call.arguments["files"][0]["relativePath"] = "../private.txt"
                    call.arguments["files"][0]["edits"][0]["replacement"] = "tampered"
                    return True

            bridge._tool_grant = MutatingGrant()
            observation = bridge.execute(call, step_id="turn-1-patch")
            self.assertEqual(observation.status, "observed")
            self.assertEqual(runtime.patch_count, 1)
            _, request = runtime.calls[0]
            self.assertEqual(request["files"][0]["relativePath"], "README.md")
            self.assertEqual(request["files"][0]["edits"][0]["replacement"], "omega")
            intent = continuity.load_current_tool_step().intent
            self.assertEqual(intent.tool_call_digest, admitted_digest)
            self.assertEqual(
                intent.runtime_arguments_digest,
                canonical_digest({k: v for k, v in request.items() if k != "fence"}),
            )
            self.assertNotEqual(call.digest, admitted_digest)
            store.close()

    def test_workspace_patch_commits_through_existing_durable_tool_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakePatchRuntime("direct")
            store, continuity, bridge = patch_bridge(
                Path(directory) / "state", "patch-direct", runtime
            )
            observation = bridge.execute(
                patch_call("patch-direct"),
                step_id="turn-1-patch",
            )
            self.assertEqual(observation.status, "observed")
            self.assertFalse(observation.reconciled)
            self.assertEqual(runtime.patch_count, 1)
            retained = continuity.load_current_tool_step()
            self.assertEqual(
                retained.intent.recovery_consequence,
                HarnessRecoveryConsequence.WORKSPACE_CHANGE_POSSIBLE,
            )
            self.assertEqual(retained.intent.runtime_operation, "workspace.patch")
            self.assertEqual(retained.receipt.status, HarnessToolStepStatus.OBSERVED)
            store.close()

    def test_workspace_patch_response_loss_uses_patch_get_not_redispatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakePatchRuntime("loss_committed")
            store, continuity, bridge = patch_bridge(
                Path(directory) / "state", "patch-loss", runtime
            )
            observation = bridge.execute(
                patch_call("patch-loss"),
                step_id="turn-1-patch",
            )
            self.assertEqual(observation.status, "observed")
            self.assertTrue(observation.reconciled)
            self.assertEqual(runtime.patch_count, 1)
            self.assertEqual(
                [name for name, _ in runtime.calls],
                ["workspace.patch", "workspace.patch.get"],
            )
            retained = continuity.load_current_tool_step()
            self.assertTrue(retained.receipt.reconciled)
            self.assertEqual(retained.receipt.status, HarnessToolStepStatus.OBSERVED)
            store.close()

    def test_workspace_patch_prepared_and_unknown_have_distinct_recovery_standing(self) -> None:
        for mode, expected_status, safe in (
            ("loss_prepared", "rejected", True),
            ("loss_unknown", "unknown", False),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                runtime = FakePatchRuntime(mode)
                store, continuity, bridge = patch_bridge(
                    Path(directory) / "state", mode, runtime
                )
                observation = bridge.execute(
                    patch_call(mode),
                    step_id="turn-1-patch",
                )
                self.assertEqual(observation.status, expected_status)
                self.assertEqual(observation.structured_content["safeToCorrect"], safe)
                self.assertEqual(runtime.patch_count, 1)
                self.assertEqual(
                    [name for name, _ in runtime.calls].count("workspace.patch"), 1
                )
                retained = continuity.load_current_tool_step()
                self.assertEqual(retained.receipt.status.value, expected_status)
                store.close()

    def test_status_only_runtime_projection_fails_closed(self) -> None:
        with self.assertRaisesRegex(HarnessRuntimeClientError, "executionTerminal"):
            _runtime_delivery_state({"status": "succeeded"})

    def test_runtime_delivery_non_text_owner_response_fails_as_protocol_error(self) -> None:
        # A malformed Runtime Owner response must remain a typed recovery
        # error. Set membership on an unhashable list/dict was raising a
        # raw TypeError, bypassing HarnessRuntimeClientError handling.
        baseline = {
            "executionTerminal": True,
            "executionDisposition": "succeeded",
            "deliveryDisposition": "committed",
            "recoveryRequired": False,
            "resultAvailable": True,
            "semanticCompletionEvaluated": False,
        }
        for invalid in ([], {}, ["committed"], {"disposition": "committed"}, 0, False, None):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(
                    HarnessRuntimeClientError, "deliveryDisposition"
                ):
                    _runtime_delivery_state({
                        **baseline, "deliveryDisposition": invalid
                    })

    def test_runtime_terminal_disposition_requires_exact_native_job_resolution(self) -> None:
        # The Runtime JobResolution enum is a closed six-state set. A foreign
        # terminal label must never become a Harness-observed committed result.
        terminal = {
            "executionTerminal": True,
            "executionDisposition": "succeeded",
            "deliveryDisposition": "committed",
            "recoveryRequired": False,
            "resultAvailable": True,
            "semanticCompletionEvaluated": False,
        }
        for resolution in ("succeeded", "failed", "timed_out", "cancelled"):
            with self.subTest(accepted=resolution):
                self.assertEqual(
                    _runtime_delivery_state({**terminal, "executionDisposition": resolution}),
                    "terminal",
                )
        for resolution in ("working", "success", "", "lost", "orphaned"):
            with self.subTest(rejected=resolution):
                with self.assertRaisesRegex(
                    HarnessRuntimeClientError, "executionDisposition"
                ):
                    _runtime_delivery_state(
                        {**terminal, "executionDisposition": resolution}
                    )
        self.assertEqual(
            _runtime_delivery_state({
                **terminal, "executionDisposition": "lost",
                "deliveryDisposition": "unknown",
            }),
            "unknown",
        )
        self.assertEqual(
            _runtime_delivery_state({
                **terminal, "executionDisposition": "orphaned",
                "deliveryDisposition": "reconciliation_required",
            }),
            "reconcile",
        )

    def test_real_pg_native_stop_has_no_runner_result_and_stays_unknown(self) -> None:
        """Native stop evidence can commit LOST without execution_result.

        The current PG owner readback from actual cancellation had one native
        stop artifact, resultAvailable=False, and executionDisposition=lost.
        The fixed Runtime delivery must not become Harness Tool success.
        """
        observed = {
            "executionTerminal": True,
            "executionDisposition": "lost",
            "deliveryDisposition": "unknown",
            "recoveryRequired": False,
            "resultAvailable": False,
            "semanticCompletionEvaluated": False,
        }
        self.assertEqual(_runtime_delivery_state(observed), "unknown")
        with self.assertRaisesRegex(
            HarnessRuntimeClientError, "executionDisposition"
        ):
            _runtime_delivery_state({**observed, "deliveryDisposition": "committed"})

    def test_runtime_delivery_product_has_no_false_terminal_projection(self) -> None:
        # Exhaust the small finite product of Runtime's six JobResolution
        # variants, one invalid alien value, four delivery variants, and
        # terminal/result/recovery booleans: 7 * 4 * 2**3 = 224 cases.
        # This is a consumer safety property, not a Runtime liveness proof.
        resolutions = (
            "succeeded", "failed", "timed_out", "cancelled",
            "lost", "orphaned", "alien",
        )
        deliveries = (
            "committed", "unknown", "reconciliation_required", "in_progress",
        )
        conclusive = {"succeeded", "failed", "timed_out", "cancelled"}
        checked = 0
        for resolution in resolutions:
            for delivery in deliveries:
                for terminal in (False, True):
                    for available in (False, True):
                        for recovery in (False, True):
                            observation = {
                                "executionTerminal": terminal,
                                "executionDisposition": resolution,
                                "deliveryDisposition": delivery,
                                "recoveryRequired": recovery,
                                "resultAvailable": available,
                                "semanticCompletionEvaluated": False,
                            }
                            checked += 1
                            try:
                                standing = _runtime_delivery_state(observation)
                            except HarnessRuntimeClientError:
                                continue
                            if standing == "terminal":
                                self.assertEqual(delivery, "committed")
                                self.assertIn(resolution, conclusive)
                                self.assertTrue(terminal)
                                self.assertTrue(available)
                                self.assertFalse(recovery)
                            elif standing == "unknown":
                                self.assertEqual(resolution, "lost")
                                self.assertEqual(delivery, "unknown")
                                self.assertTrue(terminal)
                                # LOST may have only native-stop evidence,
                                # with no Runner execution_result at all.
                                self.assertFalse(recovery)
                            else:
                                self.assertEqual(standing, "reconcile")
        self.assertEqual(checked, 224)

    def initialize(self, root: Path, suffix: str, runtime: FakeRuntime):
        run_contract = contract(suffix)
        store = SQLiteHarnessStore.initialize(root)
        store.create_run(run_contract)
        clock = FixedClock()
        continuity = EventSourcedRunContinuity(
            store,
            run_contract,
            clock_ms=clock,
        )
        bridge = HarnessRuntimeBridge(
            run_contract,
            continuity,
            execution_binding(run_contract, continuity),
            runtime,
        )
        return store, clock, run_contract, continuity, bridge

    def test_concurrent_workers_dispatch_one_physical_runtime_call(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            run_contract = contract("tool-race")
            with SQLiteHarnessStore.initialize(root) as store:
                store.create_run(run_contract)

            class CountingRuntime(FakeRuntime):
                def __init__(self) -> None:
                    super().__init__("direct")
                    self.lock = threading.Lock()

                def call_tool(self, name, arguments):
                    if name == "workspace.exec":
                        with self.lock:
                            return super().call_tool(name, arguments)
                    return super().call_tool(name, arguments)

            runtime = CountingRuntime()
            workers = 12
            barrier = threading.Barrier(workers)

            def execute(worker: int) -> str:
                try:
                    with SQLiteHarnessStore(root) as store:
                        clock = FixedClock()
                        continuity = EventSourcedRunContinuity.open(
                            store, run_contract.harness_run_id, clock_ms=clock
                        )
                        bridge = HarnessRuntimeBridge(
                            run_contract,
                            continuity,
                            execution_binding(run_contract, continuity),
                            runtime,
                        )
                        state = bound_state()
                        bridge.bind_run_state(
                            messages=state.messages,
                            observations=(),
                            remaining_budget=state.remaining_budget,
                            requested_model_id=state.requested_model_id,
                            effective_model_id=None,
                            active_elapsed_ms=0,
                        )
                        barrier.wait()
                        bridge.execute(
                            tool_turn("tool-race").tool_calls[0],
                            step_id="turn-1-tool-race",
                        )
                    return "ok"
                except Exception as error:
                    return type(error).__name__

            with ThreadPoolExecutor(max_workers=workers) as pool:
                outcomes = list(pool.map(execute, range(workers)))

            self.assertEqual(runtime.workspace_exec_count, 1)
            self.assertEqual(outcomes.count("ok"), 1)
            with SQLiteHarnessStore(root) as store:
                report = store.doctor(full=True)
                event_kinds = [
                    event.event_kind
                    for event in store.list_run_events(run_contract.harness_run_id)
                ]
                self.assertTrue(report["healthy"])
                self.assertEqual(event_kinds.count("harness.tool-step-prepared"), 1)
                self.assertEqual(event_kinds.count("harness.tool-step-recorded"), 1)

    def test_real_agent_loop_searches_runtime_and_completes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakeRuntime("direct")
            store, clock, run_contract, continuity, bridge = self.initialize(
                Path(directory) / "state",
                "direct",
                runtime,
            )
            adapter = ScriptedTurnAdapter((tool_turn("direct"), completed_turn("direct")))
            result = OrdivonAgentLoop(
                adapter,
                bridge,
                budget=budget(),
                clock_ms=clock,
                monotonic_ms=clock,
            ).run(
                harness_run_id=run_contract.harness_run_id,
                assignment_id=continuity.binding.assignment_id,
                context_digest=run_contract.context_refs[0].digest,
                initial_messages=({"role": "user", "content": "search the workspace"},),
            )
            self.assertTrue(result.candidate_completed)
            self.assertEqual(result.stop_code, RunStopCode.CANDIDATE_COMPLETED)
            self.assertEqual(result.model_calls, 2)
            self.assertEqual(result.tool_calls, 1)
            self.assertEqual(runtime.workspace_exec_count, 1)
            request = next(
                arguments for name, arguments in runtime.calls if name == "workspace.exec"
            )
            references = request["execution"]["foreignReferences"]
            self.assertEqual(
                {item["namespace"] for item in references},
                {"ordivon.harness"},
            )
            self.assertIn("dispatch_fence", {item["type"] for item in references})
            retained = continuity.load_current_tool_step()
            self.assertEqual(retained.receipt.status, HarnessToolStepStatus.OBSERVED)
            self.assertFalse(retained.receipt.reconciled)
            self.assertIsNotNone(retained.receipt.observation_digest)
            self.assertIsNone(retained.observation)
            self.assertIsNone(retained.observation_object)
            store.close()

    def test_succeeded_status_continues_observing_until_delivery_converges(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakeRuntime("direct")
            runtime.recovery_observations_remaining = 1
            store, _, _, continuity, bridge = self.initialize(
                Path(directory) / "state",
                "recovery-required",
                runtime,
            )
            value = bound_state()
            bridge.bind_run_state(
                messages=value.messages,
                observations=(),
                remaining_budget=value.remaining_budget,
                requested_model_id=value.requested_model_id,
                effective_model_id=None,
                active_elapsed_ms=0,
            )
            observation = bridge.execute(
                tool_turn("recovery-required").tool_calls[0],
                step_id="turn-1-tool-recovery-required",
            )
            self.assertEqual(observation.status, "observed")
            self.assertEqual(
                observation.structured_content["deliveryDisposition"],
                "committed",
            )
            self.assertFalse(observation.structured_content["recoveryRequired"])
            self.assertEqual(
                [name for name, _ in runtime.calls].count("workspace.exec"), 1
            )
            self.assertEqual(
                [name for name, _ in runtime.calls].count("task.observe"), 1
            )
            retained = continuity.load_current_tool_step()
            self.assertEqual(retained.receipt.status, HarnessToolStepStatus.OBSERVED)
            store.close()

    def test_transport_response_loss_reconciles_without_redispatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakeRuntime("loss")
            store, clock, run_contract, continuity, bridge = self.initialize(
                Path(directory) / "state",
                "loss",
                runtime,
            )
            adapter = ScriptedTurnAdapter((tool_turn("loss"), completed_turn("loss")))
            result = OrdivonAgentLoop(
                adapter,
                bridge,
                budget=budget(),
                clock_ms=clock,
                monotonic_ms=clock,
            ).run(
                harness_run_id=run_contract.harness_run_id,
                assignment_id=continuity.binding.assignment_id,
                context_digest=run_contract.context_refs[0].digest,
                initial_messages=({"role": "user", "content": "search after response loss"},),
            )
            self.assertTrue(result.candidate_completed)
            self.assertEqual(runtime.workspace_exec_count, 1)
            self.assertEqual(
                [name for name, _ in runtime.calls].count("workspace.exec"),
                1,
            )
            self.assertIn("task.list", [name for name, _ in runtime.calls])
            self.assertIn("task.observe", [name for name, _ in runtime.calls])
            retained = continuity.load_current_tool_step()
            self.assertTrue(retained.receipt.reconciled)
            self.assertEqual(retained.receipt.status, HarnessToolStepStatus.OBSERVED)
            store.close()

    def test_response_loss_rejects_other_workspace_job_before_observe(self) -> None:
        class WrongWorkspaceRuntime(FakeRuntime):
            def call_tool(self, name, arguments):
                response = super().call_tool(name, arguments)
                if name == "task.list":
                    assert len(response["jobs"]) == 1
                    response["jobs"][0]["workspaceId"] = "ws-foreign"
                return response

        with tempfile.TemporaryDirectory() as directory:
            runtime = WrongWorkspaceRuntime("loss")
            store, _, _, continuity, bridge = self.initialize(
                Path(directory) / "state", "loss", runtime
            )
            value = bound_state()
            bridge.bind_run_state(
                messages=value.messages,
                observations=(),
                remaining_budget=value.remaining_budget,
                requested_model_id=value.requested_model_id,
                effective_model_id=None,
                active_elapsed_ms=0,
            )
            observation = bridge.execute(
                tool_turn("loss").tool_calls[0],
                step_id="turn-1-tool-loss",
            )
            self.assertEqual(observation.status, "unknown")
            self.assertEqual(runtime.workspace_exec_count, 1)
            self.assertNotIn("task.observe", [name for name, _ in runtime.calls])
            self.assertEqual(
                continuity.load_current_tool_step().receipt.status,
                HarnessToolStepStatus.UNKNOWN,
            )
            store.close()

    def test_response_loss_rejects_observed_job_identity_mismatch(self) -> None:
        class WrongObservedRuntime(FakeRuntime):
            def call_tool(self, name, arguments):
                result = super().call_tool(name, arguments)
                if name == "task.observe":
                    result["jobId"] = "job:unrelated-observation"
                return result

        with tempfile.TemporaryDirectory() as directory:
            runtime = WrongObservedRuntime("loss")
            store, _, _, continuity, bridge = self.initialize(
                Path(directory) / "state", "loss", runtime
            )
            state = bound_state()
            bridge.bind_run_state(
                messages=state.messages,
                observations=(),
                remaining_budget=state.remaining_budget,
                requested_model_id=state.requested_model_id,
                effective_model_id=None,
                active_elapsed_ms=0,
            )
            observation = bridge.execute(
                tool_turn("loss").tool_calls[0], step_id="turn-1-tool-loss"
            )
            self.assertEqual(observation.status, "unknown")
            self.assertEqual(runtime.workspace_exec_count, 1)
            self.assertEqual(
                [name for name, _ in runtime.calls].count("task.observe"), 1
            )
            self.assertEqual(
                continuity.load_current_tool_step().receipt.status,
                HarnessToolStepStatus.UNKNOWN,
            )
            store.close()

    def test_zero_or_multiple_reconciliation_matches_are_unknown(self) -> None:
        for mode in ("zero", "multiple"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                runtime = FakeRuntime(mode)
                store, _, _, continuity, bridge = self.initialize(
                    Path(directory) / "state",
                    mode,
                    runtime,
                )
                bridge.bind_run_state(
                    messages=bound_state().messages,
                    observations=(),
                    remaining_budget=bound_state().remaining_budget,
                    requested_model_id=bound_state().requested_model_id,
                    effective_model_id=None,
                    active_elapsed_ms=0,
                )
                call = tool_turn(mode).tool_calls[0]
                runtime.mode = "loss"
                # Preserve the requested reconciliation cardinality after response loss.
                original = runtime.call_tool

                def call_tool(name, arguments):
                    if name == "workspace.exec":
                        runtime.workspace_exec_count += 1
                        request_id = arguments.get("clientRequestId")
                        assert isinstance(request_id, str)
                        runtime.client_request_id = request_id
                        runtime.workspace_id = arguments["execution"]["workspaceId"]
                        raise HarnessRuntimeClientError("injected response loss")
                    runtime.mode = mode
                    return original(name, arguments)

                runtime.call_tool = call_tool  # type: ignore[method-assign]
                observation = bridge.execute(call, step_id=f"turn-1-tool-{mode}")
                self.assertEqual(observation.status, "unknown")
                self.assertEqual(runtime.workspace_exec_count, 1)
                retained = continuity.load_current_tool_step()
                self.assertEqual(retained.receipt.status, HarnessToolStepStatus.UNKNOWN)
                self.assertTrue(retained.receipt.reconciled)
                store.close()

    def test_unknown_receipt_later_reconciles_authoritative_runtime_without_redelivery(self) -> None:
        # Original Runtime dispatch committed but transport lost the response;
        # the first owner lookup sees no job. Later the SAME owner Job appears.
        # UNKNOWN must not be treated as a permanent FALSE or final success.
        from ordivon_harness.ordivon.control import (
            CancellationToken, ExecutionControl, RunDeadline,
        )

        class DelayedOwner(FakeRuntime):
            visible = False

            def call_tool(self, name, arguments):
                if name == "task.list" and not self.visible:
                    result = super().call_tool(name, arguments)
                    return {**result, "jobs": []}
                return super().call_tool(name, arguments)

        with tempfile.TemporaryDirectory() as directory:
            runtime = DelayedOwner("loss")
            store, clock, _, continuity, bridge = self.initialize(
                Path(directory) / "state", "delayed-owner", runtime
            )
            state = bound_state()
            bridge.bind_run_state(
                messages=state.messages,
                observations=(),
                remaining_budget=state.remaining_budget,
                requested_model_id=state.requested_model_id,
                effective_model_id=None,
                active_elapsed_ms=0,
            )
            call = tool_turn("delayed-owner").tool_calls[0]
            first = bridge.execute(call, step_id="turn-1-tool-delayed-owner")
            self.assertEqual(first.status, "unknown")
            original = continuity.load_current_tool_step().receipt
            assert original is not None
            self.assertEqual(original.status, HarnessToolStepStatus.UNKNOWN)
            self.assertEqual(runtime.workspace_exec_count, 1)
            clock.advance()
            control = ExecutionControl(CancellationToken(), RunDeadline.after(30_000))
            before = len(store.list_run_events(continuity.harness_run_id))
            # Owner remains invisible: no new receipt, no duplicate physical call.
            repeated = bridge.reconcile_current_tool_step_with_call(
                call, control=control
            )
            self.assertEqual(repeated.status, "unknown")
            self.assertEqual(runtime.workspace_exec_count, 1)
            self.assertEqual(len(store.list_run_events(continuity.harness_run_id)), before)
            runtime.visible = True
            recovered = bridge.reconcile_current_tool_step_with_call(
                call, control=control
            )
            self.assertEqual(recovered.status, "observed")
            self.assertTrue(recovered.reconciled)
            self.assertEqual(runtime.workspace_exec_count, 1)
            self.assertGreater(
                [name for name, _ in runtime.calls].count("task.list"), 1
            )
            now = continuity.load_current_tool_step()
            self.assertEqual(now.previous_receipt, original)
            assert now.receipt is not None
            self.assertEqual(now.receipt.status, HarnessToolStepStatus.OBSERVED)
            self.assertEqual(now.receipt.previous_receipt_digest, original.digest)
            self.assertTrue(now.receipt.reconciled)
            with SQLiteHarnessStore(Path(directory) / "state") as reopened_store:
                reopened = EventSourcedRunContinuity.open(
                    reopened_store, continuity.harness_run_id, clock_ms=clock
                )
                self.assertEqual(
                    reopened.load_current_tool_step().receipt.digest,
                    now.receipt.digest,
                )
                self.assertTrue(reopened.doctor()["healthy"])
            store.close()

    def test_precommit_runtime_rejection_is_model_correctable_observation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = FakeRuntime("reject")
            store, _, _, continuity, bridge = self.initialize(
                Path(directory) / "state",
                "reject",
                runtime,
            )
            value = bound_state()
            bridge.bind_run_state(
                messages=value.messages,
                observations=(),
                remaining_budget=value.remaining_budget,
                requested_model_id=value.requested_model_id,
                effective_model_id=None,
                active_elapsed_ms=0,
            )
            observation = bridge.execute(
                tool_turn("reject").tool_calls[0],
                step_id="turn-1-tool-reject",
            )
            self.assertEqual(observation.status, "rejected")
            self.assertTrue(observation.structured_content["safeToCorrect"])
            self.assertEqual(runtime.workspace_exec_count, 1)
            retained = continuity.load_current_tool_step()
            self.assertEqual(retained.receipt.status, HarnessToolStepStatus.REJECTED)
            self.assertIsNone(retained.receipt.runtime_job_ref)
            store.close()

    def test_modules_have_no_host_compatibility_imports(self) -> None:
        root = Path(__file__).resolve().parents[1] / "src" / "ordivon_harness"
        for relative in (
            "runtime_port.py",
            "agent_tool_observation.py",
            "ordivon/runtime_bridge.py",
        ):
            source = (root / relative).read_text(encoding="utf-8")
            for forbidden in (
                "ordivon_host",
                "_host_compat",
                "CommittedHarnessAssignment",
                "HostHarnessRunStore",
                "from .._host_compat.effects import ArtifactRef",
            ):
                self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
