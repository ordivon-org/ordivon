from __future__ import annotations

from dataclasses import replace
import unittest

from anc_canonical import canonical_digest

from ordivon_harness.protocol import (
    HarnessProviderCallFailureReceipt,
    HarnessProviderCallRecord,
    HarnessProviderCallSource,
    HarnessProviderCallStatus,
)
from ordivon_harness.ordivon.model import (
    AgentRunConclusion,
    AgentToolCall,
    AgentToolDefinition,
    AgentTurnAdapterError,
    AgentTurnDispatchSafety,
    AgentTurnFailureCode,
    AgentTurnRequest,
    AgentTurnResult,
)
from ordivon_harness.protocol import HarnessProtocolError


def _digest(label: str) -> str:
    return canonical_digest({"fixture": label})


def _initial_record(
    source_kind: HarnessProviderCallSource = HarnessProviderCallSource.ASSIGNMENT,
) -> HarnessProviderCallRecord:
    return HarnessProviderCallRecord(
        record_id="harness-provider-call-record:fixture:claimed:g1",
        provider_call_id="provider-call:fixture:turn-1",
        task_id="task:fixture",
        harness_run_id="harness-run:fixture",
        assignment_id="assignment:fixture:g1",
        assignment_generation=1,
        assignment_digest=_digest("assignment"),
        source_kind=source_kind,
        source_digest=_digest(f"{source_kind.value}-source"),
        source_object_digest=_digest(f"{source_kind.value}-source-object"),
        state_object_digest=_digest(f"{source_kind.value}-run-state-object"),
        turn_id="turn:fixture:1",
        turn_sequence=1,
        request_digest=_digest("request"),
        provider_request_digest=_digest("provider-request"),
        adapter_id="ordivon.fixture-adapter.v1",
        requested_model_id="fixture-model",
        holder_id="holder:fixture:a",
        claim_generation=1,
        status=HarnessProviderCallStatus.CLAIMED,
        result_digest=None,
        result_object_digest=None,
        failure_digest=None,
        failure_object_digest=None,
        previous_record_digest=None,
        issued_at_ms=1_000,
        expires_at_ms=31_000,
        recorded_at_ms=1_000,
    )


class HarnessProviderCallRecordTests(unittest.TestCase):
    def test_assignment_claim_round_trips_with_stable_digest(self) -> None:
        record = _initial_record()

        decoded = HarnessProviderCallRecord.from_dict(record.to_dict())

        self.assertEqual(decoded, record)
        self.assertEqual(decoded.digest, canonical_digest(record.to_dict()))
        self.assertEqual(decoded.source_kind, HarnessProviderCallSource.ASSIGNMENT)
        self.assertEqual(
            decoded.state_object_digest,
            _digest("assignment-run-state-object"),
        )

    def test_snapshot_transition_chain_round_trips(self) -> None:
        claimed = _initial_record(HarnessProviderCallSource.SNAPSHOT)
        dispatching = replace(
            claimed,
            record_id="harness-provider-call-record:fixture:dispatching:g1",
            status=HarnessProviderCallStatus.DISPATCHING,
            previous_record_digest=claimed.digest,
            recorded_at_ms=1_001,
        )
        terminal = {
            status: replace(
                dispatching,
                record_id=f"harness-provider-call-record:fixture:{status.value}:g1",
                status=status,
                previous_record_digest=dispatching.digest,
                recorded_at_ms=1_002,
                **evidence,
            )
            for status, evidence in (
                (HarnessProviderCallStatus.COMPLETED, {
                    "result_digest": _digest("result"),
                    "result_object_digest": _digest("result-object"),
                }),
                (HarnessProviderCallStatus.FAILED, {
                    "failure_digest": _digest("provider-rejection"),
                    "failure_object_digest": _digest("provider-rejection-object"),
                }),
                (HarnessProviderCallStatus.UNKNOWN, {
                    "failure_digest": _digest("ambiguous-dispatch"),
                    "failure_object_digest": _digest("ambiguous-dispatch-object"),
                }),
            )
        }
        completed = terminal[HarnessProviderCallStatus.COMPLETED]
        reclaimed = replace(
            claimed,
            record_id="harness-provider-call-record:fixture:claimed:g2",
            holder_id="holder:fixture:b",
            claim_generation=2,
            previous_record_digest=completed.digest,
            issued_at_ms=32_000,
            expires_at_ms=62_000,
            recorded_at_ms=32_000,
        )

        for record in (claimed, dispatching, *terminal.values(), reclaimed):
            with self.subTest(status=record.status, generation=record.claim_generation):
                self.assertEqual(
                    HarnessProviderCallRecord.from_dict(record.to_dict()),
                    record,
                )

    def test_generation_one_claim_may_link_to_a_completed_source_chain(self) -> None:
        claimed = _initial_record()
        replacement = replace(
            claimed,
            record_id="harness-provider-call-record:fixture:replacement:g1",
            previous_record_digest=_digest("previous-completed-record"),
        )

        self.assertEqual(
            HarnessProviderCallRecord.from_dict(replacement.to_dict()),
            replacement,
        )

    def test_malformed_records_are_rejected(self) -> None:
        claimed = _initial_record()
        dispatching = replace(
            claimed,
            record_id="harness-provider-call-record:fixture:dispatching:g1",
            status=HarnessProviderCallStatus.DISPATCHING,
            previous_record_digest=claimed.digest,
        )
        completed = replace(
            dispatching,
            record_id="harness-provider-call-record:fixture:completed:g1",
            status=HarnessProviderCallStatus.COMPLETED,
            result_digest=_digest("result"),
            result_object_digest=_digest("result-object"),
            previous_record_digest=dispatching.digest,
        )

        claim = claimed.to_dict()
        dispatch = dispatching.to_dict()
        malformed = (
            claim | {"unexpected": True},
            claim | {"kind": "ordivon.wrong"},
            claim | {"sourceKind": "checkpoint"},
            claim | {"status": "sent"},
            claim | {"providerCallId": "model-call:fixture"},
            claim | {"turnSequence": True},
            claim | {"expiresAtMs": claim["issuedAtMs"]},
            claim | {"providerRequestDigest": "sha256:UPPER"},
            claim | {"stateObjectDigest": None},
            claim | {"sourceKind": "snapshot", "stateObjectDigest": None},
            completed.to_dict() | {"resultDigest": None},
            claim | {"resultDigest": _digest("unexpected-result")},
            claim | {"failureDigest": _digest("unexpected-failure")},
            dispatch | {"status": "failed", "failureDigest": _digest("failure")},
            dispatch | {"status": "failed", "failureObjectDigest": _digest("failure-object")},
            dispatch | {"status": "unknown"},
            dispatch | {"previousRecordDigest": None},
            claim | {"claimGeneration": 2},
        )
        for index, value in enumerate(malformed):
            with self.subTest(case=index):
                with self.assertRaises(HarnessProtocolError):
                    HarnessProviderCallRecord.from_dict(value)


