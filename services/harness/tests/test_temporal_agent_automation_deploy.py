from __future__ import annotations
import ast
import sys
from unittest.mock import patch
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TemporalDeployTests(unittest.TestCase):
    def test_incompatible_live_worker_never_receives_in_place_pip_install(self):
        # Failure injection: live Worker still imports old MCP, update wants
        # 2.3.0. Mutating its venv while it polls the queue is unsafe.
        sys.path.insert(0, str(ROOT / "scripts"))
        import temporal_agent_automation_deploy as deploy

        current = {
            "worker": {"active": True},
            "runtimeVersionsExact": False,
            "temporalBinaryValid": True,
            "temporalSdkPresent": True,
        }
        with patch.object(deploy, "plan", return_value=current), patch.object(
            deploy, "provision_runtime_dependencies"
        ) as provision:
            with self.assertRaisesRegex(RuntimeError, "active.*worker|quiescent"):
                deploy.apply()
            provision.assert_not_called()

    def test_staged_exact_dependencies_do_not_authorize_restarting_old_live_worker(self):
        import tempfile
        from scripts import temporal_agent_automation_deploy as deploy
        current = {
            "worker": {"active": True, "installed": True,
                       "runtimeBinding": {"kind": "mismatch"}},
            "runtimeVersionsExact": True,
            "temporalBinaryValid": True,
            "temporalSdkPresent": True,
            "browserlessConfigPresent": True,
            "admissionAddress": deploy.PRODUCTION_ADDRESS,
            "productionCluster": {"healthy": True},
            "serverActive": True,
        }
        after = {**current, "worker": {"active": True, "installed": True,
                                      "runtimeBinding": {"kind": "bound"}}}
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(deploy, "SYSTEMD", Path(temp)),
            patch.object(deploy, "plan", side_effect=[current, after]),
            patch.object(deploy, "provision_runtime_dependencies") as provision,
            patch.object(deploy.subprocess, "run") as invoke,
        ):
            with self.assertRaisesRegex(RuntimeError, "active.*worker|quiescent"):
                deploy.apply()
            provision.assert_not_called()
            invoke.assert_not_called()
            self.assertFalse((Path(temp) / deploy.WORKER).exists())

    def test_worker_packages_derive_exclusively_from_qualified_freeze(self):
        import tempfile
        sys.path.insert(0, str(ROOT / "scripts"))
        import temporal_agent_automation_deploy as deploy

        expected = deploy.expected_runtime_versions()
        declared = dict(
            line.strip().split("==", 1)
            for line in deploy.REQUIREMENTS.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
        self.assertEqual({name: expected[name] for name in deploy.RUNTIME_PACKAGES}, declared)
        self.assertEqual(expected["pythonVersion"], "3.15.1")
        self.assertEqual(expected["sqliteVersion"], "3.54.0")
        with tempfile.TemporaryDirectory() as tmp:
            freeze = Path(tmp) / "temporal-requirements.txt"
            freeze.write_text(
                "temporalio==1.35.0\nrfc8785==0.1.4\nmcp==2.3.0\nhttpx2==2.16.0\npsycopg==3.3.6\n"
            )
            with patch.object(deploy, "REQUIREMENTS", freeze):
                self.assertEqual(deploy.expected_runtime_versions()["temporalio"], "1.35.0")
                for invalid in (
                    "temporalio>=1.35.0\nrfc8785==0.1.4\nmcp==2.3.0\nhttpx2==2.16.0\npsycopg==3.3.6\n",
                    "temporalio==1.35.0\nmcp==2.3.0\nmcp==2.3.1\nhttpx2==2.16.0\npsycopg==3.3.6\n",
                    "temporalio==1.35.0\nrfc8785==0.1.4\nmcp==2.3.0\nunknown==1\n",
                ):
                    freeze.write_text(invalid)
                    with self.assertRaises(RuntimeError):
                        deploy.expected_runtime_versions()

    def test_production_plan_observes_one_runtime_version_snapshot(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import temporal_agent_automation_deploy as deploy

        observed = deploy.expected_runtime_versions()
        with patch.object(deploy, "runtime_versions", return_value=observed) as read, patch.object(
            deploy, "active", return_value=False
        ), patch.object(deploy, "cluster_health", return_value=False):
            plan = deploy.plan()
        read.assert_called_once_with()
        self.assertEqual(plan["runtimeVersions"], observed)
        self.assertTrue(plan["runtimeVersionsExact"])
    def test_provisioning_requires_both_version_drift_and_quiescence(self):
        import tempfile
        from unittest.mock import Mock

        sys.path.insert(0, str(ROOT / "scripts"))
        import temporal_agent_automation_deploy as deploy

        # Existing incompatible active-worker rejection covers the fourth case.
        for active, versions_exact, expected_installs in (
            (False, False, 1),
            (False, True, 0),
            (True, True, 0),
        ):
            with self.subTest(active=active, versions_exact=versions_exact):
                current = {
                    "worker": {"active": active, "installed": True,
                               "runtimeBinding": {"kind": "bound"}},
                    "runtimeVersionsExact": versions_exact,
                    "temporalBinaryValid": True,
                    "temporalSdkPresent": True,
                    "browserlessConfigPresent": True,
                    "admissionAddress": deploy.PRODUCTION_ADDRESS,
                    "productionCluster": {"healthy": True},
                    "serverActive": True,
                }
                exact = {**current, "runtimeVersionsExact": True, "worker": {"active": True, "installed": True,
                                                      "runtimeBinding": {"kind": "bound"}}}
                observations = [current, exact, exact] if not versions_exact else [current, exact]
                with (
                    tempfile.TemporaryDirectory() as temp,
                    patch.object(deploy, "plan", side_effect=observations),
                    patch.object(deploy, "SYSTEMD", Path(temp)),
                    patch.object(deploy, "provision_runtime_dependencies") as provision,
                    patch.object(deploy.subprocess, "run", return_value=Mock(returncode=0)),
                ):
                    self.assertEqual(deploy.apply(), exact)
                    self.assertEqual(provision.call_count, expected_installs)

    def test_canonical_worker_targets_production_cluster(self):
        text = (ROOT / "systemd/ordivon-agent-temporal-worker.service").read_text()
        self.assertIn("Production Temporal worker", text)
        from scripts import temporal_agent_automation_deploy as deploy
        self.assertIn("ExecStart=" + str(deploy.VENV_PY) + " ", text)
        self.assertIn("agent-automation-browserless.json", text)
        self.assertIn("--address 127.0.0.1:17233", text)
        self.assertIn("Requires=temporal.service", text)
        self.assertNotIn("--address 127.0.0.1:7233", text)
        self.assertNotIn("Xvfb", text)
        self.assertNotIn("chromium", text.lower())

    def test_transitional_worker_and_dev_server_units_are_removed(self):
        self.assertFalse((ROOT / "systemd/ordivon-agent-temporal-worker-green.service").exists())
        self.assertFalse((ROOT / "systemd/ordivon-temporal-agent-dev.service").exists())

    def test_deployer_owns_one_production_worker(self):
        text = (ROOT / "scripts/temporal_agent_automation_deploy.py").read_text()
        tree = ast.parse(text)
        constants = {}
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Constant)
            ):
                constants[node.targets[0].id] = node.value.value
        self.assertEqual(constants.get("PRODUCTION_ADDRESS"), "127.0.0.1:17233")
        self.assertEqual(constants.get("WORKER"), "ordivon-agent-temporal-worker.service")
        self.assertEqual(constants.get("PRODUCTION_SERVER"), "temporal.service")
        self.assertNotIn("BLUE_", text)
        self.assertNotIn("GREEN_", text)
        self.assertNotIn("127.0.0.1:7233", text)
        self.assertIn('"pip", "install", "--python"', text)
        self.assertIn("agent-automation-temporal-requirements.txt", text)


if __name__ == "__main__":
    unittest.main()
