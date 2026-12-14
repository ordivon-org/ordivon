from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/ordivon-runtime-pressure-control"
POLICY = REPO / "packaging/systemd/ordivon-storage-pressure-control.json"
SERVICE = REPO / "packaging/systemd/ordivon-runtime-storage-pressure.service"
TIMER = REPO / "packaging/systemd/ordivon-runtime-storage-pressure.timer"


class PressureControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.module = runpy.run_path(str(SCRIPT))
        cls.policy = json.loads(POLICY.read_text(encoding="utf-8"))

    def test_qualified_readonly_observer_resets_foreign_carrier_state(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            policy = root / "policy.json"
            policy.write_text(json.dumps({**self.policy, "hostStoragePath": str(root)}))
            state = root / "state.json"
            state.write_text(json.dumps({"schemaVersion": 1, "registrySignal": {"backend": "sqlite"},
                                        "samples": [{"observedAtMs": 1, "freeBytes": 1}],
                                        "zeroYieldStreak": 8}))
            original = state.read_bytes()
            parse = self.module["parse_args"]
            args = parse(["observe-pg", "--qualified-state", "--env-file", str(root / "env"),
                          "--policy-file", str(policy), "--state-file", str(state)])
            st = root.stat()
            carrier = {"path": str(root.resolve()), "device": st.st_dev, "inode": st.st_ino}
            registry = {"backend": "postgresql", "writerEpoch": "fixture", "storageCarrier": carrier}
            def planner(**kwargs):
                self.assertEqual(kwargs["state"]["zeroYieldStreak"], 0)
                self.assertEqual(kwargs["state"]["samples"], [])
                return {"samples": [{"observedAtMs": kwargs["now_ms"], "freeBytes": 123}],
                        "decision": {"freeBytes": 123, "action": False}}
            observe = self.module["observe"]
            with patch.dict(observe.__globals__, {"pg_registry_signal": lambda *a, **k: registry,
                                                  "native_pressure_plan": planner}):
                result = observe(args)
                self.assertEqual(result["state"]["registrySignal"], registry)
                self.assertEqual(result["state"]["lastFreeBytes"], 123)
                self.assertEqual(state.read_bytes(), original)
                carrier["inode"] += 1
                with self.assertRaisesRegex(RuntimeError, "carrier changed"):
                    observe(args)
            self.assertEqual(state.read_bytes(), original)

    def test_retired_sqlite_pressure_commands_cannot_dispatch(self):
        # Parse the formerly complete argv: unknown input must stop before
        # consulting an archive, obtaining a lock or selecting a subprocess.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = [item for key in ("database", "registry-root", "runtime-store-root",
                    "env-file", "policy-file", "state-file", "receipt-root", "lock-file",
                    "reclaim-lock-file", "cache-lock-file") for item in ("--" + key, str(root / key))]
            for name in ("observe", "cycle"):
                with self.subTest(command=name):
                    result = subprocess.run([sys.executable, str(SCRIPT), name, *args],
                                            capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(list(root.iterdir()), [])

    def test_policy_rejects_unknown_fields_instead_of_defaulting_silently(self):
        policy = dict(self.policy)
        policy["hardFl00rBytes"] = policy["hardFloorBytes"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps(policy), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "unknown.*hardFl00rBytes"):
                self.module["load_policy"](path)

    def test_policy_rejects_duplicate_json_keys_at_source_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            policy = POLICY.read_text(encoding="utf-8").rstrip()
            self.assertTrue(policy.endswith("}"))
            policy = policy[:-1] + ', "hardFloorBytes": 1}'
            path.write_text(policy, encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "duplicate JSON key.*hardFloorBytes"):
                self.module["load_policy"](path)

    def test_schema_version_boolean_alias_does_not_pass_integer_const(self):
        policy = dict(self.policy)
        policy["schemaVersion"] = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.json"
            path.write_text(json.dumps(policy), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "schemaVersion"):
                self.module["load_policy"](path)

    def test_pressure_policy_requires_explicit_storage_carrier(self):
        load = self.module["load_policy"]
        with tempfile.TemporaryDirectory() as directory:
            policy_file = Path(directory) / "policy.json"
            for value in ({}, {"hostStoragePath": None}, {"hostStoragePath": "relative"}):
                with self.subTest(value=value):
                    policy_file.write_text(json.dumps(value), encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, "hostStoragePath must be absolute"):
                        load(policy_file)
            policy_file.write_text(json.dumps({"hostStoragePath": directory}), encoding="utf-8")
            self.assertEqual(load(policy_file)["hostStoragePath"], directory)
            self.assertEqual(load(POLICY)["hostStoragePath"], self.policy["hostStoragePath"])

    def test_policy_separates_hard_floor_from_soft_trigger(self):
        self.assertEqual(self.policy["hardFloorBytes"], 20 * 1024**3)
        self.assertEqual(self.policy["softTriggerBytes"], 28 * 1024**3)
        self.assertGreater(self.policy["softTriggerBytes"], self.policy["hardFloorBytes"])

    def test_zero_yield_backoff_grows_and_effective_yield_resets(self):
        state = {}
        update = self.module["update_backoff"]
        update(state, now_ms=1_000, yield_bytes=0, policy=self.policy)
        first = state["lastCooldownSeconds"]
        self.assertEqual(state["zeroYieldStreak"], 1)
        update(state, now_ms=2_000, yield_bytes=0, policy=self.policy)
        self.assertEqual(state["zeroYieldStreak"], 2)
        self.assertGreater(state["lastCooldownSeconds"], first)
        update(state, now_ms=3_000, yield_bytes=self.policy["minimumEffectiveYieldBytes"], policy=self.policy)
        self.assertEqual(state["zeroYieldStreak"], 0)
        self.assertEqual(state["lastCooldownSeconds"], self.policy["baseCooldownSeconds"])

    def test_unknown_yield_is_not_zero_yield_evidence(self):
        update = self.module["update_backoff"]
        for prior in (0, 1, 7, 20):
            with self.subTest(prior=prior):
                state = {"zeroYieldStreak": prior}
                for now in (1000, 2000, 3000):
                    update(state, now_ms=now, yield_bytes=None, policy=self.policy)
                    self.assertEqual(state["zeroYieldStreak"], prior)
                    self.assertIsNone(state["lastYieldBytes"])
                    self.assertEqual(state["nextExpensiveProbeAfterMs"],
                                     now + 1000 * self.policy["baseCooldownSeconds"])
                update(state, now_ms=4000, yield_bytes=0, policy=self.policy)
                self.assertEqual(state["zeroYieldStreak"], min(prior + 1, 20))

    def test_incomplete_yield_deadline_is_consumed_by_native_planner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            free = self.module["physical_free_bytes"](root)
            self.assertGreater(free, 2)
            policy = dict(self.policy, hostStoragePath=directory,
                          hardFloorBytes=free // 2, softTriggerBytes=free * 2)
            signal = {"backend": "postgresql", "writerEpoch": "test", "jobsTotal": 2,
                      "activeReservations": 0, "heldReservations": 0,
                      "unfinishedTransitionAttempts": 0}
            state = {"registrySignal": signal, "samples": []}
            self.module["update_backoff"](state, now_ms=1000, yield_bytes=None, policy=policy)
            deadline = state["nextExpensiveProbeAfterMs"]
            plan = self.module["native_pressure_plan"]
            before = plan(now_ms=deadline - 1, policy=policy, registry=signal, state=state)["decision"]
            at = plan(now_ms=deadline, policy=policy, registry=signal, state=state)["decision"]
            self.assertFalse(before["action"])
            self.assertEqual((at["action"], at["reason"]), (True, "SOFT_PRESSURE_INCOMPLETE_RETRY"))

    def test_corrupted_backoff_streak_cannot_escape_bounded_integer_state(self):
        """A corrupt historical counter must not become a negative/float cooldown."""
        update = self.module["update_backoff"]
        for bad in (-10, True, 1.5, "10"):
            with self.subTest(value=bad):
                state = {"zeroYieldStreak": bad}
                update(state, now_ms=10_000, yield_bytes=0, policy=self.policy)
                self.assertEqual(state["zeroYieldStreak"], 1)
                self.assertIs(type(state["lastCooldownSeconds"]), int)
                self.assertIs(type(state["nextExpensiveProbeAfterMs"]), int)
                self.assertGreaterEqual(
                    state["nextExpensiveProbeAfterMs"], 10_000
                )

    def test_policy_integer_fields_fail_closed_on_coerced_json_values(self):
        """A disk-pressure safety threshold must never use a rounded or text value."""
        load = self.module["load_policy"]
        with tempfile.TemporaryDirectory() as temporary:
            policy_file = Path(temporary) / "policy.json"
            for bad in (1.9, 1.0, "21474836480", True):
                with self.subTest(value=bad):
                    candidate = dict(self.policy)
                    candidate["hardFloorBytes"] = bad
                    policy_file.write_text(json.dumps(candidate), encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, "hardFloorBytes.*positive integer"):
                        load(policy_file)

    def test_pg_readonly_commands_cannot_request_effects(self):
        parse = self.module["parse_args"]
        args = ["--env-file", "/tmp/pg.env", "--policy-file", "/tmp/policy.json",
                "--state-file", "/tmp/state.json"]
        self.assertEqual(parse(["observe-pg", *args]).command, "observe-pg")
        self.assertEqual(parse(["sample-pg", *args, "--lock-file", "/tmp/p.lock"]).command,
                         "sample-pg")
        with self.assertRaises(SystemExit):
            parse(["sample-pg", *args, "--lock-file", "/tmp/p.lock", "--apply"])
        with self.assertRaises(SystemExit):
            parse(["observe-pg", *args, "--apply"])

    def test_pg_observation_native_qualified_epoch_counts_and_no_effect(self):
        # Reuse the existing native release fixture's private socket-only PG
        # cluster and exact Runtime schema, not a production connection.
        from scripts.tests.test_pg_operator_release import NativePgReleaseOperator

        class ScratchPg(NativePgReleaseOperator):
            root = db = postgres = log = None

        self.addCleanup(ScratchPg.tearDownClass)
        ScratchPg.setUpClass()
        scratch = ScratchPg.root
        # A working legacy inspector may still be installed beside a retired
        # registry. Neither good PG data nor failed PG qualification may use it.
        marker = scratch / "legacy-inspected"
        inspector = scratch / "old-inspect"
        inspector.write_text("#!/bin/sh\ntouch " + str(marker) + "\nexit 0\n")
        inspector.chmod(0o700)
        self.enterContext(patch.dict(os.environ, {"ORDIVON_RUNTIME_INSPECT": str(inspector)}))
        base = scratch / "pressure.env"
        overlay = scratch / "pressure-overlay.env"
        base.write_text(
            f"ORDIVON_PG_DSN={ScratchPg.dsn}\nORDIVON_PG_SCHEMA=fresh\n"
            f"ORDIVON_PG_SOURCE_SHA256={'b' * 64}\n"
            f"ORDIVON_PG_STORE_ROOT={scratch}\n", encoding="utf-8",
        )
        # The base may be stale; later installed overlays are authoritative.
        overlay.write_text(f"ORDIVON_PG_SOURCE_SHA256={ScratchPg.source_sha}\n",
                           encoding="utf-8")
        policy = scratch / "pressure-policy.json"
        policy.write_text(json.dumps({**self.policy, "hostStoragePath": str(scratch)}),
                          encoding="utf-8")
        state = scratch / "pressure-state.json"
        command = [sys.executable, str(SCRIPT), "observe-pg",
                   "--env-file", str(base), "--env-overlay", str(overlay),
                   "--policy-file", str(policy), "--state-file", str(state)]

        def observe():
            result = subprocess.run(command, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(state.exists(), "observe-pg must not persist or actuate")
            return json.loads(result.stdout)["decision"]["registrySignal"]

        initial = observe()
        self.assertEqual(initial, {
            "backend": "postgresql", "writerEpoch": ScratchPg.epoch,
            "jobsTotal": 0, "activeReservations": 0, "heldReservations": 0,
            "unfinishedTransitionAttempts": 0, "unresolvedJobs": 0,
            "heldWorkspaceClaims": 0, "protectedJobs": 0,
        })
        for n, attempt_state, reservation_state, finished in (
            (1, "starting", "active", None),
            (2, "succeeded", "held_orphaned", 20),
        ):
            ScratchPg.db.execute(
                "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
                "operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,"
                "execution_plan_digest,created_at_ms,desired_state,current_attempt_id) "
                "VALUES(%s,'pressure-fixture',%s,'r','o','ws-pressure-fixture','{}','{}','p',"
                "10,'run',%s)", (f"j{n}", f"r{n}", f"a{n}"),
            )
            ScratchPg.db.execute(
                "INSERT INTO attempts(attempt_id,job_id,attempt_number,state,"
                "termination_intent,launch_token_digest,bundle_path,unit_name,created_at_ms,"
                "finished_at_ms) VALUES(%s,%s,1,%s,'natural','d','fixture',%s,10,%s)",
                (f"a{n}", f"j{n}", attempt_state, f"fixture{n}.service", finished),
            )
            ScratchPg.db.execute(
                "INSERT INTO concurrency_reservations(reservation_id,attempt_id,global_limit,"
                "state,acquired_at_ms,state_observed_at_ms) VALUES(%s,%s,1,%s,10,10)",
                (f"v{n}", f"a{n}", reservation_state),
            )
        # A queued Job and a claim without any Job must be visible globally,
        # even when neither has a concurrency reservation.
        ScratchPg.db.execute(
            "INSERT INTO jobs(job_id,principal,client_request_id,request_digest,"
            "operation_digest,workspace_id,workspace_snapshot_json,execution_plan_json,"
            "execution_plan_digest,created_at_ms,desired_state) "
            "VALUES('queued','other','queued-r','r','o','queued-ws','{}','{}','p',10,'run')"
        )
        for claim, standing in (("held", "held"), ("released", "released")):
            ScratchPg.db.execute(
                "INSERT INTO workspace_consumer_claims "
                "(claim_id,principal,client_request_id,store_root,workspace_id,run_ref,"
                "source_repo,source_revision,source_state_digest,state,created_at_ms,updated_at_ms) "
                "VALUES(%s,'other',%s,%s,'no-job','run','repo','rev','digest',%s,1,1)",
                (claim, claim, str(scratch), standing),
            )
        self.assertEqual(observe(), {
            **initial, "jobsTotal": 3, "activeReservations": 1, "heldReservations": 1,
            "unfinishedTransitionAttempts": 1, "unresolvedJobs": 3,
            "heldWorkspaceClaims": 1, "protectedJobs": 3,
        })
        ScratchPg.db.execute("UPDATE workspace_consumer_claims SET state='released' WHERE claim_id='held'")
        ScratchPg.db.execute("UPDATE jobs SET resolution='cancelled' WHERE job_id='queued'")
        settled = observe()
        self.assertEqual(settled["unresolvedJobs"], 2)
        self.assertEqual(settled["heldWorkspaceClaims"], 0)
        # A terminal label without a matching Attempt is still a protected root.
        self.assertEqual(settled["protectedJobs"], 3)
        # Persistent sampling uses only the installed PG carrier and never
        # imports another backend/carrier's previous pressure history.
        sample_state = scratch / "pg-sample.json"
        sample_state.write_text(json.dumps({
            "schemaVersion": 1,
            "registrySignal": {"backend": "sqlite"},
            "samples": [{"observedAtMs": 1, "freeBytes": 1}],
            "lastExpensiveProbeAtMs": 1,
        }), encoding="utf-8")
        sample = [sys.executable, str(SCRIPT), "sample-pg",
                  "--env-file", str(base), "--env-overlay", str(overlay),
                  "--policy-file", str(policy), "--state-file", str(sample_state),
                  "--lock-file", str(scratch / "pg-sample.lock")]
        def sample_once():
            result = subprocess.run(sample, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            saved = json.loads(sample_state.read_text())
            self.assertEqual(saved, output["state"])
            self.assertEqual(saved["registrySignal"]["storageCarrier"]["path"], str(scratch.resolve()))
            self.assertEqual(saved["lastFreeBytes"], output["decision"]["freeBytes"])
            self.assertNotIn("lastExpensiveProbeAtMs", saved)
            return saved
        first = sample_once()
        self.assertEqual(len(first["samples"]), 1)
        second = sample_once()
        self.assertEqual(len(second["samples"]), 2)
        wrong = scratch / "different-carrier"
        wrong.mkdir()
        policy.write_text(json.dumps({**self.policy, "hostStoragePath": str(wrong)}),
                          encoding="utf-8")
        wrong_carrier = subprocess.run(sample, capture_output=True, text=True, timeout=25)
        self.assertEqual(wrong_carrier.returncode, 1)
        self.assertEqual(json.loads(sample_state.read_text()), second)
        # Exercise the actual new CLI against the same private qualified PG.
        # Tiny fixture-only thresholds ensure no real reclaim is requested.
        policy.write_text(json.dumps({**self.policy, "hostStoragePath": str(scratch),
                                      "hardFloorBytes": 1, "softTriggerBytes": 2}),
                          encoding="utf-8")
        cycle_state = scratch / "cycle-state.json"
        cycle = [sys.executable, str(SCRIPT), "cycle-pg", "--env-file", str(base),
                 "--env-overlay", str(overlay), "--policy-file", str(policy),
                 "--state-file", str(cycle_state), "--lock-file", str(scratch / "cycle.lock"),
                 "--receipt-root", str(scratch / "cycle-receipts"),
                 "--reclaim-lock-file", str(scratch / "reclaim.lock"),
                 "--retention-policy-file", str(scratch / "unused-retention.json"),
                 "--source-repo", str(scratch / "unused-repo")]
        normal = subprocess.run(cycle, capture_output=True, text=True, timeout=25)
        self.assertEqual(normal.returncode, 0, normal.stderr)
        normal_result = json.loads(normal.stdout)
        self.assertEqual(normal_result["status"], "completed")
        self.assertIsNone(normal_result["action"])
        self.assertFalse((scratch / "cycle-receipts").exists())
        cycle_saved = json.loads(cycle_state.read_text())
        self.assertEqual(cycle_saved["registrySignal"]["storageCarrier"]["path"], str(scratch.resolve()))
        policy.write_text(json.dumps({**self.policy, "hostStoragePath": str(wrong)}),
                          encoding="utf-8")
        bad_cycle = subprocess.run(cycle, capture_output=True, text=True, timeout=25)
        self.assertEqual(bad_cycle.returncode, 1)
        self.assertEqual(json.loads(cycle_state.read_text()), cycle_saved)
        policy.write_text(json.dumps({**self.policy, "hostStoragePath": str(scratch)}),
                          encoding="utf-8")
        # A stale base source and a mismatched physical epoch both fail closed.
        stale = subprocess.run(command[:5] + command[7:],
                               capture_output=True, text=True, timeout=25)
        self.assertEqual(stale.returncode, 1)
        self.assertIn("qualified PostgreSQL pressure observation unavailable", stale.stderr)
        ScratchPg.db.execute("UPDATE _stage_control SET source_sha256=%s WHERE id='epoch'",
                             ("c" * 64,))
        invalid = subprocess.run(command, capture_output=True, text=True, timeout=25)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("qualified PostgreSQL pressure observation unavailable", invalid.stderr)
        self.assertNotIn(ScratchPg.dsn, invalid.stderr)
        self.assertFalse(state.exists())
        invalid_sample = subprocess.run(sample, capture_output=True, text=True, timeout=25)
        self.assertEqual(invalid_sample.returncode, 1)
        self.assertEqual(json.loads(sample_state.read_text()), second)
        invalid_cycle = subprocess.run(cycle, capture_output=True, text=True, timeout=25)
        self.assertEqual(invalid_cycle.returncode, 1)
        self.assertEqual(json.loads(cycle_state.read_text()), cycle_saved)
        self.assertFalse((scratch / "cycle-receipts").exists())
        self.assertFalse(marker.exists(), "PG must not fall back to the legacy inspector")

    def test_pg_cycle_uses_only_certified_native_reclaim_and_records_partial(self):
        cycle = self.module["cycle_pg"]
        for mode in ("busy", "legacy", "false", "qualified"):
            with self.subTest(mode=mode):
                calls = []
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    policy = dict(self.policy, hostStoragePath=str(root))
                    signal = {"backend": "postgresql", "writerEpoch": "a" * 64,
                              "storageCarrier": {"path": str(root), "device": root.stat().st_dev,
                                                 "inode": root.stat().st_ino}}
                    args = SimpleNamespace(lock_file=root / "pressure.lock", env_file=root / "pg.env",
                        env_overlay=[root / "overlay.env"], state_file=root / "state.json",
                        receipt_root=root / "receipts", reclaim_lock_file=root / "reclaim.lock",
                        retention_policy_file=root / "retention.json", source_repo=[root / "remote"],
                        local_source_repo=[root / "local"])
                    def sample(_args):
                        return {"observedAtMs": 10_000, "policy": policy,
                                "decision": {"action": True, "freeBytes": 1, "registrySignal": signal},
                                "state": {"registrySignal": signal, "samples": []}}
                    def run(command, accepted):
                        calls.append(command)
                        self.assertIn("ordivon-runtime-pg-reclaim", command[1])
                        self.assertIn("--require-owner-disposition", command)
                        self.assertIn("--native-age24", command)
                        self.assertEqual(command[command.index("--min-age-hours") + 1], "24")
                        self.assertIn("--apply", command)
                        self.assertNotIn("--force", command)
                        self.assertNotIn("--database", command)
                        self.assertEqual(command[command.index("--env-overlay") + 1], str(args.env_overlay[0]))
                        report = {
                            "kind": "ordivon.pg-native-workspace-reclaim", "applied": True,
                            "requireOwnerDisposition": True, "nativeAge24": True,
                            "receipt": str(root / "native.json"),
                            "errors": [], "closed": ["fixture"]}
                        if len(calls) == 2:
                            if mode == "busy":
                                return {"status": "already_running"}
                            if mode == "legacy":
                                report.pop("nativeAge24")
                            if mode == "false":
                                report["nativeAge24"] = False
                        return report
                    with patch.dict(cycle.__globals__, {"observe": sample,
                            "pg_registry_signal": lambda *a, **k: signal,
                            "operator_program": lambda name: root / name,
                            "physical_free_bytes": lambda _path: 2,
                            "run_json": run}):
                        result = cycle(args)
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(result["status"], "completed" if mode == "qualified" else "partial")
                    self.assertEqual(result["action"]["reclaim"][0]["closed"], ["fixture"])
                    saved = json.loads(args.state_file.read_text())
                    qualified = mode == "qualified"
                    self.assertEqual(saved["lastYieldBytes"], 1 if qualified else None)
                    self.assertEqual(saved["zeroYieldStreak"], 1 if qualified else 0)
                    self.assertEqual(saved["lastCooldownSeconds"],
                                     (2 if qualified else 1) * policy["baseCooldownSeconds"])
                    self.assertEqual(result["action"]["observedFreeDeltaBytes"], 1)
                    self.assertEqual(json.loads((Path(result["receipt"]) / "result.json").read_text()), result)

    def test_pg_cycle_no_action_and_epoch_drift_never_reclaim(self):
        cycle = self.module["cycle_pg"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            signal = {"backend": "postgresql", "writerEpoch": "a" * 64,
                      "storageCarrier": {"path": str(root), "device": root.stat().st_dev,
                                         "inode": root.stat().st_ino}}
            args = SimpleNamespace(lock_file=root / "lock", env_file=root / "env", env_overlay=[],
                state_file=root / "state", receipt_root=root / "receipts", reclaim_lock_file=root / "gc.lock",
                retention_policy_file=root / "retention", source_repo=[root / "remote"], local_source_repo=[])
            for requested in (False, True):
                with self.subTest(requested=requested), patch.dict(cycle.__globals__, {
                    "observe": lambda _args: {"observedAtMs": 10_000, "policy": dict(self.policy, hostStoragePath=str(root)),
                        "decision": {"action": requested, "freeBytes": 1, "registrySignal": signal}, "state": {}},
                    "pg_registry_signal": lambda *a, **k: {**signal, "writerEpoch": "b" * 64},
                    "run_json": lambda *a, **k: self.fail("unqualified reclamation"),
                }):
                    result = cycle(args)
                    self.assertEqual(result["status"], "partial" if requested else "completed")

    def test_systemd_timer_samples_often_but_service_calls_only_controller(self):
        service = SERVICE.read_text(encoding="utf-8")
        timer = TIMER.read_text(encoding="utf-8")
        self.assertIn("ordivon-runtime-pressure-control cycle-pg", service)
        self.assertNotIn("--database", service)
        self.assertIn("PYTHONPATH=/usr/local/libexec/ordivon/pg-release-operator", service)
        self.assertIn("PYTHONDONTWRITEBYTECODE=1", service)
        self.assertIn("--reclaim-lock-file /run/ordivon-runtime-pg-reclaim.lock", service)
        self.assertEqual(self.policy["hostStoragePath"], "/var/lib/ordivon/pg-candidate")
        self.assertNotIn("ordivon-runtime-reclaim apply", service)
        self.assertNotIn("ordivon-runtime-cache prune", service)
        self.assertIn("OnActiveSec=5min", timer)
        self.assertIn("OnUnitInactiveSec=5min", timer)


if __name__ == "__main__":
    unittest.main()
