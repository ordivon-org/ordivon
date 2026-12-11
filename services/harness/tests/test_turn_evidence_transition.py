"""Bounded behavioral and aliasing tests for extracted Harness evidence transitions."""

from __future__ import annotations

from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.ordivon.model import AgentToolCall
from ordivon_harness.ordivon.run_contract import RunBudget
from ordivon_harness.ordivon.run_recovery import (
    _advance_turn_evidence,
    _decide_turn_progress,
)


OBSERVATION_ONLY = frozenset({"search_workspace", "read_workspace"})


def search(call_id: str, path: str = "src") -> AgentToolCall:
    return AgentToolCall(
        tool_call_id=call_id,
        name="search_workspace",
        arguments={"query": "term", "relativePath": path},
    )


def observed(call_id: str, *, exit_code: int = 0) -> HarnessToolObservation:
    return HarnessToolObservation(
        tool_call_id=call_id,
        tool_name="search_workspace",
        status="observed",
        structured_content={
            "matches": [{"path": "src/a.py", "line": 7, "text": "term"}],
            "exitCode": exit_code,
            "executionDisposition": "succeeded" if exit_code == 0 else "failed",
        },
    )


def test_transition_does_not_mutate_predecessor_state() -> None:
    state_signatures = {"prior"}
    state_searches = {("other", "src"): {"old"}}
    first = _advance_turn_evidence(
        (search("call-1"),),
        (observed("call-1"),),
        OBSERVATION_ONLY,
        state_signatures,
        state_searches,
    )
    assert first.observation_only
    assert not first.action_progress
    assert first.new_evidence
    assert state_signatures == {"prior"}
    assert state_searches == {("other", "src"): {"old"}}
    assert first.search_evidence[("term", "src")]


def test_identical_and_subsumed_search_do_not_create_progress() -> None:
    first = _advance_turn_evidence(
        (search("call-1"),),
        (observed("call-1"),),
        OBSERVATION_ONLY,
        set(),
        {},
    )
    replay = _advance_turn_evidence(
        (search("call-2"),),
        (observed("call-2"),),
        OBSERVATION_ONLY,
        first.evidence_signatures,
        first.search_evidence,
    )
    assert not replay.new_evidence
    narrower = _advance_turn_evidence(
        (search("call-3", "src/sub"),),
        (observed("call-3"),),
        OBSERVATION_ONLY,
        replay.evidence_signatures,
        replay.search_evidence,
    )
    assert not narrower.new_evidence
    assert narrower.observation_only
    assert not narrower.action_progress


def test_search_failure_is_new_evidence_even_with_same_partial_matches() -> None:
    first = _advance_turn_evidence(
        (search("call-1"),),
        (observed("call-1"),),
        OBSERVATION_ONLY,
        set(),
        {},
    )
    second = _advance_turn_evidence(
        (search("call-2"),),
        (observed("call-2", exit_code=2),),
        OBSERVATION_ONLY,
        first.evidence_signatures,
        first.search_evidence,
    )
    assert second.new_evidence
    assert second.observation_only


def test_rejected_tool_is_not_action_progress() -> None:
    call = AgentToolCall(tool_call_id="call-1", name="apply_workspace", arguments={})
    rejected = HarnessToolObservation(
        tool_call_id=call.tool_call_id,
        tool_name=call.name,
        status="rejected",
        structured_content={"reason": "not admitted"},
    )
    result = _advance_turn_evidence(
        (call,),
        (rejected,),
        OBSERVATION_ONLY,
        set(),
        {},
    )
    assert not result.new_evidence
    assert not result.action_progress
    assert not result.observation_only


