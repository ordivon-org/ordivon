from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.parametrize("fault", [
    None, "foreign_job", "wrong_operation", "truncated", "ambiguous_list",
    "artifact_bytes", "partial_artifact", "generation", "changed_commitment", "unsettled",
])
def test_native_history_observes_only(monkeypatch, tmp_path, fault):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "packaging"))
    module = importlib.import_module("observe_release_history")
    desired, previous, tree, artifact = "a"*40, "b"*40, "c"*40, "d"*64
    physical = {"release": desired, "generations": [{"InvocationID": "one"}]}
    observation = {
        "status": "OBSERVED", "execution": "NOOP", "nextEffect": "NOOP",
        "desiredCommit": desired, "desiredHostTree": tree,
        "observedArtifactDigest": artifact, "physical": physical,
    }
    raw = json.dumps(observation) + "\n"
    digest = "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
    ref = module.ReceiptRef("job", "workspace", "request", "operation", "attempt", digest)
    identity = {"jobId": "job", "workspaceId": "workspace", "clientRequestId": "request",
                "operationDigest": "operation"}
    inspection = {
        "migrationVersion": 0, "job": {**identity, "resolution": "succeeded",
        "mechanicallyConverged": True, "semanticCompletionEvaluated": False},
        "attemptsTruncated": False, "attempts": [{"attemptId": "attempt", "state": "succeeded",
        "resultAvailable": True, "truncatedArtifacts": 0}], "artifacts": {"truncated": 0},
    }
    row = {**identity, "attemptId": "attempt", "executionTerminal": True,
           "recoveryRequired": False, "executionDisposition": "succeeded"}
    receipt = {"jobId": "job", "artifactId": "attempt.stdout", "offset": 0,
               "nextOffset": len(raw.encode()), "eof": True, "content": raw, "digest": digest}
    page = {"jobs": [row]}
    current = copy.deepcopy(observation)
    if fault == "foreign_job":
        inspection["job"]["jobId"] = "different"
    elif fault == "wrong_operation":
        row["operationDigest"] = "different"
    elif fault == "truncated":
        inspection["artifacts"]["truncated"] = 1
    elif fault == "ambiguous_list":
        page["nextCursor"] = {"jobId": "next"}
    elif fault == "artifact_bytes":
        receipt["content"] += "x"
    elif fault == "partial_artifact":
        receipt["eof"] = False
    elif fault == "generation":
        current["physical"]["generations"][0]["InvocationID"] = "two"
    elif fault == "changed_commitment":
        current["observedArtifactDigest"] = "different"
    elif fault == "unsettled":
        inspection["job"]["mechanicallyConverged"] = False
    responses = {"job.get": inspection, "job.list": page, "artifact.read": receipt}

    async def call(name, args):
        assert name in responses
        return SimpleNamespace(is_error=False, structured_content=responses[name])

    client = SimpleNamespace(call_tool=AsyncMock(side_effect=call))
    live = AsyncMock(return_value=current)
    monkeypatch.setattr(module, "resume_activated", live)
    result = asyncio.run(module.observe_history(client, ref, tmp_path, desired, previous, tree, artifact, tmp_path))
    assert result["status"] == ("UNKNOWN" if fault else "OBSERVED_HISTORICAL_TARGET_CURRENT")
    assert result["nextEffect"] == "OBSERVE_ONLY" and result["authorization"] == "NOT_EVALUATED"
    if fault not in (None, "generation", "changed_commitment"):
        live.assert_not_called()
    else:
        assert live.call_args.kwargs == {"expected_effect": "NOOP"}
