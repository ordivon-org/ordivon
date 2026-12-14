"""PG lifecycle: integrated source + value/consumer fences, not Job success alone."""
from __future__ import annotations

import json
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import os
import sys
import unittest

ENTRY = Path(__file__).resolve().parents[1] / "ordivon-runtime-pg-reclaim"
sys.path.insert(0, str(ENTRY.parent))
loader = SourceFileLoader("ordivon_runtime_pg_reclaim", str(ENTRY))
spec = spec_from_loader(loader.name, loader)
assert spec is not None
mod = module_from_spec(spec)
loader.exec_module(mod)


class PgWorkspaceReclaimTests(unittest.TestCase):
    def test_close_evidence_preserves_independent_observations_without_prose(self):
        from itertools import combinations, product

        base = {"dirty": False, "activeJobIds": [], "sourceStateDigest": "sha256:" + "f" * 64,
                "deferredCloseChecks": list(mod.DEFERRED)}
        recheck = {"kind": "recheck_at_close"}
        clean = dict(base, closeObservation=recheck, closeBlockedPaths=[])
        self.assertTrue(mod.close_evidence(clean).can_recheck)
        for key in ("dirty", "activeJobIds", "closeObservation", "closeBlockedPaths"):
            partial = {k: v for k, v in clean.items() if k != key}
            self.assertEqual(mod.close_evidence(partial).missingEvidence, (key,))
            for invalid in (partial, dict(clean, **{key: None}), dict(clean, **{key: 0})):
                self.assertFalse(mod.close_evidence(invalid).can_recheck)
        reasons = ("protected_job", "held_claim", "tracked_paths", "untracked_paths", "ignored_paths")
        for n in range(1, len(reasons) + 1):
            for subset, truncated in product(combinations(reasons, n), (False, True)):
                blocked = {"kind": "blocked", "blockers": list(subset), "pathsTruncated": truncated}
                observed = dict(base, closeObservation=blocked, closeBlockedPaths=["delivery.bin"])
                decision = mod.close_evidence(observed)
                self.assertFalse(decision.can_recheck)
                self.assertTrue(set(subset).issubset(decision.blockers))
                self.assertIs(decision.pathsTruncated, truncated)
                blocked["blockers"].reverse()
                self.assertEqual(decision, mod.close_evidence(dict(observed, message="success", help="close")))

    def test_advisory_blocker_distinguishes_wait_from_unknown_and_protection(self):
        from itertools import product

        resolutions = (None, "succeeded", "failed", "timed_out", "cancelled", "lost", "orphaned", "running")
        for last, resolution, protected in product((None, True, "invalid", 9, 10, 11), resolutions, (0, 1, 2)):
            previous_blocked = bool(protected or (
                last is None and resolution is not None
            ) or (
                last is not None and (
                    type(last) is not int or last > 10
                    or resolution not in mod.QUIET_TERMINAL_RESOLUTIONS
                )
            ))
            with self.subTest(last=last, resolution=resolution, protected=protected):
                self.assertEqual(
                    mod._job_candidate_blocker(last, resolution, protected, 10) is not None,
                    previous_blocked,
                )
        for args, reason in (
            ((None, None, 1, 10), "job_or_held_claim_protected"),
            ((None, "succeeded", 0, 10), "job_activity_inconsistent"),
            ((11, "lost", 0, 10), "job_terminal_outcome_unknown"),
            ((11, "succeeded", 0, 10), "job_quiet_window_not_elapsed"),
            ((10, "succeeded", 0, 10), None),
            ((None, None, 0, 10), None),
        ):
            self.assertEqual(mod._job_candidate_blocker(*args), reason)

    def test_quiet_candidate_boundary(self):
        # Independent examples of the policy contract; all are only hints,
        # not authorization to close a Workspace.
        base = dict(now_ms=10_000_000, created_ms=1_000_000,
                    latest_job_ms=5_000_000, latest_resolution="succeeded",
                    unresolved=0, min_age_ms=3_000_000)
        cases = [
            ("quiet success", {}, True),
            ("quiet boundary", {"latest_job_ms": 7_000_000}, True),
            ("just too recent", {"latest_job_ms": 7_000_001}, False),
            ("unresolved", {"unresolved": 1}, False),
            ("quiet no job", {"latest_job_ms": None, "latest_resolution": None}, True),
            ("inconsistent no job", {"latest_job_ms": None}, False),
            ("recent no job", {"latest_job_ms": None, "latest_resolution": None,
                               "created_ms": 9_000_000}, False),
            ("recent job", {"latest_job_ms": 8_000_000}, False),
            ("boolean creation", {"created_ms": True}, False),
            ("future creation", {"created_ms": 20_000_000}, False),
            ("job predates identity", {"created_ms": 6_000_000}, False),
        ]
        cases += [(f"quiet {resolution}", {"latest_resolution": resolution}, True)
                  for resolution in ("failed", "timed_out", "cancelled")]
        cases += [(f"unknown {resolution}", {"latest_resolution": resolution}, False)
                  for resolution in ("lost", "orphaned", "running", None)]
        for label, changes, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(mod.eligible(**(base | changes)), expected)


