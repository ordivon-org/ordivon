"""Native source graph LEGO: two-sided exact patch classes and no false consumer claims."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.repo import source_history_legos

from tools.repo.source_history_test_support import git


class AgentCompactSourceImpactTests(unittest.TestCase):
    def test_unchanged_scope_does_not_promote_proof_and_skips_expensive_members(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-agent-opaque-source-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Agent Source CDC")
            git(repo, "config", "user.email", "cdc@example.invalid")
            impl = repo / "services/runtime/src/public.py"
            impl.parent.mkdir(parents=True)
            impl.write_text("def handle(): return 1\\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "original contract")
            start = git(repo, "rev-parse", "HEAD")
            unrelated = repo / "services/harness/config.json"
            unrelated.parent.mkdir(parents=True)
            unrelated.write_text('{"changed": true}\\n')
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "a different consumer changes")
            mid = git(repo, "rev-parse", "HEAD")
            cli = Path(__file__).with_name("source_history_legos.py")
            args = [
                sys.executable, str(cli), "--repo", str(repo),
                "--left", start, "--right", mid,
                "--impact-prefix", "services/runtime/", "--compact-impact",
            ]
            compact = json.loads(subprocess.check_output(args, text=True))
            full_args = args[:-1]
            full = json.loads(subprocess.check_output(full_args, text=True))
            self.assertEqual(compact["sourceDisposition"], "SOURCE_SCOPE_UNCHANGED")
            self.assertFalse(compact["proofReuseAdmissible"])
            self.assertNotIn("authorityRefs", compact)
            self.assertEqual(compact["sourceCuts"], full["sourceCuts"])
            self.assertEqual(compact["sourceSetDigest"], full["memberSetDigests"])
            self.assertEqual(compact["sourceValueDigest"], full["memberValuesDigests"])
            self.assertEqual(compact["changedRefs"], [])
            self.assertIn("runtime_configuration_and_dynamic_dependencies",
                          compact["missingQualification"])
            # Another owner changes while the selected source subtree remains
            # identical: no proof, installed state or consumer closure is asserted.
            self.assertNotEqual(start, mid)
            impl.write_text("def handle(): return 2\\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "runtime implementation change")
            end = git(repo, "rev-parse", "HEAD")
            changed = json.loads(subprocess.check_output(
                [
                    sys.executable, str(cli), "--repo", str(repo),
                    "--left", start, "--right", end,
                    "--impact-prefix", "services/runtime/", "--compact-impact",
                ],
                text=True,
            ))
            self.assertEqual(changed["sourceDisposition"], "SOURCE_CHANGE_RECHECK")
            self.assertEqual(changed["changedValuePaths"], [
                "services/runtime/src/public.py"
            ])
            self.assertFalse(changed["proofReuseAdmissible"])

    def test_compact_source_impact_rejects_fake_proof_and_unqualified_input(self):
        with self.assertRaisesRegex(ValueError, "qualified non-admitting"):
            source_history_legos.compact_source_impact({
                "kind": "ordivon.git-source-membership-delta",
                "gitSourceQueryComplete": True,
                "proofReuseAdmissible": True,
            })
        with self.assertRaisesRegex(ValueError, "qualified non-admitting"):
            source_history_legos.compact_source_impact({})
        cli = Path(__file__).with_name("source_history_legos.py")
        proc = subprocess.run(
            [sys.executable, str(cli), "--compact-impact"], text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--compact-impact requires --impact-prefix", proc.stderr)


class SourceHistoryMembershipTests(unittest.TestCase):
    def test_batch_keeps_prefix_semantics_and_qualifies_cut_pair_once(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-source-batch-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Ordivon Test")
            git(repo, "config", "user.email", "test@example.invalid")
            (repo / "a" / "nested").mkdir(parents=True)
            (repo / "b").mkdir()
            (repo / "a" / "nested" / "old").write_text("old")
            (repo / "b" / "stable").write_text("stable")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "initial")
            old = git(repo, "rev-parse", "HEAD")
            (repo / "a" / "nested" / "old").unlink()
            (repo / "a" / "nested" / "new").write_text("new")
            (repo / "boundary").write_text("not a directory")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "changed")
            new = git(repo, "rev-parse", "HEAD")
            module = source_history_legos
            prefixes = ["a/", "a/nested/", "b/", "absent/"]
            expected = [module.source_membership_delta(repo, old, new, p)
                        for p in prefixes]
            with (
                mock.patch.object(module, "_require_ancestral_source_trees",
                                  wraps=module._require_ancestral_source_trees) as ancestry,
                mock.patch.object(module, "_source_scope_ref",
                                  wraps=module._source_scope_ref) as scope,
            ):
                actual = module.source_membership_deltas(repo, old, new, prefixes)
            self.assertEqual(actual, expected)
            self.assertEqual(ancestry.call_count, 1)
            self.assertEqual(scope.call_count, 1)
            self.assertEqual(actual[0]["removedPaths"], ["a/nested/old"])
            self.assertEqual(actual[0]["addedPaths"], ["a/nested/new"])
            self.assertTrue(all(not row["proofReuseAdmissible"] for row in actual))
            self.assertEqual(
                module.source_membership_deltas(repo, new, new, prefixes),
                [module.source_membership_delta(repo, new, new, p) for p in prefixes],
            )
            with self.assertRaisesRegex(ValueError, "ancestry"):
                module.source_membership_deltas(repo, new, old, prefixes)
            with self.assertRaisesRegex(ValueError, "non-directory"):
                module.source_membership_deltas(repo, old, new, ["a/", "boundary/"])
            with self.assertRaisesRegex(ValueError, "canonical"):
                module.source_membership_deltas(repo, old, new, ["a/", "../"])

    def test_nested_scope_batch_reuses_qualified_parent_membership(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-nested-source-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Ordivon Test")
            git(repo, "config", "user.email", "test@example.invalid")
            (repo / "a" / "nested" / "deep").mkdir(parents=True)
            (repo / "a" / "nested" / "deep" / "value").write_text("old")
            (repo / "a" / "other").write_text("stable")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "old")
            old = git(repo, "rev-parse", "HEAD")
            (repo / "a" / "nested" / "deep" / "value").write_text("new")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "new")
            new = git(repo, "rev-parse", "HEAD")
            module = source_history_legos
            prefixes = ["a/", "a/nested/", "a/nested/deep/", "a/absent/"]
            expected = [module.source_membership_delta(repo, old, new, p) for p in prefixes]
            with mock.patch.object(module, "current_tree", wraps=module.current_tree) as read:
                actual = module.source_membership_deltas(repo, old, new, prefixes)
            self.assertEqual(actual, expected)
            self.assertEqual(read.call_count, 2)
            with self.assertRaisesRegex(ValueError, "non-directory"):
                module.source_membership_deltas(repo, old, new, ["a/", "a/other/child/"])
            with self.assertRaisesRegex(ValueError, "bound exceeded"):
                module.source_membership_deltas(repo, old, new, ["a/", "a/nested/"], max_members=1)
            with self.assertRaisesRegex(ValueError, "canonical"):
                module.source_membership_deltas(repo, old, new, ["a/", "a/../"])
            from itertools import permutations
            for order in permutations(range(len(prefixes))):
                with self.subTest(order=order):
                    with mock.patch.object(module, "current_tree", wraps=module.current_tree) as read:
                        actual = module.source_membership_deltas(
                            repo, old, new, [prefixes[i] for i in order],
                        )
                    self.assertEqual(actual, [expected[i] for i in order])
                    self.assertEqual(read.call_count, 2)

    def test_source_membership_query_separates_membership_and_values(self):
        """Negative dependencies require querying the namespace, not only old files."""
        with tempfile.TemporaryDirectory(prefix="ordivon-git-membership-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            namespace = root / "services/runtime/providers"
            namespace.mkdir(parents=True)
            (namespace / "a.rs").write_text("healthy", encoding="utf-8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "initial member")
            initial = git(root, "rev-parse", "HEAD")
            query = source_history_legos.source_membership_query
            a = query(root, initial, "services/runtime/providers/")
            self.assertTrue(a["gitSourceQueryComplete"])
            self.assertFalse(a["proofReuseAdmissible"])
            self.assertEqual(a["memberCount"], 1)
            self.assertEqual(
                [entry["path"] for entry in a["members"]],
                ["services/runtime/providers/a.rs"],
            )
            (namespace / "a.rs").write_text(
                "still healthy but different", encoding="utf-8"
            )
            git(root, "add", ".")
            git(root, "commit", "-qm", "change value only")
            after_value = git(root, "rev-parse", "HEAD")
            b = query(root, after_value, "services/runtime/providers/")
            self.assertEqual(a["memberSetDigest"], b["memberSetDigest"])
            self.assertNotEqual(a["memberValuesDigest"], b["memberValuesDigest"])

            (namespace / "b.rs").write_text("failed", encoding="utf-8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "add failed provider")
            after_add = git(root, "rev-parse", "HEAD")
            c = query(root, after_add, "services/runtime/providers/")
            self.assertNotEqual(b["memberSetDigest"], c["memberSetDigest"])
            self.assertNotEqual(b["memberValuesDigest"], c["memberValuesDigest"])
            self.assertEqual(c["memberCount"], 2)
            self.assertEqual(a, query(root, initial, "services/runtime/providers/"))

            (namespace / "b.rs").rename(namespace / "renamed.rs")
            git(root, "add", "-A")
            git(root, "commit", "-qm", "rename identical object bytes")
            after_rename = git(root, "rev-parse", "HEAD")
            d = query(root, after_rename, "services/runtime/providers/")
            self.assertNotEqual(c["memberSetDigest"], d["memberSetDigest"])
            self.assertNotEqual(c["memberValuesDigest"], d["memberValuesDigest"])
            missing_a = query(root, initial, "services/runtime/absent/")
            missing_b = query(root, initial, "services/runtime/other-absent/")
            self.assertEqual(missing_a["memberCount"], 0)
            self.assertEqual(missing_b["memberCount"], 0)
            self.assertNotEqual(missing_a["memberSetDigest"], missing_b["memberSetDigest"])

    def test_source_membership_scope_rejects_ambiguous_inputs_and_truncation(self):
        with tempfile.TemporaryDirectory(
            prefix="ordivon-git-membership-fence-"
        ) as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            (root / "provider.txt").write_text("one", encoding="utf-8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            commit = git(root, "rev-parse", "HEAD")
            query = source_history_legos.source_membership_query
            for bad in (
                "",
                "/",
                "../hidden/",
                "/absolute/",
                "services//runtime/",
                "services/./runtime/",
                "services\\runtime/",
            ):
                with (
                    self.subTest(prefix=bad),
                    self.assertRaisesRegex(ValueError, "canonical non-root directory"),
                ):
                    query(root, commit, bad)
            with self.assertRaisesRegex(ValueError, "exact 40-hex"):
                query(root, "HEAD", "services/runtime/")
            with self.assertRaisesRegex(ValueError, "non-directory source boundary"):
                query(root, commit, "provider.txt/nested/")
            with self.assertRaisesRegex(ValueError, "positive integer"):
                query(root, commit, "services/runtime/", max_members=0)
            (root / "services").mkdir()
            (root / "services" / "a.txt").write_text("a", encoding="utf-8")
            (root / "services" / "b.txt").write_text("b", encoding="utf-8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "two members")
            with self.assertRaisesRegex(ValueError, "membership bound exceeded"):
                query(root, git(root, "rev-parse", "HEAD"), "services/", max_members=1)

    def test_literal_subtree_projection_matches_full_tree_oracle(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-literal-membership-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            prefixes = ("src/", "src/[x]*/", "src/:(glob)/", "src/odd:%\n/",
                        "src/x/", "unrelated/", "src/empty/")
            for prefix in prefixes[:-1]:
                path = root / prefix / "member.py"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("same bytes", encoding="utf-8")
            (root / "src" / "plain").write_text("not a directory")
            (root / "src" / "link").symlink_to("x")
            git(root, "add", ".")
            git(root, "commit", "-qm", "literal namespaces")
            initial = git(root, "rev-parse", "HEAD")
            git(root, "update-index", "--add", "--cacheinfo",
                f"160000,{initial},src/gitlink")
            git(root, "commit", "-qm", "opaque gitlink")
            cut = git(root, "rev-parse", "HEAD")
            full = source_history_legos.current_tree(root, cut)
            for prefix in (*prefixes, "src/missing/nested/"):
                with self.subTest(prefix=prefix):
                    actual = source_history_legos.source_membership_query(root, cut, prefix)
                    expected = [{"path": path, "gitIdentity": identity}
                                for path, identity in sorted(full.items())
                                if path.startswith(prefix)]
                    self.assertEqual(actual["members"], expected)
            for path in ("src/plain/", "src/plain/nested/", "src/link/nested/",
                         "src/gitlink/", "src/gitlink/nested/"):
                with self.subTest(path=path), self.assertRaisesRegex(
                    ValueError, "non-directory source boundary"
                ):
                    source_history_legos.source_membership_query(root, cut, path)

    def test_source_membership_delta_is_selective_and_fails_closed_on_additions(self):
        """One real Git delta must separate paths from negative namespace reads."""
        with tempfile.TemporaryDirectory(prefix="ordivon-git-delta-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            prefix = "services/runtime/registry/"
            directory = root / prefix
            directory.mkdir(parents=True)
            (directory / "cas.rs").write_text("state == accepted", encoding="utf8")
            (directory / "unrelated.rs").write_text("unchanged", encoding="utf8")
            (root / "README").write_text("initial", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            baseline = git(root, "rev-parse", "HEAD")
            delta = source_history_legos.source_membership_delta
            no_change = delta(root, baseline, baseline, prefix)
            self.assertEqual(no_change["changedRefs"], [])
            self.assertFalse(no_change["proofReuseAdmissible"])
            self.assertTrue(no_change["gitSourceQueryComplete"])

            (root / "README").write_text("outside", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "unrelated outside")
            outside = git(root, "rev-parse", "HEAD")
            self.assertEqual(delta(root, baseline, outside, prefix)["changedRefs"], [])

            (directory / "cas.rs").write_text("true", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "regress CAS")
            weakened = git(root, "rev-parse", "HEAD")
            changed = delta(root, outside, weakened, prefix)
            self.assertEqual(changed["changedValuePaths"], [prefix + "cas.rs"])
            self.assertEqual(changed["addedPaths"], [])
            self.assertFalse(changed["membershipChanged"])
            self.assertEqual(
                changed["changedRefs"], [changed["sourceScopeRef"] + ":path:" + prefix + "cas.rs"]
            )

            (directory / "new.rs").write_text("failed", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "new provider")
            added = git(root, "rev-parse", "HEAD")
            new = delta(root, weakened, added, prefix)
            self.assertEqual(new["addedPaths"], [prefix + "new.rs"])
            self.assertTrue(new["membershipChanged"])
            self.assertEqual(
                new["changedRefs"],
                sorted([
                    new["sourceScopeRef"] + ":members:" + prefix,
                    new["sourceScopeRef"] + ":path:" + prefix + "new.rs",
                ])
            )

            # A path containing newlines, colon or percent must not collide
            # with other typed source dependencies when encoded.
            (directory / "odd:\\n%.rs").write_text("opaque")
            git(root, "add", ".")
            git(root, "commit", "-qm", "odd path")
            escaped = delta(root, added, git(root, "rev-parse", "HEAD"), prefix)
            self.assertTrue(any("%3A" in item and "%25" in item for item in escaped["changedRefs"]))
            self.assertEqual(
                delta(root, baseline, baseline, prefix, max_members=2)["changedRefs"], []
            )
            self.assertTrue(set(new["changedRefs"]).issubset(new["authorityRefs"]))
            self.assertIn(new["membershipRef"], new["authorityRefs"])
            with self.assertRaisesRegex(ValueError, "membership bound exceeded"):
                delta(root, baseline, added, prefix, max_members=2)
            # Two independent Git worktrees with matching relative paths
            # cannot alias each other's source-root or proof-dependency refs.
            second = root / "other-repository"
            second.mkdir()
            git(second, "init", "-q", "-b", "main")
            git(second, "config", "user.name", "Ordivon Test")
            git(second, "config", "user.email", "test@example.invalid")
            matching = second / prefix / "cas.rs"
            matching.parent.mkdir(parents=True)
            matching.write_text("state == accepted", encoding="utf8")
            git(second, "add", ".")
            git(second, "commit", "-qm", "same relative path, different source")
            other_cut = git(second, "rev-parse", "HEAD")
            second_scope = delta(second, other_cut, other_cut, prefix)
            assert second_scope["sourceScopeRef"] != no_change["sourceScopeRef"]
            assert set(second_scope["authorityRefs"]).isdisjoint(no_change["authorityRefs"])

    def test_native_cutoff_preserves_literal_scope_modes_gitlinks_and_boundaries(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-native-cutoff-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Source Cut Test")
            git(repo, "config", "user.email", "cdc@example.invalid")
            prefix = "sc[ope]/"
            scoped = repo / prefix / "run"
            scoped.parent.mkdir()
            scoped.write_text("same bytes")
            other = repo / "scope" / "run"
            other.parent.mkdir()
            other.write_text("outside")
            odd = repo / "line\nbreak" / "member"
            odd.parent.mkdir()
            odd.write_text("literal path")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            first = git(repo, "rev-parse", "HEAD")
            git(repo, "update-index", "--add", "--cacheinfo",
                f"160000,{first},{prefix}linked")
            git(repo, "commit", "-qm", "gitlink")
            before = git(repo, "rev-parse", "HEAD")
            query = source_history_legos.source_membership_query
            delta = source_history_legos.source_membership_delta
            self.assertEqual(query(repo, before, prefix)["memberCount"], 2)
            other.write_text("new outside bytes")
            git(repo, "add", "scope/run")
            git(repo, "commit", "-qm", "unrelated")
            outside = git(repo, "rev-parse", "HEAD")
            self.assertEqual(delta(repo, before, outside, prefix)["changedRefs"], [])
            self.assertEqual(delta(repo, before, outside, "line\nbreak/")["changedRefs"], [])
            git(repo, "commit", "--allow-empty", "-qm", "same root distinct commit")
            equal_root = git(repo, "rev-parse", "HEAD")
            self.assertEqual(delta(repo, outside, equal_root, prefix)["changedRefs"], [])
            git(repo, "config", "diff.ignoreSubmodules", "all")
            git(repo, "update-index", "--cacheinfo",
                f"160000,{before},{prefix}linked")
            git(repo, "commit", "-qm", "gitlink only")
            linked = git(repo, "rev-parse", "HEAD")
            self.assertEqual(delta(repo, outside, linked, prefix)["changedValuePaths"],
                             [prefix + "linked"])
            git(repo, "update-index", "--chmod=+x", prefix + "run")
            git(repo, "commit", "-qm", "mode only")
            changed = git(repo, "rev-parse", "HEAD")
            self.assertEqual(delta(repo, linked, changed, prefix)["changedValuePaths"],
                             [prefix + "run"])
            git(repo, "rm", "--cached", prefix + "linked")
            git(repo, "rm", "-f", prefix + "run")
            scoped.parent.symlink_to("scope")
            git(repo, "add", prefix[:-1])
            git(repo, "commit", "-qm", "namespace becomes symlink")
            blocked = git(repo, "rev-parse", "HEAD")
            with self.assertRaisesRegex(ValueError, "non-directory source boundary"):
                delta(repo, changed, blocked, prefix)
            with self.assertRaisesRegex(ValueError, "non-directory source boundary"):
                delta(repo, before, blocked, prefix + "missing/")
            self.assertEqual(delta(repo, before, before, prefix)["changedRefs"], [])

    def test_scoped_membership_requires_only_its_own_native_tree_objects(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-scoped-tree-availability-") as temp:
            repo = Path(temp)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "config", "user.name", "Scoped Source Test")
            git(repo, "config", "user.email", "source@example.invalid")
            for relative in ("scope/a", "outside/b"):
                path = repo / relative
                path.parent.mkdir()
                path.write_text(relative)
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "baseline")
            before = git(repo, "rev-parse", "HEAD")
            (repo / "outside/b").write_text("changed outside")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "outside change")
            after = git(repo, "rev-parse", "HEAD")
            query = source_history_legos.source_membership_query
            delta = source_history_legos.source_membership_delta
            expected_query = query(repo, after, "scope/")
            expected_delta = delta(repo, before, after, "scope/")

            def remove_tree(relative):
                oid = git(repo, "rev-parse", after + ":" + relative)
                (repo / ".git/objects" / oid[:2] / oid[2:]).unlink()

            remove_tree("outside")
            self.assertEqual(query(repo, after, "scope/"), expected_query)
            self.assertEqual(delta(repo, before, after, "scope/"), expected_delta)
            remove_tree("scope")
            for operation in (
                lambda: query(repo, after, "scope/"),
                lambda: delta(repo, before, after, "scope/"),
            ):
                with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                    operation()

    def test_source_membership_delta_requires_ancestral_order_for_proof_evolution(self):
        """Opposite Git branches are a comparison, not a previous/current transition."""
        with tempfile.TemporaryDirectory(prefix="ordivon-git-delta-history-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            path = root / "services" / "runtime" / "proving" / "a.rs"
            path.parent.mkdir(parents=True)
            path.write_text("base", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            ancestor = git(root, "rev-parse", "HEAD")
            git(root, "branch", "left")
            path.write_text("right", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "right branch change")
            right = git(root, "rev-parse", "HEAD")
            git(root, "checkout", "-q", "left")
            path.write_text("left", encoding="utf8")
            git(root, "add", ".")
            git(root, "commit", "-qm", "left branch change")
            left = git(root, "rev-parse", "HEAD")
            query = source_history_legos.source_membership_delta
            prefix = "services/runtime/proving/"
            self.assertEqual(query(root, ancestor, ancestor, prefix)["changedRefs"], [])
            self.assertEqual(len(query(root, ancestor, left, prefix)["changedRefs"]), 1)
            with self.assertRaisesRegex(ValueError, "ancestry"):
                query(root, left, right, prefix)
            with self.assertRaisesRegex(ValueError, "ancestry"):
                query(root, right, left, prefix)
            with self.assertRaisesRegex(ValueError, "ancestry"):
                query(root, left, ancestor, prefix)
