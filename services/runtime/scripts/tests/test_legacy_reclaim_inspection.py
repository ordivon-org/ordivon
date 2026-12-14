from __future__ import annotations
import argparse
import json
import os
import runpy
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
import unittest
from runtime_test_git_fixtures import REPO
from runtime_test_legacy_registry_fixtures import initialize_registry, fake_runtime_inspect


class LegacyReclaimInspectionTests(unittest.TestCase):
    def test_reclaim_accepts_compact_open_record_identity_from_location(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace_id = "compact"
            record_path = root / "workspace-records" / f"{workspace_id}.json"
            record_path.parent.mkdir()
            record_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "sourceRepo": str(root / "source"),
                        "sourceRevision": "a" * 40,
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            result = module["classify_record"](
                record_path,
                root / "workspaces" / workspace_id,
                workspace_id,
                active_job_ids=["job-1"],
                measure_bytes=False,
            )
            self.assertEqual(result["classification"], "blocked_active")
            self.assertEqual(result["workspaceId"], workspace_id)

    def test_reclaim_inspector_timeout_is_bounded_and_hides_authority_paths(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        inspect = module["runtime_inspection"]
        with (
            patch.dict(inspect.__globals__, {
                "runtime_inspect_binary": lambda: Path("/usr/bin/true")
            }),
            patch.object(
                subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(
                    cmd=["inspector", "--database", "/secret/registry.sqlite3"],
                    timeout=15.0,
                ),
            ) as executed,
        ):
            with self.assertRaisesRegex(
                RuntimeError, "Runtime inspection exceeded 15s wall timeout"
            ) as failure:
                inspect(Path("/secret/registry.sqlite3"), 5000, "registry")
        self.assertNotIn("/secret/", str(failure.exception))
        self.assertEqual(executed.call_args.kwargs.get("timeout"), 15.0)

    def test_reclaim_apply_rejects_boolean_registry_activity_before_any_effect(self) -> None:
        # Historical local commit 35b7e06ffd40 exposed an owner safety oracle
        # missing from remote tests. The live provider already rejects bool,
        # so preserve only the consumer test, not the historical implementation.
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["apply_reclaim"].__globals__
        candidate = {
            "workspaceId": "fake",
            "classification": "closable",
            "createdUnixMs": 1,
        }

        def forbidden_receipt(_root: Path) -> Path:
            raise AssertionError("invalid registry activity reached receipt creation")

        with tempfile.TemporaryDirectory() as temp:
            args = argparse.Namespace(
                confirm_policy="RECLAIM_ELIGIBLE_WORKSPACES",
                classifications=["closable"],
                workspace_ids=["fake"],
                minimum_age_hours=0.0,
                lock_file=Path(temp) / "lock",
                receipt_root=Path(temp) / "receipts",
                database=Path(temp) / "registry.sqlite3",
                busy_timeout_ms=1000,
            )
            for raw_last_activity in (True, False):
                with self.subTest(raw_last_activity=raw_last_activity):
                    replacements = {
                        "exclusive_lock": lambda _path: nullcontext(),
                        "inspect_workspaces": lambda *_args, **_kwargs: {
                            "candidates": [candidate]
                        },
                        "registry_workspace_projection": lambda *_args, **_kwargs: {
                            "workspace": {
                                "workspaceId": "fake",
                                "activeJobIds": [],
                                "lastActivityMs": raw_last_activity,
                            }
                        },
                        "reclaim_receipt": forbidden_receipt,
                    }
                    with patch.dict(globals_, replacements):
                        with self.assertRaisesRegex(RuntimeError, "invalid lastActivityMs"):
                            module["apply_reclaim"](args)
                    self.assertFalse((Path(temp) / "receipts").exists())

    def test_reclaim_inspection_rejects_duplicate_workspace_registry_identity(self) -> None:
        # A list->map projection must be injective: a later empty activeJobIds
        # cannot overwrite an earlier held Job and make deletion appear safe.
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["inspect_workspaces"].__globals__
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = argparse.Namespace(
                workspace_root=root / "workspaces",
                runtime_store_root=root,
                database=root / "registry.sqlite3",
                busy_timeout_ms=1000,
                measure_bytes=False,
            )
            for first, second in (
                (["job-held"], []),
                ([], ["job-held"]),
            ):
                with self.subTest(first=first, second=second):
                    with patch.dict(globals_, {
                        "registry_projection": lambda *_a, **_k: {
                            "migrationVersion": 1,
                            "activeWorkspaces": [
                                {"workspaceId": "sensitive", "activeJobIds": first},
                                {"workspaceId": "sensitive", "activeJobIds": second},
                            ],
                        }
                    }):
                        with self.assertRaisesRegex(RuntimeError, "duplicate.*workspace"):
                            module["inspect_workspaces"](args)

    def test_reclaim_boolean_creation_time_cannot_authorize_workspace_close(self) -> None:
        # Python bool subclasses int, but true is not a timestamp. A malformed
        # record must never turn unknown age into permission for destructive close.
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["apply_reclaim"].__globals__
        for creation in (True, False, -1, "-1", 1.0, None):
            with self.subTest(creation=creation), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                args = argparse.Namespace(
                    confirm_policy="RECLAIM_ELIGIBLE_WORKSPACES",
                    classifications=["closable"],
                    workspace_ids=["unproven"],
                    minimum_age_hours=24.0,
                    lock_file=root / "lock",
                    receipt_root=root / "receipts",
                    runtime_store_root=root,
                    database=root / "registry.sqlite3",
                    busy_timeout_ms=1000,
                    env_file=root / "runtime.env",
                    workspace_root=root / "workspaces",
                )
                calls = []
                candidate = {
                    "workspaceId": "unproven",
                    "classification": "closable",
                    "createdUnixMs": creation,
                    "workspaceHeadRevision": "a" * 40,
                }
                with patch.dict(globals_, {
                    "exclusive_lock": lambda _path: nullcontext(),
                    "inspect_workspaces": lambda *_a, **_k: {"candidates": [candidate], "summary": {}},
                    "registry_workspace_projection": lambda *_a, **_k: {
                        "workspace": {
                            "workspaceId": "unproven",
                            "activeJobIds": [],
                            "lastActivityMs": None,
                        },
                    },
                    "close_workspace": lambda *_a, **_k: calls.append("CLOSED") or {
                        "closureDisposition": "removed"
                    },
                    "reclaim_receipt": lambda _path: root / "receipts" / "current",
                }):
                    module["apply_reclaim"](args)
                assert calls == [], "boolean creation time wrongly admitted destructive close"
                plan = json.loads((root / "receipts" / "current" / "plan.json").read_text())
                assert plan["candidates"][0]["eligible"] is False
                assert plan["candidates"][0]["reason"] == "creation_time_unknown"

    def test_reclaim_registry_migration_version_rejects_boolean_alias(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        globals_ = module["registry_projection"].__globals__
        with patch.dict(globals_, {
            "runtime_inspection": lambda *_a, **_k: {
                "migrationVersion": True, "activeWorkspaces": []
            }
        }):
            with self.assertRaisesRegex(RuntimeError, "migrationVersion"):
                module["registry_projection"](Path("/not-accessed.db"), 1000)

    def test_reclaim_numeric_bounds_follow_sqlite_and_finite_policy_values(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        self.assertEqual(module["positive_timeout"]("60001"), 60_001)
        self.assertEqual(module["positive_timeout"]("2147483647"), 2_147_483_647)
        with self.assertRaises(Exception):
            module["positive_timeout"]("2147483648")
        self.assertEqual(module["nonnegative_float"]("87601"), 87_601.0)
        with self.assertRaises(Exception):
            module["nonnegative_float"]("nan")

    def test_reclaim_skips_terminal_tombstones_without_dropping_stale_or_unknown(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records = root / "workspace-records"
            workspaces = root / "workspaces"
            records.mkdir()
            workspaces.mkdir()
            for name, state in (
                ("closed-gone", "closed"),
                ("closed-residual", "closed"),
                ("stale-open", "open"),
            ):
                (records / f"{name}.json").write_text(
                    json.dumps({
                        "schemaVersion": 1,
                        "workspaceId": name,
                        "state": state,
                    }),
                    encoding="utf-8",
                )
            (workspaces / "closed-residual").mkdir()
            (records / "closed-dangling.json").write_text(
                json.dumps({"schemaVersion": 1, "workspaceId": "closed-dangling", "state": "closed"}),
                encoding="utf-8",
            )
            (workspaces / "closed-dangling").symlink_to(root / "missing-workspace-carrier")
            (records / "broken.json").write_text("{not JSON", encoding="utf-8")
            (records / "symlink.json").symlink_to(records / "closed-gone.json")
            globals_ = module["inspect_workspaces"].__globals__
            original_registry = globals_["registry_projection"]
            original_sha = globals_["sha256_file"]
            sha_calls = []
            def tracked_sha(path):
                sha_calls.append(path.stem)
                return original_sha(path)
            globals_["registry_projection"] = lambda _db, _timeout: {
                "migrationVersion": 6, "activeWorkspaces": []
            }
            globals_["sha256_file"] = tracked_sha
            try:
                results = module["inspect_workspaces"](
                    argparse.Namespace(
                        database=root / "unused.sqlite3",
                        busy_timeout_ms=1000,
                        runtime_store_root=root,
                        workspace_root=None,
                        measure_bytes=False,
                    ),
                )
            finally:
                globals_["registry_projection"] = original_registry
                globals_["sha256_file"] = original_sha
            by_id = {c["workspaceId"]: c["classification"] for c in results["candidates"]}
            self.assertNotIn("closed-gone", by_id)
            self.assertNotIn("closed-gone", sha_calls)
            self.assertEqual(by_id["closed-residual"], "unknown")
            self.assertEqual(by_id["closed-dangling"], "unknown")
            self.assertEqual(by_id["stale-open"], "stale_record")
            self.assertEqual(by_id["broken"], "unknown")
            self.assertEqual(by_id["symlink"], "unknown")

    def test_reclaim_inspect_cli_accepts_bounded_workspace_selection(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        previous = sys.argv
        sys.argv = [
            "ordivon-runtime-reclaim",
            "inspect",
            "--database",
            "/tmp/registry.sqlite3",
            "--runtime-store-root",
            "/tmp/runtime",
            "--workspace-id",
            "ws-alpha",
            "--workspace-id",
            "ws-beta",
        ]
        try:
            args = module["parse_args"]()
        finally:
            sys.argv = previous
        self.assertEqual(args.command, "inspect")
        self.assertEqual(args.workspace_ids, ["ws-alpha", "ws-beta"])

    def test_reclaim_requested_selection_does_not_scan_unrelated_workspaces(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-reclaim"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            workspaces = runtime / "workspaces"
            records.mkdir(parents=True)
            workspaces.mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            selected = "selected-stale"
            (records / f"{selected}.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": selected,
                        "sourceRepo": "/source",
                        "sourceRevision": "a" * 40,
                        "workspacePath": str(workspaces / selected),
                        "createdUnixMs": 1,
                    }
                ),
                encoding="utf-8",
            )
            unrelated = workspaces / "unrelated-orphan"
            unrelated.mkdir()
            (unrelated / "payload.txt").write_text("unrelated\n", encoding="utf-8")
            args = type(
                "Args",
                (),
                {
                    "database": database,
                    "busy_timeout_ms": 5_000,
                    "runtime_store_root": runtime,
                    "workspace_root": None,
                    "measure_bytes": False,
                },
            )()
            previous = os.environ.get("ORDIVON_RUNTIME_INSPECT")
            os.environ["ORDIVON_RUNTIME_INSPECT"] = str(fake_runtime_inspect(root))
            try:
                report = module["inspect_workspaces"](
                    args,
                    selected_workspace_ids={selected},
                )
            finally:
                if previous is None:
                    os.environ.pop("ORDIVON_RUNTIME_INSPECT", None)
                else:
                    os.environ["ORDIVON_RUNTIME_INSPECT"] = previous
            self.assertEqual(report["selection"], "requested")
            self.assertEqual(report["summary"]["counts"], {"stale_record": 1})
            self.assertEqual(
                [item["workspaceId"] for item in report["candidates"]],
                [selected],
            )

    def test_reclaim_inspect_reports_orphan_directory_without_record(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            workspace = runtime / "workspaces/orphan"
            workspace.mkdir(parents=True)
            (workspace / "payload.txt").write_text("orphan\n", encoding="utf-8")
            database = root / "registry.sqlite3"
            initialize_registry(database)
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-reclaim",
                    "inspect",
                    "--database",
                    str(database),
                    "--runtime-store-root",
                    str(runtime),
                    "--measure-bytes",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["summary"]["counts"], {"orphan_directory": 1})
            self.assertEqual(len(report["candidates"]), 1)
            orphan = report["candidates"][0]
            self.assertEqual(orphan["workspaceId"], "orphan")
            self.assertEqual(orphan["classification"], "orphan_directory")
            self.assertEqual(orphan["detail"], "physical Workspace has no identity record")
            self.assertGreater(orphan["estimatedBytes"], 0)

    def test_reclaim_missing_workspace_with_active_job_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            records.mkdir(parents=True)
            database = root / "registry.sqlite3"
            initialize_registry(database, active_workspace="stale-active")
            (records / "stale-active.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "workspaceId": "stale-active",
                        "sourceRepo": "/source",
                        "sourceRevision": "a" * 40,
                        "workspacePath": str(runtime / "workspaces/stale-active"),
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
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["candidates"][0]["classification"], "blocked_active")
            self.assertEqual(report["candidates"][0]["activeJobIds"], ["job-active"])

    def test_reclaim_symlink_record_is_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "runtime"
            records = runtime / "workspace-records"
            records.mkdir(parents=True)
            (runtime / "workspaces").mkdir()
            database = root / "registry.sqlite3"
            initialize_registry(database)
            target = root / "outside.json"
            target.write_text("{}\n", encoding="utf-8")
            (records / "linked.json").symlink_to(target)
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
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["candidates"][0]["classification"], "unknown")
            self.assertIn("regular file", report["candidates"][0]["detail"])


if __name__ == "__main__":
    unittest.main()
