from __future__ import annotations
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from runtime_test_git_fixtures import REPO, initialize_git_repository
from runtime_test_release_fixtures import add_release_operator_sources


class ReleaseSourceIdentityTests(unittest.TestCase):
    def test_disposable_git_fixture_never_schedules_implicit_maintenance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            initialize_git_repository(repo, remote=True)
            for candidate in (repo, Path(temporary) / "remote.git"):
                for key, expected in (("maintenance.auto", "false"), ("gc.auto", "0")):
                    observed = subprocess.run(
                        ["git", "-C", str(candidate), "config", "--get", key],
                        check=True,
                        text=True,
                        capture_output=True,
                    ).stdout.strip()
                    self.assertEqual(observed, expected)

    def test_exact_source_checkout_materializes_promisor_commit_beyond_local_head(self) -> None:
        """A partial local clone may advertise only an older local main."""
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            checkout_source = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))[
                "exact_source_checkout"
            ]
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bare = root / "bare.git"
            seed = root / "seed"
            source = root / "partial"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
            subprocess.run(
                ["git", "-C", str(bare), "config", "uploadpack.allowFilter", "true"],
                check=True,
            )
            subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
            for key, value in (
                ("user.name", "Release Test"),
                ("user.email", "release-test@example.invalid"),
            ):
                subprocess.run(["git", "-C", str(seed), "config", key, value], check=True)
            owner_file = seed / "services/runtime/owner.txt"
            owner_file.parent.mkdir(parents=True)
            owner_file.write_text("old\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(seed), "commit", "-qm", "old"], check=True)
            subprocess.run(
                ["git", "-C", str(seed), "remote", "add", "origin", str(bare)], check=True
            )
            subprocess.run(
                ["git", "-C", str(seed), "push", "-q", "-u", "origin", "main"],
                check=True,
            )
            subprocess.run(
                [
                    "git", "-c", "protocol.file.allow=always", "clone", "-q",
                    "--filter=blob:none", "--depth=1", bare.as_uri(), str(source),
                ],
                check=True,
            )
            old_head = subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
            ).strip()
            owner_file.write_text("intermediate-never-checked-out\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(seed), "commit", "-qm", "intermediate"], check=True)
            historical_blob = subprocess.check_output(
                ["git", "-C", str(seed), "rev-parse", "HEAD:services/runtime/owner.txt"],
                text=True,
            ).strip()
            owner_file.write_text("new\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(seed), "commit", "-qm", "new"], check=True)
            target = subprocess.check_output(
                ["git", "-C", str(seed), "rev-parse", "HEAD"], text=True
            ).strip()
            subprocess.run(
                ["git", "-C", str(seed), "push", "-q", "origin", "main"], check=True
            )
            subprocess.run(["git", "-C", str(source), "fetch", "-q", "origin"], check=True)
            self.assertNotEqual(old_head, target)
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
                ).strip(),
                old_head,
            )
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", str(source), "config", "remote.origin.promisor"],
                    text=True,
                ).strip(),
                "true",
            )
            self.assertEqual(subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "--is-shallow-repository"],
                text=True,
            ).strip(), "true")
            with patch.dict(os.environ, {"GIT_NO_LAZY_FETCH": "1"}):
                with self.assertRaisesRegex(RuntimeError, "cannot materialize exact release source"):
                    with checkout_source(source / "services/runtime", target):
                        self.fail("missing required blob must not produce a checkout")
            # Materialize only the requested tree; unrelated historical blobs
            # remain promised. Release checkout must not negotiate full history.
            subprocess.run(
                ["git", "-C", str(source), "archive", "--format=tar", target],
                stdout=subprocess.DEVNULL, check=True,
            )
            offline = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
            missing = subprocess.run(
                ["git", "-C", str(source), "cat-file", "-e", historical_blob],
                env=offline, capture_output=True,
            )
            self.assertNotEqual(missing.returncode, 0)
            with patch.dict(os.environ, {"GIT_NO_LAZY_FETCH": "1"}):
                with checkout_source(source / "services/runtime", target) as materialized:
                    self.assertEqual(
                        (materialized / "owner.txt").read_text(encoding="utf-8"), "new\n"
                    )
                    self.assertEqual(
                        subprocess.check_output(
                            ["git", "-C", str(materialized), "rev-parse", "HEAD"], text=True,
                        ).strip(),
                        target,
                    )
            self.assertNotEqual(subprocess.run(
                ["git", "-C", str(source), "cat-file", "-e", historical_blob],
                env=offline, capture_output=True,
            ).returncode, 0)

    def test_release_source_owner_revision_ignores_sibling_monorepo_commits(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            owner = root / "services" / "runtime"
            owner.mkdir(parents=True)
            subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
            subprocess.run(
                ["git", "-C", str(root), "config", "user.email", "runtime@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(root), "config", "user.name", "Runtime Test"],
                check=True,
            )
            policy = owner / "packaging/systemd/ordivon-runtime.env.example"
            policy.parent.mkdir(parents=True)
            policy.write_text(
                "ORDIVON_DEFAULT_RUNTIME_MS=3600000\n"
                "ORDIVON_MAX_RUNTIME_MS=86400000\n",
                encoding="utf-8",
            )
            (owner / "owner.txt").write_text("runtime-owner\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "runtime owner"], check=True)
            owner_commit = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()

            (root / "sibling.txt").write_text("gateway-only\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "sibling.txt"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "sibling owner"], check=True)
            repo_head = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()
            self.assertNotEqual(owner_commit, repo_head)

            git = Path(shutil.which("git") or "/usr/bin/git")
            git_root, owner_prefix = module["release_source_layout"](git, owner)
            self.assertEqual(git_root, root.resolve())
            self.assertEqual(owner_prefix, Path("services/runtime"))
            self.assertEqual(
                module["owner_revision"](git, owner, "HEAD"),
                owner_commit,
            )
            policy_state = module["committed_runtime_policy"](git, owner, owner_commit)
            self.assertEqual(policy_state["defaultRuntimeMs"], 3_600_000)
            self.assertEqual(policy_state["maxRuntimeMs"], 86_400_000)

            with module["exact_source_checkout"](owner, owner_commit) as materialized:
                self.assertEqual(materialized.relative_to(materialized.parents[1]), Path("services/runtime"))
                self.assertEqual(
                    (materialized / "owner.txt").read_text(encoding="utf-8"),
                    "runtime-owner\n",
                )
                self.assertFalse((materialized.parents[1] / "sibling.txt").exists())

    def test_nested_owner_required_ref_allows_unrelated_monorepo_churn(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=True)

            docs = repo / "docs"
            docs.mkdir()
            (docs / "gateway.md").write_text("unrelated owner churn\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "docs/gateway.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "gateway churn"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                owner,
                candidate_commit,
                "origin/main",
            )

            self.assertTrue(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertTrue(authority["candidateIsAncestor"])
            self.assertEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_nested_owner_required_ref_rejects_same_tree_without_ancestry(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            baseline = initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=False)

            subprocess.run(["git", "-C", str(repo), "branch", "candidate", candidate_commit], check=True)
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-B", "alternate", baseline], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "cherry-pick", candidate_commit],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "commit", "--amend", "-qm", "alternate release operator sources"],
                check=True,
            )
            required_commit = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            self.assertNotEqual(required_commit, candidate_commit)
            subprocess.run(
                ["git", "-C", str(repo), "push", "-q", "--force", "origin", "alternate:main"],
                check=True,
            )

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                repo / "services" / "runtime",
                candidate_commit,
                "origin/main",
            )

            self.assertFalse(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertFalse(authority["candidateIsAncestor"])
            self.assertEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_nested_owner_required_ref_rejects_changed_owner_tree(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=True)

            (owner / "scripts" / "mcp_probe.py").write_text(
                "PROBE_REVISION = 'changed'\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["git", "-C", str(repo), "add", "services/runtime/scripts/mcp_probe.py"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "runtime churn"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                owner,
                candidate_commit,
                "origin/main",
            )

            self.assertFalse(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertTrue(authority["candidateIsAncestor"])
            self.assertNotEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_standalone_required_ref_remains_exact_commit(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "runtime"
            initialize_git_repository(repo, remote=True)
            candidate_commit = add_release_operator_sources(repo, push=True)

            (repo / "UNRELATED.md").write_text("still part of standalone owner\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "UNRELATED.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "later standalone commit"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)

            authority = module["required_ref_authority"](
                Path("/usr/bin/git"),
                repo,
                candidate_commit,
                "origin/main",
            )

            self.assertFalse(authority["authorized"])
            self.assertEqual(authority["mode"], "exact_commit")
            self.assertNotEqual(authority["requiredRefCommit"], candidate_commit)

    def test_committed_runtime_policy_resolves_monorepo_owner_prefix(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=False)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            commit = add_release_operator_sources(owner, push=False)

            policy = module["committed_runtime_policy"](
                Path("/usr/bin/git"),
                owner,
                commit,
            )

            self.assertEqual(
                policy,
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
            )


if __name__ == "__main__":
    unittest.main()