class HarnessProviderCallFailureReceiptTests(unittest.TestCase):
    def test_failure_receipt_round_trips_with_a_stable_digest(self) -> None:
        receipt = HarnessProviderCallFailureReceipt(
            provider_call_id="provider-call:fixture:turn-1",
            request_digest=_digest("request"),
            provider_request_digest=_digest("provider-request"),
            failure_code="provider_transport_failed",
            dispatch_safety="pre_dispatch_safe",
            detail="connection refused before request dispatch",
        )

        decoded = HarnessProviderCallFailureReceipt.from_dict(receipt.to_dict())

        self.assertEqual(decoded, receipt)
        self.assertEqual(decoded.digest, canonical_digest(receipt.to_dict()))

    def test_failure_receipt_rejects_unbounded_or_unknown_fields(self) -> None:
        receipt = HarnessProviderCallFailureReceipt(
            provider_call_id="provider-call:fixture:turn-1",
            request_digest=_digest("request"),
            provider_request_digest=_digest("provider-request"),
            failure_code="provider_rejected",
            dispatch_safety="provider_rejected",
            detail="quota rejected",
        )
        malformed = (
            receipt.to_dict() | override
            for override in (
                {"retryable": True},
                {"failureCode": "maybe"},
                {"dispatchSafety": "probably_safe"},
                {"detail": "界" * 683},
            )
        )
        for index, value in enumerate(malformed):
            with self.subTest(case=index):
                with self.assertRaises(HarnessProtocolError):
                    HarnessProviderCallFailureReceipt.from_dict(value)