def test_turn_progress_decision_replays_without_new_evidence_or_mutating_state() -> None:
    budget = RunBudget(
        max_model_calls=5,
        max_tool_calls=5,
        max_observation_bytes=1_024,
        max_wall_time_ms=10_000,
        max_no_progress_turns=2,
    )
    first = _decide_turn_progress(
        (search("call-1"),),
        (observed("call-1"),),
        OBSERVATION_ONLY,
        set(),
        {},
        prior_observation_only_turns=0,
        prior_no_progress_turns=0,
        budget=budget,
    )
    assert first.evidence.new_evidence
    assert first.observation_only_turns == 1
    assert first.no_progress_turns == 0
    assert first.gate_reason is None

    previous_signatures = set(first.evidence.evidence_signatures)
    previous_searches = {
        key: set(matches) for key, matches in first.evidence.search_evidence.items()
    }
    second = _decide_turn_progress(
        (search("call-2"),),
        (observed("call-2"),),
        OBSERVATION_ONLY,
        previous_signatures,
        previous_searches,
        prior_observation_only_turns=first.observation_only_turns,
        prior_no_progress_turns=first.no_progress_turns,
        budget=budget,
    )
    assert not second.evidence.new_evidence
    assert second.observation_only_turns == 2
    assert second.no_progress_turns == 1
    assert second.gate_reason is None
    assert previous_signatures == first.evidence.evidence_signatures
    assert previous_searches == first.evidence.search_evidence

    third = _decide_turn_progress(
        (search("call-3"),),
        (observed("call-3"),),
        OBSERVATION_ONLY,
        second.evidence.evidence_signatures,
        second.evidence.search_evidence,
        prior_observation_only_turns=second.observation_only_turns,
        prior_no_progress_turns=second.no_progress_turns,
        budget=budget,
    )
    assert third.no_progress_turns == 2
    assert third.gate_reason is not None


def test_turn_progress_decision_resets_counters_for_observed_action() -> None:
    decision = _decide_turn_progress(
        (AgentToolCall(tool_call_id="action-1", name="apply_workspace", arguments={}),),
        (
            HarnessToolObservation(
                tool_call_id="action-1",
                tool_name="apply_workspace",
                status="observed",
                structured_content={"executionDisposition": "succeeded"},
            ),
        ),
        OBSERVATION_ONLY,
        set(),
        {},
        prior_observation_only_turns=4,
        prior_no_progress_turns=2,
        budget=RunBudget(
            max_model_calls=5,
            max_tool_calls=5,
            max_observation_bytes=1_024,
            max_wall_time_ms=10_000,
        ),
    )
    assert decision.evidence.action_progress
    assert not decision.evidence.observation_only
    assert decision.observation_only_turns == 0
    assert decision.no_progress_turns == 0
    assert decision.gate_reason is None


def test_selected_turn_progress_keeps_exact_replay_and_does_not_fall_back(monkeypatch) -> None:
    import os

    args = (
        (search("call-1"),), (observed("call-1"),), OBSERVATION_ONLY, set(), {},
    )
    kwargs = dict(
        prior_observation_only_turns=0,
        prior_no_progress_turns=0,
        budget=RunBudget(
            max_model_calls=5, max_tool_calls=5,
            max_observation_bytes=1024, max_wall_time_ms=10_000,
            max_no_progress_turns=1,
        ),
    )
    monkeypatch.delenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", raising=False)
    baseline = _decide_turn_progress(*args, **kwargs)
    monkeypatch.setenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", "/nonexistent/journal")
    import pytest

    with pytest.raises(RuntimeError, match="selected native turn progress unavailable"):
        _decide_turn_progress(*args, **kwargs)

    if binary := os.environ.get("HARNESS_NATIVE_JOURNAL_TEST_BIN"):
        monkeypatch.setenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", binary)
        assert _decide_turn_progress(*args, **kwargs) == baseline
        replay = _decide_turn_progress(
            (search("call-2", "src/sub"),), (observed("call-2"),),
            OBSERVATION_ONLY, baseline.evidence.evidence_signatures,
            baseline.evidence.search_evidence,
            **{**kwargs, "prior_observation_only_turns": 1},
        )
        assert not replay.evidence.new_evidence
        assert replay.no_progress_turns == 1 and replay.observation_only_turns == 2
        assert replay.gate_reason == kwargs["budget"].observation_gate_reason(
            no_progress_turns=1, observation_only_turns=2
        )
        assert ("term", "src/sub") not in baseline.evidence.search_evidence



def test_native_turn_progress_retains_python_exact_large_counters(monkeypatch) -> None:
    import os
    import pytest

    binary = os.environ.get("HARNESS_NATIVE_JOURNAL_TEST_BIN")
    if binary is None:
        pytest.skip("isolated native Journal executable not configured")
    huge = 2**80 + 79
    budget = RunBudget(
        max_model_calls=5, max_tool_calls=5, max_observation_bytes=1024,
        max_wall_time_ms=10_000, max_no_progress_turns=huge + 1,
        max_observation_only_turns=huge + 1,
    )
    args = ((), (), OBSERVATION_ONLY, set(), {})
    kwargs = dict(prior_no_progress_turns=huge, prior_observation_only_turns=huge, budget=budget)
    monkeypatch.delenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", raising=False)
    original = _decide_turn_progress(*args, **kwargs)
    monkeypatch.setenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", binary)
    resumed = _decide_turn_progress(*args, **kwargs)
    assert resumed == original
    assert resumed.no_progress_turns == huge + 1
    assert str(huge + 1) in resumed.gate_reason


