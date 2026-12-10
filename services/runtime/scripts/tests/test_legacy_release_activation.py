from __future__ import annotations
import argparse
import hashlib
import json
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import threading
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import patch
import unittest
from runtime_test_git_fixtures import REPO, initialize_git_repository, write_executable
from runtime_test_mcp_fixture import mcp_server
from runtime_test_legacy_registry_fixtures import initialize_registry, fake_runtime_inspect_with_active_jobs
from runtime_test_release_fixtures import (
    add_release_operator_sources,
    fake_cargo_for_default_release,
    write_candidate_manifest,
    fake_systemctl,
)


class LegacyReleaseActivationTests(unittest.TestCase):
    def test_default_apply_and_rollback_cover_operator_and_support_artifacts(self) -> None:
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
            release_names = [
                "ordivon-runtime",
                "ordivon-runtime-runner",
                "ordivon-runtime-doctor",
                "ordivon-runtime-inspect",
                "ordivon-runtime-repair",
                "ordivon-runtime-deploy",
                "ordivon-runtime-lifecycle",
                "ordivon-runtime-reclaim",
                "ordivon-runtime-pg-reclaim",
                "ordivon-runtime-cache",
                "ordivon-runtime-status",
                "ordivon-runtime-capacity-acceptance",
                "ordivon-runtime-pressure-control",
            ]
            previous_release_names = [
                name for name in release_names
                if name not in {"ordivon-runtime-pressure-control", "ordivon-runtime-pg-reclaim"}
            ]
            for name in previous_release_names:
                write_executable(install / name, f"old-{name}\n")
            (install / "mcp_probe.py").write_text("OLD_PROBE = True\n", encoding="utf-8")
            (install / "mcp_probe.py").chmod(0o644)
            prior_commit = "a" * 40
            prior_receipt = root / "receipts" / "prior"
            prior_receipt.mkdir(parents=True)
            prior_installed = []
            for name in [*previous_release_names, "mcp_probe.py"]:
                path = install / name
                prior_installed.append(
                    {
                        "name": name,
                        "kind": "support" if name == "mcp_probe.py" else (
                            "binary" if name in {
                                "ordivon-runtime",
                                "ordivon-runtime-runner",
                                "ordivon-runtime-doctor",
                                "ordivon-runtime-inspect",
                                "ordivon-runtime-repair",
                            } else "operator"
                        ),
                        "mode": path.stat().st_mode & 0o777,
                        "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                        "bytes": path.stat().st_size,
                        "path": str(path),
                    }
                )
            (prior_receipt / "result.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 2,
                        "status": "deployed",
                        "commit": prior_commit,
                        "finishedAtMs": 1,
                        "installed": prior_installed,
                    }
                ),
                encoding="utf-8",
            )
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=test\n"
                    "UNRELATED_RELEASE_SETTING=preserve-me\n"
                    "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n"
                    f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n"
                    "ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n"
                    "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                    encoding="utf-8",
                )
                deployed = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--confirm-commit",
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
                        "--systemctl",
                        str(systemctl),
                        "--git",
                        shutil.which("git") or "/usr/bin/git",
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--required-tool",
                        "workspace.get",
                        "--expected-tool-count",
                        "1",
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(deployed.returncode, 0, deployed.stderr or deployed.stdout)
                result = json.loads(deployed.stdout)
                installed = {item["name"]: item for item in result["installed"]}
                self.assertEqual(len(installed), 14)
                self.assertEqual(installed["mcp_probe.py"]["mode"], 0o644)
                self.assertEqual((install / "mcp_probe.py").stat().st_mode & 0o777, 0o644)
                self.assertEqual(
                    (install / "ordivon-runtime-status").read_bytes(),
                    (repo / "scripts/ordivon-runtime-status").read_bytes(),
                )
                receipt = Path(result["receipt"])
                receipt_manifest = json.loads((receipt / "manifest.json").read_text())
                self.assertEqual(receipt_manifest["schemaVersion"], 2)
                self.assertEqual(len(receipt_manifest["artifacts"]), 14)
                previous_by_name = {
                    item["name"]: item for item in receipt_manifest["previous"]
                }
                self.assertFalse(previous_by_name["ordivon-runtime-pressure-control"]["present"])
                self.assertFalse(previous_by_name["ordivon-runtime-pg-reclaim"]["present"])
                self.assertIsNone(previous_by_name["ordivon-runtime-pressure-control"]["digest"])
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["previous"]["defaultRuntimeMs"],
                    None,
                )
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["previous"]["maxRuntimeMs"],
                    3_600_000,
                )
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["previous"]["globalMaxConcurrency"],
                    8,
                )
                self.assertEqual(
                    receipt_manifest["runtimePolicy"]["candidate"],
                    {
                        "schemaVersion": 1,
                        "defaultRuntimeMs": 3_600_000,
                        "maxRuntimeMs": 86_400_000,
                        "globalMaxConcurrency": 16,
                    },
                )
                self.assertEqual(
                    receipt_manifest["releaseAuthority"]["previous"],
                    {
                        "schemaVersion": 1,
                        "sourceRepo": str(root / "standalone-runtime"),
                        "requiredRef": "origin/legacy",
                    },
                )
                self.assertEqual(
                    receipt_manifest["releaseAuthority"]["candidate"],
                    {
                        "schemaVersion": 1,
                        "sourceRepo": str(repo.resolve()),
                        "requiredRef": "origin/main",
                    },
                )
                deployed_env = env_file.read_text(encoding="utf-8")
                self.assertIn("ORDIVON_DEFAULT_RUNTIME_MS=3600000\n", deployed_env)
                self.assertIn("ORDIVON_MAX_RUNTIME_MS=86400000\n", deployed_env)
                self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n", deployed_env)
                self.assertIn("ORDIVON_BEARER_TOKEN=test\n", deployed_env)
                self.assertIn("UNRELATED_RELEASE_SETTING=preserve-me\n", deployed_env)
                self.assertIn(f"ORDIVON_RELEASE_SOURCE_REPO={repo.resolve()}\n", deployed_env)
                self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/main\n", deployed_env)
                rolled_back = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
            rollback = json.loads(rolled_back.stdout)
            self.assertEqual(rollback["status"], "restored_previous")
            self.assertEqual(rollback["commit"], prior_commit)
            self.assertTrue(rollback["commitKnown"])
            self.assertEqual(len(rollback["installed"]), 12)
            self.assertIn("ordivon-runtime-pressure-control", rollback["removedArtifacts"])
            self.assertFalse((install / "ordivon-runtime-pressure-control").exists())
            self.assertEqual((install / "ordivon-runtime-status").read_text(), "old-ordivon-runtime-status\n")
            self.assertEqual((install / "mcp_probe.py").read_text(), "OLD_PROBE = True\n")
            self.assertEqual((install / "mcp_probe.py").stat().st_mode & 0o777, 0o644)
            rolled_back_env = env_file.read_text(encoding="utf-8")
            self.assertNotIn("ORDIVON_DEFAULT_RUNTIME_MS=", rolled_back_env)
            self.assertIn("ORDIVON_MAX_RUNTIME_MS=3600000\n", rolled_back_env)
            self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n", rolled_back_env)
            self.assertIn("ORDIVON_BEARER_TOKEN=test\n", rolled_back_env)
            self.assertIn("UNRELATED_RELEASE_SETTING=preserve-me\n", rolled_back_env)
            self.assertIn(
                f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n",
                rolled_back_env,
            )
            self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n", rolled_back_env)

    def test_new_deployer_rolls_back_legacy_v1_binary_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            install.mkdir()
            write_executable(install / "runtime", "current\n")
            receipt = root / "receipt"
            previous = receipt / "previous"
            previous.mkdir(parents=True)
            write_executable(previous / "runtime", "legacy-previous\n")
            previous_digest = "sha256:" + hashlib.sha256((previous / "runtime").read_bytes()).hexdigest()
            env_file = root / "runtime.env"
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                (receipt / "manifest.json").write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "service": "ordivon-runtime.service",
                            "binaries": ["runtime"],
                            "installDir": str(install),
                            "envFile": str(env_file),
                            "previous": [
                                {
                                    "name": "runtime",
                                    "digest": previous_digest,
                                    "bytes": (previous / "runtime").stat().st_size,
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                completed = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(json.loads(completed.stdout)["status"], "restored_previous")
            self.assertEqual((install / "runtime").read_text(), "legacy-previous\n")
            self.assertEqual((install / "runtime").stat().st_mode & 0o777, 0o755)

    def test_full_release_readiness_failure_rolls_back_binary_and_runtime_policy(self) -> None:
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
            install = root / "install"
            install.mkdir()
            release_names = (
                "ordivon-runtime",
                "ordivon-runtime-runner",
                "ordivon-runtime-doctor",
                "ordivon-runtime-inspect",
                "ordivon-runtime-repair",
                "ordivon-runtime-deploy",
                "ordivon-runtime-lifecycle",
                "ordivon-runtime-reclaim",
                "ordivon-runtime-pg-reclaim",
                "ordivon-runtime-cache",
                "ordivon-runtime-status",
                "ordivon-runtime-capacity-acceptance",
                "ordivon-runtime-pressure-control",
            )
            for name in release_names:
                write_executable(install / name, f"old-{name}\n")
            (install / "mcp_probe.py").write_text("OLD_PROBE = True\n", encoding="utf-8")
            (install / "mcp_probe.py").chmod(0o644)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=secret\n"
                    "UNRELATED=preserve\n"
                    f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n"
                    "ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n"
                    "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo", str(repo),
                        "--commit", commit,
                        "--confirm-commit", commit,
                        "--candidate-dir", str(candidate),
                        "--candidate-manifest", str(manifest),
                        "--install-dir", str(install),
                        "--database", str(database),
                        "--env-file", str(env_file),
                        "--receipt-root", str(root / "receipts"),
                        "--systemctl", str(systemctl),
                        "--git", shutil.which("git") or "/usr/bin/git",
                        "--lock-file", str(root / "deploy.lock"),
                        "--required-tool", "workspace.get",
                        "--expected-tool-count", "2",
                        "--drain-seconds", "1",
                        "--wait-seconds", "0.25",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("rolled_back", result.stderr)
            self.assertEqual((install / "ordivon-runtime").read_text(), "old-ordivon-runtime\n")
            self.assertEqual((install / "mcp_probe.py").read_text(), "OLD_PROBE = True\n")
            env_text = env_file.read_text(encoding="utf-8")
            self.assertNotIn("ORDIVON_DEFAULT_RUNTIME_MS=", env_text)
            self.assertNotIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=", env_text)
            self.assertIn("ORDIVON_MAX_RUNTIME_MS=3600000\n", env_text)
            self.assertIn("ORDIVON_BEARER_TOKEN=secret\n", env_text)
            self.assertIn("UNRELATED=preserve\n", env_text)
            self.assertIn(
                f"ORDIVON_RELEASE_SOURCE_REPO={root / 'standalone-runtime'}\n",
                env_text,
            )
            self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n", env_text)

    def test_rollback_rejects_stale_receipt_before_current_backup_or_restore(self) -> None:
        """A valid old backup must not be a rollback for a newer release."""
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        rollback = module["rollback_deployment"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "install"
            install.mkdir()
            installed = install / "runtime"
            write_executable(installed, "current-release\n")
            receipt_root = root / "receipts"
            old = receipt_root / "old"
            latest = receipt_root / "latest"
            (old / "previous").mkdir(parents=True)
            latest.mkdir(parents=True)
            prior = old / "previous/runtime"
            write_executable(prior, "historical-build\n")
            prior_digest = "sha256:" + hashlib.sha256(prior.read_bytes()).hexdigest()
            previous = {
                "name": "runtime", "kind": "binary", "present": True,
                "digest": prior_digest, "mode": 0o755,
            }
            env = root / "env"
            old_manifest = {
                "schemaVersion": module["SCHEMA_VERSION"],
                "installDir": str(install),
                "envFile": str(env),
                "service": "ordivon-runtime.service",
                "artifacts": [{"name": "runtime", "kind": "binary", "mode": 0o755}],
                "previous": [previous],
            }
            (old / "manifest.json").write_text(json.dumps(old_manifest), encoding="utf-8")
            for path, ts, sha in ((old, 100, "a"), (latest, 200, "b")):
                (path / "result.json").write_text(json.dumps({
                    "status": "deployed",
                    "commit": sha * 40,
                    "finishedAtMs": ts,
                    "installed": [{
                        "name": "runtime", "kind": "binary",
                        "digest": "sha256:" + sha * 64, "mode": 0o755,
                    }],
                }), encoding="utf-8")
            args = argparse.Namespace(
                receipt=old, confirm_receipt=old, install_dir=install,
                service="ordivon-runtime.service", env_file=env,
                database=root / "registry.sqlite3", lock_file=root / "lock",
                drain_seconds=0.5, systemctl=Path("/bin/true"), wait_seconds=1.0,
            )
            restore_calls = []
            def must_not_restore(*_args, **_kw):
                restore_calls.append("UNAUTHORIZED_RESTORE")
                raise AssertionError("stale receipt reached physical rollback")
            with patch.dict(rollback.__globals__, {
                "rollback_database": lambda _args: root / "registry.sqlite3",
                "exclusive_lock": lambda _path: nullcontext(),
                "fenced_execution_drain": lambda *_args, **_kw: nullcontext(),
                "restore_previous": must_not_restore,
            }):
                with self.assertRaisesRegex(RuntimeError, "not the current release"):
                    rollback(args)
            self.assertEqual(restore_calls, [])
            self.assertFalse(list(old.glob("rollback-current-*")))
            self.assertEqual(installed.read_text(), "current-release\n")
            # An unknown-Commit rollback by a different receipt still consumes
            # the release epoch even though it cannot be a known build baseline.
            other_rollback = receipt_root / "recovery"
            other_rollback.mkdir()
            (other_rollback / "rollback-result.json").write_text(json.dumps({
                "status": "restored_previous", "commit": None, "finishedAtMs": 300,
                "installed": [{
                    "name": "runtime", "digest": "sha256:" + "c" * 64,
                    "mode": 0o755,
                }],
            }), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "not the current release"):
                module["require_current_rollback_receipt"](latest)

    def test_deploy_apply_and_explicit_rollback_are_receipted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            for name in ("runtime", "runner"):
                write_executable(candidate / name, f"new-{name}\n")
                write_executable(install / name, f"old-{name}\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime", "runner"), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="draining")
            systemctl = fake_systemctl(root)

            def release_drain_job() -> None:
                time.sleep(0.2)
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute("UPDATE jobs SET resolution='succeeded' WHERE job_id='job-active'")
                    connection.execute("UPDATE concurrency_reservations SET state='released' WHERE attempt_id='attempt-active'")
                    connection.commit()

            release = threading.Thread(target=release_drain_job)
            release.start()
            with mcp_server(["workspace.get", "workspace.execPlan"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                command = [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "apply",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--confirm-commit",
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
                    "--systemctl",
                    str(systemctl),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--lock-file",
                    str(root / "deploy.lock"),
                    "--binary",
                    "runtime",
                    "--binary",
                    "runner",
                    "--required-tool",
                    "workspace.get",
                    "--required-tool",
                    "workspace.execPlan",
                    "--expected-tool-count",
                    "2",
                    "--wait-seconds",
                    "2",
                    "--drain-seconds",
                    "2",
                ]
                deployed = subprocess.run(
                    command,
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
                release.join(timeout=2)
                self.assertFalse(release.is_alive())
                deployment = json.loads(deployed.stdout)
                self.assertEqual(deployment["status"], "deployed")
                self.assertEqual(deployment["probe"]["lifecycle"], "modern")
                self.assertEqual(deployment["probe"]["protocolVersion"], "2026-07-28")
                self.assertIn("2026-07-28", deployment["probe"]["supportedVersions"])
                self.assertEqual(
                    deployment["probe"]["toolCatalogDigest"],
                    "sha256:" + "a" * 64,
                )
                self.assertEqual(deployment["probe"]["toolCount"], 2)
                self.assertEqual(deployment["candidatePrune"]["status"], "skipped")
                self.assertEqual((install / "runtime").read_text(), "new-runtime\n")
                self.assertEqual((install / "runtime.previous").read_text(), "old-runtime\n")
                receipt = Path(deployment["receipt"])
                # Recovery from the latest receipted release remains possible
                # even if an installed operator has unreceipted byte drift.
                write_executable(install / "runtime", "manual-drift-after-release\n")
                rolled_back = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
                # A completed rollback without a known previous Commit
                # still consumes its receipt; it cannot run a second time.
                replay = subprocess.run(
                    rolled_back.args, cwd=REPO, check=False, text=True,
                    capture_output=True,
                )
                self.assertEqual(replay.returncode, 1, replay.stderr)
                self.assertIn("not the current release", replay.stderr)
            rollback = json.loads(rolled_back.stdout)
            self.assertEqual(rollback["status"], "restored_previous")
            self.assertEqual((install / "runtime").read_text(), "old-runtime\n")
            self.assertTrue(Path(rollback["currentBackup"]).is_dir())
            self.assertEqual(
                (Path(rollback["currentBackup"]) / "runtime").read_text(),
                "manual-drift-after-release\n",
            )

    def test_structured_deploy_effect_has_deterministic_receipt_and_exact_replay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            for name in ("runtime", "runner"):
                write_executable(candidate / name, f"new-{name}\n")
                write_executable(install / name, f"old-{name}\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime", "runner"), repo)
            manifest_digest = "sha256:" + hashlib.sha256(manifest.read_bytes()).hexdigest()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            effect_id = "e" * 64
            request_digest = "runtime-release-v1:sha256:" + "f" * 64

            with mcp_server(["workspace.get", "workspace.execPlan"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=test\n"
                    "ORDIVON_RELEASE_DRAIN_TIMEOUT_MS=2500\n",
                    encoding="utf-8",
                )
                command = [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "apply",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--confirm-commit",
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
                    "--systemctl",
                    str(systemctl),
                    "--git",
                    shutil.which("git") or "/usr/bin/git",
                    "--lock-file",
                    str(root / "deploy.lock"),
                    "--binary",
                    "runtime",
                    "--binary",
                    "runner",
                    "--required-tool",
                    "workspace.get",
                    "--required-tool",
                    "workspace.execPlan",
                    "--expected-tool-count",
                    "2",
                    "--wait-seconds",
                    "2",
                    "--drain-seconds",
                    "2",
                    "--effect-id",
                    effect_id,
                    "--effect-request-digest",
                    request_digest,
                    "--candidate-manifest-digest",
                    manifest_digest,
                ]
                first = subprocess.run(
                    command, cwd=REPO, check=True, text=True, capture_output=True
                )
                first_result = json.loads(first.stdout)
                receipt = root / "receipts" / f"effect-{effect_id}"
                self.assertEqual(Path(first_result["receipt"]), receipt)
                self.assertFalse(first_result.get("replayed", False))
                self.assertEqual(first_result["releaseEffect"]["effectId"], effect_id)
                self.assertEqual(
                    json.loads((receipt / "effect-request.json").read_text()),
                    first_result["releaseEffect"],
                )
                applied_plan = json.loads((receipt / "plan.json").read_text())
                self.assertEqual(applied_plan["drainSeconds"], 2.5)
                self.assertEqual(
                    applied_plan["drainPolicySource"],
                    "ORDIVON_RELEASE_DRAIN_TIMEOUT_MS",
                )
                self.assertEqual(len(list((root / "receipts").iterdir())), 1)

                # Exact replay returns the historical effect receipt before consulting the
                # current installed world. It must not repeat physical replacement.
                write_executable(install / "runtime", "manual-after-effect\n")
                replayed = subprocess.run(
                    command, cwd=REPO, check=True, text=True, capture_output=True
                )
                replay_result = json.loads(replayed.stdout)
                self.assertTrue(replay_result["replayed"])
                self.assertEqual(Path(replay_result["receipt"]), receipt)
                self.assertEqual((install / "runtime").read_text(), "manual-after-effect\n")
                self.assertEqual(len(list((root / "receipts").iterdir())), 1)

                conflicting = command.copy()
                digest_index = conflicting.index("--effect-request-digest") + 1
                conflicting[digest_index] = "runtime-release-v1:sha256:" + "a" * 64
                conflict = subprocess.run(
                    conflicting, cwd=REPO, check=False, text=True, capture_output=True
                )
                self.assertEqual(conflict.returncode, 1)
                self.assertIn(
                    "effect-id is already bound to a different release request",
                    conflict.stderr,
                )

    def test_explicit_rollback_rejects_tampered_previous_binary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                deployed = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--confirm-commit",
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
                        "--systemctl",
                        str(systemctl),
                        "--git",
                        shutil.which("git") or "/usr/bin/git",
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--binary",
                        "runtime",
                        "--required-tool",
                        "workspace.get",
                        "--expected-tool-count",
                        "1",
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                )
                receipt = Path(json.loads(deployed.stdout)["receipt"])
                write_executable(receipt / "previous" / "runtime", "tampered\n")
                rollback = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "rollback",
                        "--receipt",
                        str(receipt),
                        "--confirm-receipt",
                        str(receipt),
                        "--install-dir",
                        str(install),
                        "--database",
                        str(database),
                        "--env-file",
                        str(env_file),
                        "--systemctl",
                        str(systemctl),
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--wait-seconds",
                        "2",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(rollback.returncode, 1)
            self.assertIn("previous artifact digest does not match receipt", rollback.stderr)
            self.assertEqual((install / "runtime").read_text(), "new\n")

    def test_deploy_suppresses_automatic_binary_rollback_after_registry_schema_advance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)

            state = root / "service-state"
            state.write_text("active\n", encoding="utf-8")
            systemctl = root / "systemctl"
            write_executable(
                systemctl,
                "#!/usr/bin/env python3\n"
                "import sqlite3, sys\n"
                "from pathlib import Path\n"
                f"state=Path({str(state)!r})\n"
                f"database=Path({str(database)!r})\n"
                "command=sys.argv[1]\n"
                "if command == 'is-active':\n"
                "    print(state.read_text().strip())\n"
                "elif command == 'stop':\n"
                "    state.write_text('inactive\\n')\n"
                "elif command == 'start':\n"
                "    state.write_text('active\\n')\n"
                "    with sqlite3.connect(database) as connection:\n"
                "        connection.execute('UPDATE schema_migrations SET version=2')\n"
                "        connection.commit()\n"
                "else:\n"
                "    raise SystemExit(1)\n",
            )

            inspect = fake_runtime_inspect_with_active_jobs(root)
            with mcp_server(["workspace.get"]) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\n"
                    "ORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo", str(repo),
                        "--commit", commit,
                        "--confirm-commit", commit,
                        "--candidate-dir", str(candidate),
                        "--candidate-manifest", str(manifest),
                        "--install-dir", str(install),
                        "--database", str(database),
                        "--env-file", str(env_file),
                        "--receipt-root", str(root / "receipts"),
                        "--systemctl", str(systemctl),
                        "--git", shutil.which("git") or "/usr/bin/git",
                        "--lock-file", str(root / "deploy.lock"),
                        "--binary", "runtime",
                        "--required-tool", "workspace.get",
                        "--expected-tool-count", "2",
                        "--wait-seconds", "0.25",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                    env={**os.environ, "ORDIVON_RUNTIME_INSPECT": str(inspect)},
                )

            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("reconciliation_required", result.stderr)
            self.assertEqual((install / "runtime").read_text(), "new\n")
            receipts = list((root / "receipts").iterdir())
            self.assertEqual(len(receipts), 1)
            receipt_result = json.loads((receipts[0] / "result.json").read_text())
            self.assertEqual(receipt_result["status"], "reconciliation_required")
            self.assertEqual(
                receipt_result["reconciliationIssue"],
                "REGISTRY_SCHEMA_ADVANCED_ROLLBACK_UNSAFE",
            )
            self.assertEqual(receipt_result["registryMigration"]["before"], 1)
            self.assertEqual(receipt_result["registryMigration"]["after"], 2)
            self.assertTrue(receipt_result["rollback"]["suppressed"])
            self.assertTrue(receipt_result["rollback"]["serviceActive"])

    def test_deploy_requires_modern_and_restores_legacy_previous_binary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new\n")
            write_executable(install / "runtime", "old\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database)
            systemctl = fake_systemctl(root)
            with mcp_server(["workspace.get"], modern=False) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "apply",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--confirm-commit",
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
                        "--systemctl",
                        str(systemctl),
                        "--git",
                        shutil.which("git") or "/usr/bin/git",
                        "--lock-file",
                        str(root / "deploy.lock"),
                        "--binary",
                        "runtime",
                        "--expected-tool-count",
                        "1",
                        "--required-tool",
                        "workspace.get",
                        "--wait-seconds",
                        "0.5",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )
            self.assertEqual(result.returncode, 1)
            self.assertIn("rolled_back", result.stderr)
            self.assertEqual((install / "runtime").read_text(), "old\n")
            receipts = list((root / "receipts").iterdir())
            self.assertEqual(len(receipts), 1)
            status = json.loads((receipts[0] / "result.json").read_text())["status"]
            self.assertEqual(status, "rolled_back")


if __name__ == "__main__":
    unittest.main()