class PgOperatorRetentionPolicyTests(unittest.TestCase):
    """Reuse the actual Git storage and retention contract, not fake a close."""

    def setUp(self):
        from tempfile import TemporaryDirectory
        self.temp = TemporaryDirectory(prefix="ordivon-pg-retention-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.workspaces = self.root / "workspaces"
        self.workspaces.mkdir()
        import subprocess

        def git(*argv, cwd=None):
            result = subprocess.run(
                ["git", "-C", str(cwd or self.repo), *argv],
                capture_output=True, text=True, check=True,
            )
            return result.stdout.strip()

        self.git = git
        git("init", "-q", "-b", "main")
        git("config", "user.name", "Test Operator")
        git("config", "user.email", "test-operator@example.invalid")
        (self.repo / "initial").write_text("initial")
        git("add", "initial")
        git("commit", "-qm", "initial")
        self.base = git("rev-parse", "HEAD")
        git("update-ref", "refs/remotes/origin/main", self.base)
        self.workspace = self.workspaces / "ws-clean-unintegrated-test"
        git("worktree", "add", "--detach", str(self.workspace), "HEAD")
        (self.workspace / "new-work").write_text("valuable isolated research work")
        git("add", "new-work", cwd=self.workspace)
        git("commit", "-qm", "valuable work", cwd=self.workspace)
        self.head = git("rev-parse", "HEAD", cwd=self.workspace)
        self.assertNotEqual(self.base, self.head)

    def policy_file(
        self, allow: bool, *, pinned: bool = False, released: bool = False
    ) -> Path:
        import json

        content = {
            "schemaVersion": 1, "defaultClass": "ephemeral",
            "classes": {
                "ephemeral": {
                    "retentionHours": 4,
                    "forceCloseUnintegratedAfterRetention": allow,
                },
                "pinned": {
                    "retentionHours": None,
                    "forceCloseUnintegratedAfterRetention": False,
                },
            },
            "rules": (
                ([{"workspaceId": self.workspace.name, "class": "pinned"}]
                 if pinned else [])
                + ([{"workspaceId": self.workspace.name, "class": "ephemeral",
                     "operatorConsumerReleased": True}] if released else [])
            ),
        }
        path = self.root / "policy.json"
        path.write_text(json.dumps(content))
        return path

    def test_policy_absent_or_operator_disabled_means_no_unintegrated_close(self):
        self.assertEqual(mod._workspace_retention(None, self.workspace.name, 4),
                         (14_400_000, False))
        config = mod._retention_policy(self.policy_file(False))
        self.assertEqual(mod._workspace_retention(config, self.workspace.name, 4),
                         (14_400_000, False))
        config = mod._retention_policy(self.policy_file(True, pinned=True))
        self.assertEqual(mod._workspace_retention(config, self.workspace.name, 4),
                         (None, False))

    def test_class_retention_never_shortens_installed_minimum(self):
        config = mod._retention_policy(self.policy_file(True))
        self.assertEqual(mod._workspace_retention(config, self.workspace.name, 8),
                         (28_800_000, True))

    def test_installed_policy_requires_controlled_file_and_directory(self):
        """A world-writable policy cannot authorize deleting unpublished work."""
        path = self.policy_file(True)
        self.assertTrue(mod._workspace_retention(
            mod._retention_policy(path), self.workspace.name, 4
        )[1])
        try:
            path.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "retention policy"):
                mod._retention_policy(path)
            path.chmod(0o644)
            path.parent.chmod(0o777)
            with self.assertRaisesRegex(ValueError, "retention policy"):
                mod._retention_policy(path)
        finally:
            path.parent.chmod(0o700)
            path.chmod(0o644)
        if os.geteuid() == 0:
            try:
                os.chown(path, 65534, -1)
                with self.assertRaisesRegex(ValueError, "retention policy"):
                    mod._retention_policy(path)
            finally:
                os.chown(path, 0, -1)

    def test_malformed_operator_policy_blocks_instead_of_falling_back(self):
        invalid = self.root / "policy.json"
        invalid.write_text('{"schemaVersion":1,"defaultClass":"not-existing","classes":{}}')
        with self.assertRaises(ValueError):
            mod._retention_policy(invalid)
        with self.assertRaises(ValueError):
            mod._retention_policy(Path("relative-policy.json"))

    def test_unintegrated_head_has_native_git_retention_ref_and_replay(self):
        digest = "sha256:" + "d" * 64
        first = mod._preserve_unintegrated_head(
            self.repo, self.workspace.name, self.head, digest
        )
        self.assertEqual(first["disposition"], "created")
        second = mod._preserve_unintegrated_head(
            self.repo, self.workspace.name, self.head, digest
        )
        self.assertEqual(second["disposition"], "existing")
        self.git("worktree", "remove", "--force", str(self.workspace))
        self.assertEqual(self.git("rev-parse", first["retentionRef"]), self.head)
        self.assertEqual(self.git("show", f'{self.head}:new-work'),
                         "valuable isolated research work")

    def test_existing_retention_ref_mismatch_never_overwritten(self):
        digest = "sha256:" + "e" * 64
        ref = f"refs/ordivon/retention/{self.workspace.name}/" + "e" * 64
        self.git("update-ref", ref, self.base)
        with self.assertRaisesRegex(RuntimeError, "collides"):
            mod._preserve_unintegrated_head(
                self.repo, self.workspace.name, self.head, digest
            )
        self.assertEqual(self.git("rev-parse", ref), self.base)

    def test_git_inventory_excludes_locked_worktrees_with_or_without_reason(self):
        for reason in (None, "consumer retained", "line one\nline two"):
            args = ["worktree", "lock"]
            if reason is not None:
                args.extend(("--reason", reason))
            self.git(*args, str(self.workspace))
            try:
                self.assertNotIn(
                    (self.workspace, self.head),
                    mod._worktrees(self.repo, self.workspaces),
                )
            finally:
                self.git("worktree", "unlock", str(self.workspace))
            self.assertIn(
                (self.workspace, self.head),
                mod._worktrees(self.repo, self.workspaces),
            )

    def test_git_queries_remain_bound_to_owner_despite_foreign_git_environment(self):
        import subprocess
        from unittest.mock import patch

        foreign = self.root / "foreign"
        foreign.mkdir()
        clean_env = {key: value for key, value in os.environ.items()
                     if not key.startswith("GIT_")}
        for argv in (
            ("init", "-q"),
            ("config", "user.name", "Foreign"),
            ("config", "user.email", "foreign@example.invalid"),
        ):
            subprocess.run(["git", "-C", str(foreign), *argv],
                           env=clean_env, check=True, capture_output=True)
        (foreign / "different").write_text("foreign git identity")
        for argv in (("add", "."), ("commit", "-qm", "foreign")):
            subprocess.run(["git", "-C", str(foreign), *argv],
                           env=clean_env, check=True, capture_output=True)

        for field, value in (
            ("GIT_DIR", str(foreign / ".git")),
            ("GIT_OBJECT_DIRECTORY", str(foreign / ".git" / "objects")),
        ):
            with self.subTest(field=field), patch.dict(os.environ, {field: value}):
                # Prove the counterexample actually poisons a raw Git call.
                raw = subprocess.run(
                    ["git", "-C", str(self.repo), "cat-file", "-t", self.head],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(raw.returncode, 0)

                # The existing reclaim Git reader must never cross the owner.
                qualified = mod._git(self.repo, "cat-file", "-t", self.head)
                self.assertEqual(qualified.returncode, 0, qualified.stderr)
                self.assertEqual(qualified.stdout.strip(), "commit")
                self.assertTrue(mod._unintegrated_head(self.repo, self.head))
                self.assertIn(
                    (self.workspace, self.head),
                    mod._worktrees(self.repo, self.workspaces),
                )

    def test_git_membership_error_cannot_be_misread_as_policy_unintegrated(self):
        from unittest.mock import patch
        import subprocess

        original = mod._git

        def fail_membership(repo, *args, **kwargs):
            if args and args[0] == "merge-base":
                return subprocess.CompletedProcess(args=args, returncode=128,
                                                   stdout="", stderr="unknown Git state")
            return original(repo, *args, **kwargs)

        with patch.object(mod, "_git", side_effect=fail_membership):
            self.assertIsNone(mod._unintegrated_head(self.repo, self.head))

    def run_operator_plan(self, *, allow: bool, apply: bool = False,
                          pinned: bool = False, revoke_during_get: bool = False,
                          process_enters_during_get: bool = False,
                          ignored_emerges_during_get: bool = False,
                          close_transport_uncertain: bool = False,
                          job_case: str = "succeeded",
                          owner_released: bool = False,
                          active_at_get: bool = False,
                          job_changes_before_close: bool = False,
                          integration_ref: str = "refs/remotes/origin/main",
                          second_success: bool = False,
                          require_owner_disposition: bool = False,
                          native_age24: bool = False,
                          disposable: bool = False, release_driven: bool = False,
                          held_claim: bool = False, limit: int = 25,
                          inspect: bool | str = False, discovery: list | None = None,
                          get_override: dict | Exception | None = None,
                          connect_error: Exception | None = None,
                          workspace_id: str | None = None,
                          close_fields: dict | None = None,
                          close_reply: dict | None = None, replay: bool = False):
        import argparse
        from unittest.mock import patch
        import time

        recent = release_driven and (not disposable or owner_released)
        future_ms = int((time.time() + (0.001 if recent else (30 if native_age24 or disposable else 6)) * 3600) * 1000)
        native_age24 = native_age24 or release_driven
        policy_path = self.policy_file(
            allow, pinned=pinned, released=owner_released
        )
        if disposable:
            import json
            policy = json.loads(policy_path.read_text())
            policy["classes"]["disposable"] = {
                "retentionHours": 24, "disposableAfterIdle": True,
                "forceCloseUnintegratedAfterRetention": allow,
            }
            policy["rules"].insert(0, {"prefix": self.workspace.name, "class": "disposable"})
            policy_path.write_text(json.dumps(policy))
        second = self.workspaces / "ws-z-success"
        if second_success and not second.exists():
            self.git("worktree", "add", "--detach", str(second), self.head)
        args = argparse.Namespace(
            env_file=self.root / "mock-env",
            env_overlay=[],
            source_repo=self.repo,
            workspace_root=self.workspaces,
            min_age_hours=0 if release_driven else 4,
            limit=limit,
            apply=apply, inspect="evidence" if inspect is True else inspect, workspace_id=workspace_id,
            policy_file=policy_path,
            integration_ref=integration_ref,
            require_owner_disposition=require_owner_disposition,
            native_age24=native_age24,
        )
        # Isolated PG projection only. Real Git worktrees, status, commits and
        # durable retention refs are used. Native PG close is a separate owner.
        class RecordingRuntimeClient:
            def __init__(self, enclosing):
                self.enclosing = enclosing
                self.calls = []
                self.discovery = []

            def call_tool(self, name, parameters):
                if name == "runtime.describe":
                    self.discovery.append(parameters)
                    reply = discovery.pop(0) if discovery else None
                    if isinstance(reply, Exception):
                        raise reply
                    if reply is not None:
                        return reply
                    read = "closeObservation" in parameters["requiredSuccessKeys"]
                    return {"effectCeiling": None,
                            "inputKeySelection": {"kind": "unique_key_match",
                                                  "tool": "workspace.get" if read else "workspace.close"},
                            "effectMatches": [{
                        "tool": "workspace.get" if read else "workspace.close",
                        "requiredInputs": ["workspaceId"], "missingInputs": [],
                        "effects": ["read"] if read else ["removeWorkspace", "read", "releaseResource", "write"],
                    }]}
                self.calls.append(name)
                workspace_id = parameters["workspaceId"]
                workspace_path = self.enclosing.workspaces / workspace_id
                if name == "workspace.get":
                    if isinstance(get_override, Exception):
                        raise get_override
                    if get_override is not None:
                        return get_override
                    if process_enters_during_get:
                        process_cwd_after_get.append(str(self.enclosing.workspace / "source"))
                    if ignored_emerges_during_get:
                        (self.enclosing.workspace / "ignored-cache").mkdir(exist_ok=True)
                        (self.enclosing.workspace / "ignored-cache" / "result").write_text("keep")
                    if revoke_during_get and workspace_path == self.enclosing.workspace:
                        policy_path.write_text(
                            __import__("json").dumps({
                                "schemaVersion": 1,
                                "defaultClass": "ephemeral",
                                "classes": {"ephemeral": {
                                    "retentionHours": 4,
                                    "forceCloseUnintegratedAfterRetention": False,
                                }},
                                "rules": [],
                            })
                        )
                    return {
                        "workspaceId": workspace_id,
                        "dirty": False,
                        "activeJobIds": (["job-new"] if active_at_get else []),
                        "sourceRepo": str(self.enclosing.repo.resolve()),
                        "currentHeadRevision": self.enclosing.head,
                        "createdAtMs": future_ms - (7200 if recent else (111_600_000 if native_age24 or disposable else 25_200_000)),
                        "sourceStateDigest": "sha256:" + "f" * 64,
                        "deferredCloseChecks": ["systemd_consumers", "retirement_policy",
                                                "dependent_workspaces", "source_preservation"],
                        **(close_fields if close_fields is not None and workspace_path == self.enclosing.workspace else {
                            "closeBlockedPaths": [], "closeObservation": {"kind": "recheck_at_close"},
                        }),
                    }
                if name == "workspace.close":
                    assert parameters["force"] is False
                    assert parameters["consumerReleased"] is (release_driven and owner_released)
                    assert parameters["expectedSourceStateDigest"] == "sha256:" + "f" * 64
                    if native_age24:
                        row = job_rows.get(workspace_id)
                        assert parameters["age24Fence"] == {
                            "createdMs": future_ms - (7200 if recent else 111_600_000),
                            "activityGeneration": 1 if row else 0,
                            "lastCreatedMs": row[0] if row else None,
                        }
                    else:
                        assert "age24Fence" not in parameters
                    if native_age24 and job_changes_before_close:
                        raise RuntimeError("native generation CAS rejected changed admission")
                    if close_transport_uncertain:
                        raise TimeoutError("the test transport has no effect receipt")
                    if close_reply is not None:
                        return close_reply
                    self.enclosing.git(
                        "worktree", "remove", str(workspace_path),
                    )
                    return {
                        "workspaceId": workspace_id, "removed": not replay,
                        "sourceStateDigest": parameters["expectedSourceStateDigest"],
                        "closureDisposition": "already_closed" if replay else "removed",
                    }
                raise AssertionError("unexpected call")

        client = RecordingRuntimeClient(self)
        process_cwd_after_get = []
        assert job_case in {"succeeded", "failed", "timed_out", "cancelled",
                            "lost", "orphaned", "no_job", "active"}
        job_rows = {} if job_case == "no_job" else {
            self.workspace.name: (
                future_ms - (1000 if recent else (90_000_000 if native_age24 or disposable else 18_000_000)),
                job_case if job_case != "active" else None,
                1 if job_case == "active" else 0,
            )
        }
        if held_claim:
            row = job_rows.get(self.workspace.name, (None, None, 0))
            job_rows[self.workspace.name] = (row[0], row[1], row[2] + 1)
        if second_success:
            job_rows[second.name] = (future_ms - 5 * 3600 * 1000, "succeeded", 0)
        with (
            patch.object(mod, "WORKSPACE_ROOT", self.workspaces.resolve()),
            patch.object(
                mod, "load_environment_file",
                return_value={"ORDIVON_PG_BIND": "127.0.0.1:0", "ORDIVON_PG_TOKEN": "test"},
            ),
            patch.object(mod, "_jobs", side_effect=lambda env, ids: {
                k: ((future_ms, "succeeded", 0)
                    if job_changes_before_close and client.calls and k == self.workspace.name
                    else v)
                for k, v in job_rows.items() if k in ids
            }) as jobs_projection,
            patch.object(mod, "_job_projection", return_value={
                k: (*v, 1, v[0]) for k, v in job_rows.items()
            }),
            patch.object(mod, "_active_process_cwds",
                         side_effect=lambda _: process_cwd_after_get.copy()),
            patch.object(mod.time, "time", return_value=future_ms / 1000),
            patch.object(mod, "connect_compatible", return_value=client, side_effect=connect_error),
        ):
            report = mod.run(args)
        if native_age24 or (workspace_id is not None and workspace_id not in {self.workspace.name, second.name}):
            jobs_projection.assert_not_called()
        else:
            self.assertGreaterEqual(jobs_projection.call_count, 1)
            for call in jobs_projection.call_args_list[1:]:
                self.assertEqual(len(call.args[1]), 1)
        return report, client

    def test_inspect_reports_retained_workspace_with_ignored_output(self):
        (self.repo / ".git/info/exclude").write_text("ignored-cache/\n")
        cache = self.workspace / "ignored-cache"
        cache.mkdir()
        (cache / "result").write_text("keep")
        report, client = self.run_operator_plan(
            allow=True, inspect=True, workspace_id=self.workspace.name,
            close_fields={"closeBlockedPaths": ["ignored-cache/result"],
                          "closeObservation": {"kind": "blocked", "blockers": ["ignored_paths"],
                                               "pathsTruncated": False}},
        )
        self.assertEqual(report["candidates"], [])
        self.assertEqual(client.calls, ["workspace.get"])
        [defer] = report["closeDeferrals"]
        self.assertEqual(defer["localBlocker"], "ignored_files_or_git_error")
        self.assertIn("ignored_paths", defer["blockers"])
        self.assertEqual(defer["workspaceId"], self.workspace.name)
        self.assertFalse(report["observations"])
        self.assertEqual((cache / "result").read_text(), "keep")

    def test_inspect_cannot_redirect_or_silently_ignore_absent_target(self):
        report, client = self.run_operator_plan(allow=True, inspect=True, workspace_id="../missing")
        self.assertEqual(report["inspectionTargets"], [])
        self.assertEqual(report["errors"][0]["selection"], "not_in_git_inventory")
        self.assertEqual(client.calls + client.discovery, [])
        with self.assertRaises(ValueError):
            self.run_operator_plan(allow=True, apply=True, workspace_id=self.workspace.name)

    def test_visibility_never_substitutes_an_action_or_adds_an_effect(self):
        from itertools import combinations, product

        effects = ("read", "write", "releaseResource", "removeWorkspace")
        ceilings = [list(c) for n in range(5) for c in combinations(effects, n)]
        operations = ((mod.GET, "workspace.get", {"read"}), (mod.CLOSE, "workspace.close", set(effects)))
        for op, name, need in operations:
            for limit, offered, tool, count, missing in product(
                ceilings, ceilings, ("workspace.get", "workspace.close"), range(3), ([], ["workspaceId"]),
            ):
                row = {"tool": tool, "effects": offered, "requiredInputs": ["workspaceId"],
                       "missingInputs": missing}
                actual = op.classify({"effectCeiling": limit, "effectMatches": [row] * count})
                legal = (need <= set(limit) and set(offered) == need
                         and name == tool and count == 1 and not missing)
                self.assertEqual(actual == "selected", legal, (op, limit, row, count))

    def test_only_a_bound_ingress_refusal_is_a_ceiling_decision(self):
        import json
        from unittest.mock import patch
        data = {"tool": "runtime.describe", "kind": "outside_ceiling", "commitState": "not_started",
                "effectCeiling": [], "missing": ["read"]}
        for updates, expected in (
            ({}, "outside_ceiling"), ({"tool": "workspace.close"}, "contract_conflict"),
            ({"effectCeiling": ["read"]}, "contract_conflict"), ({"missing": []}, "contract_conflict"),
            ({"commitState": "committed"}, "contract_conflict"),
        ):
            with self.subTest(update=updates):
                rpc = {"jsonrpc": "2.0", "id": 1, "error": {
                    "code": -32602, "data": data | updates, "message": "ignored"}}
                client = mod.McpClient("http://127.0.0.1:1/mcp", "fixture", "test")
                report = {"discovery": [], "errors": []}
                with patch.object(client, "exchange", return_value=(200, rpc, {})) as send:
                    self.assertFalse(mod.GET.select(client, report))
                send.assert_called_once()
                self.assertEqual(report["discovery"][0]["status"], expected)
                self.assertNotIn("ignored", json.dumps(report))

    def test_preclose_failure_is_not_a_read_failure(self):
        from unittest.mock import patch
        with patch.object(mod, "_preserve_unintegrated_head", side_effect=OSError):
            report, client = self.run_operator_plan(allow=True, apply=True)
        [error] = report["errors"]
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertEqual(error["operation"], "git.preserve")
        self.assertFalse(error["nativeCloseRequested"])

    def test_authority_and_contract_boundaries_survive_prose_erasure(self):
        read = {"tool": "workspace.get", "effects": ["read"], "requiredInputs": ["workspaceId"],
                "missingInputs": []}
        success = {"effectMatches": [read],
                   "inputKeySelection": {"kind": "unique_key_match", "tool": "workspace.get"}}
        self.assertEqual(mod.GET.classify(dict(success, effectCeiling=["read"])), "selected")
        denial = mod.McpToolError("runtime.describe", {"structuredContent": {"error": {
            "code": "PERMISSION_DENIED", "origin": "mcp_adapter", "message": "untrusted"}}})
        for reply, status in (
            (dict(success, effectCeiling=[]), "outside_ceiling"),
            (dict(success, effectCeiling="read"), "contract_conflict"),
            (dict(success, inputKeySelection={"kind": "unique_key_match", "tool": "workspace.close"}),
             "contract_conflict"),
            (denial, "rejected"), (TimeoutError(), "unavailable"),
        ):
            with self.subTest(status=status):
                report, client = self.run_operator_plan(allow=True, apply=True, discovery=[reply])
                [check] = report["discovery"]
                self.assertEqual(check["status"], status)
                if reply is denial:
                    self.assertEqual(check["rejection"], {"code": "PERMISSION_DENIED", "origin": "mcp_adapter"})
                self.assertEqual(client.calls, [])

    def test_inspection_partitions_targets_even_when_discovery_is_refused(self):
        (self.repo / ".git/info/exclude").write_text("ignored-cache/\n")
        cache = self.workspace / "ignored-cache"
        cache.mkdir()
        (cache / "result").write_text("keep")
        report, client = self.run_operator_plan(
            allow=True, inspect="evidence", second_success=True, discovery=[{"effectCeiling": []}],
        )
        self.assertEqual(client.calls, [])
        rows = report["closeDeferrals"]
        self.assertCountEqual([row["workspaceId"] for row in rows], report["inspectionTargets"])
        self.assertEqual({x["nativeObservation"] for x in rows}, {"discovery_failed"})
        self.assertEqual({x["localBlocker"] for x in rows}, {None, "ignored_files_or_git_error"})
        self.assertEqual(report["errors"][0]["selection"], "outside_ceiling")

    def test_recheck_elides_only_the_bound_local_negatives(self):
        (self.repo / ".git/info/exclude").write_text("ignored-cache/\n")
        cache = self.workspace / "ignored-cache"
        cache.mkdir()
        (cache / "result").write_text("keep")
        from unittest.mock import patch
        with patch.object(mod.time, "time", return_value=mod.time.time()):
            complete, full = self.run_operator_plan(allow=True, inspect=True, second_success=True)
            reduced, short = self.run_operator_plan(allow=True, inspect="recheck", second_success=True)
        self.assertEqual(full.calls, ["workspace.get", "workspace.get"])
        self.assertEqual(short.calls, ["workspace.get"])
        self.assertEqual(short.discovery[0]["projection"], "selection")
        self.assertEqual(complete["observations"], reduced["observations"])
        self.assertEqual(reduced["observations"][0]["workspaceId"], "ws-z-success")
        [defer] = reduced["closeDeferrals"]
        self.assertEqual(defer["workspaceId"], self.workspace.name)
        self.assertEqual(defer["nativeObservation"], "not_queried_local_gate")
        self.assertNotIn("pathsTruncated", defer)
        self.assertEqual(reduced["inspectionGoal"], "recheck")
        self.assertEqual(complete["inspectionGoal"], "evidence")

    def test_short_circuit_does_not_refill_a_bounded_batch(self):
        from unittest.mock import patch
        (self.repo / ".git/info/exclude").write_text("ignored-cache/\n")
        cache = self.workspace / "ignored-cache"
        cache.mkdir()
        (cache / "result").write_text("keep")
        with patch.object(mod, "randrange", return_value=0):
            report, client = self.run_operator_plan(
                allow=True, inspect="recheck", second_success=True, limit=1,
            )
        self.assertEqual(report["inspectionTargets"], [self.workspace.name])
        self.assertEqual(client.discovery + client.calls, [])
        self.assertEqual(report["observations"], [])
        self.assertEqual(report["closeDeferrals"][0]["nativeObservation"], "not_queried_local_gate")

    def test_bound_inspection_preserves_local_blocker_on_failed_read(self):
        for value, expected in ((TimeoutError(), "read_failed"),
                                ({"workspaceId": "w-other"}, "identity_mismatch")):
            with self.subTest(expected=expected):
                report, client = self.run_operator_plan(
                    allow=True, inspect=True, pinned=True, get_override=value,
                )
                [defer] = report["closeDeferrals"]
                self.assertEqual(defer["localBlocker"], "policy_pinned")
                self.assertEqual(defer["nativeObservation"], expected)
                self.assertEqual(defer["workspaceId"], self.workspace.name)
                self.assertNotIn("blockers", defer)
                self.assertEqual(client.calls, ["workspace.get"])

    def test_failed_connection_retains_per_target_decisions(self):
        report, client = self.run_operator_plan(
            allow=True, inspect=True, pinned=True, second_success=True, connect_error=TimeoutError(),
        )
        self.assertEqual(client.calls + client.discovery, [])
        self.assertEqual(report["errors"][0]["operation"], "mcp.connect")
        self.assertCountEqual([d["workspaceId"] for d in report["closeDeferrals"]], report["inspectionTargets"])
        self.assertEqual({d["nativeObservation"] for d in report["closeDeferrals"]}, {"connection_failed"})

    def test_compact_selection_cannot_downgrade_to_unbound_get(self):
        row = {"tool": "workspace.get", "effects": ["read"], "requiredInputs": ["workspaceId"],
               "missingInputs": []}
        for reply in ({"effectMatches": [row]}, {"effectMatches": [row], "effectCeiling": None}):
            report, client = self.run_operator_plan(allow=True, inspect="recheck", discovery=[reply])
            self.assertEqual(client.calls, [])
            self.assertEqual(report["errors"][0]["selection"], "contract_conflict")
            self.assertEqual(report["closeDeferrals"][0]["nativeObservation"], "discovery_failed")

    def test_inspect_discovers_once_for_the_batch_without_writes(self):
        before = self.git("show-ref")
        report, client = self.run_operator_plan(
            allow=True, inspect=True, second_success=True,
        )
        self.assertEqual(client.calls, ["workspace.get", "workspace.get"])
        [query] = client.discovery
        self.assertEqual(query["effectBudget"], ["read"])
        self.assertEqual(query["availableInputKeys"], ["workspaceId"])
        self.assertIn("deferredCloseChecks", query["requiredSuccessKeys"])
        self.assertEqual(report["mode"], "inspect")
        self.assertEqual(report["preserved"] + report["closed"] + report["errors"], [])
        self.assertEqual([row["workspaceId"] for row in report["observations"]], report["candidates"])
        self.assertTrue(all(row["deferredCloseChecks"] for row in report["observations"]))
        self.assertEqual(self.git("show-ref"), before)
        self.assertTrue(self.workspace.exists())

    def test_invalid_discovery_never_issues_a_target_call(self):
        read = {"tool": "workspace.get", "effects": ["read"], "requiredInputs": ["workspaceId"],
                "missingInputs": []}
        for reply in (
            {}, {"effectMatches": []}, {"effectMatches": [read, read]},
            {"effectMatches": [dict(read, tool="workspace.close")]},
            {"effectMatches": [dict(read, effects=["read", "write"])]},
            {"effectMatches": [dict(read, effects=[])]},
            {"effectMatches": [dict(read, requiredInputs=[])]},
            {"effectMatches": [dict(read, missingInputs=["workspaceId"])]},
            {"effectMatches": [dict(read, missingInputs=None)]},
            TimeoutError("no reply"),
        ):
            with self.subTest(reply=reply):
                report, client = self.run_operator_plan(allow=True, apply=True, discovery=[reply])
                self.assertEqual(client.calls, [])
                self.assertEqual(report["closed"] + report["preserved"], [])
                [error] = report["errors"]
                self.assertEqual(error["operation"], "workspace.get")
                self.assertFalse(error["nativeCloseRequested"])
                self.assertTrue(self.workspace.exists())

    def test_discovery_cannot_promote_observation_to_removal(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, second_success=True, discovery=[None, {"effectMatches": []}],
        )
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertEqual(len(client.discovery), 2)
        self.assertEqual(report["errors"][0]["operation"], "workspace.close")
        self.assertEqual(report["closed"] + report["preserved"], [])
        self.assertTrue(self.workspace.exists())

    def test_missing_deferred_check_is_not_a_recheck_proposal(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, close_fields={
                "closeBlockedPaths": [], "closeObservation": {"kind": "recheck_at_close"},
                "deferredCloseChecks": ["retirement_policy"],
            },
        )
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertEqual(len(client.discovery), 1)
        self.assertEqual(report["closed"] + report["preserved"], [])
        self.assertIn("deferredCloseChecks", report["closeDeferrals"][0]["invalidEvidence"])

    def test_job_admitted_and_finished_after_scan_blocks_close(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, job_changes_before_close=True,
        )
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertEqual(report["closed"], [])
        self.assertEqual(report["skipped"].get("job_activity_changed_at_close"), 1)
        self.assertTrue(self.workspace.exists())

    def test_packaged_three_sources_use_exact_release_without_age_delay(self):
        import argparse
        import shlex
        import sys
        from unittest.mock import patch

        script = Path(mod.__file__)
        unit = script.parents[1] / "packaging/systemd/ordivon-runtime-lifecycle.service"
        commands = [shlex.split(line.removeprefix("ExecStart=")) for line in
                    unit.read_text().splitlines() if line.startswith("ExecStart=")]
        self.assertEqual(len(commands), 3)
        parsed = []
        original = argparse.ArgumentParser.parse_args

        class Parsed(Exception):
            pass

        def observe(parser):
            parsed.append(original(parser))
            raise Parsed

        for argv in commands:
            self.assertEqual(Path(argv[1]).name, script.name)
            with patch.object(sys, "argv", argv[1:]), patch.object(
                argparse.ArgumentParser, "parse_args", observe
            ), self.assertRaises(Parsed):
                mod.main()
        self.assertEqual(len({a.source_repo for a in parsed}), 3)
        for a in parsed:
            self.assertTrue(a.apply and a.native_age24 and a.require_owner_disposition)
            self.assertEqual(a.min_age_hours, 0)

    def test_recent_released_workspace_uses_native_immediate_close(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        report, client = self.run_operator_plan(
            allow=False, apply=True, owner_released=True,
            require_owner_disposition=True, release_driven=True,
        )
        self.assertEqual(report["closed"], [self.workspace.name], report)
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertFalse(self.workspace.exists())

    def test_zero_age_preserves_unreleased_pinned_and_active_consumers(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        for options in ({}, {"owner_released": True, "pinned": True},
                        {"owner_released": True, "active_at_get": True},
                        {"owner_released": True, "revoke_during_get": True},
                        {"owner_released": True, "process_enters_during_get": True}):
            with self.subTest(options=options):
                report, client = self.run_operator_plan(
                    allow=False, apply=True, require_owner_disposition=True,
                    release_driven=True, **options,
                )
                self.assertEqual(report["closed"], [], report)
                self.assertNotIn("workspace.close", client.calls)
                self.assertTrue(self.workspace.exists())

    def test_zero_age_keeps_native_admission_generation_guard(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        report, client = self.run_operator_plan(
            allow=False, apply=True, owner_released=True,
            require_owner_disposition=True, release_driven=True,
            job_changes_before_close=True,
        )
        self.assertEqual(report["closed"], [], report)
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertTrue(report["errors"][0]["recoveryRequired"])
        self.assertTrue(self.workspace.exists())

    def test_zero_age_mode_preserves_disposable_age_without_forging_release(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        report, client = self.run_operator_plan(
            allow=False, apply=True, require_owner_disposition=True,
            release_driven=True, disposable=True,
        )
        self.assertEqual(report["closed"], [self.workspace.name], report)
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])

    def test_zero_age_requires_explicit_disposition_mode(self):
        with self.assertRaisesRegex(ValueError, "zero-age reclamation requires"):
            self.run_operator_plan(allow=False, release_driven=True)

    def test_native_age24_exact_generation_reaches_close_and_uncertain_receipt(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, native_age24=True, close_transport_uncertain=True,
        )
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertEqual(report["closed"], [])
        self.assertTrue(report["errors"][0]["recoveryRequired"])
        request = report["errors"][0]["closeRequest"]
        self.assertEqual(request["age24Fence"]["activityGeneration"], 1)
        self.assertIsInstance(request["age24Fence"]["lastCreatedMs"], int)
        self.assertFalse(request["consumerReleased"])
        self.assertTrue(self.workspace.exists())

    def test_real_git_dry_run_respects_installed_unintegrated_policy(self):
        disabled, _ = self.run_operator_plan(allow=False)
        self.assertEqual(disabled["eligible"], 0)
        self.assertEqual(disabled["skipped"].get("head_not_in_main"), 1)
        allowed, _ = self.run_operator_plan(allow=True)
        self.assertEqual(allowed["eligible"], 1)
        self.assertEqual(allowed["eligibleUnintegrated"], 1)
        self.assertEqual(allowed["candidates"], [self.workspace.name])
        self.assertTrue(self.workspace.exists())
        pinned, _ = self.run_operator_plan(allow=True, pinned=True)
        self.assertEqual(pinned["eligible"], 0)
        self.assertEqual(pinned["skipped"].get("policy_pinned"), 1)

    def test_known_terminal_failure_with_merged_clean_source_is_candidate(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        for outcome in ("failed", "timed_out", "cancelled"):
            with self.subTest(outcome=outcome):
                report, _ = self.run_operator_plan(
                    allow=False, job_case=outcome, owner_released=True
                )
                self.assertEqual(report["eligible"], 1, report)
                self.assertEqual(report["candidates"], [self.workspace.name])

    def test_idle_no_job_or_failed_needs_exact_owner_release(self):
        # Native PG Job/cwd state is insufficient when a separate Harness Run
        # may be paused before or after its first Job.
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        for outcome in ("no_job", "failed", "timed_out", "cancelled"):
            with self.subTest(outcome=outcome):
                report, client = self.run_operator_plan(
                    allow=False, job_case=outcome, apply=True
                )
                self.assertEqual(report["eligible"], 0)
                self.assertEqual(
                    report["skipped"].get("needs_owner_disposition"), 1
                )
                self.assertEqual(report["needsOwnerDisposition"], [self.workspace.name])
                self.assertEqual(client.calls, [])
                self.assertTrue(self.workspace.exists())

    def test_automatic_sweep_requires_exact_disposition_even_after_success(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        # A historical PAUSED consumer can have a quiet, successful last Job
        # but no Runtime-owned Claim. No exact release means no close.
        report, client = self.run_operator_plan(
            allow=False, apply=True, require_owner_disposition=True,
            second_success=True,
        )
        self.assertEqual(report["eligible"], 0)
        self.assertEqual(report["skipped"].get("needs_owner_disposition"), 2)
        self.assertEqual(client.calls, [])
        self.assertTrue(self.workspace.exists())
        self.assertTrue((self.workspaces / "ws-z-success").exists())

        # An exact owner disposition authorizes only this subject, not its
        # sibling. The real native Close remains the authority on held Claims.
        report, client = self.run_operator_plan(
            allow=False, apply=True, require_owner_disposition=True,
            owner_released=True, second_success=True,
        )
        self.assertEqual(report["closed"], [self.workspace.name], report)
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertTrue((self.workspaces / "ws-z-success").exists())

    def test_disposable_lifetime_requires_native_generation_and_explicit_selection(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        for case in ("no_job", "succeeded", "failed", "timed_out", "cancelled"):
            with self.subTest(case=case):
                # Recreate the same immutable source after each real Git removal.
                if not self.workspace.exists():
                    self.git("worktree", "add", "--detach", str(self.workspace), self.head)
                report, client = self.run_operator_plan(
                    allow=False, apply=True, require_owner_disposition=True,
                    native_age24=True, disposable=True, job_case=case,
                )
                self.assertEqual(report["disposableIdleCandidates"], 1)
                self.assertEqual(report["closed"], [self.workspace.name])
                self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
                self.assertFalse(self.workspace.exists())

    def test_disposable_policy_never_bypasses_native_or_value_boundaries(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        (self.repo / ".git" / "info" / "exclude").write_text("ignored-cache/\n")
        for case, overrides, expected in (
            ("legacy", {"native_age24": False}, "needs_owner_disposition"),
            ("revoked", {"revoke_during_get": True}, "owner_disposition_revoked"),
            ("active", {"active_at_get": True}, "runtime_authority_not_eligible"),
            ("unknown", {"job_case": "lost"}, "job_terminal_outcome_unknown"),
            ("ignored", {"ignored_emerges_during_get": True}, "ignored_files_at_close"),
        ):
            with self.subTest(case=case):
                report, _ = self.run_operator_plan(**({
                    "allow": False, "apply": True, "require_owner_disposition": True,
                    "native_age24": True, "disposable": True,
                } | overrides))
                self.assertEqual(report["closed"], [], report)
                self.assertEqual(report["skipped"].get(expected), 1, report)
                self.assertTrue(self.workspace.exists())

    def test_disposable_default_is_rejected_and_packaged_prefix_is_explicit(self):
        import json
        path = self.policy_file(False)
        policy = json.loads(path.read_text())
        policy["classes"]["ephemeral"]["disposableAfterIdle"] = True
        path.write_text(json.dumps(policy))
        with self.assertRaisesRegex(ValueError, "explicit class selector"):
            mod._retention_policy(path)
        policy["classes"]["disposable"] = policy["classes"]["ephemeral"].copy()
        policy["classes"]["ephemeral"]["disposableAfterIdle"] = False
        policy["rules"] = [{"prefix": "", "class": "disposable"}]
        path.write_text(json.dumps(policy))
        with self.assertRaisesRegex(ValueError, "nonempty selector"):
            mod._retention_policy(path)
        path.write_bytes((ENTRY.parents[1] /
                          "packaging/systemd/ordivon-workspace-retention.json").read_bytes())
        packaged = mod._retention_policy(path)
        for workspace, expected in (("ws-disposable-new", True), ("ws-legacy", False)):
            self.assertEqual(mod._disposable_idle_policy(
                packaged, workspace, native_age24=True), expected)
            self.assertFalse(mod._operator_attests_consumer_release(packaged, workspace))

    def test_automatic_sweep_rechecks_successful_owner_disposition(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        report, client = self.run_operator_plan(
            allow=False, apply=True, require_owner_disposition=True,
            owner_released=True, revoke_during_get=True,
        )
        self.assertEqual(report["closed"], [], report)
        self.assertEqual(report["skipped"].get("owner_disposition_revoked"), 1)
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertTrue(self.workspace.exists())

    def test_broad_prefix_cannot_assert_consumer_released(self):
        import json
        policy = self.policy_file(True)
        data = json.loads(policy.read_text())
        data["rules"] = [
            {"prefix": "ws-", "class": "ephemeral",
             "operatorConsumerReleased": True}
        ]
        policy.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "owner release"):
            mod._retention_policy(policy)

    def test_duplicate_exact_operator_releases_fail_closed(self):
        import json
        policy = self.policy_file(True, released=True)
        data = json.loads(policy.read_text())
        data["rules"].append({
            "workspaceId": self.workspace.name, "class": "ephemeral",
            "operatorConsumerReleased": False,
        })
        policy.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "duplicate exact owner release"):
            mod._retention_policy(policy)

    def test_explicit_release_revoked_during_get_refuses_close(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        report, client = self.run_operator_plan(
            allow=False, job_case="no_job", owner_released=True,
            revoke_during_get=True, apply=True, second_success=True,
        )
        self.assertEqual(report["closed"], ["ws-z-success"], report)
        self.assertEqual(client.calls, ["workspace.get", "workspace.get", "workspace.close"])
        self.assertEqual(report["skipped"].get("owner_disposition_revoked"), 1)
        self.assertTrue(self.workspace.exists())
        self.assertFalse((self.workspaces / "ws-z-success").exists())

    def test_no_job_merged_clean_carrier_is_closed_only_through_runtime(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        report, client = self.run_operator_plan(
            allow=False, apply=True, job_case="no_job",
            owner_released=True,
        )
        self.assertEqual(report["closed"], [self.workspace.name], report)
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertFalse(self.workspace.exists())

    def test_no_job_or_failed_unmerged_head_is_not_assumed_delivered(self):
        for outcome in ("failed", "no_job", "lost", "orphaned", "active"):
            with self.subTest(outcome=outcome):
                report, client = self.run_operator_plan(
                    allow=True, apply=True, job_case=outcome,
                    owner_released=True,
                )
                self.assertEqual(report["closed"], [], report)
                self.assertEqual(client.calls, [])
                self.assertTrue(self.workspace.exists())

    def test_mismatched_receipt_requires_reconciliation_without_retry(self):
        receipt = {"workspaceId": self.workspace.name, "sourceStateDigest": "sha256:" + "f" * 64,
                   "closureDisposition": "removed", "removed": True}
        for reply in (
            dict(receipt, workspaceId="elsewhere"), dict(receipt, sourceStateDigest="sha256:" + "a" * 64),
            dict(receipt, removed=1), dict(receipt, removed=False),
            dict(receipt, closureDisposition="already_closed"),
            {"closureDisposition": "already_closed", "removed": False},
            dict(receipt, closureDisposition="recovered_missing"),
            dict(receipt, closureDisposition="recovered_missing", removed=False, workspaceId="elsewhere"),
            dict(receipt, closureDisposition="recovered_missing", removed=False, sourceStateDigest=None),
            dict(receipt, closureDisposition="recovered_missing", removed=0),
        ):
            with self.subTest(reply=reply):
                report, client = self.run_operator_plan(
                    allow=True, apply=True, native_age24=True, close_reply=reply,
                )
                self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
                self.assertEqual(report["closed"], [])
                self.assertEqual(report["removed"], [])
                [error] = report["errors"]
                self.assertEqual(error["errorType"], "InvalidCloseReceipt")
                self.assertTrue(error["recoveryRequired"])
                self.assertEqual(error["physicalCloseStanding"], "UNKNOWN")
                self.assertEqual(error["closeRequest"]["workspaceId"], self.workspace.name)

    def test_matching_recovered_missing_proves_closure_without_new_removal(self):
        receipt = {"workspaceId": self.workspace.name, "sourceStateDigest": "sha256:" + "f" * 64,
                   "closureDisposition": "recovered_missing", "removed": False}
        report, client = self.run_operator_plan(
            allow=True, apply=True, native_age24=True, close_reply=receipt,
        )
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["closed"], [self.workspace.name])
        self.assertEqual(report["removed"], [])

    def test_matching_tombstone_proves_closure_without_new_removal(self):
        report, client = self.run_operator_plan(allow=True, apply=True, replay=True)
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertEqual(report["closed"], [self.workspace.name])
        self.assertEqual(report["removed"], [])
        self.assertFalse(self.workspace.exists())

    def test_bad_source_binding_stops_before_preservation(self):
        for bad in ({"workspaceId": "foreign"}, {"currentHeadRevision": "0" * 40},
                    {"sourceRepo": "other"}, {"sourceStateDigest": "sha256:"}):
            with self.subTest(bad=bad):
                report, client = self.run_operator_plan(
                    allow=True, apply=True, close_fields={
                        "closeBlockedPaths": [], "closeObservation": {"kind": "recheck_at_close"}, **bad,
                    },
                )
                self.assertEqual(client.calls, ["workspace.get"])
                self.assertEqual(report["preserved"], [])
                self.assertEqual(report["errors"], [])

    def test_exact_get_deferrals_skip_preservation_and_native_close(self):
        blocked = {"kind": "blocked", "blockers": ["held_claim"], "pathsTruncated": False}
        recheck = {"kind": "recheck_at_close"}
        cases = (
            ({}, [], ["closeBlockedPaths", "closeObservation"], []),
            ({"closeBlockedPaths": []}, [], ["closeObservation"], []),
            ({"closeObservation": recheck}, [], ["closeBlockedPaths"], []),
            ({"closeBlockedPaths": ["…"]}, ["residual_paths"], ["closeObservation"], []),
            ({"closeObservation": blocked, "closeBlockedPaths": []}, ["held_claim"], [], []),
            ({"closeObservation": dict(blocked, blockers=["ignored_paths"], pathsTruncated=True),
              "closeBlockedPaths": ["cache"]}, ["ignored_paths", "residual_paths"], [], []),
            ({"closeObservation": dict(blocked, blockers=["held_claim", "protected_job"]),
              "activeJobIds": ["job-live"]}, ["held_claim", "protected_job"], ["closeBlockedPaths"], []),
            ({"closeObservation": recheck, "closeBlockedPaths": ["cache"]},
             ["residual_paths"], [], ["closeObservation"]),
            ({"closeObservation": dict(recheck, pathsTruncated=True), "closeBlockedPaths": []},
             [], [], ["closeObservation"]),
            ({"closeObservation": recheck, "closeBlockedPaths": None}, [], [], ["closeBlockedPaths"]),
            ({"closeObservation": dict(blocked, blockers=[]), "closeBlockedPaths": []},
             [], [], ["closeObservation"]),
            ({"closeObservation": dict(blocked, blockers=["held_claim", "future"]), "closeBlockedPaths": []},
             ["held_claim"], [], ["closeObservation"]),
        )
        for fields, blockers, missing, invalid in cases:
            with self.subTest(fields=fields):
                report, client = self.run_operator_plan(allow=True, apply=True, close_fields=fields)
                self.assertEqual(client.calls, ["workspace.get"])
                self.assertEqual(report["preserved"], [])
                self.assertEqual(report["closed"], [])
                self.assertTrue(self.workspace.exists())
                [decision] = json.loads(json.dumps(report))["closeDeferrals"]
                self.assertEqual(decision["workspaceId"], self.workspace.name)
                self.assertEqual(decision["blockers"], blockers)
                self.assertEqual(decision["missingEvidence"], missing)
                self.assertEqual(decision["invalidEvidence"], invalid)
                if "ignored_paths" in blockers:
                    self.assertIs(decision["pathsTruncated"], True)

    def test_new_job_observed_by_runtime_get_blocks_candidate(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        report, client = self.run_operator_plan(
            allow=False, apply=True, job_case="failed",
            owner_released=True, active_at_get=True,
        )
        self.assertEqual(report["closed"], [], report)
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertTrue(self.workspace.exists())

    def test_no_job_does_not_erase_ignored_outputs(self):
        self.git("update-ref", "refs/remotes/origin/main", self.head)
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.write_text(exclude.read_text() + "\nignored-cache/\n")
        (self.workspace / "ignored-cache").mkdir()
        (self.workspace / "ignored-cache" / "release.zip").write_bytes(b"not archived")
        report, client = self.run_operator_plan(
            allow=False, apply=True, job_case="no_job",
            owner_released=True,
        )
        self.assertEqual(report["closed"], [], report)
        self.assertEqual(client.calls, [])
        self.assertEqual(report["needsOwnerDisposition"], [])
        self.assertTrue((self.workspace / "ignored-cache" / "release.zip").exists())

    def test_local_only_main_proves_integrated_source_without_origin(self):
        # Research and Paper2 use local Git repositories without origin/main.
        self.git("update-ref", "refs/heads/main", self.head)
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        report, _ = self.run_operator_plan(
            allow=False, integration_ref="refs/heads/main"
        )
        self.assertEqual(report["eligible"], 1)
        self.assertEqual(report["eligibleUnintegrated"], 0)
        self.assertEqual(report["candidates"], [self.workspace.name])
        with self.assertRaisesRegex(ValueError, "configured GC integration ref"):
            self.run_operator_plan(allow=False)

    def test_local_main_cannot_override_repository_with_remote(self):
        self.git("remote", "add", "origin", "file:///unreachable-test")
        with self.assertRaisesRegex(ValueError, "without remotes"):
            self.run_operator_plan(
                allow=False, integration_ref="refs/heads/main"
            )
        self.assertTrue(self.workspace.exists())

    def test_local_main_does_not_license_unmerged_source(self):
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        report, _ = self.run_operator_plan(
            allow=False, integration_ref="refs/heads/main"
        )
        self.assertEqual(report["eligible"], 0)
        self.assertEqual(report["skipped"].get("head_not_in_main"), 1)

    def test_packaged_lifecycle_routes_required_git_authorities_through_pg(self):
        import shlex
        import subprocess

        runtime = Path(__file__).resolve().parents[2]
        packaging = runtime / "packaging/systemd"
        unit = (packaging / "ordivon-runtime-lifecycle.service").read_text()
        starts = [shlex.split(line.removeprefix("ExecStart="))
                  for line in unit.splitlines() if line.startswith("ExecStart=")]
        required = {
            "/root/projects/ordivon": "refs/remotes/origin/main",
            "/root/projects/ordivon-research-v2": "refs/heads/main",
            "/root/projects/ordivon-paper2": "refs/heads/main",
        }
        observed = {}
        for argv in starts:
            self.assertEqual(Path(argv[1]).name, "ordivon-runtime-pg-reclaim")
            self.assertIn("--apply", argv)
            self.assertIn("--require-owner-disposition", argv)
            self.assertFalse(set(argv) & {
                "--force", "--database", "--registry-root",
                "--high-watermark-bytes", "--low-watermark-bytes",
            })

            def value(flag, default=None):
                return argv[argv.index(flag) + 1] if flag in argv else default

            repo = value("--source-repo")
            self.assertIsNotNone(repo)
            self.assertNotIn(repo, observed)
            observed[repo] = value("--integration-ref", "refs/remotes/origin/main")
            self.assertEqual(value("--workspace-root"),
                             "/var/lib/ordivon/pg-candidate/workspaces")
            self.assertEqual(value("--env-file"),
                             "/etc/ordivon/ordivon-runtime-pg-only.env")
            self.assertEqual(value("--policy-file"),
                             "/etc/ordivon/workspace-retention.json")
            self.assertEqual(float(value("--min-age-hours")), 0)
            self.assertIn("--native-age24", argv)
        for repo, ref in required.items():
            self.assertEqual(observed.get(repo), ref)
        self.assertNotIn("registry.sqlite3", unit)
        timer = (packaging / "ordivon-runtime-lifecycle.timer").read_text()
        self.assertIn("Unit=ordivon-runtime-lifecycle.service", timer)
        self.assertIn("OnBootSec=1min", timer)
        self.assertIn("OnUnitInactiveSec=1min", timer)
        subprocess.run([sys.executable, str(ENTRY), "--help"],
                       check=True, capture_output=True, text=True)

    def test_other_git_source_repo_workspace_is_not_unknown_directory(self):
        """One Runtime root can host unrelated Git repos; neither is an orphan."""
        import json
        other = self.root / "another-source-repo"
        other.mkdir()
        self.git("init", "-q", "-b", "main", cwd=other)
        self.git("config", "user.name", "Other Operator", cwd=other)
        self.git("config", "user.email", "other@example.invalid", cwd=other)
        (other / "main.txt").write_text("distinct Git authority")
        self.git("add", "main.txt", cwd=other)
        self.git("commit", "-qm", "other root", cwd=other)
        other_workspace = self.workspaces / "ws-other-source"
        self.git("worktree", "add", "--detach", str(other_workspace), "HEAD", cwd=other)
        records = self.root / "workspace-records"
        records.mkdir()
        compact = {
            "schemaVersion": 1,
            "sourceRepo": str(other.resolve()),
            "sourceRevision": self.git("rev-parse", "HEAD", cwd=other_workspace),
            "createdUnixMs": 1,
        }
        # Native WorkspaceRecord serializes only the compact fields. The
        # filename and managed root bind identity; legacy explicit fields
        # must still agree if present.
        for label, extra, expected in (
            ("compact", {}, 1),
            ("legacy", {"workspaceId": other_workspace.name,
                        "workspacePath": str(other_workspace.resolve())}, 1),
            ("wrong-id", {"workspaceId": "ws-different"}, 0),
            ("wrong-path", {"workspacePath": str(self.workspace)}, 0),
            ("closed", {"state": "closed"}, 0),
        ):
            with self.subTest(label=label):
                (records / (other_workspace.name + ".json")).write_text(
                    json.dumps(compact | extra)
                )
                report, client = self.run_operator_plan(allow=False)
                self.assertEqual(report["otherSourceRepoManagedWorkspaceCount"], expected)
                self.assertEqual(report["otherSourceRepoManagedWorkspaceSample"],
                                 [other_workspace.name] if expected else [])
                self.assertEqual(report["unregisteredDirectoryCount"], 1)
                self.assertEqual(report["unclassifiedDirectoryCount"], 1 - expected)
                self.assertEqual(report["eligible"], 0)
                self.assertTrue(other_workspace.exists())
                self.assertEqual(client.calls, [])

    def test_unproven_cross_repo_record_remains_unknown_without_deletion(self):
        """An untrusted record is not enough to declare an orphan or a consumer."""
        import json
        other_workspace = self.workspaces / "ws-unproven-source"
        other_workspace.mkdir()
        records = self.root / "workspace-records"
        records.mkdir()
        # The record points at a genuine *other Git repository*, but Git
        # never registered this directory as its worktree. Metadata alone
        # must not make the directory appear safely owned or disposable.
        foreign_repo = self.root / "unrelated-source"
        foreign_repo.mkdir()
        self.git("init", "-q", "-b", "main", cwd=foreign_repo)
        self.git("config", "user.name", "Other Operator", cwd=foreign_repo)
        self.git("config", "user.email", "other@example.invalid", cwd=foreign_repo)
        self.git("commit", "--allow-empty", "-qm", "other root", cwd=foreign_repo)
        (records / (other_workspace.name + ".json")).write_text(
            json.dumps({
                "schemaVersion": 1,
                "sourceRepo": str(foreign_repo.resolve()),
                "sourceRevision": self.git("rev-parse", "HEAD", cwd=foreign_repo),
                "createdUnixMs": 1,
            })
        )
        report, client = self.run_operator_plan(allow=True)
        self.assertEqual(report["otherSourceRepoManagedWorkspaceCount"], 0)
        self.assertEqual(report["unregisteredDirectoryCount"], 1)
        self.assertEqual(report["unclassifiedDirectoryCount"], 1)
        self.assertEqual(report["unregisteredDirectorySample"],
                         [other_workspace.name])
        self.assertEqual(report["eligible"], 1)  # unrelated source repo W is eligible
        self.assertTrue(other_workspace.exists())
        self.assertEqual(client.calls, [])

    def test_workspace_disappearing_after_inventory_is_a_bounded_skip(self):
        from unittest.mock import patch

        original = mod._worktrees

        def inventory_then_remove(repo, root):
            rows = original(repo, root)
            self.git("worktree", "remove", "--force", str(self.workspace))
            return rows

        with patch.object(mod, "_worktrees", side_effect=inventory_then_remove):
            report, client = self.run_operator_plan(allow=True)
        self.assertEqual(report["eligible"], 0, report)
        self.assertEqual(report["skipped"].get("workspace_disappeared"), 1)
        self.assertEqual(client.calls, [])

    def test_ignored_workspace_output_never_qualifies_for_deletion(self):
        # Git status --porcelain reports clean, but ordinary worktree remove
        # would still remove this cache or data under ignore rules.
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.write_text(exclude.read_text() + "\nignored-cache/\n")
        (self.workspace / "ignored-cache").mkdir()
        (self.workspace / "ignored-cache" / "result").write_text("valuable ignored bytes")
        report, client = self.run_operator_plan(allow=True, apply=True)
        self.assertEqual(client.calls, [])
        self.assertEqual(report["closed"], [])
        self.assertEqual(report["skipped"].get("ignored_files_or_git_error"), 1)
        self.assertTrue((self.workspace / "ignored-cache" / "result").exists())

    def test_ignored_output_created_during_sweep_blocks_native_close(self):
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.write_text(exclude.read_text() + "\nignored-cache/\n")
        report, client = self.run_operator_plan(
            allow=True, apply=True, ignored_emerges_during_get=True
        )
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertEqual(report["closed"], [])
        self.assertEqual(report["skipped"].get("ignored_files_at_close"), 1)
        self.assertTrue((self.workspace / "ignored-cache" / "result").exists())

    def test_process_enters_workspace_after_scan_and_prevents_close(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, process_enters_during_get=True
        )
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertEqual(report["closed"], [])
        self.assertEqual(report["preserved"], [])
        self.assertEqual(report["skipped"].get("process_cwd_active_at_close"), 1)
        self.assertTrue(self.workspace.exists())

    def test_native_close_timeout_keeps_accurate_unknown_and_preserved_head(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, close_transport_uncertain=True
        )
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertEqual(report["closed"], [])
        self.assertEqual(len(report["errors"]), 1)
        self.assertEqual(report["errors"][0]["physicalCloseStanding"], "UNKNOWN")
        self.assertTrue(report["errors"][0]["recoveryRequired"])
        self.assertEqual(len(report["preserved"]), 1)
        self.assertEqual(
            self.git("rev-parse", report["preserved"][0]["retentionRef"]), self.head
        )

    def test_operator_revocation_during_sweep_prevents_closure(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, revoke_during_get=True
        )
        self.assertEqual(client.calls, ["workspace.get"])
        self.assertEqual(report["closed"], [])
        self.assertEqual(report["preserved"], [])
        self.assertEqual(report["skipped"].get("retention_policy_changed"), 1)
        self.assertTrue(self.workspace.exists())

    def test_deferred_prefix_cannot_monopolize_bounded_gets(self):
        from unittest.mock import patch

        options = dict(allow=True, apply=True, second_success=True, limit=1, close_fields={})
        with patch.object(mod, "randrange", side_effect=[0, 1]):
            first, initial = self.run_operator_plan(**options)
            second, next_batch = self.run_operator_plan(**options)
        self.assertEqual(initial.calls, ["workspace.get"])
        self.assertEqual(next_batch.calls, ["workspace.get", "workspace.close"])
        self.assertEqual(first["candidates"], [self.workspace.name])
        self.assertEqual(second["candidates"], ["ws-z-success"])
        self.assertEqual(second["removed"], ["ws-z-success"])
        self.assertTrue(self.workspace.exists())

    def test_held_consumer_does_not_occupy_bounded_close_batch(self):
        report, client = self.run_operator_plan(
            allow=True, apply=True, held_claim=True, second_success=True, limit=1,
        )
        self.assertEqual(report["closed"], ["ws-z-success"])
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertTrue(self.workspace.exists())
        self.assertFalse((self.workspaces / "ws-z-success").exists())

    def test_real_git_apply_preserves_unmerged_source_before_native_close(self):
        report, client = self.run_operator_plan(allow=True, apply=True)
        self.assertEqual(report["closed"], [self.workspace.name])
        self.assertEqual(report["eligibleUnintegrated"], 1)
        self.assertEqual(report["removed"], [self.workspace.name])
        self.assertEqual(client.calls, ["workspace.get", "workspace.close"])
        self.assertFalse(self.workspace.exists())
        self.assertEqual(len(report["preserved"]), 1)
        self.assertEqual(
            self.git("rev-parse", report["preserved"][0]["retentionRef"]), self.head
        )
        self.assertEqual(self.git("show", f"{self.head}:new-work"),
                         "valuable isolated research work")


@unittest.skipUnless(os.environ.get("ORDIVON_PG_RECLAIM_TEST_DSN"),
                     "requires explicit disposable socket-only PostgreSQL fixture")
class NativeReclaimerWriterTests(unittest.TestCase):
    def test_effective_writer_projection_rejects_stale_source(self):
        import argparse
        import tempfile
        import uuid
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict

        dsn = os.environ["ORDIVON_PG_RECLAIM_TEST_DSN"]
        self.assertTrue(Path(conninfo_to_dict(dsn)["host"]).is_absolute())
        schema = "test_reclaim_" + uuid.uuid4().hex
        with psycopg.connect(dsn, autocommit=True) as db:
            self.assertEqual(db.info.dbname, "ordivon_reclaim_test")
            self.assertEqual(db.execute("SHOW listen_addresses").fetchone()[0], "")
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                db.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                ddl = ENTRY.parents[1] / "crates/ordivon-runtime-core/sql/pg_fresh_epoch.sql"
                db.execute(ddl.read_text(encoding="utf-8"))
                source = "a" * 64
                db.execute(
                    "INSERT INTO _stage_control VALUES ('source','QUALIFIED_WRITER',%s,true)",
                    (source,),
                )
                db.execute(
                    "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
                    "operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,"
                    "execution_plan_digest,created_at_ms,desired_state,resolution) "
                    "VALUES('j','test','r','request','operation','ws-reclaim','{}','{}',"
                    "'plan',1000,'run','succeeded')"
                )
                with tempfile.TemporaryDirectory() as temp:
                    base, first, overlay = (Path(temp) / name for name in ("base.env", "first.env", "overlay.env"))
                    base.write_text(
                        f"ORDIVON_PG_DSN={dsn}\nORDIVON_PG_SCHEMA={schema}\n"
                        f"ORDIVON_PG_STORE_ROOT={temp}\n"
                        f"ORDIVON_PG_SOURCE_SHA256={'b' * 64}\n"
                    )
                    first.write_text(f"ORDIVON_PG_SOURCE_SHA256={'c' * 64}\n")
                    overlay.write_text(f"ORDIVON_PG_SOURCE_SHA256={source}\n")
                    with self.assertRaisesRegex(RuntimeError, "qualified writer"):
                        mod._jobs(mod.load_environment_file(base), {"ws-reclaim"})
                    effective = mod._effective_environment(
                        argparse.Namespace(env_file=base, env_overlay=[first, overlay])
                    )
                    self.assertEqual(mod._jobs(effective, {"ws-reclaim"}), {"ws-reclaim": (1000, "succeeded", 0)})
                    self.assertEqual(mod._jobs(effective, ["ws-reclaim", "missing"]),
                                     {"ws-reclaim": (1000, "succeeded", 0)})
                    self.assertEqual(mod._jobs(effective, ["missing"]), {})
                    self.assertEqual(mod._jobs(effective, []), {})
                    self.assertEqual(mod._job_projection(effective, ["ws-reclaim"]),
                                     {"ws-reclaim": (1000, "succeeded", 0, 1, 1000, "j")})
                    # Exercise late events/attempts, equal creation timestamps,
                    # unresolved Jobs, duplicate scope IDs and unrelated history.
                    for job_id, workspace_id, created, resolution in (
                        ("j-old", "ws-reclaim", 900, None),
                        ("j-new", "ws-reclaim", 1000, "failed"),
                        ("j-foreign", "ws-other", 9999, "succeeded"),
                    ):
                        db.execute(
                            "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
                            "operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,"
                            "execution_plan_digest,created_at_ms,desired_state,resolution) "
                            "VALUES(%s,'test',%s,'request','operation',%s,'{}','{}','plan',%s,'run',%s)",
                            (job_id, job_id, workspace_id, created, resolution),
                        )
                    db.execute(
                        "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,termination_intent,"
                        "launch_token_digest,bundle_path,unit_name,created_at_ms,finished_at_ms) "
                        "VALUES('a-late','j-old',1,'succeeded','natural','token','bundle','unit',900,8000)"
                    )
                    db.execute(
                        "INSERT INTO job_events(event_id,job_id,event_sequence,event_type,origin,"
                        "reason_code,detail_json,detail_digest,observed_at_ms) "
                        "VALUES('e-late','j',1,'TEST','SYSTEM_DERIVED','TEST','{}','detail',7000)"
                    )
                    expected = {"ws-reclaim": (8000, "failed", 1), "ws-other": (9999, "succeeded", 0)}
                    self.assertEqual(mod._jobs(effective, set(expected)), expected)
                    self.assertEqual(mod._jobs(effective, ["ws-reclaim", "missing", "ws-reclaim"]),
                                     {"ws-reclaim": expected["ws-reclaim"]})
                    self.assertEqual(mod._jobs(effective, ["ws-other"]),
                                     {"ws-other": expected["ws-other"]})
                    self.assertEqual(mod._jobs(effective, []), {})
                    self.assertEqual(mod._jobs(effective, list(expected)), expected)
                    # A strict consumer must never silently fall back to mutable counts.
                    with self.assertRaises(psycopg.errors.UndefinedTable):
                        mod._job_projection(effective, ["ws-reclaim"], durable=True)
                    db.execute("SELECT set_config('ordivon.activity_writer_role',current_user,false)")
                    db.execute((ddl.parent / "pg_workspace_activity_generation_r1.sql").read_text())
                    durable = mod._job_projection(effective, ["ws-reclaim"], durable=True)
                    self.assertEqual(durable, {"ws-reclaim": (8000, "failed", 1, 3, 1000)})
                    db.execute("DELETE FROM jobs WHERE job_id='j-foreign'")
                    self.assertEqual(mod._job_projection(effective, ["ws-other"], durable=True),
                                     {"ws-other": (9999, None, 0, 1, 9999)})

                    # Real scoped Claim roots: held without a Job, held after
                    # terminal history, released in this store, and held in a
                    # foreign store. Neither history nor the root's name is
                    # evidence of a current consumer.
                    for claim_id, store, wid, state in (
                        ("held-no-job", temp, "ws-held-empty", "held"),
                        ("held-terminal", temp, "ws-other", "held"),
                        ("released", temp, "ws-released", "released"),
                        ("foreign", temp + "/other", "ws-foreign", "held"),
                    ):
                        db.execute(
                            "INSERT INTO workspace_consumer_claims VALUES"
                            "(%s,'test',%s,%s,%s,'run','repo','rev','digest',%s,1,1)",
                            (claim_id, claim_id, store, wid, state),
                        )
                    scope = ["ws-held-empty", "ws-other", "ws-released", "ws-foreign"]
                    self.assertEqual(mod._jobs(effective, scope), {
                        "ws-held-empty": (None, None, 1),
                        "ws-other": (None, None, 1),
                    })
                    self.assertEqual(mod._job_projection(effective, scope, durable=True), {
                        "ws-held-empty": (None, None, 1, 0, None),
                        "ws-other": (9999, None, 1, 1, 9999),
                    })
                    db.execute("UPDATE workspace_consumer_claims SET state='released' WHERE claim_id='held-no-job'")
                    self.assertEqual(mod._jobs(effective, ["ws-held-empty"]), {})

                    db.execute("UPDATE _stage_control SET promotion_allowed=false WHERE id='source'")
                    with self.assertRaisesRegex(RuntimeError, "qualified writer"):
                        mod._jobs(effective, {"ws-reclaim"})
            finally:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


if __name__ == "__main__":
    unittest.main()