def test_exact_reattachment_does_not_reset_action_progress() -> None:
    from dataclasses import replace

    budget = RunBudget(
        max_model_calls=5, max_tool_calls=5, max_observation_bytes=1024,
        max_wall_time_ms=10_000, max_no_progress_turns=3,
    )
    call = AgentToolCall(tool_call_id="call-1", name="apply_workspace", arguments={})
    first_observation = HarnessToolObservation(
        tool_call_id="call-1",
        tool_name=call.name,
        status="observed",
        structured_content={"executionDisposition": "succeeded"},
        runtime_job_ref="runtime:job-1",
    )
    first = _decide_turn_progress(
        (call,), (first_observation,), OBSERVATION_ONLY, set(), {},
        prior_observation_only_turns=0, prior_no_progress_turns=0, budget=budget,
    )
    assert first.evidence.action_progress and first.evidence.new_evidence

    def next_decision(observation):
        return _decide_turn_progress(
            (call,), (observation,), OBSERVATION_ONLY,
            first.evidence.evidence_signatures, first.evidence.search_evidence,
            prior_observation_only_turns=0, prior_no_progress_turns=1, budget=budget,
        )

    repeated = next_decision(replace(first_observation, reconciled=True))
    assert not repeated.evidence.action_progress
    assert not repeated.evidence.new_evidence
    assert repeated.no_progress_turns == 2
    assert repeated.gate_reason is None
    # Identical output from a different Job is not a known replay.
    other = next_decision(replace(first_observation, reconciled=True, runtime_job_ref="runtime:job-2"))
    assert other.evidence.action_progress and other.evidence.new_evidence
    assert other.no_progress_turns == 0
    # A changed observation of the same Job is still valuable new evidence.
    changed = next_decision(replace(first_observation, reconciled=True, structured_content={"executionDisposition": "failed"}))
    assert changed.evidence.new_evidence and changed.no_progress_turns == 0
    # An opaque unreconciled action is not proved to have had no effect.
    assert next_decision(first_observation).evidence.action_progress
    no_job = replace(first_observation, reconciled=True, runtime_job_ref=None)
    assert next_decision(no_job).evidence.action_progress


def test_progress_uses_sealed_observation_not_mutable_projection() -> None:
    call = AgentToolCall("read-1", "read_workspace", {"relativePath": "src/a.py"})
    item = HarnessToolObservation(
        tool_call_id=call.tool_call_id, tool_name=call.name, status="observed",
        structured_content={"content": "original", "digest": "sha256:" + "a" * 64},
    )
    original = _advance_turn_evidence((call,), (item,), OBSERVATION_ONLY, set(), {})
    digest = item.digest
    item.structured_content["content"] = "changed outside the sealed observation"
    assert item.digest == digest
    repeated = _advance_turn_evidence(
        (call,), (item,), OBSERVATION_ONLY,
        original.evidence_signatures, original.search_evidence,
    )
    assert not repeated.new_evidence
    assert repeated.evidence_signatures == original.evidence_signatures


def test_search_progress_uses_sealed_matches_and_outcome() -> None:
    call = search("sealed-search")
    item = observed(call.tool_call_id)
    first = _advance_turn_evidence((call,), (item,), OBSERVATION_ONLY, set(), {})
    item.structured_content["matches"][0]["text"] = "unadmitted match"
    item.structured_content["exitCode"] = 2
    repeated = _advance_turn_evidence(
        (call,), (item,), OBSERVATION_ONLY,
        first.evidence_signatures, first.search_evidence,
    )
    assert not repeated.new_evidence
    assert repeated.search_evidence == first.search_evidence
    genuine = _advance_turn_evidence(
        (call,), (observed(call.tool_call_id, exit_code=2),), OBSERVATION_ONLY,
        first.evidence_signatures, first.search_evidence,
    )
    assert genuine.new_evidence


