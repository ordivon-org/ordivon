"""Search progress tracks full delivery of retained Runtime stdout, not mere EOF."""

from __future__ import annotations

import hashlib
import os

import pytest

from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.ordivon.model import AgentToolCall
from ordivon_harness.ordivon.run_contract import RunBudget
from ordivon_harness.ordivon.run_recovery import _decide_turn_progress


@pytest.mark.parametrize("batch", [False, True], ids=["scalar", "batch"])
@pytest.mark.parametrize("native", [False, True], ids=["python", "journal"])
def test_retained_search_stream_coverage_is_evidence_once(monkeypatch, batch, native):
    monkeypatch.delenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", raising=False)
    if native:
        binary = os.environ.get("HARNESS_NATIVE_JOURNAL_TEST_BIN")
        if not binary:
            pytest.skip("installed Journal executable not configured")
        monkeypatch.setenv("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN", binary)
    budget = RunBudget(max_model_calls=10, max_tool_calls=10,
                       max_observation_bytes=4096, max_wall_time_ms=10000)
    signatures, searches = set(), {}
    matches = [{"relativePath": "src/a.py", "lineNumber": 1}]
    stdout = "c" * 965
    artifact = {"digest": "sha256:" + hashlib.sha256(stdout.encode()).hexdigest(),
                "kind": "stdout", "attemptId": "attempt-A", "truncated": False,
                "retainedBytes": 965}
    full = dict(jobId="job-A", attemptId="attempt-A", executionTerminal=True,
                stdoutOffset=0, stdoutNextOffset=965, stdoutAvailableBytes=965,
                stdoutEof=True, stdoutTail=stdout, artifacts=[artifact])
    clipped = {**full, "stdoutOffset": 105}
    query_result = {"query": "needle", "exitCode": 0, "status": "matched", "matches": matches}
    def observed(span, ordinal):
        nonlocal signatures, searches
        call = AgentToolCall(f"call-{ordinal}", "search_workspace",
                             {"queries": ["needle"]} if batch else {"query": "needle"})
        payload = ({"queryResults": [query_result]} if batch
                   else {"exitCode": 0, "executionDisposition": "succeeded", "matches": matches})
        obs = HarnessToolObservation(tool_call_id=call.tool_call_id, tool_name=call.name,
                                     status="observed", structured_content={**payload, **span},
                                     runtime_job_ref=span.get("jobId"))
        d = _decide_turn_progress((call,), (obs,), frozenset({call.name}), signatures,
                                  searches, prior_observation_only_turns=0,
                                  prior_no_progress_turns=0, budget=budget)
        signatures, searches = d.evidence.evidence_signatures, d.evidence.search_evidence
        assert not d.evidence.action_progress
        return d.evidence.new_evidence

    assert observed(clipped, 1)  # New matches, not a complete stdout witness.
    assert not observed({**clipped, "stdoutOffset": 70}, 2)  # Still a missing prefix.
    assert not observed({**full, "stdoutNextOffset": 64, "stdoutEof": False}, 3)
    assert not observed({}, 4)  # An adapter without native coordinates.
    assert not observed({**full, "stdoutTruncated": True}, 5)
    assert not observed({**full, "artifacts": [{**artifact, "droppedBytes": 7}]}, 6)
    assert not observed({**full, "artifacts": [{**artifact, "truncated": True}]}, 7)
    assert not observed({**full, "stdoutOffset": False}, 8)
    assert not observed({**full, "artifacts": [{**artifact, "digest": "sha256:" + "0" * 64}]}, 11)
    assert observed(full, 9)
    assert not observed(full, 10)
