"""Native source graph LEGO: two-sided exact patch classes and no false consumer claims."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.repo import source_history_legos
from tools.repo.source_history_legos import history

from tools.repo.source_history_test_support import CANONICAL_OWNER_HEADER, git


class SourceHistoryGitEnvironmentTests(unittest.TestCase):
    def test_batched_merge_parent_paths_preserve_empty_and_literal_names(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "History Test")
            git(repo, "config", "user.email", "history@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            names = {"\nleading-newline", source_history_legos.HEADER + base}
            for name in names:
                (repo / name).write_text("content")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "changed")
            tip = git(repo, "rev-parse", "HEAD")
            pairs = [(tip, base), (tip, tip)] * 130
            self.assertEqual(
                list(source_history_legos.merge_parent_paths(repo, pairs)),
                [names, set()] * 130,
            )

    def test_source_git_env_disables_promisor_lazy_fetch(self):
        from unittest.mock import patch

        with patch.dict(os.environ, {"GIT_NO_LAZY_FETCH": "0", "GIT_DIR": "/tmp/foreign"}):
            env = source_history_legos._source_git_env()
        self.assertEqual(env["GIT_NO_LAZY_FETCH"], "1")
        self.assertEqual(env["GIT_GRAFT_FILE"], os.devnull)
        self.assertNotIn("GIT_DIR", env)

    def test_explicit_source_repo_ignores_foreign_ambient_git_namespace(self):
        # Composition runs this native source-history producer with --repo.
        # Inherited GIT_DIR must not replace that explicit immutable source.
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="ordivon-history-foreign-env-") as temp:
            root = Path(temp)
            actual, foreign = root / "actual", root / "foreign"
            for repo in (actual, foreign):
                repo.mkdir()
                git(repo, "init", "-q")
                git(repo, "config", "user.name", "History Env CDC")
                git(repo, "config", "user.email", "history@example.invalid")
                (repo / "init.txt").write_text(repo.name + "\\n")
                git(repo, "add", ".")
                git(repo, "commit", "-qm", "initial")
            before = git(actual, "rev-parse", "HEAD")
            member = actual / "sources" / "owner.py"
            member.parent.mkdir()
            member.write_text("PUBLIC = True\\n")
            git(actual, "add", ".")
            git(actual, "commit", "-qm", "real source member")
            after = git(actual, "rev-parse", "HEAD")
            source = source_history_legos.source_membership_query
            expected = source(actual, after, "sources/")
            self.assertEqual([e["path"] for e in expected["members"]],
                             ["sources/owner.py"])
            delta = source_history_legos.source_membership_delta(
                actual, before, after, "sources/"
            )
            for override in (
                {"GIT_DIR": str(foreign / ".git")},
                {"GIT_OBJECT_DIRECTORY": str(foreign / ".git" / "objects")},
                {"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(foreign / ".git" / "objects")},
            ):
                with self.subTest(override=tuple(override)):
                    with patch.dict(os.environ, override):
                        self.assertEqual(source(actual, after, "sources/"), expected)
                        self.assertEqual(
                            source_history_legos.source_membership_delta(
                                actual, before, after, "sources/"
                            ), delta
                        )


class ExactCommitIdentityTests(unittest.TestCase):
    def test_ancestry_rejects_peeled_tag_object_at_either_cut(self):
        """A full Git object ID is not necessarily an exact commit ID."""
        with tempfile.TemporaryDirectory(prefix="ordivon-exact-commit-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "SourceCut Test")
            git(repo, "config", "user.email", "cdc@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            before = git(repo, "rev-parse", "HEAD")
            git(repo, "tag", "-a", "-m", "before", "before")
            before_tag = git(repo, "rev-parse", "before")
            git(repo, "commit", "--allow-empty", "-qm", "next")
            after = git(repo, "rev-parse", "HEAD")
            git(repo, "tag", "-a", "-m", "after", "after")
            after_tag = git(repo, "rev-parse", "after")
            require = source_history_legos.require_ancestral_source_cuts
            require(repo, before, after)
            require(repo, after, after)
            for left, right in (
                (before_tag, after),
                (before, after_tag),
                (before_tag, after_tag),
            ):
                with self.subTest(left=left, right=right):
                    with self.assertRaisesRegex(ValueError, "exact.*commit"):
                        require(repo, left, right)

    def test_exact_membership_rejects_noncommit_and_missing_object(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-exact-object-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "SourceCut Test")
            git(repo, "config", "user.email", "cdc@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            commit = git(repo, "rev-parse", "HEAD")
            tree = git(repo, "rev-parse", "HEAD^{tree}")
            for bad in (tree, "0" * len(commit)):
                with self.subTest(bad=bad):
                    with self.assertRaisesRegex(ValueError, "exact.*commit"):
                        source_history_legos.source_membership_query(
                            repo, bad, "sources/"
                        )
                    with self.assertRaisesRegex(ValueError, "exact.*commit"):
                        source_history_legos.require_ancestral_source_cuts(
                            repo, bad, commit
                        )


class NativeGitGraftIsolationTests(unittest.TestCase):
    def test_native_source_ancestry_ignores_graft_overlay(self):
        """Exact source DAG must ignore the deprecated Git graft overlay."""
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="ordivon-graft-source-cdc-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Formal Source CDC")
            git(repo, "config", "user.email", "formal@example.invalid")
            target = repo / "sources" / "owner.py"
            target.parent.mkdir(parents=True)
            target.write_text("VALUE = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "baseline")
            oldest = git(repo, "rev-parse", "HEAD")
            target.write_text("VALUE = 2\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "middle")
            target.write_text("VALUE = 3\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "latest")
            newest = git(repo, "rev-parse", "HEAD")

            # Grafts rewrite ancestry without changing the immutable commits.
            grafts = repo / ".git" / "info" / "grafts"
            grafts.write_text(newest + "\n", encoding="ascii")
            unqualified = subprocess.run(
                ["git", "--no-replace-objects", "-C", str(repo),
                 "merge-base", "--is-ancestor", oldest, newest],
                capture_output=True, check=False,
            )
            self.assertEqual(unqualified.returncode, 1)
            source_history_legos.require_ancestral_source_cuts(repo, oldest, newest)
            qualified = source_history_legos.source_membership_delta(
                repo, oldest, newest, "sources/"
            )
            self.assertEqual(qualified["changedValuePaths"], ["sources/owner.py"])
            self.assertFalse(qualified["proofReuseAdmissible"])

            # A single removed graft-environment binding changes the verdict.
            def without_graft_binding():
                return {
                    key: value for key, value in os.environ.items()
                    if not key.startswith("GIT_")
                }
            with patch.object(source_history_legos, "_source_git_env",
                              side_effect=without_graft_binding):
                with self.assertRaisesRegex(ValueError, "ancestry not established"):
                    source_history_legos.require_ancestral_source_cuts(
                        repo, oldest, newest
                    )


class SourceHistoryGraphCompletenessTests(unittest.TestCase):
    def test_shallow_repository_negative_ancestry_is_not_full_graph_disconnection(self):
        """Actual Git consumer CDC for an omitted shallow boundary, not a mock.

        Complete Git objects still exist. A shallow declaration deliberately
        masks a real parent, making an exact ancestry query return false.
        Removing only that declaration changes the result without modifying
        any source commit or object bytes. The production source-cut checker
        must not promote a shallow false negative into proved disconnection.
        """
        with tempfile.TemporaryDirectory(prefix="ordivon-r21-shallow-graph-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "R2.1 Graph CDC")
            git(repo, "config", "user.email", "graph@example.invalid")
            path = repo / "source"
            for i in range(3):
                path.write_text(f"revision={i}\n")
                git(repo, "add", "source")
                git(repo, "commit", "-qm", f"revision {i}")
                if i == 0:
                    oldest = git(repo, "rev-parse", "HEAD")
                if i == 1:
                    cutoff = git(repo, "rev-parse", "HEAD")
            newest = git(repo, "rev-parse", "HEAD")
            self.assertEqual(git(repo, "rev-parse", "--is-shallow-repository"), "false")
            self.assertEqual(
                subprocess.run(
                    ["git", "-C", str(repo), "merge-base", "--is-ancestor", oldest, newest],
                    check=False,
                ).returncode,
                0,
            )
            # This is a synthetic test-only Git shallow boundary, not a
            # persistent repository rewrite or source object replacement.
            (repo / ".git" / "shallow").write_text(cutoff + "\n", encoding="ascii")
            self.assertEqual(git(repo, "rev-parse", "--is-shallow-repository"), "true")
            self.assertEqual(git(repo, "cat-file", "-t", oldest), "commit")
            self.assertEqual(
                subprocess.run(
                    ["git", "-C", str(repo), "merge-base", "--is-ancestor", oldest, newest],
                    check=False,
                ).returncode,
                1,
            )
            with self.assertRaisesRegex(ValueError, "ancestry not established"):
                source_history_legos.require_ancestral_source_cuts(repo, oldest, newest)
            # Explicitly qualify a COMPLETE graph view for the controlled
            # fixture only; NEVER use this override to bypass production
            # missing-parent qualification.
            full = {**os.environ, "GIT_SHALLOW_FILE": "/dev/null", "GIT_NO_LAZY_FETCH": "1"}
            self.assertEqual(
                subprocess.run(
                    [
                        "git", "--no-replace-objects", "-C", str(repo),
                        "merge-base", "--is-ancestor", oldest, newest,
                    ],
                    env=full,
                    check=False,
                ).returncode,
                0,
            )
            self.assertEqual(git(repo, "rev-parse", "HEAD"), newest)


class SourceHistoryIdentityTests(unittest.TestCase):
    def test_criss_cross_merge_bases_cannot_be_called_one_common_ancestor(self):
        # A real Git DAG may have two best common ancestors. A projection
        # claiming one canonical ancestor would lose provenance information.
        with tempfile.TemporaryDirectory(prefix="ordivon-history-crisscross-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "left")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            owner = root / "tools/repo/owners.toml"
            owner.parent.mkdir(parents=True)
            owner.write_text(
                '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
            )
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "right")
            (root / "left.txt").write_text("left")
            git(root, "add", ".")
            git(root, "commit", "-qm", "left first")
            left_first = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "right")
            (root / "right.txt").write_text("right")
            git(root, "add", ".")
            git(root, "commit", "-qm", "right first")
            right_first = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "left")
            git(root, "merge", "--no-ff", "-qm", "left merge", right_first)
            git(root, "switch", "-q", "right")
            git(root, "merge", "--no-ff", "-qm", "right merge", left_first)
            self.assertEqual(
                len(git(root, "merge-base", "--all", "left", "right").splitlines()), 2
            )
            with self.assertRaisesRegex(ValueError, "ambiguous merge bases"):
                history(root, "left", "right")

    def test_source_cut_ignores_git_replace(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            git(root, "init", "-q")
            git(root, "config", "user.name", "Test")
            git(root, "config", "user.email", "test@example.invalid")
            (root / "sources").mkdir()
            p = root / "sources" / "a.txt"
            p.write_text("original")
            git(root, "add", ".")
            git(root, "commit", "-qm", "old")
            old = git(root, "rev-parse", "HEAD")
            first = source_history_legos.source_membership_query(root, old, "sources/")
            p.write_text("different")
            git(root, "add", ".")
            git(root, "commit", "-qm", "new")
            git(root, "replace", old, git(root, "rev-parse", "HEAD"))
            self.assertEqual(first, source_history_legos.source_membership_query(root, old, "sources/"))

    def test_same_git_common_authority_has_stable_refs_across_worktrees(self):
        """A Runtime workspace is not a new source authority or proof identity."""
        with tempfile.TemporaryDirectory(prefix="ordivon-reusable-git-source-") as temp:
            outer = Path(temp)
            source = outer / "source"
            source.mkdir()
            git(source, "init", "-q", "-b", "main")
            git(source, "config", "user.name", "Ordivon Test")
            git(source, "config", "user.email", "test@example.invalid")
            prefix = "services/runtime/providers/"
            provider = source / prefix / "cas.rs"
            provider.parent.mkdir(parents=True)
            provider.write_text("accepted", encoding="utf-8")
            git(source, "add", ".")
            git(source, "commit", "-qm", "exact source")
            commit = git(source, "rev-parse", "HEAD").strip()
            nested = outer / "detached-runtime-workspace"
            git(source, "worktree", "add", "-q", "--detach", str(nested), commit)

            projection = source_history_legos.source_membership_delta
            first = projection(source, commit, commit, prefix)
            second = projection(nested, commit, commit, prefix)
            self.assertEqual(first["memberValuesDigests"], second["memberValuesDigests"])
            self.assertEqual(first["sourceCuts"], second["sourceCuts"])
            # This is a single Git repository: the temporary worktree's
            # physical path must not invalidate an unchanged source claim.
            self.assertEqual(first["sourceScopeRef"], second["sourceScopeRef"])
            self.assertEqual(first["authorityRefs"], second["authorityRefs"])
            self.assertEqual(first["changedRefs"], second["changedRefs"])

            # A different Git repository with identical text/paths is not
            # automatically the same authority, even when blobs are equal.
            unrelated = outer / "unrelated"
            unrelated.mkdir()
            git(unrelated, "init", "-q", "-b", "main")
            git(unrelated, "config", "user.name", "Ordivon Test")
            git(unrelated, "config", "user.email", "test@example.invalid")
            another = unrelated / prefix / "cas.rs"
            another.parent.mkdir(parents=True)
            another.write_text("accepted", encoding="utf-8")
            git(unrelated, "add", ".")
            git(unrelated, "commit", "-qm", "same bytes distinct authority")
            other_cut = git(unrelated, "rev-parse", "HEAD").strip()
            isolated = projection(unrelated, other_cut, other_cut, prefix)
            self.assertNotEqual(first["sourceScopeRef"], isolated["sourceScopeRef"])
            self.assertTrue(set(first["authorityRefs"]).isdisjoint(isolated["authorityRefs"]))

    def test_ancestral_source_cuts_ignore_replace_ref_spoof(self):
        """A replace ref must not turn divergent commits into a valid temporal delta."""
        with tempfile.TemporaryDirectory(prefix="ordivon-ancestry-spoof-") as td:
            root = Path(td)
            git(root, "init", "-q")
            git(root, "config", "user.name", "Test")
            git(root, "config", "user.email", "test@example.invalid")
            (root / "a").write_text("A")
            git(root, "add", ".")
            git(root, "commit", "-qm", "A")
            baseline = git(root, "rev-parse", "HEAD")
            (root / "a").write_text("A2")
            git(root, "add", ".")
            git(root, "commit", "-qm", "A2")
            descendant = git(root, "rev-parse", "HEAD")
            git(root, "checkout", "--orphan", "other")
            (root / "a").write_text("B")
            git(root, "add", ".")
            git(root, "commit", "-qm", "B")
            divergent = git(root, "rev-parse", "HEAD")
            with self.assertRaisesRegex(ValueError, "ancestry not established"):
                source_history_legos.require_ancestral_source_cuts(
                    root, baseline, divergent
                )
            git(root, "replace", divergent, descendant)
            # Without --no-replace-objects Git falsely admits A as ancestor of B.
            self.assertEqual(
                subprocess.run(
                    ["git", "-C", str(root), "merge-base", "--is-ancestor",
                     baseline, divergent], check=False, capture_output=True
                ).returncode, 0
            )
            with self.assertRaisesRegex(ValueError, "ancestry not established"):
                source_history_legos.require_ancestral_source_cuts(
                    root, baseline, divergent
                )

    def test_git_sha256_sourcecuts_use_native_full_oid_and_temporal_ancestry(self):
        """A 64-byte-format object name is not a shortened SHA-1 source cut."""
        with tempfile.TemporaryDirectory(prefix="ordivon-git-sha256-sourcecut-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "--object-format=sha256")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            namespace = root / "providers"
            namespace.mkdir()
            (namespace / "a.rs").write_text("pass", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "old")
            first = git(root, "rev-parse", "HEAD").strip()
            self.assertEqual(len(first), 64)
            self.assertEqual(
                git(root, "rev-parse", "--show-object-format=storage").strip(),
                "sha256",
            )
            query = source_history_legos.source_membership_query
            before = query(root, first, "providers/")
            self.assertTrue(before["gitSourceQueryComplete"])
            self.assertEqual(before["sourceCut"], first)
            self.assertEqual(before["memberCount"], 1)
            self.assertFalse(before["proofReuseAdmissible"])
            with self.assertRaisesRegex(ValueError, "exact 64-hex"):
                query(root, first[:40], "providers/")
            with self.assertRaisesRegex(ValueError, "exact 64-hex"):
                query(root, first.upper(), "providers/")
            (namespace / "a.rs").write_text("fail", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "changed")
            second = git(root, "rev-parse", "HEAD").strip()
            change = source_history_legos.source_membership_delta(
                root, first, second, "providers/"
            )
            self.assertEqual(change["changedValuePaths"], ["providers/a.rs"])
            self.assertFalse(change["membershipChanged"])
            self.assertEqual(len(change["changedRefs"]), 1)
            self.assertFalse(change["proofReuseAdmissible"])
            with self.assertRaisesRegex(ValueError, "exact 64-hex"):
                source_history_legos.require_ancestral_source_cuts(
                    root, first[:40], second
                )
            with self.assertRaisesRegex(ValueError, "ancestry not established"):
                source_history_legos.require_ancestral_source_cuts(
                    root, second, first
                )

    def test_ancestry_rejects_legacy_info_grafts_not_just_replace_refs(self):
        # Two disjoint physical commits must never become a valid temporal
        # SourceCut solely because the local checkout grafts a fake parent.
        with tempfile.TemporaryDirectory(prefix="ordivon-legacy-graft-") as td:
            repo = Path(td)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "SourceCut Test")
            git(repo, "config", "user.email", "cdc@example.invalid")
            first = repo / "scope" / "first.rs"
            first.parent.mkdir(parents=True)
            first.write_text("pub fn first() {}\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "first unrelated root")
            previous = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "-q", "--orphan", "different")
            git(repo, "rm", "-q", "-rf", "--cached", ".")
            first.unlink()
            (repo / "scope" / "other.rs").write_text("pub fn other() {}\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "second unrelated root")
            current = git(repo, "rev-parse", "HEAD")
            with self.assertRaisesRegex(ValueError, "ancestry not established"):
                source_history_legos.require_ancestral_source_cuts(
                    repo, previous, current
                )
            graft = repo / ".git" / "info" / "grafts"
            graft.parent.mkdir(parents=True, exist_ok=True)
            graft.write_text(current + " " + previous + "\n")
            # Native Git, even with --no-replace-objects, is fooled by grafts.
            self.assertEqual(subprocess.run(
                ["git", "--no-replace-objects", "-C", str(repo),
                 "merge-base", "--is-ancestor", previous, current],
                capture_output=True, check=False,
            ).returncode, 0)
            with self.assertRaisesRegex(ValueError, "ancestry not established"):
                source_history_legos.require_ancestral_source_cuts(
                    repo, previous, current
                )
            with self.assertRaisesRegex(ValueError, "ancestry not established"):
                source_history_legos.source_membership_delta(
                    repo, previous, current, "scope/"
                )

    def test_history_merge_and_coverage_ignores_git_replace_grafts(self):
        """Every DAG-count and merge-parent read must share exact Git semantics."""
        with tempfile.TemporaryDirectory(prefix="ordivon-history-graft-") as td:
            repo = Path(td)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Ordivon Test")
            git(repo, "config", "user.email", "test@example.invalid")
            owner = repo / "tools/repo/owners.toml"
            owner.parent.mkdir(parents=True)
            owner.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            )
            base_file = repo / "services/runtime/base.txt"
            base_file.parent.mkdir(parents=True)
            base_file.write_text("base")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-q", "-c", "left")
            (repo / "services/runtime/left.txt").write_text("left")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "left")
            left = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-q", "-c", "right", base)
            (repo / "services/runtime/right.txt").write_text("right")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "right")
            git(repo, "merge", "-q", "--no-ff", "-m", "merge both", left)
            merged = git(repo, "rev-parse", "HEAD")
            initial = source_history_legos.history(repo, left, merged)
            self.assertTrue(any(c["kind"] == "merge-provenance" for c in initial["commits"]))
            git(repo, "replace", "--graft", merged, base)
            self.assertEqual(source_history_legos.history(repo, left, merged), initial)
            # Legacy .git/info/grafts is a SEPARATE local Git history
            # overlay: --no-replace-objects by itself does not disable it.
            graft_file = repo / ".git" / "info" / "grafts"
            graft_file.parent.mkdir(parents=True, exist_ok=True)
            graft_file.write_text(merged + " " + base + "\n")
            self.assertEqual(source_history_legos.history(repo, left, merged), initial)

    def test_history_two_cut_projection_ignores_local_git_replace_refs(self):
        """Exact Git DAG and patch paths must not change under refs/replace."""
        with tempfile.TemporaryDirectory(prefix="ordivon-history-replace-") as td:
            root = Path(td)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            owner = root / "tools/repo/owners.toml"
            owner.parent.mkdir(parents=True)
            owner.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            )
            path = root / "services/runtime/contract.txt"
            path.parent.mkdir(parents=True)
            path.write_text("base\n", encoding="utf-8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "common ancestor")
            base = git(root, "rev-parse", "HEAD")
            path.write_text("left\n", encoding="utf-8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "left")
            left = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "-c", "right", base)
            path.write_text("right\n", encoding="utf-8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "right")
            right = git(root, "rev-parse", "HEAD")
            initial = source_history_legos.history(root, left, right)
            self.assertEqual(initial["counts"], {"local": 1, "remote": 1})
            # Native replacement changes logical Git history without changing
            # either requested exact source-cut OID.
            git(root, "replace", left, right)
            self.assertEqual(source_history_legos.history(root, left, right), initial)
            # A fresh independent Git replacement must not alter patch classes.
            git(root, "replace", "-d", left)
            git(root, "replace", right, left)
            self.assertEqual(source_history_legos.history(root, left, right), initial)
