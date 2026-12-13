from __future__ import annotations

import argparse
import importlib.util
import json
from typing import Any

from .mcp_http_client import HarnessMcpClient, LoopbackMcpEndpoint, OfficialMcpClient
from .runtime_reattachment import ReattachmentError, SubmissionRef
from .runtime_stdout import PagePolicy, PinnedStdout, StdoutEvidenceError, resume_stdout


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len(obj := dict(pairs)) != len(pairs):
        raise ValueError("duplicate submission key")
    return obj


class _ReadPort:
    def __init__(self, client: HarnessMcpClient):
        self.client = client

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in {"job.get", "runtime.describe", "artifact.read"}:
            raise RuntimeError("not a stdout read")
        # This port consumes the optional official MCP SDK, whose native
        # transport is httpx2. Keep the base wheel importable without the extra.
        import httpx2
        from mcp import MCPError

        try:
            failed, data = self.client.call_tool(name, arguments)
        except httpx2.ReadTimeout:
            raise TimeoutError from None
        except ExceptionGroup as group:
            # A grouped HTTP status or protocol failure is not a lost response.
            if group.split(httpx2.ReadTimeout)[1] is None:
                raise TimeoutError from None
            raise RuntimeError("inconclusive SDK failure") from None
        except (httpx2.HTTPError, httpx2.StreamError, MCPError):
            raise RuntimeError("read unavailable") from None
        if type(failed) is not bool or not isinstance(data, dict):
            raise RuntimeError("missing structured outcome")
        if failed != ("error" in data) or (failed and set(data) != {"error"}):
            raise RuntimeError("incoherent Runtime outcome")
        return data


def inspect_stdout(args: argparse.Namespace) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "schemaVersion": 1,
        "submissionReplayed": False,
        "semanticCompletionEvaluated": False,
    }
    field = "submission"
    try:
        if len(args.submission) > 8192:
            raise ValueError("oversized submission")
        submission = SubmissionRef.parse(json.loads(args.submission, object_pairs_hook=_unique))
        field = "policy"
        policy = PagePolicy.from_args(args)
        field = "runtimeUrl"
        endpoint = LoopbackMcpEndpoint(args.runtime_url)
    except ValueError, RecursionError:
        return {**result, "kind": "ordivon.harness.invalid-input", "field": field}
    if importlib.util.find_spec("mcp") is None:
        return {
            **result,
            "kind": "ordivon.harness.missing-dependency",
            "missing": ["ordivon-harness[mcp]"],
        }
    client = OfficialMcpClient(endpoint, bearer_token_file=args.runtime_bearer_token_file)
    try:
        checked = resume_stdout(_ReadPort(client), submission, policy)
    except (ReattachmentError, StdoutEvidenceError) as error:
        return {**result, **error.as_dict()}
    except OSError, ValueError, RuntimeError, ExceptionGroup:
        return {**result, "kind": "ordivon.harness.read-unavailable", "field": "runtime"}
    if not isinstance(checked.ref, PinnedStdout):
        return {**result, "kind": "ordivon.harness.unbound-output", "field": "stdout"}
    return {
        **result,
        "ok": True,
        "kind": "ordivon.harness.verified-stdout",
        "submission": submission.as_dict(),
        "attemptId": checked.ref.attempt_id,
        "executionDisposition": checked.ref.outcome,
        "stdoutEvidence": checked.ref.evidence(),
    }
