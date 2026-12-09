"""Native source graph LEGO: two-sided exact patch classes and no false consumer claims."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.repo import source_history_legos
from tools.repo.source_history_legos import history

CANONICAL_OWNER_HEADER = (
    'schema_version = 1\n'
    'truth_role = "repository-mechanics-only-not-domain-authority"\n'
)


def git(p: Path, *args: str) -> str:
    # Synthetic repositories must not spawn background maintenance while
    # TemporaryDirectory is removing their .git trees (Python 3.15).
    return subprocess.check_output(
        ["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0", "-C", str(p), *args],
        text=True,
    ).strip()



class SourceHistoryGitEnvironmentTests(unittest.TestCase):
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


class SourceHistoryLegosTests(unittest.TestCase):
    def test_complete_graph_and_patch_equivalence_no_automatic_retirement(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-history-legos-") as temp:
            root = Path(temp)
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
            (root / "README").write_text("base\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "remote-main")
            tracked = root / "services/runtime/contract.txt"
            tracked.parent.mkdir(parents=True)
            tracked.write_text("same property\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "local property")
            local_patch = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "remote-main")
            tracked.parent.mkdir(parents=True, exist_ok=True)
            tracked.write_text("same property\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "equivalent remote property")
            remote_patch = git(root, "rev-parse", "HEAD")
            (root / "remote-only.txt").write_text("remote unique\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote unique")

            projection = history(root, "main", "remote-main")
            self.assertEqual(projection["counts"], {"local": 1, "remote": 2})
            records = {record["commit"]: record for record in projection["commits"]}
            self.assertEqual(
                records[local_patch]["patchRelation"], "PATCH_ID_EQUIVALENT"
            )
            self.assertEqual(
                records[remote_patch]["patchRelation"], "PATCH_ID_EQUIVALENT"
            )
            self.assertEqual(records[local_patch]["owners"], ["runtime"])
            self.assertEqual(
                records[local_patch]["pathRelations"], {"SAME_BLOB_AND_MODE": 1}
            )
            for record in records.values():
                self.assertEqual(
                    record["consumerQualification"], "UNKNOWN_REQUIRES_OWNER_CDC"
                )
            self.assertEqual(
                sum(projection["patchClasses"].values()),
                sum(projection["counts"].values()),
            )
            # Independently scoped agents must see only their Owner's commits
            # while retaining exact immutable global source identity.
            runtime = source_history_legos.owner_slice(projection, "runtime")
            self.assertEqual(runtime["sourceCut"], projection["sourceCut"])
            self.assertEqual(runtime["counts"], {"local": 1, "remote": 1})
            self.assertEqual(runtime["unfilteredCounts"], projection["counts"])
            self.assertEqual(
                {entry["commit"] for entry in runtime["commits"]},
                {local_patch, remote_patch},
            )
            self.assertTrue(all(
                entry["consumerQualification"] == "UNKNOWN_REQUIRES_OWNER_CDC"
                for entry in runtime["commits"]
            ))
            unmapped = source_history_legos.owner_slice(projection, "ROOT_UNOWNED")
            self.assertEqual(unmapped["counts"], {"local": 0, "remote": 1})
            self.assertEqual(
                {entry["commit"] for entry in runtime["commits"]}.union(
                    entry["commit"] for entry in unmapped["commits"]
                ),
                set(records),
            )
            with self.assertRaisesRegex(ValueError, "unknown Owner"):
                source_history_legos.owner_slice(projection, "missing-owner")
            # A forged global count must not permit a false complete Owner view.
            altered = {**projection, "counts": {"local": 2, "remote": 2}}
            with self.assertRaisesRegex(ValueError, "DAG coverage mismatch"):
                source_history_legos.owner_slice(altered, "runtime")
            # Agent CLI yields a small source-bound subset, not the full DAG.
            cli = json.loads(subprocess.check_output(
                [
                    sys.executable,
                    str(Path(__file__).with_name("source_history_legos.py")),
                    "--repo", str(root),
                    "--left", "main",
                    "--right", "remote-main",
                    "--owner", "runtime",
                ],
                text=True,
            ))
            self.assertEqual(cli, runtime)

    def test_stable_patch_id_does_not_prove_python_consumer_behavior(self):
        """Exact native Git cherry-mark can equate behaviorally different code.

        Whitespace (including Python indentation) is ignored by stable
        patch-id. Keep the exact final-tree blob and Owner consumer truth
        independent even when the candidate looks like an absorbed commit.
        """
        with tempfile.TemporaryDirectory(prefix="ordivon-patch-id-semantic-") as temp:
            repo = Path(temp)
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
            source = repo / "services/runtime/consumer.py"
            source.parent.mkdir(parents=True)
            base = (
                "def select(flag):\n"
                "    if flag:\n"
                '        print("true")\n'
                "    return 2\n"
            )
            source.write_text(base)
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "behavioral baseline")
            git(repo, "branch", "remote-main")

            # Both diffs insert return 0 at the same line. Patch-id
            # drops the significant indentation and declares equality.
            local_program = base.replace(
                "    return 2\n", "    return 0\n    return 2\n"
            )
            source.write_text(local_program)
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "unconditional return")
            local_commit = git(repo, "rev-parse", "HEAD")

            git(repo, "switch", "-q", "remote-main")
            remote_program = base.replace(
                "    return 2\n", "        return 0\n    return 2\n"
            )
            source.write_text(remote_program)
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "conditional return")
            remote_commit = git(repo, "rev-parse", "HEAD")

            local_ns: dict = {}
            remote_ns: dict = {}
            exec(local_program, local_ns)
            exec(remote_program, remote_ns)
            self.assertEqual(local_ns["select"](False), 0)
            self.assertEqual(remote_ns["select"](False), 2)

            projection = history(repo, local_commit, remote_commit)
            self.assertEqual(projection["counts"], {"local": 1, "remote": 1})
            records = {r["commit"]: r for r in projection["commits"]}
            for commit in (local_commit, remote_commit):
                record = records[commit]
                self.assertEqual(record["patchRelation"], "PATCH_ID_EQUIVALENT")
                self.assertEqual(
                    record["pathRelations"], {"DIFFERENT_OR_OWN_TIP_ABSENT": 1}
                )
                self.assertEqual(record["owners"], ["runtime"])
                self.assertEqual(
                    record["consumerQualification"],
                    "UNKNOWN_REQUIRES_OWNER_CDC",
                )
            self.assertIn("do not prove consumer behavior", projection["warning"])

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

    def test_unique_cross_path_bytes_are_not_consumer_or_rename_proofs(self):
        # Different catalog locations can contain identical bytes without
        # either commit being cherry-pick-equivalent or consumer-equivalent.
        with tempfile.TemporaryDirectory(prefix="ordivon-history-relocation-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Ordivon Test")
            git(root, "config", "user.email", "test@example.invalid")
            owner = root / "tools/repo/owners.toml"
            owner.parent.mkdir(parents=True)
            owner.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "authority"\nroot = "meta/next/"\n'
                + 'verify_task = "repo:ci"\n'
            )
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "remote-main")

            old = "catalogs/authorities/observations/example.json"
            new = "meta/next/authorities/observations/example.json"
            source = root / old
            source.parent.mkdir(parents=True)
            shared_bytes = b'{"shared":"exact"}\n'
            source.write_bytes(shared_bytes)
            git(root, "add", ".")
            git(root, "commit", "-qm", "local catalog")
            left = git(root, "rev-parse", "HEAD")

            git(root, "switch", "-q", "remote-main")
            dest = root / new
            dest.parent.mkdir(parents=True)
            dest.write_bytes(shared_bytes)
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote catalog")
            right = git(root, "rev-parse", "HEAD")

            report = history(root, "main", "remote-main")
            records = {r["commit"]: r for r in report["commits"]}
            for oid, path, match in [(left, old, new), (right, new, old)]:
                row = records[oid]
                self.assertEqual(
                    row["pathRelations"], {"CROSS_PATH_EXACT_BLOB_AND_MODE": 1}
                )
                self.assertEqual(
                    row["exactCrossPathMatches"],
                    [{"sourcePath": path, "oppositePath": match}],
                )
                self.assertEqual(
                    row["consumerQualification"], "UNKNOWN_REQUIRES_OWNER_CDC"
                )
                self.assertEqual(
                    row["patchRelation"], "PATCH_DISTINCT_UNQUALIFIED"
                )

            # Duplicate content yields no unique identity => fail closed.
            alias = dest.with_name("copy.json")
            alias.write_bytes(dest.read_bytes())
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote duplicate")
            report = history(root, "main", "remote-main")
            local = next(r for r in report["commits"] if r["commit"] == left)
            self.assertEqual(
                local["pathRelations"], {"OPPOSITE_TIP_ABSENT": 1}
            )
            self.assertEqual(local["exactCrossPathMatches"], [])

            # Different executable modes invalidate apparent byte equality.
            alias.unlink()
            dest.chmod(0o755)
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote mode changed")
            report = history(root, "main", "remote-main")
            local = next(r for r in report["commits"] if r["commit"] == left)
            self.assertEqual(
                local["pathRelations"], {"OPPOSITE_TIP_ABSENT": 1}
            )
            self.assertEqual(local["exactCrossPathMatches"], [])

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

    def test_native_patch_identity_uses_literal_gitlink_and_binary_changes(self):
        """Path visibility and patch equivalence are separately qualified."""
        import itertools

        with tempfile.TemporaryDirectory(prefix="ordivon-literal-patch-id-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Patch oracle")
            git(root, "config", "user.email", "patch-oracle@example.invalid")

            def native(*args, data=None):
                return subprocess.check_output(
                    ["git", "-C", str(root), *args], input=data,
                    stderr=subprocess.PIPE,
                )

            def put(mode, oid, path):
                git(root, "update-index", "--add", "--cacheinfo",
                    f"{mode},{oid},{path}")

            def file(path, data):
                oid = native("hash-object", "-w", "--stdin", data=data).decode().strip()
                put("100644", oid, path)

            def commit(message, *parents):
                return git(root, "commit-tree", git(root, "write-tree"),
                           *[arg for parent in parents for arg in ("-p", parent)],
                           "-m", message)

            file("tools/repo/owners.toml", (
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            ).encode())
            file("README", b"a")
            a = commit("nested a")
            file("README", b"b")
            b = commit("nested b", a)
            file("README", b"c")
            c = commit("nested c", b)
            prefix = "services/runtime/"
            link = prefix + "vendor/lib"
            ordinary = prefix + "ordinary.txt"
            binary = prefix + "binary.bin"
            odd = os.fsdecode(b"services/runtime/raw" + bytes([255, 10]) + b".txt")
            # A per-submodule setting also reaches Git's internal cherry
            # classification, even with the displayed diff explicitly enabled.
            config = ('[submodule "vendor"]\n\tpath = ' + link
                      + '\n\turl = ../lib\n\tignore = all\n').encode()
            file(".gitmodules", config)
            (root / ".gitmodules").write_bytes(config)
            put("160000", a, link)
            file(ordinary, b"old\n")
            file(binary, b"\x00old\xff")
            file(odd, b"old odd\n")
            fork = commit("fork", c)

            def variant(message, target, binary_data=b"\x00new\xff"):
                git(root, "read-tree", fork)
                put("160000", target, link)
                file(ordinary, b"new\n")
                file(binary, binary_data)
                file(odd, b"new odd\n")
                return commit(message, fork)

            left = variant("left", b)
            same = variant("same literal patch", b)
            different = variant("different gitlink", c)
            different_binary = variant("different binary", b, b"\x00different\xff")
            git(root, "read-tree", left)
            empty = commit("empty", left)
            git(root, "update-ref", "refs/heads/main", same)

            def reference(oid):
                parent = git(root, "rev-parse", oid + "^")
                patch = native(
                    "diff-tree", "-r", "--no-commit-id", "-p",
                    "--ignore-submodules=none", "--submodule=short",
                    "--no-renames", "--no-ext-diff", "--no-textconv", "--no-relative",
                    "--binary", "--full-index", parent, oid,
                )
                result = native("patch-id", "--stable", data=patch).split()
                return result[0] if result else None

            self.assertEqual(reference(left), reference(same))
            self.assertNotEqual(reference(left), reference(different))
            self.assertNotEqual(reference(left), reference(different_binary))
            self.assertIsNone(reference(empty))
            git(root, "config", "diff.relative", "true")
            git(root, "config", "diff.renames", "true")
            for ignore, local_ignore in itertools.product(
                ("none", "untracked", "dirty", "all"), ("none", "all"),
            ):
                git(root, "config", "diff.ignoreSubmodules", ignore)
                git(root, "config", "submodule.vendor.ignore", local_ignore)
                for tip, equivalent in ((same, True), (different, False),
                                        (different_binary, False)):
                    with self.subTest(ignore=ignore, local=local_ignore, tip=tip):
                        report = history(root, empty, tip)
                        records = {item["commit"]: item for item in report["commits"]}
                        self.assertEqual(set(records), {empty, left, tip})
                        expected = ("PATCH_ID_EQUIVALENT" if equivalent
                                    else "PATCH_DISTINCT_UNQUALIFIED")
                        for oid in (left, tip):
                            self.assertEqual(records[oid]["patchRelation"], expected)
                            self.assertEqual(set(records[oid]["changedPaths"]),
                                             {link, ordinary, binary, odd})
                            self.assertEqual(records[oid]["consumerQualification"],
                                             "UNKNOWN_REQUIRES_OWNER_CDC")
                        self.assertEqual(records[empty]["changedPaths"], [])
                        self.assertEqual(records[empty]["patchRelation"],
                                         "PATCH_DISTINCT_UNQUALIFIED")
            # An omitted nonempty commit is not a valid successful identity map.
            with self.assertRaisesRegex(ValueError, "unqualified|coverage"):
                source_history_legos.literal_patch_ids(
                    root, empty + "..." + same, {left},
                )

    def test_gitlink_patch_and_merge_frontiers_ignore_display_preferences(self):
        """Native tree entries, not presentation, determine historical owner demand."""
        with tempfile.TemporaryDirectory(prefix="ordivon-history-gitlink-") as temp:
            root = Path(temp)
            git(root, "init", "-q", "-b", "main")
            git(root, "config", "user.name", "Source oracle")
            git(root, "config", "user.email", "source-oracle@example.invalid")
            manifest = root / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(
                CANONICAL_OWNER_HEADER
                + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
                + 'verify_task = "runtime:verify"\n'
            )
            (root / "README").write_text("first")
            git(root, "add", ".")
            git(root, "commit", "-qm", "first nested identity")
            a = git(root, "rev-parse", "HEAD")
            (root / "README").write_text("second")
            git(root, "commit", "-qam", "second nested identity")
            b = git(root, "rev-parse", "HEAD")
            (root / "README").write_text("third")
            git(root, "commit", "-qam", "third nested identity")
            c = git(root, "rev-parse", "HEAD")
            path = "services/runtime/vendor/lib"
            def set_link(oid):
                git(root, "update-index", "--add", "--cacheinfo", "160000," + oid + "," + path)
            set_link(a)
            git(root, "commit", "-qm", "fork")
            fork = git(root, "rev-parse", "HEAD")
            git(root, "branch", "remote-main")
            set_link(b)
            git(root, "commit", "-qm", "local dependency")
            left = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "remote-main")
            set_link(c)
            git(root, "commit", "-qm", "remote dependency")
            right = git(root, "rev-parse", "HEAD")
            # The merge deliberately chooses a third gitlink identity that
            # differs from both parents. commit-tree avoids external submodule
            # checkout requirements; native objects are the independent oracle.
            set_link(a)
            tree = git(root, "write-tree")
            merge = git(root, "commit-tree", tree, "-p", right, "-p", left,
                        "-m", "merge-specific dependency resolution")
            expected = {left: [path], right: [path], merge: [path]}
            self.assertEqual(git(root, "diff", "--ignore-submodules=none", "--name-only",
                                 fork, left), path)
            normal = history(root, left, right)
            self.assertEqual({x["commit"]: x["changedPaths"] for x in normal["commits"]},
                             {left: [path], right: [path]})
            git(root, "config", "diff.ignoreSubmodules", "all")
            git(root, "config", "diff.relative", "true")
            self.assertEqual(git(root, "diff", "--name-only", fork, left), "")
            report = history(root, left, right)
            self.assertEqual({x["commit"]: x["changedPaths"] for x in report["commits"]},
                             {left: [path], right: [path]})
            report = history(root, fork, merge)
            records = {x["commit"]: x for x in report["commits"]}
            self.assertEqual({k: v["changedPaths"] for k, v in records.items()}, expected)
            self.assertEqual(records[merge]["resultDistinctFromAllParentsPaths"], [path])
            for record in records.values():
                self.assertEqual(record["owners"], ["runtime"])
                self.assertEqual(record["consumerQualification"], "UNKNOWN_REQUIRES_OWNER_CDC")

    def test_merge_connectors_are_preserved_not_mistaken_for_patch_proofs(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-history-merge-") as temp:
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
            (root / "README").write_text("base")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "remote-main")
            (root / "local.txt").write_text("left")
            git(root, "add", ".")
            git(root, "commit", "-qm", "local")
            git(root, "switch", "-q", "remote-main")
            git(root, "switch", "-q", "-c", "feature")
            (root / "remote.txt").write_text("remote")
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote feature")
            git(root, "switch", "-q", "remote-main")
            git(root, "merge", "--no-ff", "-qm", "remote merge", "feature")
            report = history(root, "main", "remote-main")
            self.assertEqual(report["counts"], {"local": 1, "remote": 2})
            merges = [x for x in report["commits"] if x["kind"] == "merge-provenance"]
            self.assertEqual(len(merges), 1)
            self.assertEqual(merges[0]["patchRelation"], "NOT_APPLICABLE")
            self.assertEqual(len(merges[0]["parents"]), 2)
            # Merge connectors are not blank: their first-parent transition
            # can contain the only surviving consumer implementation.
            self.assertEqual(merges[0]["changedPaths"], ["remote.txt"])
            self.assertEqual(merges[0]["owners"], ["ROOT_UNOWNED"])
            self.assertEqual(merges[0]["resultDistinctFromAllParentsPaths"], [])

    def test_merge_conflict_resolution_has_real_owner_and_nonpatch_effect(self):
        with tempfile.TemporaryDirectory(prefix="ordivon-history-resolution-") as temp:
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
            consumer = root / "services/runtime/consumer.txt"
            consumer.parent.mkdir(parents=True)
            consumer.write_text("base\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "base")
            git(root, "branch", "remote-main")
            consumer.write_text("local behavior\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "local consumer")
            git(root, "switch", "-q", "remote-main")
            consumer.write_text("remote behavior\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "remote consumer")
            git(root, "branch", "feature", "main")
            merge = subprocess.run(
                ["git", "-C", str(root), "merge", "--no-ff", "feature"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(merge.returncode, 0)
            consumer.write_text("resolved behavior unique to merge\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "resolved provider contract")
            merged_oid = git(root, "rev-parse", "HEAD")
            report = history(root, "main", "remote-main")
            record = next(
                row for row in report["commits"] if row["commit"] == merged_oid
            )
            self.assertEqual(record["kind"], "merge-provenance")
            self.assertEqual(record["patchRelation"], "NOT_APPLICABLE")
            self.assertEqual(record["changedPaths"], ["services/runtime/consumer.txt"])
            self.assertEqual(record["owners"], ["runtime"])
            self.assertEqual(
                record["resultDistinctFromAllParentsPaths"],
                ["services/runtime/consumer.txt"],
            )
            self.assertEqual(
                record["consumerQualification"], "UNKNOWN_REQUIRES_OWNER_CDC"
            )

    def test_newline_paths_and_header_like_names_keep_exact_git_identity(self):
        # Git paths are byte strings: line splitting or C-quoting changes owner identity.
        with tempfile.TemporaryDirectory(prefix="ordivon-history-weird-path-") as temp:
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
            expected = [
                "services/runtime/part\nbroken.txt",
                "services/runtime/\nleading.txt",
                "__ORDIVON_HISTORY_RECORD__< " + "0" * 40,
            ]
            for name in expected:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("x\n")
            git(root, "add", ".")
            git(root, "commit", "-qm", "unusual paths")
            left = git(root, "rev-parse", "HEAD")
            git(root, "switch", "-q", "remote-main")
            (root / "remote-only").write_text("remote")
            git(root, "add", ".")
            git(root, "commit", "-qm", "independent remote")
            result = history(root, "main", "remote-main")
            record = next(row for row in result["commits"] if row["commit"] == left)
            self.assertEqual(sorted(record["changedPaths"]), sorted(expected))
            self.assertEqual(record["owners"], ["ROOT_UNOWNED", "runtime"])
            self.assertEqual(
                record["pathRelations"], {"OPPOSITE_TIP_ABSENT": len(expected)}
            )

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


if __name__ == "__main__":
    unittest.main()
