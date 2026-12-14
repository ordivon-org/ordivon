from __future__ import annotations
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import unittest
from runtime_test_git_fixtures import REPO, initialize_git_repository, write_executable
from runtime_test_mcp_fixture import mcp_server
from runtime_test_legacy_registry_fixtures import initialize_registry, fake_runtime_inspect


class LegacyReclaimCloseTests(unittest.TestCase):
    def test_reclaim_close_binds_current_source_digest_to_planned_head(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            observed: list[dict[str, object]] = []
            planned_head = "a" * 40
            digest = "sha256:" + "b" * 64
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_arguments_callback=lambda arguments: observed.append(dict(arguments)),
                workspace_get_result={
                    "workspaceId": "closable",
                    "currentHeadRevision": planned_head,
                    "sourceStateDigest": digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                scripts_path = str(REPO / "scripts")
                sys.path.insert(0, scripts_path)
                try:
                    module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
                finally:
                    sys.path.remove(scripts_path)
                result = module["close_workspace"](
                    env_file,
                    "closable",
                    expected_head_revision=planned_head,
                )
            self.assertTrue(result["removed"])
            self.assertEqual(
                observed,
                [
                    {
                        "schemaVersion": 1,
                        "workspaceId": "closable",
                        "force": False,
                        "expectedSourceStateDigest": digest,
                    }
                ],
            )

    def test_reclaim_closed_tombstone_is_convergence_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            records = root / "workspace-records"
            records.mkdir()
            digest = "sha256:" + "f" * 64
            (records / "closed.json").write_text(
                json.dumps({"schemaVersion": 1, "state": "closed", "sourceStateDigest": digest}),
                encoding="utf-8",
            )
            scripts_path = str(REPO / "scripts")
            sys.path.insert(0, scripts_path)
            try:
                module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
            finally:
                sys.path.remove(scripts_path)
            tombstone = module["closed_workspace_tombstone"](root, "closed")
            self.assertIsNotNone(tombstone)
            self.assertEqual(tombstone["sourceStateDigest"], digest)
            self.assertIsNone(
                module["closed_workspace_tombstone"](
                    root,
                    "closed",
                    expected_source_state_digest="sha256:" + "0" * 64,
                )
            )
            self.assertEqual(
                module["closed_workspace_tombstone"](
                    root,
                    "closed",
                    expected_source_state_digest=digest,
                )["sourceStateDigest"],
                digest,
            )
            self.assertIsNone(module["closed_workspace_tombstone"](root, "missing"))

    def test_reclaim_close_reconciles_timeout_by_exact_tombstone_replay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:8897\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            scripts_path = str(REPO / "scripts")
            sys.path.insert(0, scripts_path)
            try:
                module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
            finally:
                sys.path.remove(scripts_path)

            planned_head = "a" * 40
            digest = "sha256:" + "b" * 64
            calls = []

            class InitialClient:
                def call_tool(self, name, arguments):
                    calls.append(("initial", name, dict(arguments)))
                    if name == "workspace.get":
                        return {
                            "workspaceId": "closable",
                            "currentHeadRevision": planned_head,
                            "sourceStateDigest": digest,
                            "dirty": False,
                        }
                    if name == "workspace.close":
                        raise TimeoutError("timed out")
                    raise AssertionError(name)

            class ReconcileClient:
                def call_tool(self, name, arguments):
                    calls.append(("reconcile", name, dict(arguments)))
                    assert name == "workspace.close"
                    return {
                        "workspaceId": "closable",
                        "removed": False,
                        "closureDisposition": "already_closed",
                        "sourceStateDigest": digest,
                    }

            clients = iter((InitialClient(), ReconcileClient()))
            module["close_workspace"].__globals__["connect_compatible"] = (
                lambda *args, **kwargs: next(clients)
            )
            result = module["close_workspace"](
                env_file,
                "closable",
                expected_head_revision=planned_head,
            )
            self.assertEqual(result["closureDisposition"], "already_closed")
            self.assertTrue(result["deliveryReconciled"])
            self.assertEqual([entry[1] for entry in calls], ["workspace.get", "workspace.close", "workspace.close"])
            self.assertEqual(calls[1][2], calls[2][2])
            self.assertEqual(calls[2][2]["expectedSourceStateDigest"], digest)

    def test_reclaim_close_rejects_head_change_before_cas_close(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            observed: list[dict[str, object]] = []
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_arguments_callback=lambda arguments: observed.append(dict(arguments)),
                workspace_get_result={
                    "workspaceId": "closable",
                    "currentHeadRevision": "c" * 40,
                    "sourceStateDigest": "sha256:" + "d" * 64,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                scripts_path = str(REPO / "scripts")
                sys.path.insert(0, scripts_path)
                try:
                    module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
                finally:
                    sys.path.remove(scripts_path)
                with self.assertRaisesRegex(RuntimeError, "HEAD changed after reclaim planning"):
                    module["close_workspace"](
                        env_file,
                        "closable",
                        expected_head_revision="a" * 40,
                    )
            self.assertEqual(observed, [])

    def test_reclaim_apply_receipts_stale_record_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            records.mkdir(parents=True)
            (runtime / "workspaces").mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            record = records / "stale.json"
            record.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "stale",
                        "sourceRepo": "/source",
                        "sourceRevision": "b" * 40,
                        "workspacePath": str(runtime / "workspaces/stale"),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            env_file = root / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\nORDIVON_BEARER_TOKEN=test\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "apply",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                    "--env-file",
                    str(env_file),
                    "--receipt-root",
                    str(root / "receipts"),
                    "--lock-file",
                    str(root / "reclaim.lock"),
                    "--minimum-age-hours",
                    "0",
                    "--classification",
                    "stale_record",
                    "--workspace-id",
                    "stale",
                    "--confirm-policy",
                    "RECLAIM_ELIGIBLE_WORKSPACES",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["status"], "completed")
            self.assertFalse(record.exists())
            receipt = Path(report["receipt"])
            self.assertTrue((receipt / "records/stale.json").is_file())
            self.assertEqual(report["actions"][0]["action"], "record_deleted")

    def test_lifecycle_close_helper_uses_force_and_exact_source_digest(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-lifecycle"))
        close_once = module["close_workspace_once"]
        globals_ = close_once.__globals__
        original_client = globals_["runtime_client"]
        observed: list[dict[str, object]] = []
        expected_digest = "sha256:" + "d" * 64

        class FakeClient:
            def call_tool(self, name, arguments):
                self_outer.assertEqual(name, "workspace.close")
                observed.append(dict(arguments))
                return {"closureDisposition": "removed", "removed": True}

        self_outer = self
        try:
            globals_["runtime_client"] = lambda *_args, **_kwargs: FakeClient()
            result = close_once(
                Path("/unused"),
                "dirty-expired",
                force=True,
                expected_source_state_digest=expected_digest,
            )
        finally:
            globals_["runtime_client"] = original_client

        self.assertEqual(result["closureDisposition"], "removed")
        self.assertEqual(len(observed), 1)
        self.assertTrue(observed[0]["force"])
        self.assertEqual(
            observed[0]["expectedSourceStateDigest"], expected_digest
        )

    def test_reclaim_apply_uses_workspace_close_for_clean_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            workspace = workspaces / "closable"
            revision = initialize_git_repository(workspace, remote=False)
            record = records / "closable.json"
            record.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "closable",
                        "sourceRepo": str(workspace),
                        "sourceRevision": revision,
                        "workspacePath": str(workspace),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )

            def close_callback(workspace_id: str) -> None:
                self.assertEqual(workspace_id, "closable")
                shutil.rmtree(workspace)
                record.write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "workspaceId": workspace_id,
                            "state": "closed",
                        }
                    ),
                    encoding="utf-8",
                )

            source_digest = "sha256:" + "e" * 64
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_callback,
                workspace_get_result={
                    "workspaceId": "closable",
                    "currentHeadRevision": revision,
                    "sourceStateDigest": source_digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                environment = dict(os.environ)
                environment["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-reclaim",
                        "apply",
                        "--database",
                        str(database),
                        "--runtime-store-root",
                        str(runtime),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--lock-file",
                        str(root / "reclaim.lock"),
                        "--minimum-age-hours",
                        "0",
                        "--classification",
                        "closable",
                        "--workspace-id",
                        "closable",
                        "--confirm-policy",
                        "RECLAIM_ELIGIBLE_WORKSPACES",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                    env=environment,
                )
            report = json.loads(result.stdout)
            self.assertEqual(report["actions"][0]["action"], "workspace_closed")
            self.assertFalse(workspace.exists())

    def test_reclaim_apply_uses_recent_registry_activity_for_minimum_age(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)

            workspace = workspaces / "recent-clean"
            revision = initialize_git_repository(workspace, remote=False)
            now_ms = int(time.time() * 1000)
            created_ms = now_ms - 30 * 60 * 60 * 1000
            recent_activity_ms = now_ms - 2 * 60 * 60 * 1000
            record = records / "recent-clean.json"
            record.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "recent-clean",
                        "sourceRepo": str(workspace),
                        "sourceRevision": revision,
                        "workspacePath": str(workspace),
                        "createdUnixMs": created_ms,
                    }
                ),
                encoding="utf-8",
            )

            inspect = root / "ordivon-runtime-inspect-recent"
            write_executable(
                inspect,
                f"""#!/usr/bin/env python3
import json
import sys

command = sys.argv[1]
if command == "registry":
    print(json.dumps({{"migrationVersion": 1, "activeWorkspaces": []}}))
elif command == "registry-workspace":
    workspace_id = sys.argv[sys.argv.index("--workspace-id") + 1]
    print(json.dumps({{"workspace": {{
        "workspaceId": workspace_id,
        "activeJobIds": [],
        "lastActivityMs": {recent_activity_ms}
    }}}}))
else:
    raise SystemExit(2)
""",
            )

            closed: list[str] = []

            def close_callback(workspace_id: str) -> None:
                closed.append(workspace_id)
                shutil.rmtree(workspace)
                record.write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "workspaceId": workspace_id,
                            "state": "closed",
                        }
                    ),
                    encoding="utf-8",
                )

            source_digest = "sha256:" + "f" * 64
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_callback,
                workspace_get_result={
                    "workspaceId": "recent-clean",
                    "currentHeadRevision": revision,
                    "sourceStateDigest": source_digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file = root / "runtime.env"
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                environment = dict(os.environ)
                environment["ORDIVON_RUNTIME_INSPECT"] = str(inspect)
                result = subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-reclaim",
                        "apply",
                        "--database",
                        str(database),
                        "--runtime-store-root",
                        str(runtime),
                        "--env-file",
                        str(env_file),
                        "--receipt-root",
                        str(root / "receipts"),
                        "--lock-file",
                        str(root / "reclaim.lock"),
                        "--minimum-age-hours",
                        "24",
                        "--classification",
                        "closable",
                        "--workspace-id",
                        "recent-clean",
                        "--confirm-policy",
                        "RECLAIM_ELIGIBLE_WORKSPACES",
                    ],
                    cwd=REPO,
                    check=True,
                    text=True,
                    capture_output=True,
                    env=environment,
                )

            report = json.loads(result.stdout)
            self.assertEqual(closed, [])
            self.assertEqual(report["actions"], [])
            plan = json.loads(
                (Path(report["receipt"]) / "plan.json").read_text(encoding="utf-8")
            )
            [candidate] = plan["candidates"]
            self.assertFalse(candidate["eligible"])
            self.assertEqual(candidate["reason"], "younger_than_minimum_age")
            self.assertEqual(candidate["lastActivityUnixMs"], recent_activity_ms)
            self.assertEqual(candidate["minimumAgeBasisUnixMs"], recent_activity_ms)
            self.assertTrue(workspace.is_dir())

            write_executable(
                inspect,
                """#!/usr/bin/env python3
import json
import sys

command = sys.argv[1]
if command == "registry":
    print(json.dumps({"migrationVersion": 1, "activeWorkspaces": []}))
elif command == "registry-workspace":
    workspace_id = sys.argv[sys.argv.index("--workspace-id") + 1]
    print(json.dumps({"workspace": {
        "workspaceId": workspace_id,
        "activeJobIds": [],
        "lastActivityMs": True,
    }}))
else:
    raise SystemExit(2)
""",
            )
            with mcp_server(
                ["workspace.get", "workspace.close"],
                close_callback,
                workspace_get_result={
                    "workspaceId": "recent-clean",
                    "currentHeadRevision": revision,
                    "sourceStateDigest": source_digest,
                    "dirty": False,
                },
                modern=False,
            ) as port:
                env_file.write_text(
                    f"ORDIVON_BIND=127.0.0.1:{port}\nORDIVON_BEARER_TOKEN=test\n",
                    encoding="utf-8",
                )
                malformed = subprocess.run(
                    result.args,
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                    env=environment,
                )

            self.assertNotEqual(malformed.returncode, 0)
            self.assertEqual(closed, [])
            self.assertTrue(workspace.is_dir())


if __name__ == "__main__":
    unittest.main()
