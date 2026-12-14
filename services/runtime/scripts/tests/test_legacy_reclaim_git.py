from __future__ import annotations
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from runtime_test_git_fixtures import REPO, initialize_git_repository
from runtime_test_legacy_registry_fixtures import initialize_registry, fake_runtime_inspect


class LegacyReclaimGitTests(unittest.TestCase):
    def test_reclaim_clean_unique_commit_is_blocked_until_canonical_integration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "unique"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            subprocess.run(["git", "-C", str(workspace), "config", "user.name", "Test"], check=True)
            subprocess.run(
                ["git", "-C", str(workspace), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            (workspace / "UNIQUE.md").write_text("not integrated\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "UNIQUE.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "unique branch change"], check=True)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "unique.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "unique",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "blocked_unintegrated")
            self.assertEqual(item["closureReason"], "UNINTEGRATED_GIT_COMMITS")
            self.assertEqual(
                item["workspaceHeadRevision"],
                subprocess.run(
                    ["git", "-C", str(workspace), "rev-parse", "HEAD"],
                    check=True,
                    text=True,
                    capture_output=True,
                ).stdout.strip(),
            )
            self.assertEqual(item["canonicalHeadRevision"], baseline)

    def test_reclaim_patch_equivalent_branch_is_semantically_closable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "equivalent"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            for repo in (source, workspace):
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                    check=True,
                )
            (workspace / "README.md").write_text("equivalent change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace form"], check=True)
            (source / "README.md").write_text("equivalent change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical form"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "equivalent.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "equivalent",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "closable")
            self.assertEqual(item["closureReason"], "PATCH_EQUIVALENT_IN_CANONICAL")
            self.assertEqual(item["canonicalHeadRevision"], canonical)
            self.assertGreaterEqual(item["equivalentCommitCount"], 1)

    def test_reclaim_patch_equivalence_preserves_whitespace_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "whitespace"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            for repo in (source, workspace):
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                    check=True,
                )
            (workspace / "README.md").write_text("alpha beta\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace whitespace"], check=True)
            workspace_head = subprocess.run(
                ["git", "-C", str(workspace), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()
            (source / "README.md").write_text("alphabeta\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical whitespace"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            # Git's ordinary patch-id equivalence intentionally ignores whitespace.
            cherry = subprocess.run(
                ["git", "-C", str(workspace), "cherry", canonical, workspace_head],
                check=True, text=True, capture_output=True,
            ).stdout.strip()
            self.assertTrue(cherry.startswith("- "), cherry)

            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "whitespace.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "whitespace",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "blocked_unintegrated")
            self.assertEqual(item["closureReason"], "UNINTEGRATED_GIT_COMMITS")
            self.assertEqual(item["uniqueCommitCount"], 1)

    def test_reclaim_prefers_published_origin_main_over_local_head_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=True)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "published-equivalent"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            subprocess.run(["git", "-C", str(workspace), "config", "user.name", "Test"], check=True)
            subprocess.run(
                ["git", "-C", str(workspace), "config", "user.email", "test@example.invalid"],
                check=True,
            )

            (source / "README.md").write_text("published equivalent\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical published form"], check=True)
            subprocess.run(["git", "-C", str(source), "push", "-q", "origin", "main"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "refs/remotes/origin/main"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            (workspace / "README.md").write_text("published equivalent\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace equivalent form"], check=True)

            subprocess.run(["git", "-C", str(source), "checkout", "--detach", "-q", baseline], check=True)
            (source / "LOCAL_ONLY.md").write_text("unpublished local drift\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "LOCAL_ONLY.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "unpublished local drift"], check=True)
            local_head = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()
            self.assertNotEqual(local_head, canonical)

            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "published-equivalent.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "published-equivalent",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "closable")
            self.assertEqual(item["closureReason"], "PATCH_EQUIVALENT_IN_CANONICAL")
            self.assertEqual(item["canonicalHeadRevision"], canonical)
            self.assertEqual(item["canonicalRef"], "origin/main")

    def test_reclaim_does_not_collapse_unique_merge_topology(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "merge-topology"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            for repo in (source, workspace):
                subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
                subprocess.run(
                    ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                    check=True,
                )

            subprocess.run(["git", "-C", str(workspace), "checkout", "-qb", "workspace-main", baseline], check=True)
            (workspace / "A.md").write_text("A\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "A.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace A"], check=True)
            subprocess.run(["git", "-C", str(workspace), "checkout", "-qb", "workspace-side", baseline], check=True)
            (workspace / "B.md").write_text("B\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(workspace), "add", "B.md"], check=True)
            subprocess.run(["git", "-C", str(workspace), "commit", "-qm", "workspace B"], check=True)
            subprocess.run(["git", "-C", str(workspace), "checkout", "-q", "workspace-main"], check=True)
            subprocess.run(
                ["git", "-C", str(workspace), "merge", "--no-ff", "-qm", "workspace merge", "workspace-side"],
                check=True,
            )
            workspace_head = subprocess.run(
                ["git", "-C", str(workspace), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            (source / "A.md").write_text("A\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "A.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical A"], check=True)
            (source / "B.md").write_text("B\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "B.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "canonical B"], check=True)
            canonical = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                check=True, text=True, capture_output=True,
            ).stdout.strip()

            # Ordinary git cherry sees the non-merge patches as copied upstream.
            cherry_lines = subprocess.run(
                ["git", "-C", str(workspace), "cherry", canonical, workspace_head],
                check=True, text=True, capture_output=True,
            ).stdout.splitlines()
            self.assertTrue(cherry_lines)
            self.assertFalse([line for line in cherry_lines if line.startswith("+ ")], cherry_lines)

            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "merge-topology.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "merge-topology",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "blocked_unintegrated")
            self.assertEqual(item["closureReason"], "UNINTEGRATED_MERGE_TOPOLOGY")
            self.assertEqual(item["uniqueMergeCommitCount"], 1)

    def test_reclaim_ancestor_head_is_semantically_closable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            baseline = initialize_git_repository(source, remote=False)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            workspace = workspaces / "ancestor"
            subprocess.run(
                ["git", "-C", str(source), "worktree", "add", "--detach", "-q", str(workspace), baseline],
                check=True,
            )
            (source / "CANONICAL.md").write_text("later\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(source), "add", "CANONICAL.md"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-qm", "advance canonical"], check=True)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            (records / "ancestor.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "ancestor",
                        "sourceRepo": str(source),
                        "sourceRevision": baseline,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
                env=environment,
            )
            item = json.loads(result.stdout)["candidates"][0]
            self.assertEqual(item["classification"], "closable")
            self.assertEqual(item["closureReason"], "HEAD_REACHABLE_FROM_CANONICAL")
            self.assertEqual(item["workspaceHeadRevision"], baseline)


if __name__ == "__main__":
    unittest.main()