class AgentTurnPersistenceModelTests(unittest.TestCase):
    def test_dispatch_digest_ignores_dynamic_dispatch_control_budgets(self) -> None:
        request = AgentTurnRequest(
            harness_run_id="harness-run:fixture",
            turn_id="turn:fixture:1",
            sequence=1,
            assignment_id="assignment:fixture:g1",
            context_digest=_digest("context"),
            tool_catalog_digest=_digest("tool-catalog"),
            messages=({"role": "user", "content": "Inspect the repository."},),
            tools=(
                AgentToolDefinition(
                    name="workspace_read",
                    description="Read a workspace file.",
                    input_schema={
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                    },
                ),
            ),
            remaining_budget={
                "modelCalls": 3,
                "toolCalls": 4,
                "modelRetries": 2,
                "wallTimeMs": 30_000,
            },
        )
        later_wall_clock = replace(
            request,
            remaining_budget={
                "modelCalls": 3,
                "toolCalls": 4,
                "modelRetries": 1,
                "wallTimeMs": 20_000,
            },
        )
        fewer_model_calls = replace(
            request,
            remaining_budget={
                "modelCalls": 2,
                "toolCalls": 4,
                "modelRetries": 2,
                "wallTimeMs": 30_000,
            },
        )

        self.assertNotEqual(request.digest, later_wall_clock.digest)
        self.assertEqual(request.dispatch_digest, later_wall_clock.dispatch_digest)
        self.assertNotEqual(request.dispatch_digest, fewer_model_calls.dispatch_digest)
        self.assertEqual(request.remaining_budget["wallTimeMs"], 30_000)

    def test_tool_call_round_trips_with_optional_provider_arguments(self) -> None:
        normalized = AgentToolCall(
            tool_call_id="tool-call:fixture:malformed",
            name="workspace_read",
            arguments={},
            argument_error="arguments were not valid JSON",
            raw_arguments_digest=_digest("raw-provider-arguments"),
            raw_arguments_preview="{broken",
        )
        ordinary = AgentToolCall(
            tool_call_id="tool-call:fixture:ordinary",
            name="workspace_read",
            arguments={"path": "README.md"},
        )

        self.assertEqual(AgentToolCall.from_dict(normalized.to_dict()), normalized)
        self.assertEqual(AgentToolCall.from_dict(ordinary.to_dict()), ordinary)

    def test_conclusion_and_results_round_trip_with_optional_effective_model(self) -> None:
        conclusion = AgentRunConclusion(
            status="needs_input",
            summary="Need the operator to select a target.",
            artifact_refs=("artifact:fixture",),
            evidence_refs=("evidence:fixture",),
            unresolved_unknowns=("target repository",),
        )
        concluded = AgentTurnResult(
            model_call_id="model-call:fixture:conclusion",
            model_id="requested-model",
            content=None,
            tool_calls=(),
            conclusion=conclusion,
            usage={"inputTokens": 10, "outputTokens": 5},
            finish_reason="tool_calls",
            raw_response_digest=_digest("conclusion-response"),
        )
        tool_result = AgentTurnResult(
            model_call_id="model-call:fixture:tool",
            model_id="requested-model",
            effective_model_id="effective-model",
            content="Inspecting the repository.",
            tool_calls=(
                AgentToolCall(
                    tool_call_id="tool-call:fixture:read",
                    name="workspace_read",
                    arguments={"path": "README.md"},
                ),
            ),
            conclusion=None,
            usage={"inputTokens": 20, "outputTokens": 8},
            finish_reason="tool_calls",
            raw_response_digest=_digest("tool-response"),
        )

        self.assertEqual(
            AgentRunConclusion.from_dict(conclusion.to_dict()),
            conclusion,
        )
        self.assertNotIn("effectiveModelId", concluded.to_dict())
        self.assertEqual(AgentTurnResult.from_dict(concluded.to_dict()), concluded)
        self.assertEqual(AgentTurnResult.from_dict(tool_result.to_dict()), tool_result)

    def test_malformed_normalized_results_are_rejected(self) -> None:
        call = AgentToolCall(
            tool_call_id="tool-call:fixture:read",
            name="workspace_read",
            arguments={"path": "README.md"},
        )
        result = AgentTurnResult(
            model_call_id="model-call:fixture:tool",
            model_id="requested-model",
            content=None,
            tool_calls=(call,),
            conclusion=None,
            usage={},
            finish_reason="tool_calls",
            raw_response_digest=_digest("tool-response"),
        )

        call_wire = call.to_dict()
        result_wire = result.to_dict()
        partial_diagnostics = call_wire | {
            "providerArguments": {"error": "bad", "rawDigest": _digest("raw")},
        }
        conclusion = AgentRunConclusion("needs_input", "Need input.").to_dict()
        cases = (
            (AgentToolCall.from_dict, call_wire | {"unexpected": True}),
            (AgentToolCall.from_dict, partial_diagnostics),
            (AgentToolCall.from_dict, call_wire | {"providerArguments": None}),
            (AgentRunConclusion.from_dict, conclusion | {"artifactRefs": "artifact:not-a-list"}),
            (AgentTurnResult.from_dict, result_wire | {"unexpected": True}),
            (AgentTurnResult.from_dict, result_wire | {"schemaVersion": True}),
            (AgentTurnResult.from_dict, result_wire | {"toolCalls": {}}),
            (AgentTurnResult.from_dict, result_wire | {"content": 42}),
            (AgentTurnResult.from_dict, result_wire | {"effectiveModelId": 42}),
            (AgentTurnResult.from_dict, result_wire | {"toolCalls": [partial_diagnostics]}),
        )
        for index, (decoder, value) in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(ValueError):
                    decoder(value)

    def test_adapter_error_defaults_to_ambiguous_dispatch(self) -> None:
        ambiguous = AgentTurnAdapterError("fixture failure")
        safe = AgentTurnAdapterError(
            "fixture pre-dispatch rejection",
            failure_code=AgentTurnFailureCode.REJECTED,
            dispatch_safety=AgentTurnDispatchSafety.PRE_DISPATCH_SAFE,
        )
        rejected = AgentTurnAdapterError(
            "fixture Provider rejection",
            dispatch_safety=AgentTurnDispatchSafety.PROVIDER_REJECTED,
        )

        self.assertEqual(
            ambiguous.dispatch_safety,
            AgentTurnDispatchSafety.DISPATCH_AMBIGUOUS,
        )
        self.assertEqual(safe.failure_code, AgentTurnFailureCode.REJECTED)
        self.assertEqual(
            safe.dispatch_safety,
            AgentTurnDispatchSafety.PRE_DISPATCH_SAFE,
        )
        self.assertEqual(
            rejected.dispatch_safety,
            AgentTurnDispatchSafety.PROVIDER_REJECTED,
        )


if __name__ == "__main__":
    unittest.main()
