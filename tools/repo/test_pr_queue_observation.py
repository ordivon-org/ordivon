"""Operator-facing PR observations. The fake provider supplies data, never authority."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
REPO = "ordivon-org/ordivon"
P, G, M = "1" * 40, "2" * 40, "3" * 40


def response(**changes):
    row = dict(number=7, state="OPEN", isDraft=False, headRefOid=P, baseRefName="main",
               isInMergeQueue=False, isMergeQueueEnabled=True, mergeStateStatus="CLEAN",
               autoMergeRequest={"enabledAt": "2026-01-01T00:00:00Z"},
               mergeQueueEntry=None, mergeCommit=None)
    row.update(changes)
    return {"data": {"repository": {"nameWithOwner": REPO, "pullRequest": row}}}


def queued():
    return response(isInMergeQueue=True, autoMergeRequest=None, mergeQueueEntry={
        "id": "QE_one", "headCommit": {"oid": G}, "baseCommit": {"oid": M},
        "enqueuedAt": "2026-01-01T00:00:00Z", "position": 1, "state": "AWAITING_CHECKS"})


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((HERE / "pr_queue_observation.py").is_file(),
                        "operator entry for native PR queue facts does not exist")
        import pr_queue_observation as q
        self.q = q
        self.t = q.Target(REPO, 7, "main", P)

    def test_native_auto_intent_and_membership_are_independent(self):
        for auto, obj in [(True, response()), (False, queued())]:
            row = self.q.project(self.t, obj)
            self.assertEqual(row["queue"]["standing"], "ABSENT_AT_READ" if auto else "PRESENT")
            self.assertEqual(row["autoMergeEnabledAt"] is not None, auto)
            if not auto:
                self.assertEqual(row["queue"]["groupHeadOid"], G)
                self.assertNotEqual(row["headOid"], G)

    def test_pending_group_head_is_not_absent_membership(self):
        b = queued(); b["data"]["repository"]["pullRequest"]["mergeQueueEntry"]["headCommit"] = None
        self.assertEqual(self.q.project(self.t, b)["queue"]["standing"], "PRESENT")
        self.assertIsNone(self.q.project(self.t, b)["queue"]["groupHeadOid"])

    def test_landing_requires_merged_state_and_provider_oid(self):
        self.assertEqual(self.q.project(self.t, response(state="MERGED", mergeCommit={"oid": M}))["mergedOid"], M)
        self.assertIsNone(self.q.project(self.t, response(state="OPEN", mergeCommit={"oid": M}))["mergedOid"])
        with self.assertRaises(self.q.Unobserved):
            self.q.project(self.t, response(state="MERGED", mergeCommit=None))

    def test_never_infer_absent_from_error_missing_field_or_wrong_identity(self):
        missing = response(); del missing["data"]["repository"]["pullRequest"]["mergeQueueEntry"]
        wrong_repo = response(); wrong_repo["data"]["repository"]["nameWithOwner"] = "else/repo"
        rows = [({"data": response()["data"], "errors": [{"message": "partial"}]}, "GRAPHQL_ERRORS"),
                (missing, "INCOMPLETE_FIELDS"), (response(isInMergeQueue=True), "INCONSISTENT_MEMBERSHIP"),
                (wrong_repo, "TARGET_MISMATCH"), (response(baseRefName="release"), "TARGET_MISMATCH"),
                (response(headRefOid=G), "HEAD_MOVED")]
        for row, why in rows:
            with self.subTest(why=why), self.assertRaises(self.q.Unobserved) as ctx:
                self.q.project(self.t, row)
            self.assertEqual(ctx.exception.reason, why)

    def test_exact_group_check_and_final_readback(self):
        obs = {"headSha": G, "workflowEvent": "merge_group", "workflowPath": ".github/workflows/ci.yml",
               "checkName": "root-verification", "workflowRunId": 88, "workflowRunAttempt": 2,
               "checkRunId": 889, "status": "completed", "conclusion": "success"}
        reinserted, advanced = queued(), queued()
        reinserted["data"]["repository"]["pullRequest"]["mergeQueueEntry"]["enqueuedAt"] = "2026-01-02T00:00:00Z"
        advanced["data"]["repository"]["pullRequest"]["mergeQueueEntry"]["position"] = 2
        for variant, final, standing in [
                (obs, reinserted, "GROUP_CHANGED_DURING_READ"), (obs, advanced, "OBSERVED"),
                (obs, queued(), "OBSERVED"), ({**obs, "workflowEvent": "push"}, queued(), "CHECK_SCOPE_MISMATCH"),
                ({**obs, "headSha": P}, queued(), "CHECK_SCOPE_MISMATCH"),
                ({**obs, "workflowRunId": 89}, queued(), "CHECK_SCOPE_MISMATCH"),
                (obs, response(), "GROUP_CHANGED_DURING_READ")]:
            reader = self.q.Reader(REPO)
            with self.subTest(standing=standing), patch.object(reader, "read_pr", side_effect=[queued(), final]), patch.object(self.q, "observe_check_once", return_value=variant) as check:
                out = self.q.observe(reader, self.t, 88)
                self.assertEqual(out["groupCheck"]["standing"], standing)
                check.assert_called_once_with(reader, REPO, G, "root-verification", workflow_run_id=88)

    def test_cli_single_native_observation_no_mutation(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp) / "gh"
            fake.write_text(f"#!{sys.executable}\nimport os,json,sys\n"
                            "with open(os.environ['CALLS'],'a') as f: print(json.dumps(sys.argv[1:]),file=f)\n"
                            "print(os.environ['GRAPH'])\n")
            fake.chmod(0o755)
            calls = Path(temp) / "calls"
            p = subprocess.run([sys.executable, "-B", str(HERE / "pr_queue_observation.py"), "7", "--expect-head", P],
                               env={**os.environ, "PATH": temp + os.pathsep + os.environ["PATH"],
                                    "GRAPH": json.dumps(response()), "CALLS": str(calls)},
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
            out = json.loads(p.stdout)
            self.assertEqual(out["pr"]["queue"]["standing"], "ABSENT_AT_READ")
            self.assertEqual(out["groupCheck"]["standing"], "NOT_REQUESTED")
            argv, = map(json.loads, calls.read_text().splitlines())
            self.assertIn("graphql", argv)
            self.assertNotIn("mutation", " ".join(argv).lower())


if __name__ == "__main__":
    unittest.main()
