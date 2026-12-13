from __future__ import annotations

import hashlib
import itertools
import json
from unittest.mock import patch

from ordivon_harness.cli import main
from ordivon_harness.mcp_http_client import OfficialMcpClient


REF = {
    "workspaceId": "ws",
    "clientRequestId": "req",
    "jobId": "job",
    "operationDigest": "sha256:" + "1" * 64,
}


def invoke(capsys, raw=json.dumps(REF), url="http://127.0.0.1:8897/mcp", *options):
    rc = main(
        [
            "inspect-stdout",
            raw,
            "--runtime-url",
            url,
            "--runtime-bearer-token-file",
            "/not-a-real-file",
            *options,
        ]
    )
    reply = capsys.readouterr()
    assert "secret" not in reply.out + reply.err
    assert rc == 1
    result = json.loads(reply.out)
    assert (
        result["ok"]
        is result["semanticCompletionEvaluated"]
        is result["submissionReplayed"]
        is False
    )
    return result


def test_unbound_cli_never_calls_runtime(capsys):
    with patch.object(OfficialMcpClient, "call_tool") as call:
        for choices in itertools.product((False, True), repeat=4):
            if not all(choices):
                raw = {key: REF[key] for key, include in zip(REF, choices) if include}
                assert invoke(capsys, json.dumps(raw))["field"] == "submission"
        for raw in [
            json.dumps(REF)[:-1] + ', "jobId":"job"}',
            json.dumps({**REF, "attemptId": "guessed"}),
            json.dumps({**REF, "clientRequestId": False}),
            " " * 8193 + json.dumps(REF),
        ]:
            assert invoke(capsys, raw)["field"] == "submission"
        assert invoke(capsys, url="https://example.invalid/mcp")["field"] == "runtimeUrl"
        for width in ("3", "0", "1048577"):
            assert (
                invoke(
                    capsys, json.dumps(REF), "http://127.0.0.1:1/mcp", "--stdout-page-bytes", width
                )["field"]
                == "policy"
            )
        call.assert_not_called()


def test_preserve_rejection_not_transport_text(capsys):
    for state, retry in [
        ("not_committed", "safe_same_request"),
        ("unknown", "reconcile_first"),
        ("not_started", "never"),
    ]:
        native = {
            "code": "AUTHORIZATION_DENIED" if retry == "never" else "IO_ERROR",
            "message": "secret",
            "commitState": state,
            "retryClass": retry,
            "origin": "runtime_core",
            "retryable": retry != "never",
        }
        with patch.object(
            OfficialMcpClient, "call_tool", return_value=(True, {"error": native})
        ) as call:
            out = invoke(capsys)
            assert out["ownerRecovery"]["commitState"] == state
            assert out["ownerRecovery"]["retryClass"] == retry
            assert out["ownerCode"] == native["code"]
            assert call.call_count == 1
            assert call.call_args.args[0] == "job.get"
        for mixed in [
            (True, {"error": native, "job": REF}),
            (False, {"error": native}),
            (True, {"content": [{"type": "text", "text": "secret"}]}),
        ]:
            with patch.object(OfficialMcpClient, "call_tool", return_value=mixed) as call:
                out = invoke(capsys)
                assert "ownerRecovery" not in out
                assert call.call_count == 1


def _failed_stdout():
    text = "secret-output"
    digest = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    request = dict(
        schemaVersion=1, jobId="job", artifactId="out", offset=0, maxBytes=16, expectedDigest=digest
    )
    job = dict(
        **REF,
        desiredState="run",
        semanticCompletionEvaluated=False,
        createdAtMs=1,
        mechanicallyConverged=True,
        resolution="failed",
    )
    inspection = {
        "schemaVersion": 2,
        "job": job,
        "attempts": [
            {
                "state": "failed",
                "resultAvailable": True,
                "attemptId": "a",
                "reservationState": "released",
                "exitCode": 3,
                "artifactCount": 1,
            }
        ],
        "attemptsTruncated": False,
        "artifacts": {"count": 1, "byKind": {"stdout": 1}},
        "artifactRead": {
            "kind": "proposed",
            "name": "artifact.read",
            "attemptId": "a",
            "truncated": False,
            "retainedBytes": len(text),
            "arguments": request,
        },
    }
    page = dict(
        jobId="job",
        artifactId="out",
        digest=digest,
        offset=0,
        content=text,
        nextOffset=len(text),
        eof=True,
    )
    return inspection, page