def test_batch_search_progress_uses_sealed_query_results() -> None:
    call = AgentToolCall(
        "sealed-batch", "search_workspace",
        {"queries": ["one", "two"], "relativePath": "src"},
    )
    item = HarnessToolObservation(
        tool_call_id=call.tool_call_id, tool_name=call.name, status="observed",
        structured_content={"queryResults": [
            {"query": "one", "matches": [{"path": "src/a.py", "text": "one"}], "exitCode": 0},
            {"query": "two", "matches": [], "exitCode": 1},
        ]},
    )
    original = _advance_turn_evidence((call,), (item,), OBSERVATION_ONLY, set(), {})
    item.structured_content["queryResults"][0]["matches"].clear()
    item.structured_content["queryResults"][1]["exitCode"] = 2
    repeated = _advance_turn_evidence(
        (call,), (item,), OBSERVATION_ONLY,
        original.evidence_signatures, original.search_evidence,
    )
    assert not repeated.new_evidence
    assert repeated.search_evidence == original.search_evidence


def test_committed_failed_job_is_evidence_not_action_progress() -> None:
    call = AgentToolCall("failed-check", "run_check", {})
    failed = HarnessToolObservation(
        tool_call_id=call.tool_call_id, tool_name=call.name, status="observed",
        runtime_job_ref="job-failed",
        structured_content={"jobId": "job-failed", "status": "failed",
            "executionTerminal": True, "executionDisposition": "failed",
            "deliveryDisposition": "committed", "recoveryRequired": False,
            "resultAvailable": True, "exitCode": 1, "stderrTail": "compile error"},
    )
    first = _advance_turn_evidence((call,), (failed,), OBSERVATION_ONLY, set(), {})
    assert first.new_evidence
    assert not first.action_progress
    assert not first.observation_only
    replay = _advance_turn_evidence((call,), (failed,), OBSERVATION_ONLY,
                                    first.evidence_signatures, first.search_evidence)
    assert not replay.new_evidence
    assert not replay.action_progress


def test_terminal_failure_classification_is_scoped_and_preserves_new_evidence(monkeypatch) -> None:
    import os
    from dataclasses import replace

    call = AgentToolCall("cmd", "run_in_workspace", {})
    content = {"jobId": "job-failed", "executionTerminal": True,
               "executionDisposition": "timed_out", "deliveryDisposition": "committed",
               "recoveryRequired": False, "resultAvailable": True, "exitCode": None}
    failed = HarnessToolObservation("cmd", call.name, "observed", content, "job-failed")
    good = HarnessToolObservation("cmd2", "run_in_workspace", "observed",
                                  {**content, "executionDisposition": "succeeded"}, "job-failed")
    other = replace(failed, tool_name="mutate_workspace")
    incomplete = replace(failed, structured_content={**content, "executionTerminal": False})
    partial = replace(failed, structured_content={**content, "recoveryRequired": True})
    fake = replace(failed, runtime_job_ref="different-job")
    for item in (good, other, incomplete, partial, fake):
        assert _advance_turn_evidence((), (item,), OBSERVATION_ONLY, set(), {}).action_progress
    assert _advance_turn_evidence((), (failed, good), OBSERVATION_ONLY, set(), {}).action_progress
    result = _advance_turn_evidence((), (failed,), OBSERVATION_ONLY, set(), {})
    assert not result.action_progress and result.new_evidence and not result.observation_only
    failed.structured_content["executionDisposition"] = "succeeded"
    assert _advance_turn_evidence((), (failed,), OBSERVATION_ONLY, set(), {}) == result
    budget = RunBudget(max_model_calls=10, max_tool_calls=10,
                       max_observation_bytes=1024, max_wall_time_ms=10000,
                       max_no_progress_turns=3)
    kwargs = dict(prior_observation_only_turns=0, prior_no_progress_turns=0, budget=budget)
    monkeypatch.delenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", raising=False)
    args = ((call,), (failed,), OBSERVATION_ONLY, set(), {})
    first = _decide_turn_progress(*args, **kwargs)
    assert first.no_progress_turns == 0 and first.gate_reason is None
    args = ((call,), (failed,), OBSERVATION_ONLY, first.evidence.evidence_signatures,
            first.evidence.search_evidence)
    replay = _decide_turn_progress(*args, **kwargs)
    assert replay.no_progress_turns == 1 and replay.gate_reason is None
    if binary := os.environ.get("HARNESS_NATIVE_JOURNAL_TEST_BIN"):
        monkeypatch.setenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", binary)
        assert _decide_turn_progress(*args, **kwargs) == replay
