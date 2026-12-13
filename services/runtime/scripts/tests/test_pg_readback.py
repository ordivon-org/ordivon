import importlib.util
import json
import subprocess
import sys
import tempfile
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


FENCE = dict(createdMs=1, activityGeneration=0, lastCreatedMs=None)
BINDING = dict(workspaceId="ws", sourceStateDigest=DIGEST, age24Fence=FENCE)
ARGUMENTS = dict(
    schemaVersion=1,
    workspaceId="ws",
    expectedSourceStateDigest=DIGEST,
    force=False,
    consumerReleased=True,
    age24Fence=FENCE,
)
NEEDS = dict(kind="requires_consumer_release", binding=BINDING)
PROPOSED = dict(kind="proposed", name="workspace.close", arguments=ARGUMENTS)


def preview(proposal, row=CLEAN):
    return project("workspace.get", "ws", dict(row, closeProposal=proposal))


class ProposalTests(unittest.TestCase):
    def test_tag_relation_matches_workspace_close_proposal(self):
        cases = (
            (dict(kind="not_visible"), set()),
            (dict(kind="blocked"), {"closeActionVisible", "closeProposalBlocked"}),
            (dict(kind="stale_binding"), {"closeActionVisible", "closeBindingStale"}),
            (NEEDS, {"closeActionVisible", "consumerReleaseRequired", "closeActivityObserved"}),
            (PROPOSED, {"closeActionVisible", "closeProposed", "closeActivityObserved"}),
        )
        all_facts = set.union(*(keys for _, keys in cases))
        for row in (CLEAN, dict(CLEAN, dirty=True), BLOCKED, dict(BLOCKED, dirty=True)):
            plain = project("workspace.get", "ws", row)
            self.assertTrue(all_facts.isdisjoint(plain["facts"]))
            samples = {plain["binding"]["sample"]}
            for proposal, expected in cases:
                tag = proposal["kind"]
                with self.subTest(proposal=tag, dirty=row["dirty"], observation=row["closeObservation"]):
                    if tag != "not_visible" and ((tag == "blocked") != (row != CLEAN)):
                        with self.assertRaises(ValueError):
                            preview(proposal, row)
                        continue
                    result = preview(proposal, row)
                    self.assertNotIn(result["binding"]["sample"], samples)
                    samples.add(result["binding"]["sample"])
                    self.assertEqual(result["effects"], ["read"])
                    self.assertEqual(result["facts"]["closeAuthorized"], "unsupported")
                    refuted = {"closeActionVisible", "closeActivityObserved", "closeProposed"}
                    if tag != "not_visible":
                        refuted.add("closeProposalBlocked")
                    if tag == "proposed":
                        refuted.update(("closeBindingStale", "consumerReleaseRequired"))
                    for name in all_facts:
                        negative = "refuted" if name in refuted else "unsupported"
                        self.assertEqual(result["facts"][name], "supported" if name in expected else negative)
                    extra = {"closeProposalKind": tag}
                    if "closeActivityObserved" in expected:
                        extra["age24Fence"] = FENCE
                    self.assertEqual(result["values"], plain["values"] | extra)

    def test_settled_job_distinguishes_same_source_even_at_same_millisecond(self):
        maximum = 2**63 - 1
        for tag, key, body in ((NEEDS, "binding", BINDING), (PROPOSED, "arguments", ARGUMENTS)):

            def read(fence):
                return preview({**tag, key: dict(body, age24Fence=fence)})

            self.assertEqual(read(FENCE), read(dict(createdMs=1, activityGeneration=0)))
            samples = set()
            for generation, last in ((0, None), (1, 0), (1, 1), (2, 1), (maximum, maximum)):
                fence = dict(FENCE, activityGeneration=generation, lastCreatedMs=last)
                result = read(fence)
                self.assertEqual(result["values"]["age24Fence"], fence)
                self.assertEqual(result["binding"]["source"], DIGEST)
                samples.add(result["binding"]["sample"])
            self.assertEqual(len(samples), 5)
            for changes in (
                dict(createdMs=True),
                dict(createdMs=2),
                dict(activityGeneration=False),
                dict(activityGeneration=-1, lastCreatedMs=1),
                dict(activityGeneration=1),
                dict(activityGeneration=maximum + 1, lastCreatedMs=1),
                dict(lastCreatedMs=0),
                dict(activityGeneration=1, lastCreatedMs=False),
                dict(activityGeneration=1, lastCreatedMs=-1),
                dict(activityGeneration=1, lastCreatedMs=maximum + 1),
                dict(extra=True),
            ):
                with self.assertRaises(ValueError):
                    read(FENCE | changes)

    def test_rejects_wrong_identity_shape_or_effect(self):
        for bad in (
            None,
            dict(kind="unknown"),
            dict(kind="stale_binding", binding=BINDING),
            dict(NEEDS, arguments=ARGUMENTS),
            dict(PROPOSED, name="workspace.exec"),
            dict(NEEDS, binding=dict(BINDING, workspaceId="other")),
            dict(NEEDS, binding=dict(BINDING, sourceStateDigest="sha256:" + "b" * 64)),
            dict(NEEDS, binding=dict(BINDING, age24Fence=None)),
        ):
            with self.assertRaises(ValueError):
                preview(bad)
        with self.assertRaises(ValueError):
            preview(NEEDS, WORKSPACE)
        for change in (
            dict(force=0),
            dict(force=True),
            dict(consumerReleased=1),
            dict(consumerReleased=False),
            dict(schemaVersion=True),
            dict(workspaceId="other"),
            dict(expectedSourceStateDigest="sha256:" + "b" * 64),
            dict(age24Fence=None),
            dict(extra=True),
        ):
            with self.assertRaises(ValueError):
                preview(dict(PROPOSED, arguments=ARGUMENTS | change))
        for key in ARGUMENTS:
            with self.assertRaises(ValueError):
                preview(dict(PROPOSED, arguments={k: v for k, v in ARGUMENTS.items() if k != key}))


class ReceiptInputTests(unittest.TestCase):
    def test_stdin_and_explicit_dash_file_have_distinct_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "-").write_text(json.dumps(BLOCKED), encoding="utf-8")

            def read(arg, data, code=0, *extra):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        SPEC.origin,
                        "workspace.get",
                        "ws",
                        arg,
                        "--platform",
                        "linux",
                        "--capture",
                        "get1",
                        *extra,
                    ],
                    cwd=directory,
                    input=data,
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, code, result.stderr)
                return json.loads(result.stdout)

            clean = json.dumps(CLEAN).encode()
            self.assertEqual(read("-", clean), project("workspace.get", "ws", CLEAN))
            self.assertEqual(read("./-", clean), project("workspace.get", "ws", BLOCKED))
            error = {"error": "INVALID_PG_READBACK"}
            for option, value in (("--capture", "other"), ("--platform", "windows")):
                self.assertEqual(read("-", clean, 2, option, value), error)
            for data in (b"", b"\xff", b'{"dirty":true,' + clean[1:]):
                self.assertEqual(read("-", data, 2), error)
            for value in (b"NaN", b"1e999", rb'"\ud800"'):
                data = b'{"ignored":' + value + b"," + clean[1:]
                (Path(directory) / "bad.json").write_bytes(data)
                self.assertEqual(read("-", data, 2), error)
                self.assertEqual(read("bad.json", clean, 2), error)
