from __future__ import annotations
import fcntl
import hashlib
import json
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import threading
from contextlib import closing
from pathlib import Path
import unittest
from runtime_test_git_fixtures import REPO, initialize_git_repository, write_executable
from runtime_test_mcp_fixture import mcp_server
from runtime_test_legacy_registry_fixtures import initialize_registry
from runtime_test_release_fixtures import (
    add_release_operator_sources,
    fake_cargo_for_default_release,
    write_candidate_manifest,
    fake_systemctl,
)


class LegacyReleaseDrainTests(unittest.TestCase):
    def test_deploy_admission_fence_is_exclusive_and_drain_waits_for_natural_release(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="busy")
            fence_path = module["admission_fence_path"](database)
            self.assertEqual(fence_path, root / "admission.lock")

            release_started = threading.Event()

            def release_job() -> None:
                release_started.set()
                time.sleep(0.15)
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute("UPDATE jobs SET resolution='succeeded' WHERE job_id='job-active'")
                    connection.execute("UPDATE concurrency_reservations SET state='released' WHERE attempt_id='attempt-active'")
                    connection.commit()

            release = threading.Thread(target=release_job)
            started = time.monotonic()
            release.start()
            try:
                # Keep the bounded drain clock independent of scheduler delay
                # before the fixture writer has actually entered its thread.
                self.assertTrue(release_started.wait(timeout=5.0))
                fence = module["acquire_exclusive_admission_fence"](database)
                try:
                    self.assertEqual(module["wait_for_execution_drain"](database, 5.0), [])
                    competing = fence_path.open("a+")
                    try:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(competing.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                    finally:
                        competing.close()
                finally:
                    fence.close()
            finally:
                # Otherwise a failed assertion can delete TemporaryDirectory
                # before the writer opens its SQLite connection.
                release.join()
            self.assertGreaterEqual(time.monotonic() - started, 0.1)

    def test_deploy_drain_timeout_reports_remaining_jobs_without_mutation(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="busy")
            fence = module["acquire_exclusive_admission_fence"](database)
            try:
                remaining = module["wait_for_execution_drain"](database, 0.15)
            finally:
                fence.close()
            self.assertEqual(remaining, ["job-active"])

    def test_deploy_apply_drain_timeout_never_stages_under_install_dir(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=True)
            candidate = repo / "target" / "release"
            install = root / "install"
            candidate.mkdir(parents=True)
            install.mkdir()
            write_executable(candidate / "runtime", "new-runtime\n")
            write_executable(install / "runtime", "old-runtime\n")
            manifest = root / "candidate-manifest.json"
            write_candidate_manifest(manifest, candidate, commit, ("runtime",), repo)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="busy")
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            systemctl = fake_systemctl(root)
            before = {
                path.name: (
                    path.stat().st_dev,
                    path.stat().st_ino,
                    path.stat().st_mode & 0o777,
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )
                for path in install.iterdir()
            }
            command = [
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
                "--drain-seconds", "0.30",
                "--wait-seconds", "0.20",
            ]
            process = subprocess.Popen(
                command,
                cwd=REPO,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            observed_precommit_paths: set[str] = set()
            while process.poll() is None:
                observed_precommit_paths.update(
                    path.name
                    for path in install.iterdir()
                    if path.name.endswith(".next")
                    or ".next.tmp-" in path.name
                    or path.name.endswith(".previous")
                )
                time.sleep(0.005)
            stdout, stderr = process.communicate()
            self.assertEqual(process.returncode, 1, stdout)
            self.assertIn("not_committed", stderr)
            self.assertIn("deployment drain timed out", stderr)
            self.assertEqual(
                observed_precommit_paths,
                set(),
                "drain-only apply must not perturb install_dir before the zero-job cut",
            )
            after = {
                path.name: (
                    path.stat().st_dev,
                    path.stat().st_ino,
                    path.stat().st_mode & 0o777,
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                )
                for path in install.iterdir()
            }
            self.assertEqual(after, before)
            self.assertEqual((install / "runtime").read_text(), "old-runtime\n")
            self.assertEqual(subprocess.run(
                [str(systemctl), "is-active", "ordivon-runtime.service"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip(), "active")

    def test_full_release_drain_timeout_leaves_runtime_policy_env_byte_identical(self) -> None:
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
            initialize_registry(database, active_workspace="busy")
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=secret\n"
                "UNRELATED=preserve\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            before_env = env_file.read_bytes()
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
                    "--systemctl", str(fake_systemctl(root)),
                    "--git", shutil.which("git") or "/usr/bin/git",
                    "--lock-file", str(root / "deploy.lock"),
                    "--drain-seconds", "0.15",
                    "--wait-seconds", "0.20",
                ],
                cwd=REPO,
                check=False,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("not_committed", result.stderr)
            self.assertIn("deployment drain timed out", result.stderr)
            self.assertEqual(env_file.read_bytes(), before_env)
            self.assertFalse(any(path.name.endswith(".next") for path in install.iterdir()))
            self.assertEqual((install / "ordivon-runtime").read_text(), "old-ordivon-runtime\n")

    def test_deploy_post_stop_job_race_restarts_original_without_commit(self) -> None:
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
                f"state = Path({str(state)!r})\n"
                f"database = {str(database)!r}\n"
                "command = sys.argv[1]\n"
                "if command == 'is-active':\n"
                "    print(state.read_text().strip())\n"
                "elif command == 'stop':\n"
                "    state.write_text('inactive\\n')\n"
                "    with closing(sqlite3.connect(database)) as connection:\n"
                "        connection.execute(\"INSERT INTO jobs VALUES ('job-race','other',NULL,2)\")\n"
                "        connection.execute(\"INSERT INTO attempts VALUES ('attempt-race','job-race','running')\")\n"
                "        connection.execute(\"INSERT INTO concurrency_reservations VALUES ('attempt-race','active')\")\n"
                "        connection.commit()\n"
                "elif command == 'start':\n"
                "    state.write_text('active\\n')\n"
                "else:\n"
                "    raise SystemExit(1)\n",
            )
            with mcp_server(["workspace.get"]) as port:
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
            self.assertEqual(result.returncode, 1)
            self.assertIn("not_committed", result.stderr)
            self.assertEqual((install / "runtime").read_text(), "old\n")
            self.assertEqual(state.read_text(), "active\n")
            self.assertFalse((install / "runtime.next").exists())
            receipts = list((root / "receipts").iterdir())
            self.assertEqual(len(receipts), 1)
            receipt_result = json.loads((receipts[0] / "result.json").read_text())
            self.assertEqual(receipt_result["status"], "not_committed")
            self.assertTrue(receipt_result["rollback"]["serviceActive"])

    def test_rollback_fence_refuses_to_cross_active_or_held_job(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="rollback-busy")
            with self.assertRaisesRegex(RuntimeError, "rollback drain timed out"):
                with module["fenced_execution_drain"](database, 0.05):
                    self.fail("rollback crossed an active Runtime Job")
            handle = module["acquire_exclusive_admission_fence"](database)
            handle.close()


if __name__ == "__main__":
    unittest.main()
