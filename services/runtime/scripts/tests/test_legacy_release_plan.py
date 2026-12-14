from __future__ import annotations
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from runtime_test_git_fixtures import REPO, initialize_git_repository, write_executable
from runtime_test_legacy_registry_fixtures import initialize_registry, fake_runtime_inspect_with_active_jobs
from runtime_test_release_fixtures import (
    add_release_operator_sources,
    cargo_fixture_target_setup,
    fake_cargo_for_default_release,
    write_candidate_manifest,
)


class LegacyReleasePlanTests(unittest.TestCase):
    def test_nested_owner_plan_accepts_unrelated_required_ref_churn(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=True)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            candidate_commit = add_release_operator_sources(owner, push=True)
            candidate = owner / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + "printf 'candidate\\n' > \"$target/release/runtime\"\n"
                'chmod 755 "$target/release/runtime"\n',
            )
            prepared = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(owner),
                    "--commit",
                    candidate_commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            self.assertEqual(json.loads(prepared.stdout)["commit"], candidate_commit)

            docs = repo / "docs"
            docs.mkdir()
            (docs / "gateway.md").write_text("later gateway commit\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "docs/gateway.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "gateway later"], check=True)
            subprocess.run(["git", "-C", str(repo), "push", "-q", "origin", "main"], check=True)
            required_commit = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "origin/main"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()

            install = root / "install"
            install.mkdir()
            write_executable(install / "runtime", "installed\n")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect_with_active_jobs(root))
            planned = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(owner),
                    "--commit",
                    candidate_commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                    "--require-ref",
                    "origin/main",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
                env=environment,
            )

            self.assertEqual(planned.returncode, 0, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertTrue(plan["eligible"])
            self.assertIsNone(plan["releaseAuthority"])
            self.assertEqual(plan["requiredRefCommit"], candidate_commit)
            self.assertEqual(plan["requiredRefRepositoryCommit"], required_commit)
            self.assertNotEqual(plan["requiredRefRepositoryCommit"], candidate_commit)
            authority = plan["requiredRefAuthority"]
            self.assertTrue(authority["authorized"])
            self.assertEqual(authority["mode"], "owner_tree")
            self.assertTrue(authority["candidateIsAncestor"])
            self.assertEqual(authority["candidateOwnerTree"], authority["requiredRefOwnerTree"])

    def test_full_release_plan_rejects_missing_artifact_from_latest_receipted_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=True)
            commit = add_release_operator_sources(repo, push=True)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = fake_cargo_for_default_release(root)
            subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            install = root / "install"
            install.mkdir()
            artifact_records = []
            manifest_value = json.loads(manifest.read_text(encoding="utf-8"))
            for artifact in manifest_value["artifacts"]:
                name = artifact["name"]
                mode = artifact["mode"]
                source = candidate / name
                target = install / name
                target.write_bytes(source.read_bytes())
                target.chmod(mode)
                artifact_records.append(
                    {
                        "name": name,
                        "kind": artifact["kind"],
                        "mode": mode,
                        "digest": "sha256:" + hashlib.sha256(target.read_bytes()).hexdigest(),
                        "bytes": target.stat().st_size,
                        "path": str(target),
                    }
                )
            receipt = root / "receipts" / "baseline"
            receipt.mkdir(parents=True)
            (receipt / "result.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "status": "deployed",
                        "commit": commit,
                        "finishedAtMs": 1,
                        "installed": artifact_records,
                    }
                ),
                encoding="utf-8",
            )
            (install / "ordivon-runtime-pressure-control").unlink()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            environment = dict(os.environ)
            environment["ORDIVON_RUNTIME_INSPECT"] = str(
                fake_runtime_inspect_with_active_jobs(root)
            )
            planned = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
                env=environment,
            )
            self.assertEqual(planned.returncode, 2, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertFalse(plan["eligible"])
            self.assertFalse(plan["installedBaseline"]["authorized"])
            self.assertEqual(
                [(entry["name"], entry["differenceFields"]) for entry in
                 plan["installedBaseline"]["artifactDrift"]],
                [("ordivon-runtime-pressure-control", ["missing_or_nonregular"])],
            )
            self.assertIn(
                "installed release artifacts do not match the latest deployment receipt",
                plan["blockers"],
            )

    def test_full_release_plan_rejects_runtime_policy_not_from_exact_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=True)
            commit = add_release_operator_sources(repo, push=True)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo", str(repo),
                    "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest),
                    "--cargo", str(fake_cargo_for_default_release(root)),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            value = json.loads(manifest.read_text(encoding="utf-8"))
            value["runtimePolicy"]["maxRuntimeMs"] = 7_200_000
            manifest.write_text(json.dumps(value), encoding="utf-8")
            install = root / "install"
            install.mkdir()
            for item in value["artifacts"]:
                source = candidate / item["name"]
                destination = install / item["name"]
                shutil.copy2(source, destination)
                destination.chmod(item["mode"])
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=test\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo", str(repo),
                    "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest),
                    "--install-dir", str(install),
                    "--database", str(database),
                    "--env-file", str(env_file),
                    "--receipt-root", str(root / "receipts"),
                    "--git", shutil.which("git") or "/usr/bin/git",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            plan = json.loads(result.stdout)
            self.assertFalse(plan["eligible"])
            self.assertIn(
                "candidate Runtime policy does not match exact source Commit",
                plan["blockers"],
            )

    def test_prepare_and_plan_treat_local_head_as_diagnostic_not_release_authority(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            (repo / "LOCAL.md").write_text("later local commit\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "LOCAL.md"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "local later commit"], check=True)
            local_head = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            self.assertNotEqual(local_head, commit)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + "printf 'candidate\n' > \"$target/release/runtime\"\n"
                'chmod 755 "$target/release/runtime"\n',
            )
            prepared = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            self.assertEqual(json.loads(prepared.stdout)["commit"], commit)
            install = root / "install"
            install.mkdir()
            write_executable(install / "runtime", "installed\n")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            planned = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(planned.returncode, 0, planned.stderr)
            plan = json.loads(planned.stdout)
            self.assertTrue(plan["eligible"])
            self.assertEqual(plan["sourceHead"], local_head)
            self.assertFalse(plan["sourceHeadMatchesCommit"])
            self.assertEqual(plan["requiredRefCommit"], commit)

    def test_deploy_plan_treats_mutable_checkout_dirt_as_diagnostic_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = root / "candidate"
            install = root / "install"
            candidate.mkdir()
            install.mkdir()
            write_executable(candidate / "runtime", "candidate\n")
            write_executable(install / "runtime", "installed\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            (repo / "README.md").write_text("local-uncommitted-work\n", encoding="utf-8")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            plan = json.loads(completed.stdout)
            self.assertTrue(plan["eligible"])
            self.assertFalse(plan["sourceClean"])
            self.assertNotIn("source repository is dirty", plan["blockers"])

    def test_deploy_plan_rejects_candidate_manifest_source_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            other_repo = root / "other-repo"
            commit = initialize_git_repository(repo, remote=True)
            initialize_git_repository(other_repo, remote=False)
            candidate = root / "candidate"
            install = root / "install"
            candidate.mkdir()
            install.mkdir()
            write_executable(candidate / "runtime", "candidate\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), other_repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            plan = json.loads(result.stdout)
            self.assertIn(
                "candidate manifest source repository does not match source-repo",
                plan["blockers"],
            )

    def test_deploy_plan_rejects_candidate_manifest_digest_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = root / "external-candidate"
            install = root / "install"
            candidate.mkdir()
            install.mkdir()
            write_executable(candidate / "runtime", "manifest-version\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            write_executable(candidate / "runtime", "changed-after-manifest\n")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "plan",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--install-dir",
                    str(install),
                    "--database",
                    str(database),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            plan = json.loads(result.stdout)
            self.assertFalse(plan["eligible"])
            self.assertIn(
                "candidate release artifact does not match manifest: runtime",
                plan["blockers"],
            )


if __name__ == "__main__":
    unittest.main()