def test_proposed_stdout_requires_a_possible_current_and_history_partition(capsys):
    from collections import Counter
    from unittest.mock import Mock

    from ordivon_harness.runtime_reattachment import (
        ReattachmentError, SubmissionRef, inspect_stdout,
    )

    inspection, _ = _failed_stdout()
    current = inspection["attempts"][0]
    receipt = SubmissionRef.parse(REF)
    # Independent oracle: project all assignments, not the consumer's inequality.
    client = Mock()
    client.call_tool.return_value = inspection
    for total in range(1, 7):
        for selected in range(1, total + 1):
            current["artifactCount"] = selected
            inspection["attemptsTruncated"] = selected < total
            cases = {}
            for kinds in itertools.product(("stdout", "stderr"), repeat=total):
                cases.setdefault(kinds.count("stdout"), set()).add(kinds[:selected].count("stdout"))
            for outputs, counts in cases.items():
                inventory = Counter(["stdout"] * outputs + ["stderr"] * (total - outputs))
                inspection["artifacts"] = {"count": total, "byKind": dict(inventory)}
                try:
                    inspect_stdout(client, receipt, 16, 16)
                except ReattachmentError as error:
                    assert error.field == "stdout" and 1 not in counts
                else:
                    assert 1 in counts, (total, selected, outputs)
    for groups, reason, field in (
        ({"stdout": 2}, "conflict", "stdout"),
        ({"stdout": 1, "stderr": 2}, "conflict", "byKind"),
        ({"stdout": 1, "stderr": True}, "invalid", "byKind"),
        ({"stdout": 1, "stderr": 1, "other": 0}, "invalid", "byKind"),
    ):
        current["artifactCount"] = 2
        inspection["attemptsTruncated"] = False
        inspection["artifacts"] = {"count": 2, "byKind": groups}
        with patch.object(OfficialMcpClient, "call_tool", return_value=(False, inspection)) as call:
            result = invoke(capsys, json.dumps(REF), "http://127.0.0.1:1/mcp",
                            "--stdout-page-bytes", "16")
            assert (result["reason"], result["field"]) == (reason, field)
            assert [c.args[0] for c in call.call_args_list] == ["job.get"]


def test_read_failed_job_verifies_bytes_without_replaying_or_leaking_them(capsys):
    inspection, page = _failed_stdout()
    request, text, digest = inspection["artifactRead"]["arguments"], page["content"], page["digest"]
    with patch.object(
        OfficialMcpClient, "call_tool", side_effect=[(False, inspection), (False, page)]
    ) as call:
        rc = main(
            [
                "inspect-stdout",
                json.dumps(REF),
                "--runtime-url",
                "http://127.0.0.1:1/mcp",
                "--runtime-bearer-token-file",
                "/not-a-real-file",
                "--stdout-mode",
                "bound",
                "--stdout-page-bytes",
                "16",
            ]
        )
        stream = capsys.readouterr()
        assert rc == 0 and text not in stream.out + stream.err
        result = json.loads(stream.out)
        assert result["ok"] and result["executionDisposition"] == "failed"
        assert result["stdoutEvidence"]["digest"] == digest
        assert result["submissionReplayed"] is result["semanticCompletionEvaluated"] is False
        assert [x.args[0] for x in call.call_args_list] == ["job.get", "artifact.read"]
        assert call.call_args.args[1] == {**request, "maxBytes": len(text)}


def test_optional_sdk_obligation_and_missing_transport_are_not_native_rejection(capsys):
    import httpx2

    with (
        patch("importlib.util.find_spec", return_value=None),
        patch.object(OfficialMcpClient, "call_tool") as call,
    ):
        assert invoke(capsys)["missing"] == ["ordivon-harness[mcp]"]
        call.assert_not_called()
    for exception, should_recheck in [
        (httpx2.ReadTimeout("secret"), True),
        (ExceptionGroup("secret", [httpx2.ReadTimeout("secret")]), True),
        (ExceptionGroup("secret", [httpx2.ReadTimeout("secret"), ValueError("secret")]), False),
        (httpx2.ConnectError("secret"), False),
    ]:
        with patch.object(OfficialMcpClient, "call_tool", side_effect=exception) as call:
            result = invoke(capsys)
            assert call.call_count == 1 and "ownerRecovery" not in result
            assert bool(result["nextChecks"]) is should_recheck
            if should_recheck:
                assert result["nextChecks"] == [
                    {
                        "tool": "job.get",
                        "effect": "read",
                        "arguments": call.call_args.args[1],
                    }
                ]


def test_cli_transport_does_not_expose_mutating_or_unbound_routes():
    from unittest.mock import Mock

    import pytest
    from ordivon_harness.stdout_cli import _ReadPort

    client = Mock()
    port = _ReadPort(client)
    for name in ("workspace.exec", "job.observe", "job.cancel", "job.list", "anything"):
        with pytest.raises(RuntimeError):
            port.call_tool(name, {})
    client.call_tool.assert_not_called()
