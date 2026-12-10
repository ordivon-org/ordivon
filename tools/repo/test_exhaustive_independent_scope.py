"""Explicit independent source-scope contracts."""

import pathlib
import subprocess
import unittest

from tools.repo import exhaustive_coverage as M

ROOT = pathlib.Path(__file__).resolve().parents[2]


class ExplicitIndependentScopeTests(unittest.TestCase):
    def test_exact_independent_git_cut_not_mixed_into_subject_repo(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve() / "secondary"
            root.mkdir()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("print(123)\n")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run([
                "git", "-C", str(root), "-c", "user.name=Phase1",
                "-c", "user.email=phase1@example.invalid",
                "commit", "-qm", "fixture",
            ], check=True)
            other_cut = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                text=True,
            ).strip()
            primary_cut = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                text=True,
            ).strip()
            out = M.independent_scope_frontier(
                ROOT, primary_cut,
                external_git=[f"research-example={root}@{other_cut}"],
                non_git_data=[],
            )
            self.assertEqual(out["sourceCut"], primary_cut)
            self.assertEqual(out["summary"]["externalGitTrackedPaths"], 1)
            source = out["observedScopes"][0]
            self.assertEqual(source["sourceCut"], other_cut)
            self.assertEqual(source["sourceTree"],
                             M.git(root, "rev-parse", f"{other_cut}^{{tree}}").decode().strip())
            self.assertEqual(source["sourceIdentityStanding"], "EXACT_GIT_TREE_ONLY")
            self.assertEqual(source["labelStanding"],
                             "CALLER_SCOPED_ALIAS_NOT_GLOBAL_IDENTITY")
            self.assertEqual(source["ordivonAffiliationStanding"], "UNKNOWN")
            self.assertEqual(out["summary"]["crossScopeCallsVerified"], 0)
            self.assertEqual(out["summary"]["installedSourcesBoundToGit"], 0)
            self.assertEqual(out["pendingScopeProblems"][0]["consumerStanding"], "UNKNOWN")
            self.assertEqual(out["pendingScopeProblems"][0]["runtimeCallStanding"], "NOT_ESTABLISHED")
            self.assertFalse(out["proofReuseAdmissible"])
            # A different Git cut is NOT accepted as the claimed independent identity.
            with self.assertRaises(ValueError):
                M.independent_scope_frontier(
                    ROOT, primary_cut,
                    external_git=[f"research-example={root}@HEAD"], non_git_data=[],
                )
            with self.assertRaises(ValueError):
                M.independent_scope_frontier(
                    ROOT, primary_cut,
                    external_git=[f"research-example={root / 'src'}@{other_cut}"],
                    non_git_data=[],
                )
            with self.assertRaises(ValueError):
                M.independent_scope_frontier(
                    ROOT, primary_cut,
                    external_git=[f"research-example={root}@{other_cut}"],
                    non_git_data=[f"research-example={pathlib.Path(tmp)}"],
                )


    def test_self_and_linked_worktree_never_count_as_independent_git(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            subject = pathlib.Path(tmp).resolve() / "subject"
            subject.mkdir()
            subprocess.run(["git", "init", "-q", str(subject)], check=True)
            (subject / "unit.py").write_text("stable = True\n")
            subprocess.run(["git", "-C", str(subject), "add", "unit.py"], check=True)
            subprocess.run([
                "git", "-C", str(subject), "-c", "user.name=Phase1",
                "-c", "user.email=phase1@example.invalid",
                "commit", "-qm", "fixture",
            ], check=True)
            sha = subprocess.check_output(
                ["git", "-C", str(subject), "rev-parse", "HEAD"], text=True,
            ).strip()
            linked = pathlib.Path(tmp).resolve() / "linked"
            subprocess.run(["git", "-C", str(subject), "worktree",
                            "add", "--detach", "-q", str(linked), sha], check=True)
            for other in (subject, linked):
                with self.subTest(other=other), self.assertRaisesRegex(
                        ValueError, "not independent|same Git repository"):
                    M.independent_scope_frontier(
                        subject, sha, external_git=[f"false-external={other}@{sha}"],
                        non_git_data=[],
                    )

    def test_duplicate_git_repository_and_data_locator_do_not_double_count(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            subject = pathlib.Path(tmp).resolve() / "subject"
            external = pathlib.Path(tmp).resolve() / "external"
            corpus = pathlib.Path(tmp).resolve() / "corpus"
            for root in (subject, external):
                root.mkdir()
                subprocess.run(["git", "init", "-q", str(root)], check=True)
                (root / "a.txt").write_text("content")
                subprocess.run(["git", "-C", str(root), "add", "."], check=True)
                subprocess.run([
                    "git", "-C", str(root), "-c", "user.name=Phase1",
                    "-c", "user.email=phase1@example.invalid",
                    "commit", "-qm", "fixture",
                ], check=True)
            corpus.mkdir()
            subject_cut = subprocess.check_output([
                "git", "-C", str(subject), "rev-parse", "HEAD",
            ], text=True).strip()
            other_cut = subprocess.check_output([
                "git", "-C", str(external), "rev-parse", "HEAD",
            ], text=True).strip()
            valid = M.independent_scope_frontier(
                subject, subject_cut,
                external_git=[f"other={external}@{other_cut}"],
                non_git_data=[f"data={corpus}"],
            )
            self.assertEqual(valid["summary"]["externalGitRoots"], 1)
            self.assertEqual(valid["summary"]["nonGitDirectoryLocators"], 1)
            with self.assertRaisesRegex(ValueError, "duplicate|same Git repository"):
                M.independent_scope_frontier(
                    subject, subject_cut,
                    external_git=[
                        f"first={external}@{other_cut}",
                        f"second={external}@{other_cut}",
                    ],
                    non_git_data=[],
                )
            with self.assertRaisesRegex(ValueError, "duplicate|same directory"):
                M.independent_scope_frontier(
                    subject, subject_cut, external_git=[],
                    non_git_data=[f"first={corpus}", f"second={corpus}"],
                )

    def test_non_git_directory_never_gets_fake_content_digest(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve() / "corpora"
            root.mkdir()
            (root / "dataset").mkdir()
            (root / "manifest.txt").write_text("data")
            primary = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                text=True,
            ).strip()
            args = dict(external_git=[], non_git_data=[f"paper-corpora={root}"])
            out = M.independent_scope_frontier(ROOT, primary, **args)
            self.assertEqual(out["summary"]["nonGitDirectoryLocators"], 1)
            obj = out["observedScopes"][0]
            self.assertEqual(obj["directChildEntries"], 2)
            self.assertEqual(obj["directChildKinds"], {"directory": 1, "file": 1})
            self.assertEqual(obj["sourceIdentityStanding"], "UNBOUND_NON_GIT_BYTES")
            self.assertEqual(obj["contentDigestStanding"], "NOT_COMPUTED")
            self.assertNotIn("sourceCut", obj)
            self.assertNotIn("sourceTree", obj)
            self.assertEqual(out["pendingScopeProblems"][0]["kind"],
                             "NON_GIT_DATA_IDENTITY_REVIEW")
            with self.assertRaises(ValueError):
                M.independent_scope_frontier(ROOT, primary, max_entries=1, **args)
            symlink = pathlib.Path(tmp) / "alias"
            symlink.symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError):
                M.independent_scope_frontier(
                    ROOT, primary, external_git=[],
                    non_git_data=[f"alias={symlink}"])

    def test_opt_in_checkout_observations_distinguish_commit_index_worktrees(self) -> None:
        import tempfile
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve() / "independent"
            root.mkdir()
            def run(*args):
                return subprocess.check_output(
                    ["git", "-C", str(root), *args], text=True,
                    stderr=subprocess.DEVNULL).strip()
            run("init", "-q")
            run("config", "user.name", "Fixture")
            run("config", "user.email", "fixture@example.test")
            (root / "source.py").write_text("x = 1\n")
            run("add", "source.py")
            run("commit", "-qm", "source")
            pinned = run("rev-parse", "HEAD")
            orphan = pathlib.Path(tmp).resolve() / "missing-after-worktree"
            run("worktree", "add", "-q", "-b", "fixture-other", str(orphan), pinned)
            shutil.rmtree(orphan)
            # Index is not the Git commit tree. It can be zero even while the
            # pinned commit contains a real source blob; never classify empty.
            run("rm", "--cached", "-q", "source.py")
            main_cut = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
            args = dict(external_git=[f"fixture={root}@{pinned}"], non_git_data=[])
            default = M.independent_scope_frontier(ROOT, main_cut, **args)
            self.assertNotIn("checkoutObservation", default["observedScopes"][0])
            observed = M.independent_scope_frontier(
                ROOT, main_cut, git_checkout_observations=True, **args)
            scope = observed["observedScopes"][0]
            state = scope["checkoutObservation"]
            self.assertEqual(scope["trackedPaths"], 1)
            self.assertEqual(state["pinnedCommitTreePaths"], 1)
            self.assertEqual(state["indexTrackedPaths"], 0)
            self.assertEqual(state["indexToCommitCountStanding"],
                             "COUNT_MISMATCH_NO_SEMANTIC_CONCLUSION")
            self.assertEqual(state["checkedOutHead"], pinned)
            self.assertTrue(state["checkedOutHeadMatchesSourceCut"])
            self.assertEqual(state["prunableWorktreeRecords"], 1)
            self.assertEqual(state["prunableLocationMissingCount"], 1)
            self.assertEqual(state["safeCleanupStanding"], "NOT_ESTABLISHED")
            kinds = {x["kind"] for x in observed["pendingScopeProblems"]}
            self.assertIn("INDEX_AND_COMMIT_TREE_COUNTS_DIFFER", kinds)
            self.assertIn("PRUNABLE_WORKTREE_METADATA_REQUIRES_CONSUMER_REVIEW", kinds)
            self.assertTrue(all(x["consumerStanding"] == "UNKNOWN"
                                for x in observed["pendingScopeProblems"]))
            self.assertEqual(observed["summary"]["installedSourcesBoundToGit"], 0)
            self.assertEqual(observed["summary"]["crossScopeCallsVerified"], 0)

    def test_checkout_observation_cli_requires_explicit_scope_mode(self) -> None:
        cut = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cmd = ["python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
               "--source-cut", cut, "--repo", str(ROOT), "--scope-git-worktrees"]
        bad = subprocess.run(cmd, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("require --scope-census", bad.stderr)

    def test_missing_explicit_namespace_and_invalid_mode_fail_closed(self) -> None:
        sha = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
        ).strip()
        for gis, datasets in (
            ([], []),
            (["missing"], []),
            ([], ["noncanonical=relative/path"]),
            ([], ["NOT_CANONICAL=/tmp"]),
        ):
            with self.assertRaises(ValueError):
                M.independent_scope_frontier(
                    ROOT, sha, external_git=gis, non_git_data=datasets,
                )
        p = subprocess.run([
            "python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
            "--source-cut", sha, "--external-git-cut", "fake=/tmp@HEAD",
            "--repo", str(ROOT),
        ], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("require --scope-census", p.stderr)


    def test_scope_census_cli_explicit_git_and_non_git_without_new_registry(self) -> None:
        import tempfile
        import json
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp).resolve() / "dataset"
            folder.mkdir()
            commit = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
            ).strip()
            out = subprocess.check_output([
                "python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
                "--source-cut", commit, "--repo", str(ROOT),
                "--scope-census", "--non-git-root", f"test-corpus={folder}",
            ], text=True)
            v = json.loads(out)
            self.assertEqual(v["summary"]["crossPlaneProblemRecords"], 1)
            self.assertEqual(v["summary"]["externalGitRoots"], 0)
            self.assertEqual(v["summary"]["installedSourcesBoundToGit"], 0)
            self.assertEqual(v["observedScopes"][0]["contentDigestStanding"],
                             "NOT_COMPUTED")
            self.assertFalse(v["proofReuseAdmissible"])
            self.assertNotIn("semanticPlans", v)
            self.assertNotIn("sourceCells", v)
