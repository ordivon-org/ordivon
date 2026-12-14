"""R6: one strict Runtime JSON truth rule across execution receipts and observations.

A malformed Owner field must not be coerced into an Agent-visible claimed state.
Runtime owns vocabulary and physical effect; Gateway only projects valid typed text.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from ordivon_gateway.service import GatewayError, GatewayService


class ObservationOwner:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[str] = []

    async def call_tool(
        self, owner_id: str, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        assert owner_id == "runtime.linux"
        self.calls.append(tool_name)
        if tool_name == "job.observe":
            return dict(self.payload)
        raise AssertionError(f"unexpected Owner call: {tool_name}")


def observe(owner: ObservationOwner):
    return asyncio.run(
        GatewayService(owner).execution_get(
            "ordivon-exec:v1:runtime.linux:job-r6-type-observe",
            wait_ms=0,
        )
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        (field, value)
        for field in (
            "status",
            "attemptState",
            "deliveryDisposition",
            "executionDisposition",
            "attemptId",
            "terminationIntent",
            "executionReasonCode",
        )
        for value in (True, False, 0, [], ["succeeded"], {"status": "committed"}, "", 1.0)
    ]
    + [("status", None), ("attemptState", None)],
)
def test_observation_rejects_malformed_owner_wire_text(field: str, value: Any) -> None:
    result: dict[str, Any] = {
        "jobId": "job-r6-type-observe",
        "executionTerminal": False,
        "artifactsAvailable": False,
    }
    # Preserve the sparse Attempt-only case as well as populated Job summaries.
    if field != "attemptState":
        result.update(
            status="working",
            deliveryDisposition="in_progress",
            executionDisposition="running",
        )
    result[field] = value
    caller = ObservationOwner(result)
    with pytest.raises(GatewayError, match="Runtime owner response"):
        observe(caller)
    assert caller.calls == ["job.observe"]


def test_observation_future_owner_string_vocab_remains_opaque() -> None:
    caller = ObservationOwner(
        {
            "jobId": "job-r6-type-observe",
            "executionTerminal": False,
            "artifactsAvailable": False,
            "status": "unknown_future_native_state",
            "deliveryDisposition": "unknown_future_delivery",
            "executionDisposition": "unknown_future_execution",
        }
    )
    result = observe(caller)
    assert result.state == "unknown_future_native_state"
    assert result.delivery_disposition == "unknown_future_delivery"
    assert result.execution_disposition == "unknown_future_execution"
    assert result.terminal is False


def test_observation_absent_wire_fields_preserve_unknown_not_success() -> None:
    caller = ObservationOwner(
        {
            "jobId": "job-r6-type-observe",
            "executionTerminal": False,
        }
    )
    result = observe(caller)
    assert result.state == "unknown"
    assert result.delivery_disposition is None
    assert result.execution_disposition is None
    assert result.artifacts_available is None
    assert result.terminal is False


@pytest.mark.parametrize(
    ("job_status", "attempt_state"),
    [("queued", "starting"), ("working", "running"), ("working", "stopping")],
)
def test_observation_accepts_distinct_job_summary_and_attempt_state(
    job_status: str, attempt_state: str
) -> None:
    """The Runtime producer emits these legitimate non-identical projections."""
    caller = ObservationOwner(
        {
            "jobId": "job-r6-type-observe",
            "status": job_status,
            "attemptState": attempt_state,
            "executionTerminal": False,
            "artifactsAvailable": False,
        }
    )
    result = observe(caller)
    assert result.state == job_status
    assert result.terminal is False
    assert caller.calls == ["job.observe"]


@pytest.mark.parametrize(
    ("inventory", "count", "available", "expected_ids", "complete"),
    [
        ([{"artifactId": "a"}, {"artifactId": "b"}], 2, True, ["a", "b"], True),
        ([], 0, False, [], True),
        (..., 0, ..., [], True),  # canonical omitted empty Rust wire fields
        (None, 0, False, [], False),  # explicit null inventory is not omission
        ([], 0, None, [], False),  # explicit null availability is not omission
        ([{"artifactId": "a"}], 2, True, ["a"], False),
        ([{"artifactId": "a"}, {"artifactId": "a"}], 2, True, ["a", "a"], False),
        ([{"artifactId": "a"}, None], 1, True, ["a"], False),
        ([{"artifactId": "a"}], 1, False, ["a"], False),
        ([{"artifactId": "a"}], 1, ..., ["a"], False),
        ([], 0, True, [], False),
        ("not-a-list", 0, False, [], False),
        ([{"artifactId": "a"}], True, True, ["a"], None),
        ([{"artifactId": "a"}], "1", True, ["a"], None),
        ([{"artifactId": "a"}], -1, True, ["a"], None),
        ([{"artifactId": "a"}], None, True, ["a"], None),
    ],
)
def test_same_snapshot_artifact_inventory_requires_only_one_owner_rpc(
    inventory, count, available, expected_ids, complete
) -> None:
    payload = {
        "jobId": "job-r6-type-observe",
        "status": "succeeded",
        "executionTerminal": True,
        "artifactInventoryCount": count,
    }
    if inventory is not ...:
        payload["artifacts"] = inventory
    if available is not ...:
        payload["artifactsAvailable"] = available
    caller = ObservationOwner(payload)
    result = observe(caller)
    assert result.artifact_projection_complete is complete
    assert result.artifact_ids == expected_ids
    assert result.artifact_count == (
        count if type(count) is int and count >= 0 else len(expected_ids)
    )
    assert caller.calls == ["job.observe"]


@pytest.mark.parametrize(
    "reason",
    [
        "PROCESS_EXIT_NONZERO",
        "DEADLINE_EXCEEDED",
        "CANCELLED_BEFORE_DISPATCH",
        "UNKNOWN_FUTURE_CODE",
    ],
)
def test_observation_preserves_exact_attempt_and_reason_without_extra_owner_rpc(reason):
    caller = ObservationOwner(
        {
            "jobId": "job-r6-type-observe",
            "status": "failed",
            "executionTerminal": True,
            "executionDisposition": "failed",
            "deliveryDisposition": "committed",
            "artifactInventoryCount": 0,
            "attemptId": "exact-attempt",
            "attemptState": "failed",
            "terminationIntent": "natural",
            "executionReasonCode": reason,
        }
    )
    result = observe(caller)
    assert result.attempt_id == "exact-attempt"
    assert result.attempt_state == "failed"
    assert result.termination_intent == "natural"
    assert result.execution_reason_code == reason
    assert caller.calls == ["job.observe"]


def test_observation_never_invents_terminal_reason_from_exit_code():
    caller = ObservationOwner(
        {
            "jobId": "job-r6-type-observe",
            "status": "failed",
            "executionTerminal": True,
            "exitCode": 1,
            "artifactInventoryCount": 0,
        }
    )
    result = observe(caller)
    assert result.execution_reason_code is None
    assert result.attempt_id is None
    assert result.termination_intent is None
    assert caller.calls == ["job.observe"]


@pytest.mark.parametrize(
    "field", ["allocationObservation", "schedulerIssueObservation", "placementObservation"]
)
def test_scheduling_owner_witness_preserved_only_for_exact_attempt(field):
    witness = {"attemptId": "a", "opaqueFutureOwnerField": {"reason": "no inference"}}
    scheduling = {"state": "pending", field: witness}
    payload = {
        "jobId": "job-r6-type-observe",
        "status": "accepted",
        "attemptId": "a",
        "attemptState": "accepted",
        "executionTerminal": False,
        "scheduling": scheduling,
    }
    owner = ObservationOwner(payload)
    assert observe(owner).scheduling == scheduling
    assert owner.calls == ["job.observe"]
    for bad in ({"attemptId": "b"}, {"attemptId": None}, "not an object", {}):
        owner = ObservationOwner({**payload, "scheduling": {**scheduling, field: bad}})
        with pytest.raises(GatewayError, match="mismatched Attempt"):
            observe(owner)
        assert owner.calls == ["job.observe"]
    owner = ObservationOwner({**payload, "attemptId": None})
    with pytest.raises(GatewayError, match="mismatched Attempt"):
        observe(owner)


def test_unknown_pending_cause_remains_unknown_without_extra_owner_read():
    payload = {
        "jobId": "job-r6-type-observe",
        "status": "accepted",
        "attemptId": "a",
        "executionTerminal": False,
        "scheduling": {"state": "pending", "pendingReason": "cause_unobserved"},
    }
    owner = ObservationOwner(payload)
    assert observe(owner).scheduling == payload["scheduling"]
    assert owner.calls == ["job.observe"]
