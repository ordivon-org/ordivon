from http.client import IncompleteRead
from itertools import combinations_with_replacement, product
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
        self.discovery = []

    def call_tool(self, name, args):
        if name == "runtime.describe":
            self.discovery.append((args.get("projection"), args["effectBudget"], args["requiredEffects"]))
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
    def test_reattachment_trace_matches_the_eligible_prefix_of_losses(self):
        transport = (
            TimeoutError, BrokenPipeError, ConnectionAbortedError, ConnectionResetError,
            lambda: IncompleteRead(b"private-partial"), lambda: URLError(TimeoutError("private")),
        )
        # A first-page loss has no checked prefix, so its suffix is unobservable.
        schedules = ((0,), (5,), (10,), *combinations_with_replacement((5, 10), 2))
        for factory, mode, limit, losses in product(
            (*transport, PermissionError, RuntimeError), ("bound", "selection", "discover"),
            range(3), schedules,
        ):
            error = factory()
            with self.subTest(cause=type(error).__name__, mode=mode, limit=limit, losses=losses):
                client = PageLoss(error, offsets=losses)
                resumed = losses[:limit] if factory in transport and losses[0] else ()
                if resumed == losses:
                    checked = client.resume(limit, mode)
                    self.assertEqual(checked.text, TEXT)
                    evidence = checked.ref.evidence()
                    last = 10
                else:
                    with self.assertRaises(api.StdoutEvidenceError) as blocked:
                        client.resume(limit, mode)
                    evidence = blocked.exception.as_dict()
                    self.assertEqual(
                        (evidence["reason"], evidence["readDecision"]), ("UNAVAILABLE", "stop")
                    )
                    self.assertNotIn("private", json.dumps(evidence))
                    last = losses[len(resumed)]
                self.assertEqual(evidence.get("reattachedOffsets", []), list(resumed))
                self.assertEqual(evidence["readRetries"], [])

                # One original read per reached page, one requalified resend per recovery.
                calls = ["job.get"] + ([] if mode == "bound" else ["runtime.describe"])
                for offset in range(0, last + 1, 5):
                    calls.append("artifact.read")
                    calls.extend(["job.get", "runtime.describe", "artifact.read"] * resumed.count(offset))
                self.assertEqual(client.calls, calls)
                probe = ("selection" if mode == "selection" else None, ["read"], ["read"])
                self.assertEqual(client.discovery, [probe] * calls.count("runtime.describe"))
                self.assertEqual(client.reads, [
                    {**client.args, "offset": pos, "maxBytes": min(5, len(TEXT) - pos)}
                    for pos in sorted((*range(0, last + 1, 5), *resumed))
                ])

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

    def test_reject_invalid_reattachment_budgets(self):
        for limit in [False, -1, 1.0]:
            with self.assertRaises(ValueError):
                api.PagePolicy(max_reattachments=limit)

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
