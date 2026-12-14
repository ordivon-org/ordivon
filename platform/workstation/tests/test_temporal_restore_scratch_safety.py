from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/temporal_pgbackrest_restore_smoke.sh"


class RestoreSmokeScratchSafetyTests(unittest.TestCase):
    """All negative controls fail before touching a real backup or PGDATA."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="ordivon-restore-guard-test-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.canary = self.root / "KEEP-ME"
        self.canary.write_text("unrelated pre-existing bytes", encoding="utf-8")
        self.shim = self.root / "bin"
        self.shim.mkdir()
        self.rm_called = self.root / "rm-invoked"
        fake_rm = self.shim / "rm"
        fake_rm.write_text('#!/bin/sh\nprintf "called\\n" > "$RC_TEST_RM_MARKER"\nexit 86\n')
        fake_rm.chmod(0o755)
        self.socket = Path("/tmp/" + self.root.name + "-socket")
        self.log = Path("/tmp/" + self.root.name + ".log")

    def run_smoke(self, *, data: str | None = None, socket: str | None = None,
                  log: str | None = None, workflow: str = "fixture-workflow", port: str = "55439",
                  runtime_schema: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            RESTORE_ROOT=data if data is not None else str(self.root),
            SOCKET_ROOT=socket if socket is not None else str(self.socket),
            LOG=log if log is not None else str(self.log),
            RC_TEST_RM_MARKER=str(self.rm_called),
            PATH=f"{self.shim}:/usr/bin:/bin",
        )
        args = ["nonexistent-fixture-backup", workflow, port]
        if runtime_schema is not None:
            args = ["--runtime-activity", "nonexistent-fixture-backup", runtime_schema, port]
        return subprocess.run(
            ["/bin/bash", str(SCRIPT), *args],
            text=True, capture_output=True, env=env, timeout=8, check=False,
        )

    def assert_preflight_refused(self, result: subprocess.CompletedProcess[str], reason: str) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(reason, result.stdout + result.stderr)
        self.assertFalse(self.rm_called.exists(), "preflight must never enter destructive cleanup")
        self.assertEqual(self.canary.read_text(encoding="utf-8"), "unrelated pre-existing bytes")
        self.assertFalse(self.socket.exists())
        self.assertFalse(self.log.exists())

    def test_concurrent_default_scratch_uses_distinct_native_directories(self) -> None:
        # Exercise two actual restore script processes through native scratch
        # creation. Stop at the existing sudo boundary; no backup is restored.
        with tempfile.TemporaryDirectory(prefix="restore-scratch-concurrency-") as directory:
            root = Path(directory)
            sudo = root / "sudo"
            sudo.write_text(
                '#!/bin/sh\n'
                'for arg in "$@"; do\n'
                ' case "$arg" in --pg1-path=*|--tablespace-map-all=*) printf "%s\\n" "$arg" >> "$MARKER";; esac\n'
                'done\n'
                'sleep 0.3\nexit 71\n'
            )
            sudo.chmod(0o755)
            chown = root / "chown"
            chown.write_text("#!/bin/sh\nexit 0\n")
            chown.chmod(0o755)
            env = {**os.environ, "PATH": f"{root}:/usr/bin:/bin"}
            for key in ("RESTORE_ROOT", "SOCKET_ROOT", "LOG"):
                env.pop(key, None)
            markers = [root / "one", root / "two"]
            children = []
            try:
                for marker in markers:
                    children.append(subprocess.Popen(
                        ["/bin/bash", str(SCRIPT), "fixture-backup", "fixture-workflow", "55439"],
                        env={**env, "MARKER": str(marker)}, text=True,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    ))
                for child in children:
                    _, stderr = child.communicate(timeout=10)
                    self.assertEqual(child.returncode, 71, stderr)
                paths = [
                    {line.split("=", 1)[1] for line in marker.read_text().splitlines()}
                    for marker in markers
                ]
                self.assertEqual([len(row) for row in paths], [2, 2])
                self.assertFalse(paths[0] & paths[1])
                for target in paths[0] | paths[1]:
                    path = Path(target)
                    if path.name == "tablespaces":
                        path = path.parent
                    self.assertFalse(path.exists())
                    base = path.name.removesuffix("-data").removesuffix("-socket")
                    self.assertFalse(path.with_name(base + ".log").exists())
            finally:
                for child in children:
                    if child.poll() is None:
                        child.kill()
                        child.communicate()

    def test_preexisting_restore_path_is_not_removed(self) -> None:
        self.assert_preflight_refused(self.run_smoke(), "already exists")

    def test_preexisting_log_path_is_not_overwritten(self) -> None:
        self.log.write_text("other log", encoding="utf-8")
        self.addCleanup(self.log.unlink, missing_ok=True)
        result = self.run_smoke(data="/tmp/" + self.root.name + "-not-created")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stdout + result.stderr)
        self.assertFalse(self.rm_called.exists())
        self.assertEqual(self.log.read_text(), "other log")

    def test_unowned_path_outside_is_rejected(self) -> None:
        result = self.run_smoke(data="/var/lib/ordivon/production")
        self.assert_preflight_refused(result, "must be a direct /tmp scratch path")

    def test_unsafe_port_is_rejected_before_any_scratch_effect(self) -> None:
        for port in ("0", "65536", "55439 -c listen_addresses=*", "055439"):
            with self.subTest(port=port):
                self.assert_preflight_refused(self.run_smoke(port=port), "unsafe restore port")

    def test_untrusted_runtime_schema_is_rejected_before_any_scratch_effect(self) -> None:
        for schema in ("public", "information_schema", "pg_catalog", "x.y", "x; select 1", "a" * 64):
            with self.subTest(schema=schema):
                self.assert_preflight_refused(
                    self.run_smoke(runtime_schema=schema), "unsafe Runtime schema"
                )

    def test_untrusted_workflow_identifier_is_rejected_before_shell_sql(self) -> None:
        result = self.run_smoke(data="/tmp/" + self.root.name + "-not-created",
                                workflow="candidate' OR 1=1 --")
        self.assert_preflight_refused(result, "unsafe workflow id")


if __name__ == "__main__":
    unittest.main()
