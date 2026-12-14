from __future__ import annotations

import hashlib
from http.client import IncompleteRead
import itertools
import json
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import Mock

import finance_readonly_observation as api
import test_finance_readonly_observation as finance_tests

REQUEST = {"workspaceId": "ws", "clientRequestId": "req"}
BINDING = {**REQUEST, "jobId": "job", "operationDigest": "sha256:" + "a" * 64}
TEXT = "private-output"
DIGEST = "sha256:" + hashlib.sha256(TEXT.encode()).hexdigest()


class Native:
    def __init__(self):
        self.calls = []
        self.reads = []
        self.row = {
            **BINDING,
            "createdAtMs": 1,
            "desiredState": "run",
            "sourceRevision": None,
            "status": "succeeded",
            "attemptState": "succeeded",
            "attemptId": "attempt",
            "executionTerminal": True,
            "deliveryDisposition": "committed",
            "exitCode": 0,
            "executionDisposition": "succeeded",
            "recoveryRequired": False,
            "resultAvailable": True,
            "semanticCompletionEvaluated": False,
            "artifactsAvailable": True,
            "artifactCount": 1,
        }
        self.listing = {"jobs": [self.row], "nextCursor": None}
        self.job = {
            **BINDING,
            "createdAtMs": 1,
            "desiredState": "run",
            "sourceRevision": None,
            "resolution": "succeeded",
            "mechanicallyConverged": True,
            "semanticCompletionEvaluated": False,
        }
        self.attempt = {
            "attemptId": "attempt",
            "state": "succeeded",
            "reservationState": "released",
            "artifactCount": 1,
            "resultAvailable": True,
            "exitCode": 0,
        }
        self.inspection = {
            "schemaVersion": 2,
            "job": self.job,
            "attempts": [self.attempt],
            "attemptsTruncated": False,
            "artifacts": {"byKind": {"stdout": 1}, "count": 1},
        }
        self.args = {
            "schemaVersion": 1,
            "jobId": "job",
            "artifactId": "stdout",
            "offset": 0,
            "expectedDigest": DIGEST,
        }
        self.proposal = {
            "kind": "proposed",
            "name": "artifact.read",
            "arguments": self.args,
            "attemptId": "attempt",
            "retainedBytes": len(TEXT),
            "truncated": False,
        }

    def call_tool(self, name, args):
        self.calls.append(name)
        if name == "workspace.exec":
            raise TimeoutError("private")
        if name == "job.list":
            assert args["limit"] == 2 and "cursor" not in args
            if args["clientRequestId"] != "req":
                return {"jobs": [], "nextCursor": None}
            assert args == {**REQUEST, "limit": 2}
            return self.listing
        if name == "job.get":
            assert args["jobId"] == "job" and args["eventLimit"] == 1
            if "artifactRead" not in args:
                return self.inspection
            assert args["artifactRead"]["kind"] == "stdout"
            self.args.setdefault("maxBytes", args["artifactRead"]["maxBytes"])
            return {**self.inspection, "artifactRead": self.proposal}
        if name == "runtime.describe":
            assert "expectedDigest" in args["availableInputKeys"]
            return {
                "effectMatches": [finance_tests.DiscoveryTests.row],
                "effectCeiling": ["read"],
                "inputKeySelection": {"kind": "unique_key_match", "tool": "artifact.read"},
            }
        assert name == "artifact.read"
        self.reads.append(args)
        start = args["offset"]
        end = min(start + args["maxBytes"], len(TEXT))
        return {
            "jobId": "job",
            "artifactId": "stdout",
            "offset": start,
            "nextOffset": end,
            "eof": end == len(TEXT),
            "content": TEXT[start:end],
            "digest": DIGEST,
        }


def submit(client, mode="lookup"):
    return api.submit_once(
        client,
        {"clientRequestId": "req", "execution": {"workspaceId": "ws"}},
        owner="fixture",
        operation="test",
        on_response_loss=mode,
    )


def recover(client, mode="bound", pages=8):
    return api.resume_stdout(
        client, api.SubmissionRef.parse(BINDING), api.PagePolicy(mode, 5, pages)
    )


