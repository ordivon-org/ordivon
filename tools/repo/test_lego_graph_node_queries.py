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

    def test_nested_project_resolves_from_the_last_planning_directory(self):
        project = "libs/planning/reader"
        path = project + "/planning/lego-plan-r1.json"
        (self.repo / path).parent.mkdir(parents=True)
        (self.repo / path).write_text(json.dumps(plan(ACTION)))
        (self.repo / "libs/source.py").write_bytes(b"parent")
        target = project + "/source.py"
        (self.repo / target).write_bytes(b"child")
        cut = self.commit(plan(ACTION))
        ref = path + "#C01"
        row = self.query(cut, "--node-ref", ref)["node"]
        self.assertEqual(row["nextAction"]["path"], target)
        self.assertEqual(row["nextAction"], row["evidenceReads"][0]["read"])
        self.assertEqual(subprocess.check_output(row["nextAction"]["argv"], cwd=self.repo), b"child")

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

    def test_evidence_reads_are_observations_even_for_blocked_or_external_nodes(self):
        doc = plan(None)
        node = doc["nodes"][0]
        node.update(state="BLOCKED", currentEvidence=["tools/repo/source.py"],
                    consumerBindings=[{"path": "services/host/source.py",
                                       "operation": {"argv": ["not-a-command"]}}],
                    consumerEvidence=[{"operation": {"argv": ["not-a-command"]}}])
        node.pop("evidence")
        other = doc["nodes"][1]
        other.update(state="DO_NOT_PROMOTE", evidence=[])
        doc["project"]["sourceEvidence"] = []
        cut = self.commit(doc)
        (self.repo / "tools/repo/source.py").write_text("uncommitted")
        ref = PLAN + "#C01"
        row = self.query(cut, "--node-ref", ref)["node"]
        self.assertEqual(row["declaredState"], "BLOCKED")
        self.assertIsNone(row["nextAction"])
        self.assertEqual(row["unresolvedEvidence"],
                         [{"pointer": "/nodes/0/consumerEvidence/0", "reason": "NON_LITERAL"}])
        paths = {"/nodes/0/currentEvidence/0": "tools/repo/source.py",
                 "/nodes/0/consumerBindings/0/path": "services/host/source.py"}
        self.assertEqual(len(row["evidenceReads"]), len(paths))
        for item in row["evidenceReads"]:
            read = item["read"]
            path = paths.pop(item["pointer"])
            self.assertEqual(read["path"], path)
            self.assertEqual(read["effects"], ["read"])
            self.assertEqual(read["argv"], [
                "git", "--no-replace-objects", "--no-lazy-fetch", "--no-optional-locks",
                "cat-file", "blob", git(self.repo, "rev-parse", f"{cut}:{path}"),
            ])
            self.assertEqual(subprocess.check_output(read["argv"], cwd=self.repo), b"committed\n")
        outside = self.query(cut, "--node-ref", PLAN + "#C02")["node"]
        self.assertEqual(outside["declaredState"], "DO_NOT_PROMOTE")
        self.assertEqual(outside["evidenceReads"], [])
        self.assertIsNone(outside["nextAction"])

    def test_evidence_ambiguity_does_not_suppress_explicit_project_read(self):
        (self.repo / "source.py").write_text("different root")
        (self.repo / "other.py").mkdir()
        (self.repo / "other.py/file").write_text("also a tree")
        doc = plan(ACTION)
        doc["nodes"][0]["evidence"].extend(["other.py", "tools/repo/planning", "missing",
                                             "../file", "a//b", "a/./b", "x::y", "a\n",
                                             "python -c x", "*.py", "-q", 42])
        doc["nodes"][0]["consumers"] = "free text"
        row = self.query(self.commit(doc), "--node-ref", PLAN + "#C01")["node"]
        self.assertIsNone(row["declaredState"])
        self.assertEqual(row["nextAction"]["path"], "tools/repo/source.py")
        self.assertEqual(row["evidenceReads"], [])
        reasons = ["AMBIGUOUS_ROOT"] * 2 + ["NONREGULAR", "NOT_IN_TREE"]
        reasons += ["UNSAFE_COMPONENT"] * 3 + ["NON_LITERAL"] * 6
        self.assertEqual(row["unresolvedEvidence"], [
            {"pointer": f"/nodes/0/evidence/{i}", "reason": reason}
            for i, reason in enumerate(reasons)
        ] + [{"pointer": "/nodes/0/consumers", "reason": "NON_LIST"}])
        linked = self.query(self.commit(plan(None), link=True), "--node-ref", PLAN + "#C02")["node"]
        self.assertEqual(linked["evidenceReads"], [])
        self.assertEqual(linked["unresolvedEvidence"][0]["reason"], "AMBIGUOUS_ROOT")
        (self.repo / "source.py").unlink()
        linked = self.query(self.commit(plan(None), link=True), "--node-ref", PLAN + "#C02")["node"]
        self.assertEqual(linked["evidenceReads"], [])
        self.assertEqual(linked["unresolvedEvidence"][0]["reason"], "NONREGULAR")

    def test_root_and_project_candidates_include_git_trees_and_links(self):
        modes = ("missing", "regular", "executable", "directory", "symlink", "gitlink")
        parent = self.commit(plan(None))
        oid = git(self.repo, "rev-parse", f"{parent}:tools/repo/source.py")
        evidence, expected, gaps = [], {}, {}
        for root_mode in modes:
            for project_mode in modes:
                name = f"case-{len(evidence)}"
                pointer = f"/nodes/0/evidence/{len(evidence)}"
                evidence.append(name)
                found = []
                for prefix, mode in (("", root_mode), ("tools/repo/", project_mode)):
                    if mode == "missing":
                        continue
                    path = prefix + name
                    found.append((path, mode))
                    if mode == "directory":
                        path += "/child"
                    bits = {"symlink": "120000", "gitlink": "160000", "executable": "100755"}
                    obj = parent if mode == "gitlink" else oid
                    git(self.repo, "update-index", "--add", "--cacheinfo",
                        f"{bits.get(mode, '100644')},{obj},{path}")
                if len(found) == 1 and found[0][1] in ("regular", "executable"):
                    expected[pointer] = found[0][0]
                else:
                    gaps[pointer] = ("NOT_IN_TREE", "NONREGULAR", "AMBIGUOUS_ROOT")[len(found)]
        doc = plan(None)
        doc["nodes"][0]["evidence"] = evidence
        (self.repo / PLAN).write_text(json.dumps(doc))
        git(self.repo, "add", PLAN)
        tree = git(self.repo, "write-tree")
        cut = git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                  "commit-tree", tree, "-m", "candidate matrix")
        row = self.query(cut, "--node-ref", PLAN + "#C01")["node"]
        self.assertEqual(len(row["evidenceReads"]) + len(row["unresolvedEvidence"]), len(evidence))
        self.assertEqual({r["pointer"]: r["read"]["path"] for r in row["evidenceReads"]}, expected)
        self.assertEqual({r["pointer"]: r["reason"] for r in row["unresolvedEvidence"]}, gaps)
        self.assertIsNone(row["nextAction"])
