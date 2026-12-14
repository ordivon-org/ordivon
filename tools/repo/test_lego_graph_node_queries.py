"""Exercise the source-only CLI and consume its Git reads on a synthetic SourceCut."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.repo.source_history_test_support import git

CLI = Path(__file__).with_name("exhaustive_coverage.py").resolve()
PLAN = "tools/repo/planning/lego-plan-r1.json"
OTHER = "services/host/planning/lego-plan-r1.json"
ACTION = {"path": "source.py", "effects": ["read"]}


def plan(action):
    node = {"id": "C01", "kind": "reader", "responsibility": "probe", "dependencies": [], "evidence": ["source.py"]}
    return {
        "kind": "ordivon.project-lego-plan",
        "schemaVersion": 1,
        "truthRole": "planning-projection-not-project-truth",
        "project": {"id": "fixture", "sourceEvidence": ["source.py"]},
        "nodes": [{**node, "nextAction": action}, {**node, "id": "C02"}],
    }


class NodeQueryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "--object-format=sha1")
        for path in (PLAN, OTHER):
            root = (self.repo / path).parent
            root.mkdir(parents=True)
            (root.parent / "source.py").write_bytes(b"committed\n")
        (self.repo / OTHER).write_text(json.dumps(plan("git status")))
        (self.repo / "tools/repo/other.py").write_bytes(b"not registered\n")

    def commit(self, doc, *, link=False):
        (self.repo / PLAN).write_text(doc if isinstance(doc, str) else json.dumps(doc))
        git(self.repo, "add", "-A")
        if link:
            oid = git(self.repo, "rev-parse", ":tools/repo/source.py")
            git(self.repo, "update-index", "--cacheinfo", f"120000,{oid},tools/repo/source.py")
        tree = git(self.repo, "write-tree")
        return git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                   "commit-tree", tree, "-m", "fixture")

    def query(self, cut, *args, reject=False, repo=None):
        result = subprocess.run(
            [sys.executable, "-IB", str(CLI), "--repo", str(repo or self.repo), "--source-cut", cut, *args],
            capture_output=True, check=False,
        )
        if reject:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b"Traceback", result.stderr)
            return None
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["sourceCut"], cut)
        self.assertIs(data.get("authorityGranted", False), False)
        return data

    def test_pinned_observations_and_actions_are_real_reads(self):
        cut = self.commit(plan(ACTION))
        (self.repo / "tools/repo/source.py").write_bytes(b"working copy\n")
        (self.repo / PLAN).write_text("{}")
        rows = self.query(cut, "--node-index")["nodes"]
        self.assertCountEqual([r["nodeRef"] for r in rows],
                              [p + "#" + n for p in (PLAN, OTHER) for n in ("C01", "C02")])
        for row in rows:
            ref = row["nodeRef"]
            self.assertEqual(self.query(cut, "--node-ref", ref)["node"], row)
            path, local = ref.split("#")
            self.assertEqual(row["pointer"], "/nodes/0" if local == "C01" else "/nodes/1")
            reads = [(row["observation"], path)]
            if ref == PLAN + "#C01":
                reads.append((row["nextAction"], "tools/repo/source.py"))
            else:
                self.assertIsNone(row["nextAction"])
            for read, target in reads:
                blob = git(self.repo, "rev-parse", f"{cut}:{target}")
                self.assertEqual(read["path"], target)
                self.assertEqual(read["blob"], blob)
                self.assertEqual(read["effects"], ["read"])
                self.assertIs(read.get("authorityGranted", False), False)
                self.assertEqual(read["argv"], [
                    "git", "--no-replace-objects", "--no-lazy-fetch", "--no-optional-locks",
                    "cat-file", "blob", blob,
                ])
                self.assertEqual(subprocess.check_output(read["argv"], cwd=self.repo),
                                 subprocess.check_output(["git", "show", f"{cut}:{target}"], cwd=self.repo))

    def test_head_index_reads_only_tracked_regular_blobs(self):
        root = CLI.parents[2]
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root,
                             capture_output=True, text=True, check=False)
        if top.returncode or Path(top.stdout.strip()).resolve() != root:
            self.skipTest("source export without its Git tree")
        cut = git(root, "rev-parse", "HEAD")
        tracked = {}
        for record in git(root, "ls-tree", "-rz", cut).split("\0"):
            if record:
                meta, path = record.split("\t", 1)
                mode, kind, oid = meta.split()
                if kind == "blob" and mode in ("100644", "100755"):
                    tracked[path] = oid
        rows = self.query(cut, "--node-index", repo=root)["nodes"]
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row["observation"]["path"], row["nodeRef"].split("#")[0])
            for read in (row["observation"], row["nextAction"]):
                if read is not None:
                    self.assertEqual(read["blob"], tracked[read["path"]])

    def test_ambiguous_identity_and_mixed_modes_are_rejected(self):
        cut = self.commit(plan(ACTION))
        for args in (("--node-ref", "C01"), ("--node-ref", PLAN + "#absent"),
                     ("--node-index", "--summary"), ("--node-index", "--node-ref", PLAN + "#C01")):
            with self.subTest(args=args):
                self.query(cut, *args, reject=True)
        self.query(cut[:12], "--node-index", reject=True)

    def test_malformed_declarations_cannot_supply_commands(self):
        doc = plan(ACTION)
        escape = plan({**ACTION, "path": "../../services/host/source.py"})
        escape["project"]["sourceEvidence"].append("../../services/host/source.py")
        for name, bad in (
            ("argv", plan({**ACTION, "argv": ["git", "status"]})),
            ("write", plan({**ACTION, "effects": ["write"]})),
            ("escape", escape),
            ("unregistered", plan({**ACTION, "path": "other.py"})),
            ("different node", {**doc, "project": {"sourceEvidence": ["source.py", "other.py"]},
                                "nodes": [{**doc["nodes"][0], "evidence": ["other.py"]}]}),
            ("ambiguous evidence", {**doc, "project": {"sourceEvidence": [
                "source.py", "tools/repo/source.py"]}}),
            ("symlink", doc),
            ("numeric alias", {**doc, "schemaVersion": 1.0}),
            ("duplicate id", {**doc, "nodes": doc["nodes"][:1] * 2}),
            ("duplicate key", json.dumps(doc).replace('"path":', '"path":"other.py","path":')),
        ):
            with self.subTest(name=name):
                self.query(self.commit(bad, link=name == "symlink"), "--node-index", reject=True)
