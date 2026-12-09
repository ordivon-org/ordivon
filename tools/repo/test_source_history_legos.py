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

from tools.repo.source_history_test_support import CANONICAL_OWNER_HEADER, git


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
