import importlib.util
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("pg_readback", Path(__file__).resolve().parents[1] / "pg_readback.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def project(operation, target, row):
    return MODULE.project(operation, target, row, platform="linux", capture="get1")


DIGEST = "sha256:" + "a" * 64
WORKSPACE = dict(
    workspaceId="ws",
    createdAtMs=1,
    sourceRepo="/src",
    headMode="detached",
    sourceRevision="base",
    currentHeadRevision="head",
    sourceStateDigest=DIGEST,
    dirty=False,
    activeJobIds=[],
)
CLEAN = dict(
    WORKSPACE,
    closeObservation={"kind": "recheck_at_close"},
    closeBlockedPaths=[],
    deferredCloseChecks=["dependent_workspaces", "retirement_policy", "source_preservation", "systemd_consumers"],
)
BLOCKED = dict(
    CLEAN,
    closeObservation={"kind": "blocked", "blockers": ["ignored_paths"], "pathsTruncated": False},
    closeBlockedPaths=["delivery.bin"],
)


class ReadbackTests(unittest.TestCase):
    def test_get_keeps_the_original_request_and_attempt(self):
        job = dict(
            clientRequestId="r",
            createdAtMs=0,
            jobId="j",
            workspaceId="ws",
            operationDigest=DIGEST,
            sourceRevision="base",
            resolution="succeeded",
            mechanicallyConverged=True,
            semanticCompletionEvaluated=False,
        )
        wire = dict(
            schemaVersion=2,
            migrationVersion=0,
            generatedAtMs=1,
            job=job,
            attempts=[{"attemptId": "a"}],
            attemptsTruncated=False,
        )
        result = project("job.get", "j", wire)
        self.assertEqual(result["values"]["attemptIds"], ["a"])
        self.assertEqual(result["facts"]["workspaceSourceObserved"], "unknown")
        for key in ("domainAccepted", "claimReleased"):
            self.assertEqual(result["facts"][key], "unsupported")
        for other in (
            dict(wire, generatedAtMs=2),
            dict(wire, job=dict(job, createdAtMs=1)),
            dict(wire, job=dict(job, clientRequestId="s")),
            dict(wire, attempts=[{"attemptId": "b"}]),
        ):
            self.assertNotEqual(result["binding"]["sample"], project("job.get", "j", other)["binding"]["sample"])
        self.assertEqual(result, project("job.get", "j", dict(wire, message="claim released")))
        for other in (
            dict(wire, schemaVersion=1),
            dict(wire, job=dict(job, jobId="other")),
            dict(wire, job=dict(job, semanticCompletionEvaluated=True)),
            dict(wire, error={}),
        ):
            with self.assertRaises(ValueError):
                project("job.get", "j", other)
        with self.assertRaises(ValueError):
            project("job.observe", "j", wire)

    def test_same_source_cannot_decide_retirement(self):
        legacy, clean, blocked = [project("workspace.get", "ws", w) for w in (WORKSPACE, CLEAN, BLOCKED)]
        self.assertEqual(legacy["facts"]["blockersObserved"], "unsupported")
        self.assertEqual(clean["facts"]["recheckAtClose"], "supported")
        self.assertIn("systemd_consumers", clean["values"]["deferredCloseChecks"])
        self.assertEqual(blocked["facts"]["blockersObserved"], "supported")
        self.assertEqual(blocked["binding"]["source"], clean["binding"]["source"])
        self.assertNotEqual(blocked["binding"]["sample"], clean["binding"]["sample"])
        for result in (legacy, clean, blocked):
            self.assertEqual(result["facts"]["closeAuthorized"], "unsupported")
            self.assertNotIn("expectedSourceStateDigest", result["values"])

    def test_incoherent_samples_do_not_pass(self):
        for changes in (
            {"activeJobIds": ["j"]},
            {"workspaceId": "other"},
            {"closeBlockedPaths": []},
            {"deferredCloseChecks": []},
            {"dirty": 0},
        ):
            with self.assertRaises(ValueError):
                project("workspace.get", "ws", dict(BLOCKED, **changes))
        for reasons in (["held_claim"], ["protected_job", "ignored_paths"], ["ignored_paths"] * 2):
            with self.assertRaises(ValueError):
                project(
                    "workspace.get",
                    "ws",
                    dict(BLOCKED, closeObservation=dict(BLOCKED["closeObservation"], blockers=reasons)),
                )
        with self.assertRaises(ValueError):
            project("workspace.get", "ws", dict(CLEAN, activeJobIds=["j"]))
        self.assertEqual(project("workspace.get", "ws", dict(CLEAN, dirty=True))["facts"]["dirty"], "supported")

    def test_truncation_deferred_and_lossy_path_bounds(self):
        truncated = dict(BLOCKED, closeObservation=dict(BLOCKED["closeObservation"], pathsTruncated=True))
        with self.assertRaises(ValueError):
            project("workspace.get", "ws", truncated)
        with self.assertRaises(ValueError):
            project("workspace.get", "ws", dict(BLOCKED, closeBlockedPaths=["x"] * 21))
        full = dict(truncated, closeBlockedPaths=["x"] * 20)
        self.assertEqual(project("workspace.get", "ws", full)["facts"]["blockersObserved"], "supported")
        windows = dict(CLEAN, deferredCloseChecks=CLEAN["deferredCloseChecks"][:-1])
        with self.assertRaises(ValueError):
            project("workspace.get", "ws", windows)
        win = MODULE.project("workspace.get", "ws", windows, platform="windows", capture="w")
        self.assertEqual(win["facts"]["recheckAtClose"], "supported")
        newer = MODULE.project("workspace.get", "ws", CLEAN, platform="linux", capture="get2")
        self.assertNotEqual(newer["binding"]["sample"], project("workspace.get", "ws", CLEAN)["binding"]["sample"])

    def test_same_capture_and_content_do_not_identify_a_workspace_generation(self):
        original = project("workspace.get", "ws", CLEAN)
        for key, changed in (("createdAtMs", 2), ("sourceRepo", "/other"), ("headMode", "branch")):
            with self.subTest(key=key):
                other = project("workspace.get", "ws", {**CLEAN, key: changed})
                self.assertNotEqual(original["binding"]["sample"], other["binding"]["sample"])
                with self.assertRaises(KeyError):
                    project("workspace.get", "ws", {k: v for k, v in CLEAN.items() if k != key})
        for changes in (
            {"createdAtMs": None},
            {"createdAtMs": True},
            {"createdAtMs": -1},
            {"headMode": ""},
            {"sourceRepo": ""},
        ):
            with self.assertRaises(ValueError):
                project("workspace.get", "ws", dict(CLEAN, **changes))
