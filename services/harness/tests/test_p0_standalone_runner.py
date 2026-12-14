from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import threading
import time

import pytest
import unittest

from ordivon_harness.core_contracts import HarnessPrivacyPolicy
from ordivon_harness.independent_result import (
    IndependentCompletionProposal,
    IndependentHarnessRunReceipt,
    IndependentRunRecorder,
)
from ordivon_harness.ordivon.loop import RunStopCode
from ordivon_harness.ordivon.events import HarnessRunEvent, HarnessTrace
from ordivon_harness.ordivon.model import AgentRunConclusion, ScriptedTurnAdapter
from ordivon_harness.ordivon.agent_bridge import HarnessAgentBridge
from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
from ordivon_harness.postgres_store import PostgresHarnessStore
from tests.pg_test_support import isolated_harness_schema
from ordivon_harness.standalone import StandaloneHarnessRunner
from ordivon_harness.store import HarnessRunStatus

from tests.run_fixtures import (
    FixedClock,
    budget,
    completed_result,
    contract,
    needs_input_result,
)


class StandaloneHarnessRunnerTests(unittest.TestCase):
    @staticmethod
    def initialize(dsn: str, schema: str, suffix: str, clock: FixedClock, run_contract=None):
        run_contract = contract(suffix) if run_contract is None else run_contract
        store = PostgresHarnessStore(dsn, schema=schema)
        store.create_run(run_contract)
        continuity = EventSourcedRunContinuity(
            store,
            run_contract,
            clock_ms=clock,
        )
        return run_contract, store, continuity

    @staticmethod
    def runner(run_contract, continuity, adapter, bridge, clock):
        return StandaloneHarnessRunner(
            run_contract,
            continuity,
            adapter,
            bridge,
            budget=budget(),
            clock_ms=clock,
            monotonic_ms=clock,
        )

    def test_concurrent_workers_dispatch_one_physical_provider_call(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            # This test asserts one acknowledged completion as well as one
            # physical dispatch. The metadata-only default intentionally
            # suppresses result retention, so a caller can correctly require
            # recovery even after one completed Provider call. Select the
            # existing content-authorized contract for this assertion; keep
            # metadata-only recovery behavior in its separate owner tests.
            run_contract = replace(
                contract("same-run-race"),
                privacy=HarnessPrivacyPolicy(
                    content_policy="bounded-private-content",
                    allow_model_content=True,
                    allow_tool_content=False,
                ),
            )
            with PostgresHarnessStore(dsn, schema=schema) as store:
                store.create_run(run_contract)

            workers = 12
            barrier = threading.Barrier(workers)
            physical_calls: list[int] = []
            physical_lock = threading.Lock()

            class CountingAdapter(ScriptedTurnAdapter):
                def __init__(self, worker: int) -> None:
                    super().__init__((completed_result("same-run-race"),))
                    self.worker = worker

                def invoke(self, request):
                    with physical_lock:
                        physical_calls.append(self.worker)
                    time.sleep(0.03)
                    return super().invoke(request)

            def execute(worker: int) -> str:
                clock = FixedClock()
                try:
                    with PostgresHarnessStore(dsn, schema=schema) as store:
                        continuity = EventSourcedRunContinuity.open(
                            store, run_contract.harness_run_id, clock_ms=clock
                        )
                        adapter = CountingAdapter(worker)
                        bridge = HarnessAgentBridge(run_contract, continuity)
                        runner = self.runner(
                            run_contract, continuity, adapter, bridge, clock
                        )
                        barrier.wait()
                        runner.run(({"role": "user", "content": "complete"},))
                    return "ok"
                except Exception as error:  # concurrency losers must not reach Provider
                    return f"{type(error).__name__}: {str(error)[:160]}"

            with ThreadPoolExecutor(max_workers=workers) as pool:
                outcomes = list(pool.map(execute, range(workers)))

            # Preserve the durable projection on a failed acknowledgment check:
            # physical dispatch safety and caller delivery are different claims.
            with PostgresHarnessStore(dsn, schema=schema) as store:
                report = store.doctor(full=True)
                projection = store.load_run(run_contract.harness_run_id)
                events = store.list_run_events(run_contract.harness_run_id)
                event_kinds = [event.event_kind for event in events]
                witness = (
                    f"physical_calls={physical_calls!r}; outcomes={outcomes!r}; "
                    f"status={projection.status!r}; events={event_kinds!r}; "
                    f"doctor_healthy={report['healthy']!r}"
                )
                self.assertEqual(len(physical_calls), 1, witness)
                self.assertEqual(outcomes.count("ok"), 1, witness)
                self.assertTrue(report["healthy"] )
                self.assertEqual(projection.status, HarnessRunStatus.COMPLETED)
                self.assertEqual(event_kinds.count("harness.provider-call-claimed"), 1)
                self.assertEqual(event_kinds.count("harness.provider-call-dispatching"), 1)
                self.assertEqual(event_kinds.count("harness.provider-call-completed"), 1)
                self.assertEqual(event_kinds.count("harness.run-completed"), 1)


    def test_durable_claim_does_not_rebind_state_before_dispatch(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            clock = FixedClock()
            suffix = "claim-to-dispatch-no-rebind"
            run_contract, store, continuity = self.initialize(dsn, schema, suffix, clock)
            adapter = ScriptedTurnAdapter((completed_result(suffix),))
            bridge = HarnessAgentBridge(run_contract, continuity)
            runner = self.runner(run_contract, continuity, adapter, bridge, clock)

            original_begin = bridge.begin_provider_call
            original_admit = bridge.admit_provider_call
            original_bind = bridge.bind_run_state
            claim_active = False
            dispatch_admitted = False

            def tracked_begin(*args, **kwargs):
                nonlocal claim_active
                retained = original_begin(*args, **kwargs)
                if retained is None:
                    claim_active = True
                return retained

            def tracked_admit(*args, **kwargs):
                nonlocal dispatch_admitted
                admitted = original_admit(*args, **kwargs)
                if admitted:
                    dispatch_admitted = True
                return admitted

            def guarded_bind(*args, **kwargs):
                if claim_active and not dispatch_admitted:
                    raise AssertionError(
                        "durable CLAIMED Provider Call must transition directly to dispatch admission"
                    )
                return original_bind(*args, **kwargs)

            bridge.begin_provider_call = tracked_begin
            bridge.admit_provider_call = tracked_admit
            bridge.bind_run_state = guarded_bind
            try:
                result = runner.run(({"role": "user", "content": "complete"},))
                self.assertEqual(
                    result.loop_result.stop_code,
                    RunStopCode.CANDIDATE_COMPLETED,
                )
                self.assertTrue(dispatch_admitted)
            finally:
                store.close()

    def test_structured_completion_requires_adapter_binding_to_exact_contract(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            clock = FixedClock()
            base = contract("structured-binding")
            run_contract = replace(
                base,
                completion_contract={
                    "mode": "structured-result-v1",
                    "resultSchema": {
                        "type": "object",
                        "properties": {"value": {"type": "string"}},
                        "required": ["value"],
                    },
                },
            )
            store = PostgresHarnessStore(dsn, schema=schema)
            store.create_run(run_contract)
            continuity = EventSourcedRunContinuity(
                store, run_contract, clock_ms=clock
            )
            adapter = ScriptedTurnAdapter((completed_result("structured-binding"),))
            bridge = HarnessAgentBridge(run_contract, continuity)
            with self.assertRaisesRegex(ValueError, "structured completion differs"):
                StandaloneHarnessRunner(
                    run_contract,
                    continuity,
                    adapter,
                    bridge,
                    budget=budget(),
                    clock_ms=clock,
                    monotonic_ms=clock,
                )
            store.close()


    def test_completed_run_preserves_unresolved_unknowns_for_caller(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            clock = FixedClock()
            run_contract = replace(
                contract("completed-with-unknowns"),
                privacy=HarnessPrivacyPolicy(
                    content_policy="bounded-private-content",
                    allow_model_content=True,
                    allow_tool_content=False,
                ),
            )
            run_contract, store, continuity = self.initialize(
                dsn, schema, "completed-with-unknowns", clock, run_contract
            )
            unknowns = (
                "A later Run must observe the current repository before executing the plan.",
            )
            candidate = replace(
                completed_result("completed-with-unknowns"),
                conclusion=AgentRunConclusion(
                    status="candidate_completed",
                    summary="The bounded planning Run produced a usable strategy.",
                    unresolved_unknowns=unknowns,
                ),
            )
            runner = self.runner(
                run_contract,
                continuity,
                ScriptedTurnAdapter((candidate,)),
                HarnessAgentBridge(run_contract, continuity),
                clock,
            )
            execution = runner.run(({"role": "user", "content": "plan"},))
            self.assertEqual(
                execution.loop_result.stop_code, RunStopCode.CANDIDATE_COMPLETED
            )
            assert execution.terminal_result is not None
            terminal = execution.terminal_result
            assert terminal.conclusion is not None
            assert terminal.completion_proposal is not None
            self.assertEqual(terminal.conclusion.unresolved_unknowns, unknowns)
            self.assertEqual(
                terminal.completion_proposal.unresolved_unknowns, unknowns
            )
            encoded = terminal.completion_proposal.to_dict()
            self.assertEqual(encoded["schemaVersion"], 2)
            self.assertEqual(encoded["unresolvedUnknowns"], list(unknowns))

            legacy = dict(encoded)
            legacy["schemaVersion"] = 1
            legacy.pop("unresolvedUnknowns")
            decoded_legacy = IndependentCompletionProposal.from_dict(legacy)
            self.assertEqual(decoded_legacy.unresolved_unknowns, ())
            store.close()

    def test_candidate_completion_is_terminal_and_restart_inspectable(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            clock = FixedClock()
            run_contract = replace(
                contract("standalone"),
                privacy=HarnessPrivacyPolicy(
                    content_policy="bounded-private-content",
                    allow_model_content=True,
                    allow_tool_content=False,
                ),
            )
            run_contract, store, continuity = self.initialize(
                dsn, schema, "standalone", clock, run_contract
            )
            adapter = ScriptedTurnAdapter((completed_result("standalone"),))
            bridge = HarnessAgentBridge(run_contract, continuity)
            runner = self.runner(run_contract, continuity, adapter, bridge, clock)

            execution = runner.run(
                ({"role": "user", "content": "complete independently"},)
            )

            self.assertEqual(execution.loop_result.stop_code, RunStopCode.CANDIDATE_COMPLETED)
            self.assertFalse(execution.paused)
            assert execution.terminal_result is not None
            terminal = execution.terminal_result
            self.assertEqual(terminal.receipt.stop_reason, "completed")
            self.assertEqual(terminal.receipt.contract_digest, run_contract.digest)
            self.assertEqual(terminal.receipt.trace_digest, terminal.trace.digest)
            self.assertIsNotNone(terminal.completion_proposal)
            self.assertEqual(
                terminal.completion_proposal.run_receipt_digest,
                terminal.receipt.digest,
            )
            self.assertEqual(
                store.load_run(run_contract.harness_run_id).status,
                HarnessRunStatus.COMPLETED,
            )
            self.assertEqual(runner.doctor()["result"]["terminalResults"], 1)
            receipt_digest = terminal.receipt.digest
            store.close()

            with PostgresHarnessStore(dsn, schema=schema) as reopened_store:
                reopened = EventSourcedRunContinuity.open(
                    reopened_store,
                    run_contract.harness_run_id,
                    clock_ms=clock,
                )
                recorder = IndependentRunRecorder(
                    reopened_store,
                    run_contract,
                    reopened.binding,
                    clock_ms=clock,
                )
                loaded = recorder.load_terminal_result()
                self.assertEqual(loaded.receipt.digest, receipt_digest)
                self.assertEqual(recorder.doctor()["traceSegments"], 1)
                self.assertTrue(reopened_store.doctor(full=True)["healthy"])

    def test_pause_resume_retains_two_trace_segments_and_one_proposal(self) -> None:
        with isolated_harness_schema() as (dsn, schema):
            clock = FixedClock()
            run_contract = replace(
                contract("standalone-resume"),
                privacy=HarnessPrivacyPolicy(
                    content_policy="bounded-private-content",
                    allow_model_content=True,
                    allow_tool_content=False,
                ),
            )
            run_contract, store, continuity = self.initialize(
                dsn, schema, "standalone-resume", clock, run_contract
            )
            first_adapter = ScriptedTurnAdapter((needs_input_result("standalone-pause"),))
            first_bridge = HarnessAgentBridge(run_contract, continuity)
            first = self.runner(
                run_contract,
                continuity,
                first_adapter,
                first_bridge,
                clock,
            ).run(({"role": "user", "content": "start"},))
            self.assertTrue(first.paused)
            self.assertEqual(first.loop_result.stop_code, RunStopCode.NEEDS_INPUT)
            self.assertEqual(
                store.load_run(run_contract.harness_run_id).status,
                HarnessRunStatus.PAUSED,
            )
            store.close()

            with PostgresHarnessStore(dsn, schema=schema) as reopened_store:
                reopened = EventSourcedRunContinuity.open(
                    reopened_store,
                    run_contract.harness_run_id,
                    clock_ms=clock,
                )
                retained = reopened.load_current_snapshot()
                adapter = ScriptedTurnAdapter((completed_result("standalone-resume"),))
                bridge = HarnessAgentBridge(
                    run_contract,
                    reopened,
                    provider_source=reopened.snapshot_provider_source(retained),
                )
                resumed = self.runner(
                    run_contract,
                    reopened,
                    adapter,
                    bridge,
                    clock,
                ).resume(
                    additional_messages=(
                        {"role": "user", "content": "the bounded answer is yes"},
                    )
                )
                self.assertFalse(resumed.paused)
                assert resumed.terminal_result is not None
                terminal = resumed.terminal_result
                self.assertGreater(
                    len(terminal.trace.events),
                    len(resumed.loop_result.trace.events),
                )
                self.assertEqual(
                    [
                        event.event_kind
                        for event in reopened_store.list_run_events(
                            run_contract.harness_run_id
                        )
                        if event.event_kind == "harness.trace-recorded"
                    ],
                    ["harness.trace-recorded", "harness.trace-recorded"],
                )
                recorder = IndependentRunRecorder(
                    reopened_store,
                    run_contract,
                    reopened.binding,
                    clock_ms=clock,
                )
                self.assertEqual(recorder.doctor()["traceSegments"], 2)

    def test_contract_budget_claims_exactly_bind_every_execution_limit(self) -> None:
        execution = budget()
        complete = execution.to_contract_dict()
        StandaloneHarnessRunner._validate_budget(complete, execution)

        for field, value in complete.items():
            with self.subTest(field=field):
                drifted = dict(complete)
                drifted[field] = value + 1
                with self.assertRaisesRegex(ValueError, field):
                    StandaloneHarnessRunner._validate_budget(drifted, execution)

        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            StandaloneHarnessRunner._validate_budget(
                {**complete, "futureUnimplementedBudget": 1},
                execution,
            )
        with self.assertRaisesRegex(ValueError, "must be an integer"):
            StandaloneHarnessRunner._validate_budget(
                {"maxModelCalls": True},
                execution,
            )

    def test_schema_v1_partial_budget_remains_compatible_but_bound(self) -> None:
        execution = budget()
        historical = {
            "maxModelCalls": execution.max_model_calls,
            "maxToolCalls": execution.max_tool_calls,
            "maxWallTimeMs": execution.max_wall_time_ms,
        }
        StandaloneHarnessRunner._validate_budget(historical, execution)
        drifted = dict(historical)
        drifted["maxToolCalls"] += 1
        with self.assertRaisesRegex(ValueError, "maxToolCalls"):
            StandaloneHarnessRunner._validate_budget(drifted, execution)

    def test_new_terminal_modules_do_not_import_host(self) -> None:
        root = Path(__file__).resolve().parents[1] / "src" / "ordivon_harness"
        for relative in ("independent_result.py", "standalone.py", "ordivon/events.py"):
            source = (root / relative).read_text(encoding="utf-8")
            self.assertNotIn("ordivon_host", source)
            self.assertNotIn("_host_compat", source)
            self.assertNotIn("CommittedHarnessAssignment", source)


if __name__ == "__main__":
    unittest.main()



def test_reconstructed_trace_must_not_import_foreign_run_segments() -> None:
    """A valid digest on another Run cannot become this Run's evidence."""
    foreign = HarnessTrace(
        "harness:foreign",
        (HarnessRunEvent(1, "run_started", 0, {"source": "foreign"}),),
    )

    class ForeignObjectStore:
        def list_run_events(self, harness_run_id: str):
            assert harness_run_id == "harness:target"
            return (SimpleNamespace(
                event_kind="harness.trace-recorded",
                data={"traceObjectDigest": foreign.digest, "traceDigest": foreign.digest},
            ),)

        def get_object(self, digest: str, *, expected_kind: str):
            assert digest == foreign.digest
            assert expected_kind == "harness-trace"
            return foreign.to_dict()

    recorder = object.__new__(IndependentRunRecorder)
    recorder.contract = SimpleNamespace(harness_run_id="harness:target")
    recorder.store = ForeignObjectStore()
    with pytest.raises(ValueError, match="another Run"):
        recorder._combined_trace()
    with pytest.raises(ValueError, match="another Run"):
        recorder.doctor()



@pytest.mark.parametrize(
    ("stop_reason", "termination_code", "event_kind", "error"),
    [
        ("stopped", RunStopCode.HARNESS_FAILED.value, "harness.run-stopped", "terminal Event kind differs"),
        ("failed", RunStopCode.NEEDS_INPUT.value, "harness.run-failed", "terminal Event kind differs"),
        ("stopped", RunStopCode.RUNTIME_UNKNOWN.value, "harness.run-stopped", "terminal stop reason differs"),
    ],
)
def test_terminal_event_kind_remains_bound_to_termination_code(
    stop_reason: str,
    termination_code: str,
    event_kind: str,
    error: str,
) -> None:
    """Readback preserves the historical terminationCode authority."""
    digest = "sha256:" + "a" * 64
    run_id = "harness-run:termination-code-authority"
    trace = HarnessTrace(
        run_id,
        (HarnessRunEvent(1, "run_started", 0, {"source": "exact-contract"}),),
    )
    receipt = IndependentHarnessRunReceipt(
        harness_run_id=run_id,
        caller_id="caller:test",
        caller_run_ref="run:termination-code-authority",
        contract_digest=digest,
        harness_implementation_id="harness:local",
        system_manifest_digest=digest,
        started_at_ms=0,
        finished_at_ms=1,
        stop_reason=stop_reason,
        termination_code=termination_code,
        trace_digest=trace.digest,
        context_digests=(digest,),
        tool_catalog_digest=digest,
        tool_grant_digest=digest,
        runtime_job_refs=(),
        artifact_refs=(),
        usage={},
    )
    data = {
        "runReceiptObjectDigest": receipt.digest,
        "traceObjectDigest": trace.digest,
        "observationsObjectDigest": digest,
        "runReceiptDigest": receipt.digest,
        "traceDigest": trace.digest,
        "conclusionDigest": None,
        "completionProposalDigest": None,
    }

    class MismatchedTerminalStore:
        def list_run_events(self, harness_run_id: str):
            assert harness_run_id == run_id
            return (SimpleNamespace(event_kind=event_kind, data=data),)

        def get_object(self, object_digest: str, *, expected_kind: str):
            values = {
                "independent-harness-run-receipt": (receipt.digest, receipt.to_dict()),
                "harness-trace": (trace.digest, trace.to_dict()),
                "harness-tool-observations": (digest, []),
            }
            expected_digest, value = values[expected_kind]
            assert object_digest == expected_digest
            return value

        def inspect_object(self, object_digest: str):
            return SimpleNamespace(digest=object_digest)

    recorder = object.__new__(IndependentRunRecorder)
    recorder.contract = SimpleNamespace(
        harness_run_id=run_id,
        digest=digest,
        privacy=SimpleNamespace(allow_model_content=False, allow_tool_content=True),
    )
    recorder.store = MismatchedTerminalStore()
    with pytest.raises(ValueError, match=error):
        recorder.load_terminal_result()


def test_terminal_receipt_cannot_launder_foreign_trace_into_target_run() -> None:
    """Content- and receipt-digest agreement does not imply consumer identity."""
    digest = "sha256:" + "a" * 64
    foreign = HarnessTrace(
        "harness-run:foreign",
        (HarnessRunEvent(1, "run_started", 0, {"source": "foreign"}),),
    )
    receipt = IndependentHarnessRunReceipt(
        harness_run_id="harness-run:target",
        caller_id="caller:test",
        caller_run_ref="run:target",
        contract_digest=digest,
        harness_implementation_id="harness:local",
        system_manifest_digest=digest,
        started_at_ms=0,
        finished_at_ms=1,
        stop_reason="failed",
        termination_code=RunStopCode.HARNESS_FAILED.value,
        trace_digest=foreign.digest,
        context_digests=(digest,),
        tool_catalog_digest=digest,
        tool_grant_digest=digest,
        runtime_job_refs=(),
        artifact_refs=(),
        usage={},
    )
    data = {
        "runReceiptObjectDigest": receipt.digest,
        "traceObjectDigest": foreign.digest,
        "observationsObjectDigest": digest,
        "runReceiptDigest": receipt.digest,
        "traceDigest": foreign.digest,
        "conclusionDigest": None,
        "completionProposalDigest": None,
    }

    class ForeignTerminalStore:
        def list_run_events(self, harness_run_id: str):
            assert harness_run_id == "harness-run:target"
            return (SimpleNamespace(event_kind="harness.run-failed", data=data),)

        def get_object(self, object_digest: str, *, expected_kind: str):
            values = {
                "independent-harness-run-receipt": (receipt.digest, receipt.to_dict()),
                "harness-trace": (foreign.digest, foreign.to_dict()),
                "harness-tool-observations": (digest, []),
            }
            matching_digest, value = values[expected_kind]
            assert object_digest == matching_digest
            return value

        def inspect_object(self, object_digest: str):
            return SimpleNamespace(digest=object_digest)

    recorder = object.__new__(IndependentRunRecorder)
    recorder.contract = SimpleNamespace(
        harness_run_id="harness-run:target",
        digest=digest,
        privacy=SimpleNamespace(allow_model_content=False, allow_tool_content=True),
    )
    recorder.store = ForeignTerminalStore()
    with pytest.raises(ValueError, match="another Run"):
        recorder.load_terminal_result()
