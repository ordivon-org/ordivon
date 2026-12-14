"""Shared deterministic Provider protocol fixtures."""

from anc_canonical import canonical_digest
from ordivon_harness.protocol import (
    HarnessProviderCallRecord,
    HarnessProviderCallSource,
    HarnessProviderCallStatus,
)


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