class Rejoin(unittest.TestCase):
    def test_association_is_not_a_receipt(self):
        client = Native()
        with self.assertRaises(api.ReattachmentError) as caught:
            submit(client)
        self.assertEqual(client.calls, ["workspace.exec", "job.list"])
        d = caught.exception.as_dict()
        self.assertEqual(d["reason"], "request_only")
        self.assertEqual(d["missing"], ["originalSubmission"])
        self.assertEqual(d["candidateJobId"], "job")
        self.assertNotIn("operationDigest", d)
        self.assertNotIn("private", json.dumps(d))
        self.assertIs(d["submissionReplayed"], False)

    def test_incomplete_and_denied_errors_cannot_become_read_permission(self):
        for err in (
            {"code": "ACCESS_DENIED"},
            {"code": "INVALID_REQUEST"},
            {"code": "IO_ERROR", "commitState": "not_committed"},
            {"code": "IO_ERROR", "retryClass": "never"},
            {"code": "IO_ERROR"},
            {"code": "bad private"},
        ):
            for raised in (False, True):
                client = Mock()
                fault = RuntimeError("private")
                fault.tool_name, fault.error, fault.error_envelope_complete = (
                    "workspace.exec",
                    err,
                    True,
                )
                client.call_tool.side_effect = [fault if raised else {"error": err}]
                with self.assertRaises(api.ReattachmentError) as caught:
                    submit(client)
                self.assertEqual(client.call_tool.call_count, 1)
                self.assertNotIn("private", json.dumps(caught.exception.as_dict()))
        client = Mock()
        client.call_tool.side_effect = [TimeoutError(), {"error": {"code": "ACCESS_DENIED"}}]
        with self.assertRaises(api.ReattachmentError) as caught:
            submit(client)
        self.assertEqual(caught.exception.as_dict()["ownerCode"], "ACCESS_DENIED")
        self.assertEqual(caught.exception.as_dict()["tool"], "job.list")

    def test_release_admission_preserves_retry_facts_without_granting_replay(self):
        facts = {
            "origin": "runtime_core",
            "commitState": "not_started",
            "retryAfterMs": 1000,
            "retryClass": "safe_same_request",
            "retryable": True,
        }
        err = {**facts, "code": "DEPLOYMENT_IN_PROGRESS", "message": "private"}
        for scope in ("structured", "adapter", "incomplete"):
            client = Mock()
            exc = RuntimeError("private")
            exc.tool_name, exc.error, exc.error_envelope_complete = (
                "workspace.exec",
                err,
                scope == "adapter",
            )
            client.call_tool.side_effect = [{"error": err} if scope == "structured" else exc]
            with self.assertRaises(api.ReattachmentError) as caught:
                submit(client)
            result = caught.exception.as_dict()
            self.assertEqual(result["ownerCode"], "DEPLOYMENT_IN_PROGRESS")
            self.assertEqual(result["nextChecks"], [])
            if scope == "incomplete":
                self.assertNotIn("ownerRecovery", result)
            else:
                self.assertEqual(result["ownerRecovery"], {"kind": "observed", **facts})
            self.assertNotIn("private", json.dumps(result))
            self.assertEqual(client.call_tool.call_count, 1)

    def test_only_transport_loss_opens_the_lookup_branch(self):
        denied = HTTPError("fixture", 403, "private", {}, None)
        self.addCleanup(denied.close)
        for error in (
            denied,
            PermissionError(),
            FileNotFoundError(),
            RuntimeError("private"),
            URLError("private"),
        ):
            client = Mock()
            client.call_tool.side_effect = [error]
            with self.assertRaises(api.ReattachmentError):
                submit(client)
            self.assertEqual(client.call_tool.call_count, 1)
        for error in (TimeoutError(), URLError(TimeoutError()), ConnectionResetError()):
            client = Mock()
            client.call_tool.side_effect = [error, {"jobs": [], "nextCursor": None}]
            with self.assertRaises(api.ReattachmentError):
                submit(client)
            self.assertEqual(client.call_tool.call_count, 2)

    def test_receipt_is_a_closed_product(self):
        for obj in (
            None,
            [],
            {**BINDING, "op": "exec"},
            {**BINDING, "operationDigest": "d"},
            *({**BINDING, k: v} for k in BINDING for v in (True, 2, None, " ", " x")),
            *({a: b for a, b in BINDING.items() if a != k} for k in BINDING),
        ):
            with self.assertRaises(ValueError):
                api.SubmissionRef.parse(obj)

    def test_all_four_coordinates_must_come_from_the_prior(self):
        other = ("foreign", "other", "job2", "sha256:" + "b" * 64)
        for mask in itertools.product((0, 1, 2, 3), repeat=len(BINDING)):
            client = Native()
            for key, value, switch in zip(BINDING, other, mask, strict=True):
                if switch == 1:
                    client.job[key] = value
                elif switch == 2:
                    client.job.pop(key)
                elif switch == 3:
                    client.job[key] = None
            if not any(mask):
                self.assertEqual(recover(client).text, TEXT)
                continue
            with self.assertRaises(api.ReattachmentError):
                recover(client)
            self.assertEqual(client.calls, ["job.get"])

    def test_association_only_needs_one_exhaustive_request_page(self):
        for part, key, value in (
            ("listing", "nextCursor", "more"),
            ("listing", "jobs", []),
            ("listing", "jobs", [{}, {}]),
            ("listing", "error", {"code": "IO_ERROR"}),
            ("row", "workspaceId", "other"),
            ("row", "clientRequestId", "other"),
            ("row", "operationDigest", "other"),
            ("row", "jobId", True),
            ("row", "createdAtMs", True),
        ):
            client = Native()
            getattr(client, part)[key] = value
            with self.assertRaises(api.ReattachmentError) as caught:
                submit(client)
            self.assertEqual(client.calls, ["workspace.exec", "job.list"])
            self.assertNotIn("candidateJobId", caught.exception.as_dict())

    def test_prior_query_exposes_exact_read_only_next_step_without_polling(self):
        for fault in (TimeoutError("private"), None):
            client = Native()
            requests = []

            def observe(name, args):
                requests.append((name, args))
                if fault:
                    raise fault
                client.job.update(resolution=None, mechanicallyConverged=False)
                client.attempt.update(state="running", resultAvailable=False)
                return client.call_tool(name, args)

            with self.assertRaises(api.ReattachmentError) as caught:
                recover(Mock(call_tool=observe))
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0][0], "job.get")
            report = caught.exception.as_dict()
            self.assertEqual(report["reason"], "response_lost" if fault else "unsettled")
            self.assertEqual(report["submission"], BINDING)
            self.assertEqual(
                report["nextChecks"],
                [{"tool": "job.get", "arguments": requests[0][1], "effect": "read"}],
            )
            self.assertNotIn("private", json.dumps(report))

    def test_page_loss_keeps_the_same_digest_and_never_reopens_submission(self):
        class Lost(Native):
            def call_tool(self, name, args):
                result = super().call_tool(name, args)
                if name == "artifact.read" and args["offset"] == 5:
                    raise IncompleteRead(b"private")
                return result

        client = Lost()
        with self.assertRaises(api.StdoutEvidenceError) as caught:
            recover(client)
        diagnostic = caught.exception.as_dict()
        self.assertEqual(diagnostic["expectedPage"]["arguments"], client.reads[1])
        self.assertEqual(client.reads[1]["expectedDigest"], DIGEST)
        self.assertNotIn("private", json.dumps(diagnostic))
        self.assertEqual(client.calls, ["job.get", "artifact.read", "artifact.read"])

    def test_only_bound_committed_current_output_is_read(self):
        for part, key, value in [
            ("attempt", "exitCode", 17),
            ("attempt", "artifactCount", True),
            ("attempt", "reservationState", "active"),
            ("job", "desiredState", "cancelled"),
            ("inspection", "schemaVersion", True),
            ("job", "resolution", "failed"),
            ("job", "createdAtMs", True),
            ("job", "sourceRevision", " "),
            ("job", "mechanicallyConverged", 1),
            ("job", "semanticCompletionEvaluated", True),
            ("inspection", "attemptsTruncated", 1),
            ("inspection", "attempts", []),
            ("inspection", "attempts", [{}, {}]),
            ("attempt", "attemptId", "old"),
            ("attempt", "state", "failed"),
            ("attempt", "exitCode", False),
            ("proposal", "kind", "pending"),
            ("proposal", "kind", "missing"),
            ("proposal", "kind", "ambiguous"),
            ("proposal", "name", "job.observe"),
            ("proposal", "attemptId", "foreign"),
            ("proposal", "truncated", 0),
            ("proposal", "retainedBytes", True),
            ("proposal", "retainedBytes", 3000001),
            ("args", "schemaVersion", True),
            ("args", "offset", False),
            ("args", "maxBytes", 12),
            ("args", "expectedDigest", None),
            ("args", "artifactId", ""),
            ("args", "jobId", "foreign"),
            ("args", "force", True),
        ]:
            client = Native()
            getattr(client, part)[key] = value
            with (
                self.subTest(part=part, key=key, value=value),
                self.assertRaises(api.ReattachmentError),
            ):
                recover(client)
            self.assertFalse(client.reads)

    def test_history_is_not_a_reason_to_discard_the_verified_current_attempt(self):
        client = Native()
        client.inspection["attemptsTruncated"] = True
        client.inspection["artifacts"] = {"count": 3, "byKind": {"stdout": 2, "stderr": 1}}
        self.assertEqual(recover(client).text, TEXT)
        client.proposal["attemptId"] = "past"
        with self.assertRaises(api.ReattachmentError):
            recover(client)
        self.assertEqual(len(client.reads), 3)

    def test_failed_process_can_supply_bytes_but_no_success(self):
        client = Native()
        client.row.update(
            status="failed", attemptState="failed", executionDisposition="failed", exitCode=2
        )
        client.job["resolution"] = "failed"
        client.attempt.update(state="failed", exitCode=2)
        verified = recover(client)
        self.assertEqual((verified.text, verified.ref.outcome), (TEXT, "failed"))

    def test_inventory_and_lookup_authority_are_required(self):
        for change in (
            {"count": 0},
            {"count": True},
            {"byKind": {}},
            {"byKind": {"stdout": False}},
        ):
            client = Native()
            client.inspection["artifacts"].update(change)
            with self.assertRaises(api.ReattachmentError):
                recover(client)
            self.assertFalse(client.reads)
        client = Mock()
        client.call_tool.return_value = {"error": {"code": "ACCESS_DENIED", "detail": "private"}}
        with self.assertRaises(api.ReattachmentError) as caught:
            recover(client)
        report = caught.exception.as_dict()
        self.assertEqual(report["tool"], "job.get")
        self.assertEqual(report["nextChecks"], [])
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(client.call_tool.call_count, 1)

    def test_decision_product(self):
        for states in itertools.product((True, False, 1, 0, None), repeat=5):
            client = Native()
            converged, semantic, exact, truncated, history = states
            client.job.update(mechanicallyConverged=converged, semanticCompletionEvaluated=semantic)
            client.attempt.update(resultAvailable=exact)
            client.proposal["truncated"] = truncated
            client.inspection["attemptsTruncated"] = history
            if (
                converged is True
                and semantic is False
                and exact is True
                and truncated is False
                and type(history) is bool
            ):
                self.assertEqual(recover(client).text, TEXT)
            else:
                with self.assertRaises(api.ReattachmentError):
                    recover(client)
                self.assertEqual(client.calls, ["job.get"])

    def test_digest_is_pinned_on_every_page_and_no_authority_is_granted(self):
        for mode in ("discover", "selection", "bound"):
            client = Native()
            result = recover(client, mode)
            self.assertEqual(result.text, TEXT)
            self.assertEqual(
                client.calls,
                ["job.get"]
                + ([] if mode == "bound" else ["runtime.describe"])
                + ["artifact.read"] * 3,
            )
            self.assertEqual(
                client.reads,
                [
                    {**client.args, "offset": n, "maxBytes": min(5, len(TEXT) - n)}
                    for n in (0, 5, 10)
                ],
            )
        client = Native()
        client.args["expectedDigest"] = "sha256:" + "e" * 64
        with self.assertRaises(api.StdoutEvidenceError):
            recover(client)
        self.assertEqual(len(client.reads), 1)

    def test_policy_denial_does_not_activate_an_alternate_route(self):
        for mode, pages in (("manifest_only", 8), ("bound", 2)):
            client = Native()
            with self.assertRaises(api.ReattachmentError):
                recover(client, mode, pages)
            self.assertFalse(client.reads)
