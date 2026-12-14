"""Read-only observation projection and exact restoration; no model or external effects."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256

from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.ordivon.model import AgentToolCall
from ordivon_harness.ordivon.run_contract import RunBudget
from ordivon_harness.ordivon.run_recovery import _decide_turn_progress, _restore_evidence


def item(ordinal: int, *, output: str = "retained source observation", **overrides):
    call = AgentToolCall(f"call-{ordinal}", "search_workspace", {"query": "term"})
    job = f"job-{ordinal}"
    attempt = f"attempt-{ordinal}"
    raw = output.encode()
    payload = {
        "jobId": job, "attemptId": attempt, "executionTerminal": True,
        "executionDisposition": "succeeded", "deliveryDisposition": "committed",
        "recoveryRequired": False, "resultAvailable": True, "exitCode": 0,
        "stderrAvailableBytes": 0, "stderrTail": "",
        "stdoutOffset": 0, "stdoutNextOffset": len(raw),
        "stdoutAvailableBytes": len(raw), "stdoutEof": True, "stdoutTail": output,
        "artifacts": [{"kind": "stdout", "attemptId": attempt, "retainedBytes": len(raw),
                       "truncated": False, "digest": "sha256:" + sha256(raw).hexdigest()}],
        **overrides,
    }
    return call, HarnessToolObservation(call.tool_call_id, call.name, "observed", payload, job)


def step(pair, prior=None):
    call, observation = pair
    budget = RunBudget(6, 6, 32768, 10000, max_no_progress_turns=2)
    return _decide_turn_progress(
        (call,), (observation,), frozenset({"search_workspace"}),
        prior.evidence.evidence_signatures if prior else set(),
        prior.evidence.search_evidence if prior else {},
        prior_observation_only_turns=prior.observation_only_turns if prior else 0,
        prior_no_progress_turns=prior.no_progress_turns if prior else 0, budget=budget,
    )


def test_read_only_raw_result_is_not_fresh_evidence_per_new_job():
    first, second, third = (item(i) for i in range(3))
    assert first[1].digest != second[1].digest
    assert first[1].runtime_job_ref != second[1].runtime_job_ref
    a = step(first)
    b = step(second, a)
    c = step(third, b)
    assert a.evidence.new_evidence and not a.evidence.action_progress
    assert not b.evidence.new_evidence and b.no_progress_turns == 1
    assert not c.evidence.new_evidence and c.no_progress_turns == 2
    assert c.gate_reason is not None
    assert step(item(4, output="changed source observation"), a).evidence.new_evidence
    assert _restore_evidence(
        [first[1], second[1]], {p[0].tool_call_id: p[0] for p in (first, second)},
    ) == (b.evidence.evidence_signatures, b.evidence.search_evidence)


def test_unqualified_or_changed_observation_is_not_collapsed():
    first = step(item(1))
    for index, overrides in enumerate((
        {"stdoutOffset": 1}, {"recoveryRequired": True}, {"stderrAvailableBytes": 1},
        {"executionDisposition": "failed", "exitCode": 1}, {"resultAvailable": False},
        {"stdoutTail": "unverified bytes"},
    ), 2):
        assert step(item(index, **overrides), first).evidence.new_evidence
    call, observation = item(9)
    changed = replace(call, arguments={"query": "different"})
    assert step((changed, observation), first).evidence.new_evidence


def test_restore_excludes_recovered_batch_prefix_and_preserves_other_facts():
    a, b = item(1), item(2, output="another observation")
    call = AgentToolCall("opaque", "run_in_workspace", {})
    opaque = HarnessToolObservation("opaque", call.name, "observed", {}, "opaque-job")
    calls = {x.tool_call_id: x for x in (a[0], b[0], call)}
    full = _restore_evidence([a[1], b[1], opaque], calls)
    restored = _restore_evidence([a[1], b[1], opaque], calls, exclude_call_ids={b[0].tool_call_id})
    assert restored == _restore_evidence([a[1], opaque], calls)
    assert restored[0] == full[0] and len(restored[0]) == 1
    assert restored[1] != full[1]


def test_actual_loop_stops_advertising_repeated_read_only_observation():
    from anc_canonical import canonical_digest
    from ordivon_harness.ordivon.loop import OrdivonAgentLoop
    from ordivon_harness.ordivon.model import (
        AgentRunConclusion, AgentToolDefinition, AgentTurnResult, ScriptedTurnAdapter,
    )

    class ReadOnlyBridge:
        catalog_digest = canonical_digest({"scope": "read-only fixture"})

        def __init__(self):
            self.calls = []

        def definitions(self):
            return (AgentToolDefinition("search_workspace", "Read only source search", {
                "type": "object", "properties": {"query": {"type": "string"}},
                "required": ["query"], "additionalProperties": False,
            }),)

        def execute(self, call, *, step_id):
            self.calls.append(call.tool_call_id)
            _, observation = item(len(self.calls))
            return replace(observation, tool_call_id=call.tool_call_id)

    def turn(index, calls=(), conclusion=None):
        return AgentTurnResult(
            model_call_id=f"model-call:readonly:{index}",
            model_id=ScriptedTurnAdapter.model_id,
            content=None, tool_calls=calls, conclusion=conclusion,
            usage={"inputTokens": 1, "outputTokens": 1},
            finish_reason="tool_calls" if calls else "stop",
            raw_response_digest=canonical_digest({"turn": index}),
        )

    adapter = ScriptedTurnAdapter(tuple(
        turn(i, (item(i)[0],)) for i in range(1, 4)
    ) + (turn(4, conclusion=AgentRunConclusion(
        status="candidate_completed", summary="Read-only fixture complete",
    )),))
    bridge = ReadOnlyBridge()
    result = OrdivonAgentLoop(adapter, bridge, budget=RunBudget(
        4, 4, 32768, 10000, max_no_progress_turns=2,
    )).run(
        harness_run_id="harness-run:readonly-progress",
        assignment_id="assignment:readonly-progress",
        context_digest=canonical_digest({"fixture": "readonly-progress"}),
        initial_messages=({"role": "user", "content": "Observe the fixed fixture."},),
    )
    assert len(bridge.calls) == 3
    assert len({obs.runtime_job_ref for obs in result.observations}) == 3
    progress = [event.payload for event in result.trace.events
                if event.kind == "run_progress_evaluated"]
    assert [p["newEvidence"] for p in progress] == [True, False, False]
    assert [p["noProgressTurns"] for p in progress] == [0, 1, 2]
    assert all(not p["actionProgress"] for p in progress)
    assert len(adapter.requests) == 4 and adapter.requests[3].tools == ()
