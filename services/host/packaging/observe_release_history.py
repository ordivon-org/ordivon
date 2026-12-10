"""Read-only Host release settlement through an existing authenticated Runtime session.

This consumer never calls job.observe, workspace.exec, or an effect admission API.
Explicit historical references are not a complete inventory of logical intents.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp import Client
from observe_running_release import resume_activated


@dataclass(frozen=True)
class ReceiptRef:
    job_id: str
    workspace_id: str
    request_id: str
    operation_digest: str
    attempt_id: str
    stdout_digest: str


async def read_receipt(client: Client, ref: ReceiptRef) -> dict[str, Any]:
    """Read only the exact principal-scoped historical receipt; fail closed."""
    async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await client.call_tool(name, args)
        if result.is_error or not isinstance(result.structured_content, dict):
            raise ValueError("Runtime history not established")
        return result.structured_content

    def require(value: bool) -> None:
        if not value:
            raise ValueError("Runtime receipt differs from commitment")

    inspection = await call("job.get", {"jobId": ref.job_id, "eventLimit": 1})
    job = inspection["job"]
    identity = {
        "jobId": ref.job_id, "workspaceId": ref.workspace_id,
        "clientRequestId": ref.request_id, "operationDigest": ref.operation_digest,
    }
    require(inspection["migrationVersion"] == 0)
    require(all(job[k] == v for k, v in identity.items()))
    require(job["mechanicallyConverged"] is True)
    require(job["semanticCompletionEvaluated"] is False)
    require(job["resolution"] == "succeeded")
    require(inspection["attemptsTruncated"] is False)
    attempts = inspection["attempts"]
    require(len(attempts) == 1)
    attempt = attempts[0]
    require(attempt["attemptId"] == ref.attempt_id)
    require(attempt["state"] == "succeeded" and attempt["resultAvailable"] is True)
    require(attempt["truncatedArtifacts"] == 0 and inspection["artifacts"]["truncated"] == 0)
    page = await call("job.list", {
        "clientRequestId": ref.request_id, "workspaceId": ref.workspace_id, "limit": 2,
    })
    require(page.get("nextCursor") is None and len(page["jobs"]) == 1)
    row = page["jobs"][0]
    require(all(row[k] == v for k, v in identity.items()))
    require(row["attemptId"] == ref.attempt_id and row["executionTerminal"] is True)
    require(row["recoveryRequired"] is False and row["executionDisposition"] == "succeeded")
    artifact_id = ref.attempt_id + ".stdout"
    artifact = await call("artifact.read", {
        "jobId": ref.job_id, "artifactId": artifact_id, "offset": 0, "maxBytes": 65536,
    })
    raw = artifact["content"].encode("utf-8")
    require(artifact["jobId"] == ref.job_id and artifact["artifactId"] == artifact_id)
    require(artifact["offset"] == 0 and artifact["nextOffset"] == len(raw) and artifact["eof"] is True)
    require(artifact["digest"] == ref.stdout_digest == "sha256:" + hashlib.sha256(raw).hexdigest())
    observations = [
        json.loads(line) for line in artifact["content"].splitlines() if line.startswith("{")
    ]
    require(len(observations) == 1)
    result = observations[0]
    require(result["status"] == "OBSERVED" and result["execution"] == result["nextEffect"] == "NOOP")
    return result


async def observe_history(
    client: Client, ref: ReceiptRef, repo: Path, desired: str, previous: str,
    tree: str, artifact: str, uv: Path,
) -> dict[str, Any]:
    """Compose historical NOOP with the existing qualified live NOOP consumer."""
    boundary = {
        "historicalCoverage": "EXPLICIT_RECEIPT_ONLY",
        "authorization": "NOT_EVALUATED",
        "semanticCompletionEvaluated": False,
        "nextEffect": "OBSERVE_ONLY",
    }
    try:
        past = await read_receipt(client, ref)
        current = await resume_activated(
            repo, desired, previous, tree, artifact, uv, expected_effect="NOOP",
        )
        for observation in (past, current):
            if (
                observation["status"] != "OBSERVED"
                or observation["execution"] != "NOOP"
                or observation["nextEffect"] != "NOOP"
                or observation["desiredCommit"] != desired
                or observation["desiredHostTree"] != tree
                or observation["observedArtifactDigest"] != artifact
            ):
                raise ValueError("historical or live commitment differs")
        if past["physical"] != current["physical"]:
            raise ValueError("physical generation differs")
        return {
            **boundary, "status": "OBSERVED_HISTORICAL_TARGET_CURRENT",
            "jobId": ref.job_id, "operationDigest": ref.operation_digest,
            "artifactDigest": ref.stdout_digest, "physical": current["physical"],
        }
    except Exception as exc:
        return {**boundary, "status": "UNKNOWN", "reason": type(exc).__name__}
