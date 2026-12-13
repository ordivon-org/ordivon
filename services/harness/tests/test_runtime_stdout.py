from http.client import IncompleteRead
import json
import unittest
from urllib.error import URLError

import runtime_stdout as api
from runtime_reattachment import ReattachmentError
from test_runtime_reattachment import BINDING, Native, TEXT


class PageLoss(Native):
    def __init__(self, failure=None, mutate=None, offsets=(5,)):
        super().__init__()
        self.failure = failure or IncompleteRead(b"private-partial")
        self.mutate = mutate
        self.offsets = list(offsets)

    def call_tool(self, name, args):
        result = super().call_tool(name, args)
        if name == "artifact.read" and self.offsets and self.offsets[0] == args["offset"]:
            self.offsets.pop(0)
            if self.mutate:
                self.mutate(self)
            raise self.failure
        return result

    def resume(self, limit=1, mode="selection"):
        return api.resume_stdout(
            self, api.SubmissionRef.parse(BINDING),
            api.PagePolicy(mode, 5, 3, max_reattachments=limit),
        )


class ResumeBoundPages(unittest.TestCase):
    def test_exact_page_only_after_same_receipt_and_fresh_discovery(self):
        for cause in [IncompleteRead(b"private"), URLError(TimeoutError()), ConnectionResetError()]:
            with self.subTest(cause=type(cause).__name__):
                client = PageLoss(cause)
                checked = client.resume()
                self.assertEqual(checked.text, TEXT)
                self.assertEqual(checked.ref.evidence()["reattachedOffsets"], [5])
                self.assertEqual(client.reads[1], client.reads[2])
                self.assertEqual([p["offset"] for p in client.reads], [0, 5, 5, 10])
                sequence = ["job.get", "runtime.describe", "artifact.read", "artifact.read"]
                self.assertEqual(client.calls, sequence * 2)

    def test_each_authoritative_change_invalidates_the_prefix(self):
        def new_attempt(c):
            c.row["attemptId"] = c.attempt["attemptId"] = c.proposal["attemptId"] = "new"

        def new_epoch(c):
            c.row["createdAtMs"] = c.job["createdAtMs"] = 2

        for mutate in (
            new_attempt, new_epoch, lambda c: c.args.update(artifactId="new"),
            lambda c: c.args.update(expectedDigest="sha256:" + "1" * 64),
            lambda c: c.proposal.update(retainedBytes=13),
            lambda c: c.job.update(sourceRevision="new"),
            lambda c: c.job.update(workspaceSourceDigest="sha256:" + "9" * 64),
            lambda c: c.job.update(mechanicallyConverged=False),
            lambda c: c.attempt.update(reservationState="held"),
            lambda c: c.attempt.update(resultAvailable=False),
        ):
            with self.subTest(change=mutate):
                client = PageLoss(mutate=mutate)
                with self.assertRaises((ReattachmentError, api.StdoutEvidenceError)) as blocked:
                    client.resume()
                self.assertNotIn("private", json.dumps(blocked.exception.as_dict()))
                self.assertNotIn("job.list", client.calls)
                self.assertEqual(client.calls.count("job.get"), 2)
                self.assertEqual(len(client.reads), 2)

    def test_no_implicit_retry_or_budget_reset(self):
        for limit in [False, -1, 1.0]:
            with self.assertRaises(ValueError):
                api.PagePolicy(max_reattachments=limit)
        for cause, offsets, limit, reads in [
            (PermissionError(), (5,), 1, 2), (RuntimeError(), (5,), 1, 2),
            (TimeoutError(), (0,), 1, 1), (TimeoutError(), (5,), 0, 2),
            (TimeoutError(), (5, 10), 1, 4), (TimeoutError(), (5, 5), 1, 3),
        ]:
            client = PageLoss(cause, offsets=offsets)
            with self.assertRaises(api.StdoutEvidenceError) as blocked:
                client.resume(limit)
            self.assertEqual(len(client.reads), reads)
            self.assertNotIn("private", json.dumps(blocked.exception.as_dict()))
        client = PageLoss(offsets=(5, 10))
        self.assertEqual(client.resume(2).ref.evidence()["reattachedOffsets"], [5, 10])

    def test_revoked_read_and_corrupt_prefix_cannot_be_accepted(self):
        class Revoke(PageLoss):
            def call_tool(self, name, args):
                result = super().call_tool(name, args)
                if name == "runtime.describe" and self.reads:
                    result["effectCeiling"] = []
                return result

        revoked = Revoke()
        with self.assertRaises(api.StdoutEvidenceError):
            revoked.resume()
        self.assertEqual(len(revoked.reads), 2)

        class Corrupt(PageLoss):
            def call_tool(self, name, args):
                result = super().call_tool(name, args)
                if name == "artifact.read" and args["offset"] == 0:
                    result["content"] = "wrong"
                return result

        with self.assertRaises(api.StdoutEvidenceError) as rejected:
            Corrupt().resume()
        self.assertEqual(rejected.exception.field, "digest")
