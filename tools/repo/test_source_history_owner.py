"""Native source graph LEGO: two-sided exact patch classes and no false consumer claims."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.repo import source_history_legos
from tools.repo.source_history_legos import history

from tools.repo.source_history_test_support import CANONICAL_OWNER_HEADER, git


class SourceHistoryOwnerTests(unittest.TestCase):
    def test_owner_membership_rejects_unhashable_malformed_value(self):
        projection = {
            "commits": [{"side": "remote", "owners": [["runtime"]]}],
            "ownerUniverse": ["runtime"],
        }
        with self.assertRaisesRegex(ValueError, "unbound historical Owner membership"):
            source_history_legos.owner_slice(projection, "runtime")

    def test_declared_owner_with_no_commits_has_valid_zero_delta_view(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-empty-owner-cut-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            manifest = root / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
                + '[[owners]]\nname = "harness"\nroot = "services/harness/"\n'
                + 'verify_task = "harness:verify"\n'
            )
            git(root, "add", ".")
            git(root, "commit", "-qm", "registered owners but no effects")
            git(root, "branch", "remote-main")
            report = history(root, "main", "remote-main")
            self.assertEqual(report["counts"], {"local": 0, "remote": 0})
            for owner in ("runtime", "harness", "tools/repo"):
                scoped = source_history_legos.owner_slice(report, owner)
                self.assertEqual(scoped["counts"], {"local": 0, "remote": 0})
                self.assertEqual(scoped["commits"], [])
                self.assertEqual(scoped["sourceCut"], report["sourceCut"])
            with self.assertRaisesRegex(ValueError, "unknown Owner"):
                source_history_legos.owner_slice(report, "phantom")
            target = root / "services/runtime/safe.txt"
            target.parent.mkdir(parents=True)
            target.write_text("runtime newer\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "runtime only")
            changed = history(root, "main", "remote-main")
            runtime = source_history_legos.owner_slice(changed, "runtime")
            harness = source_history_legos.owner_slice(changed, "harness")
            self.assertEqual(runtime["counts"], {"local": 1, "remote": 0})
            self.assertEqual(harness["counts"], {"local": 0, "remote": 0})
            self.assertEqual(harness["commits"], [])

    def test_one_sided_dag_owner_views_are_an_overlapping_cover(self):
        # The common fast-forward shape has NO local-only commits. A missing
        # Counter key must not be confused with a missing Git source cut.
        complete = {
            "truthRole": "derived-readonly-no-retirement-authority",
            "sourceCut": {"local": "a" * 40, "remote": "b" * 40,
                          "commonAncestor": "a" * 40},
            "ownerMappingSourceCut": "b" * 40,
            "ownerUniverse": ["harness", "runtime"],
            "counts": {"local": 0, "remote": 2},
            "ownerMembership": {
                "remote:runtime": 2,
                "remote:harness": 1,
            },
            "warning": "Native Owner CDC required.",
            "commits": [
                {"commit": "c" * 40, "side": "remote",
                 "owners": ["runtime", "harness"],
                 "consumerQualification": "UNKNOWN_REQUIRES_OWNER_CDC"},
                {"commit": "d" * 40, "side": "remote",
                 "owners": ["runtime"],
                 "consumerQualification": "UNKNOWN_REQUIRES_OWNER_CDC"},
            ],
        }
        runtime = source_history_legos.owner_slice(complete, "runtime")
        harness = source_history_legos.owner_slice(complete, "harness")
        self.assertEqual(runtime["counts"], {"local": 0, "remote": 2})
        self.assertEqual(harness["counts"], {"local": 0, "remote": 1})
        self.assertGreater(
            len(runtime["commits"]) + len(harness["commits"]),
            len(complete["commits"]),
        )
        self.assertEqual(
            {x["commit"] for view in (runtime, harness)
             for x in view["commits"]},
            {x["commit"] for x in complete["commits"]},
        )
        invalid = {**complete, "ownerMembership": {"remote:runtime": 3}}
        with self.assertRaisesRegex(ValueError, "Owner membership mismatch"):
            source_history_legos.owner_slice(invalid, "runtime")

    def test_unmapped_path_presence_is_symmetric_and_never_an_owner_proof(self):
        # ROOT_UNOWNED is only a path-mapping gap, not a natural owner or
        # consumer-based permission to revive/retire a historical project.
        with tempfile.TemporaryDirectory(prefix="ordivon-unmapped-presence-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            manifest = root / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            )
            shared = root / "both-present.txt"
            shared.write_text("base")
            absent = root / "both-absent.txt"
            absent.write_text("retired")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "remote-main")
            shared.write_text("local value")
            absent.unlink()
            local = root / "catalogs/local.json"
            local.parent.mkdir(parents=True)
            local.write_text('{"local":1}')
            git(root, "add", "-A")
            git(root, "commit", "-qm", "local unmapped project")
            local_sha = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "remote-main")
            shared.write_text("remote value")
            absent.unlink()
            remote = root / "studies/remote.txt"
            remote.parent.mkdir(parents=True)
            remote.write_text("remote")
            git(root, "add", "-A")
            git(root, "commit", "-qm", "remote unmapped project")
            remote_sha = git(root, "rev-parse", "HEAD")

            report = history(root, "main", "remote-main")
            records = {r["commit"]: r for r in report["commits"]}
            for sha, expected in [
                (local_sha, {"LOCAL_ONLY": 1, "BOTH_PRESENT": 1, "BOTH_ABSENT": 1}),
                (remote_sha, {"REMOTE_ONLY": 1, "BOTH_PRESENT": 1, "BOTH_ABSENT": 1}),
            ]:
                record = records[sha]
                self.assertEqual(record["owners"], ["ROOT_UNOWNED"])
                self.assertEqual(record["unmappedPathTipPresence"], expected)
                self.assertEqual(
                    sum(record["unmappedPathTipPresence"].values()),
                    len(record["changedPaths"]),
                )
                self.assertEqual(
                    record["consumerQualification"], "UNKNOWN_REQUIRES_OWNER_CDC"
                )

    def test_explicit_history_and_native_directory_do_not_share_a_runner_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Ordivon Test")
            git(repo, "config", "user.email", "test@example.invalid")
            manifest = repo / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                CANONICAL_OWNER_HEADER + '[[owners]]\nname = "legacy"\nroot = "apps/probe/"\n'
                'verify_task = "legacy:verify"\n'
            )
            source = repo / "apps/probe/source.py"
            source.parent.mkdir(parents=True)
            source.write_text("value = 1\n")
            runner = repo / "mise.toml"
            runner.write_text(
                'monorepo_root = true\n[monorepo]\nconfig_roots = ["apps/*"]\n'
                '[tasks."legacy:verify"]\ndir = "apps/probe"\nrun = "false"\n'
            )
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "declared")
            old = git(repo, "rev-parse", "HEAD")
            manifest.write_text(CANONICAL_OWNER_HEADER)
            git(repo, "commit", "-qam", "native")
            current = git(repo, "rev-parse", "HEAD")
            runner.write_text(runner.read_text().replace("legacy:verify", "renamed:verify"))
            git(repo, "commit", "-qam", "renamed")
            renamed = git(repo, "rev-parse", "HEAD")
            for cut, name, task in (
                (old, "legacy", "legacy:verify"),
                (current, "//apps/probe", "legacy:verify"),
                (renamed, "//apps/probe", "renamed:verify"),
            ):
                with self.subTest(cut=cut):
                    project, = source_history_legos.source_owners(repo, cut)
                    self.assertEqual((project.name, project.task), (name, task))
            with self.assertRaisesRegex(ValueError, "unknown Owner"):
                source_history_legos.owner_slice(history(repo, old, renamed), "legacy")

    def test_owner_type_universe_is_bound_to_right_source_not_worktree(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-history-owners-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            manifest = root / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            )
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "remote-main")
            runtime_file = root / "services/runtime/contract.txt"
            runtime_file.parent.mkdir(parents=True)
            runtime_file.write_text("local change\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "local runtime owner")
            left = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "remote-main")
            (root / "remote.txt").write_text("remote change\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote")
            remote = git(root, "rev-parse", "HEAD")
            before = history(root, "main", "remote-main")
            # Workspace materialization may be dirty or checked out at a
            # different ref. Its manifest must not change historical evidence.
            manifest.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "fake"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            )
            after = history(root, "main", "remote-main")
            first = next(x for x in before["commits"] if x["commit"] == left)
            second = next(x for x in after["commits"] if x["commit"] == left)
            self.assertEqual(first["owners"], ["runtime"])
            self.assertEqual(second["owners"], ["runtime"])
            self.assertEqual(after["ownerMappingSourceCut"], remote)

    def test_invalid_reference_fails_not_reported_as_empty(self):
        with (
            tempfile.TemporaryDirectory(prefix="ordivon-history-invalid-") as temp,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            history(Path(temp), "main", "nonexistent")

    def test_repo_mechanics_owner_is_distinct_from_unknown_root(self):
        # tools/repo is the existing natural owner in Formal Issue Census,
        # despite not being a domain entry in owners.toml.
        with tempfile.TemporaryDirectory(prefix="ordivon-history-repo-owner-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            manifest = root / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            )
            (root / "README").write_text("base\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "remote-main")

            local_file = root / "tools/repo/selected_consumer.py"
            local_file.write_text("consumer = 1\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "native repo consumer")
            local_commit = git(root, "rev-parse", "HEAD")

            git(root, "switch", "-q", "remote-main")
            (root / "unattributed-root.txt").write_text("remote\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote independent")
            report = history(root, "main", "remote-main")
            row = next(r for r in report["commits"] if r["commit"] == local_commit)
            self.assertEqual(row["owners"], ["tools/repo"])
            self.assertEqual(row["consumerQualification"], "UNKNOWN_REQUIRES_OWNER_CDC")

    def test_rejects_noncanonical_historical_owner_root(self):
        # Commit source-bound evidence still uses the repo's native Owner type.
        with tempfile.TemporaryDirectory(prefix="ordivon-invalid-owner-source-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            manifest = root / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                'schema_version = 1\n'
                'truth_role = "repository-mechanics-only-not-domain-authority"\n'
                '[[owners]]\nname = "runtime"\n'
                'root = "services/runtime"\n'
                'verify_task = "runtime:verify"\n'
            )
            git(root, "add", ".")
            git(root, "commit", "-qm", "malformed owner root")
            git(root, "branch", "remote-main")
            unowned = root / "services/runtime-extra/consumer.txt"
            unowned.parent.mkdir(parents=True)
            unowned.write_text("should not become runtime owner")
            git(root, "add", ".")
            git(root, "commit", "-qm", "unowned consumer")
            git(root, "switch", "-q", "remote-main")
            (root / "README").write_text("remote")
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote")
            with self.assertRaisesRegex(ValueError, "end with"):
                history(root, "main", "remote-main")
