from __future__ import annotations
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


class BrowserlessPodmanDeploymentTests(unittest.TestCase):
    def binding(self):
        return {
            "kind": "network-v2",
            "name": "browserless-prod",
            "namespace": "nv2-browserless-prod",
            "generationDigest": "sha256:" + "3" * 64,
            "serviceUnit": "network-v2-browserless.target",
            "receiptPath": "/receipt",
        }

    def _contract(self, path, receipt):
        path.write_text(
            '[agent_automation.browserless_network]\nkind="network-v2"\nname="browserless-prod"\nnamespace="nv2-browserless-prod"\nservice_unit="network-v2-browserless.target"\nreceipt="%s"\n'
            % receipt
        )

    def test_quadlet_consumes_network_v2_authority(self):
        text = (ROOT / "containers/ordivon-browserless@.container").read_text()
        self.assertIn("ghcr.io/browserless/chromium@sha256:b1ba7b054af2891a8199f884d4bd249cf8c3bd2fa8a97b339077e40f92803ba8", text)
        self.assertIn("Environment=TZ=Asia/Shanghai", text)
        self.assertIn("Network=ns:/run/netns/@NETWORK_NAMESPACE@", text)
        self.assertIn("BindsTo=@NETWORK_AUTHORITY_SERVICE@", text)
        self.assertNotIn("@SURFPATH_NAMESPACE@", text)
        self.assertNotIn("@EXTERIOR_ANCHOR_SERVICE@", text)
        self.assertIn("Secret=ordivon-browserless-token,type=env,target=TOKEN", text)
        self.assertIn("Volume=/var/lib/ordivon/browserless/%i:/data:U", text)
        self.assertIn("Environment=DISPLAY=:1%i", text)
        self.assertIn("Requires=ordivon-browserless-display@%i.service", text)
        self.assertIn("Pull=never", text)
        self.assertNotIn("docker", text.lower())

    def test_contract_declares_only_network_v2_browserless_authority(self):
        import tomllib

        contract = tomllib.loads((ROOT / "config/agent-automation.toml").read_text())
        cfg = contract["agent_automation"]["browserless_network"]
        self.assertEqual(cfg["kind"], "network-v2")
        self.assertEqual(cfg["name"], "browserless-prod")
        self.assertEqual(cfg["namespace"], "nv2-browserless-prod")
        self.assertEqual(cfg["service_unit"], "network-v2-browserless.target")
        self.assertEqual(
            cfg["receipt"], "/var/lib/network-v2/browserless-cutover/production-cutover.json"
        )
        self.assertNotIn("browserless_anchor_recovery", contract["agent_automation"])

    def test_network_v2_resolution_requires_graduated_receipt_namespace_and_service(self):
        import browserless_podman_deploy as deploy

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            netns = root / "netns"
            netns.mkdir()
            (netns / "nv2-browserless-prod").touch()
            receipt = root / "receipt.json"
            receipt.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "standing": "PRODUCTION_CUTOVER_PASS",
                        "generationDigest": "sha256:" + "2" * 64,
                    }
                )
            )
            contract = root / "contract.toml"
            self._contract(contract, receipt)
            active = mock.Mock(returncode=0, stdout=b"active\n", stderr=b"")
            with mock.patch.object(deploy, "run", return_value=active):
                binding = deploy.resolve_network_binding(contract, netns_root=netns)
            self.assertEqual(binding["kind"], "network-v2")
            self.assertEqual(binding["namespace"], "nv2-browserless-prod")
            self.assertEqual(binding["generationDigest"], "sha256:" + "2" * 64)
            bad = json.loads(receipt.read_text())
            bad["standing"] = "HOLD"
            receipt.write_text(json.dumps(bad))
            with self.assertRaisesRegex(RuntimeError, "not graduated"):
                deploy.resolve_network_binding(contract, netns_root=netns, check_service=False)

    def test_network_v2_resolution_rejects_missing_namespace(self):
        import browserless_podman_deploy as deploy

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            netns = root / "netns"
            netns.mkdir()
            receipt = root / "receipt.json"
            receipt.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "standing": "PRODUCTION_CUTOVER_PASS",
                        "generationDigest": "sha256:" + "2" * 64,
                    }
                )
            )
            contract = root / "contract.toml"
            self._contract(contract, receipt)
            with self.assertRaisesRegex(RuntimeError, "namespace is absent"):
                deploy.resolve_network_binding(contract, netns_root=netns, check_service=False)

    def test_rendered_config_and_units_bind_network_v2(self):
        import browserless_podman_deploy as deploy

        binding = self.binding()
        q = deploy.render_quadlet(binding)
        o = deploy.render_operator_proxy(binding)
        c = deploy.render_config(binding)
        self.assertIn("Network=ns:/run/netns/nv2-browserless-prod", q)
        self.assertIn("BindsTo=network-v2-browserless.target", q)
        self.assertIn("ip netns exec nv2-browserless-prod", o)
        self.assertIn("BindsTo=network-v2-browserless.target", o)
        self.assertEqual(
            c["browserNetworkAuthority"],
            {k: binding[k] for k in ("kind", "name", "generationDigest", "serviceUnit")},
        )
        self.assertTrue(
            all(
                x["networkNamespace"] == "nv2-browserless-prod"
                for x in c["browserSubstrate"]["endpoints"]
            )
        )
        b = deploy.render_browser_use_config(binding, browser_use_executable="/bin/true")
        self.assertEqual(
            [x["id"] for x in b["browserSubstrate"]["endpoints"]], ["browser-agent-22"]
        )
        self.assertTrue(
            all(
                x["networkNamespace"] == "nv2-browserless-prod"
                for x in b["browserSubstrate"]["endpoints"]
            )
        )
        self.assertTrue(
            set(x["id"] for x in c["browserSubstrate"]["endpoints"]).isdisjoint(
                x["id"] for x in b["browserSubstrate"]["endpoints"]
            )
        )

    def test_runtime_config_prefers_immutable_production_source_when_present(self):
        import browserless_podman_deploy as deploy

        with mock.patch.dict(
            deploy.os.environ,
            {
                "ORDIVON_AGENT_AUTOMATION_SOURCE_ROOT": "/opt/ordivon/agent-automation/releases/exact"
            },
        ):
            value = deploy.render_config(self.binding())
        for key in (
            "browserlessSubmitScript",
            "browserlessReconcileScript",
            "browserlessTurnScript",
            "browserlessPreflightScript",
            "browserlessHumanResumeScript",
            "temporalLaunchScript",
        ):
            self.assertTrue(
                value[key].startswith("/opt/ordivon/agent-automation/releases/exact/"), key
            )

    def test_source_tree_has_no_legacy_browserless_network_recovery_owners(self):
        for rel in (
            "scripts/browserless_anchor_recover.py",
            "scripts/browserless_netns_reconcile.py",
            "systemd/ordivon-browserless-anchor-recover.path",
            "systemd/ordivon-browserless-anchor-recover.service",
            "systemd/ordivon-browserless-netns-reconcile.path",
            "systemd/ordivon-browserless-netns-reconcile.service",
            "systemd/ordivon-exterior-anchor-chatgpt-browserless-r1.service",
        ):
            self.assertFalse((ROOT / rel).exists(), rel)
        source = (ROOT / "scripts/browserless_podman_deploy.py").read_text()
        self.assertNotIn("chatgpt-browserless-r1", source)
        self.assertNotIn("browserless-anchor-recover", source)
        self.assertNotIn("browserless-netns-reconcile", source)

    def test_websockify_resolution_consumes_stable_v2_equipment_binding_carrier(self):
        import browserless_podman_deploy as deploy

        completed = __import__("subprocess").CompletedProcess(
            [],
            0,
            stdout=json.dumps(
                {
                    "state": "AVAILABLE",
                    "equipmentId": deploy.WEBSOCKIFY_EQUIPMENT_ID,
                    "executionTarget": "local_linux",
                    "executable": "/opt/ordivon/external/websockify/0.13.0/bin/websockify",
                    "executableDigest": "sha256:" + "1" * 64,
                    "bindingDigest": "sha256:" + "2" * 64,
                }
            ).encode(),
            stderr=b"",
        )
        with mock.patch.object(deploy, "run", return_value=completed) as run:
            binding = deploy.resolve_websockify_binding(Path("/root/tools/bin/equipment-binding"))
        run.assert_called_once_with(
            [
                "/root/tools/bin/equipment-binding",
                "managed",
                "--equipment-id",
                deploy.WEBSOCKIFY_EQUIPMENT_ID,
            ],
            check=False,
        )
        self.assertEqual(binding["equipmentId"], deploy.WEBSOCKIFY_EQUIPMENT_ID)

    def test_human_transport_materialization_consumes_managed_equipment_binding(self):
        import browserless_podman_deploy as deploy

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            nv = root / "novnc"
            ws = root / "websockify"
            nv.mkdir()
            (ws / "bin").mkdir(parents=True)
            (nv / ".ordivon-source-sha256").write_text(deploy.NOVNC_SOURCE_SHA256)
            (nv / "vnc.html").write_text("x")
            (ws / ".ordivon-source-sha256").write_text(deploy.WEBSOCKIFY_SOURCE_SHA256)
            launcher = ws / "bin/websockify"
            launcher.write_bytes(b"launcher")
            fake = {
                "state": "AVAILABLE",
                "equipmentId": deploy.WEBSOCKIFY_EQUIPMENT_ID,
                "executionTarget": "local_linux",
                "executable": str(launcher),
                "executableDigest": "sha256:" + "1" * 64,
                "bindingDigest": "sha256:" + "2" * 64,
            }
            with (
                mock.patch.object(deploy, "NOVNC_ROOT", nv),
                mock.patch.object(deploy, "WEBSOCKIFY_ROOT", ws),
            ):
                value = deploy.human_transport_materialization(fake)
            self.assertTrue(value["current"])
            self.assertEqual(value["websockifyExecutable"], str(launcher))

    def test_human_interaction_units_use_authenticated_loopback_mature_substrate(self):
        display = (ROOT / "systemd/ordivon-browserless-display@.service").read_text()
        vnc = (ROOT / "systemd/ordivon-browserless-human-vnc@.service").read_text()
        import browserless_podman_deploy as deploy

        self.assertIn("-nolisten tcp", display)
        self.assertNotIn("-ac", display)
        self.assertIn("-listen 127.0.0.1", vnc)
        rendered = deploy.render_human_web_unit(
            {"executable": "/managed/websockify", "executionTarget": "local_linux"}
        )
        self.assertIn("/managed/websockify", rendered)
        self.assertNotIn(deploy.WEBSOCKIFY_EXECUTABLE_TOKEN, rendered)
        self.assertIn("127.0.0.1:160%i", rendered)

    def test_systemd_mask_observation_preserves_operator_policy(self):
        import browserless_podman_deploy as deploy

        masked = subprocess.CompletedProcess([], 1, stdout=b"masked\n", stderr=b"")
        disabled = subprocess.CompletedProcess([], 1, stdout=b"disabled\n", stderr=b"")
        with mock.patch.object(deploy, "run", side_effect=[masked, disabled]):
            self.assertTrue(deploy.systemd_unit_is_masked("example@21.service"))
            self.assertFalse(deploy.systemd_unit_is_masked("example@22.service"))

    def test_general_browser_lane_is_cold_on_demand(self):
        import browserless_podman_deploy as deploy

        target = (ROOT / "systemd/ordivon-browser-agent.target").read_text()
        self.assertIn("Requires=ordivon-browserless@22.service", target)
        self.assertIn("Requires=ordivon-browserless-operator-proxy@22.service", target)
        self.assertNotIn("WantedBy=multi-user.target", target)

        source = (ROOT / "scripts/browserless_podman_deploy.py").read_text()
        self.assertIn("BROWSER_AGENT_TARGET_DEST", source)
        self.assertNotIn('enable", "--now", "ordivon-browser-agent.target"', source)
        self.assertIn('disable", "--now", "ordivon-browser-agent.target"', source)
        self.assertNotIn('enable", "--now", *[f"ordivon-browserless@{instance}.service"', source)
        self.assertIn('"serviceUnit": f"ordivon-browserless@{instance}.service"', source)
        self.assertIn('"activationUnit": "ordivon-browser-agent.target"', source)
        self.assertIn('"idleStopUnits": [', source)
        self.assertIn('"browserlessIdleTtlSeconds": 900', source)
        self.assertIn('ordivon-browserless-idle-reaper.timer', source)

        browser = deploy.render_browser_use_config(self.binding(), browser_use_executable="/bin/true")
        endpoint = browser["browserSubstrate"]["endpoints"][0]
        self.assertEqual(endpoint["id"], "browser-agent-22")
        self.assertEqual(endpoint["activationUnit"], "ordivon-browser-agent.target")
        self.assertEqual(
            endpoint["idleStopUnits"],
            [
                "ordivon-browser-agent.target",
                "ordivon-browserless@22.service",
                "ordivon-browserless-operator-proxy@22.service",
            ],
        )

    def _apply_without_host_effects(self, deploy, directory):
        destinations = {
            name: directory / name
            for name in (
                "DISPLAY_DEST", "IDLE_REAPER_DEST", "IDLE_REAPER_TIMER_DEST",
                "HUMAN_VNC_DEST", "BROWSER_AGENT_TARGET_DEST",
                "HUMAN_WEB_DEST",
            )
        }
        original_is_file = Path.is_file
        commands = []

        def run_command(argv, **kwargs):
            commands.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

        # Keep the file/symlink transition real; isolate all external host mutations.
        with (
            mock.patch.multiple(deploy, **destinations),
            mock.patch.object(Path, "is_file", lambda p: p == Path("/usr/bin/podman") or original_is_file(p)),
            mock.patch.object(deploy, "resolve_network_binding", return_value=self.binding()),
            mock.patch.object(deploy, "prepare"),
            mock.patch.object(deploy, "token", return_value=b"fixture"),
            mock.patch.object(deploy, "human_transport_materialization", return_value={"current": True}),
            mock.patch.object(deploy, "refresh_network_binding"),
            mock.patch.object(deploy, "secret_exists", return_value=True),
            mock.patch.object(deploy, "render_human_web_unit", return_value="[Unit]\n"),
            mock.patch.object(deploy, "run", side_effect=run_command),
            mock.patch.object(deploy, "plan", return_value={}),
        ):
            deploy.apply()
        return commands

    def test_apply_retires_only_legacy_warm_alias_and_never_starts_carrier(self):
        import browserless_podman_deploy as deploy

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            template = root / "ordivon-browserless@.container"
            template.write_text("[Container]\nImage=example\n")
            instance = root / "ordivon-browserless@11.container"
            instance.symlink_to(template.name)
            unrelated = root / "ordivon-browserless@12.container"
            unrelated.symlink_to(template.name)

            with mock.patch.object(deploy, "QUADLET_DEST", template):
                first = self._apply_without_host_effects(deploy, root)
                second = self._apply_without_host_effects(deploy, root)

            self.assertFalse(instance.is_symlink())
            self.assertTrue(unrelated.is_symlink())
            self.assertTrue(template.is_file())
            self.assertFalse(any(cmd[:2] == ["/usr/bin/systemctl", "start"] for cmd in first + second))

    def test_apply_refuses_to_replace_an_independent_legacy_named_unit(self):
        import browserless_podman_deploy as deploy
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            template = root / "ordivon-browserless@.container"
            template.write_text("[Container]\nImage=example\n")
            instance = root / "ordivon-browserless@11.container"
            instance.write_text("independent unit")
            with mock.patch.object(deploy, "QUADLET_DEST", template):
                with self.assertRaises(RuntimeError):
                    self._apply_without_host_effects(deploy, root)
            self.assertEqual(instance.read_text(), "independent unit")

    def test_agent_birth_config_projects_verified_cloudflare_handoff_origins(self):
        import browserless_podman_deploy as deploy

        cfg = deploy.render_config(self.binding())
        self.assertEqual(
            cfg["browserlessHumanPublicOrigins"],
            {
                "chatgpt-carrier-11": "https://handoff-11.ordivon.com",
                "chatgpt-carrier-12": "https://handoff-12.ordivon.com",
                "chatgpt-carrier-13": "https://handoff-13.ordivon.com",
            },
        )

    def test_carrier_config_defaults_to_no_warm_endpoints(self):
        import browserless_podman_deploy as deploy

        cfg = deploy.render_config(self.binding())
        self.assertEqual(cfg["browserlessWarmEndpointIds"], [])

    def test_browserless_executes_podman_without_docker_execution_path(self):
        source = (ROOT / "scripts/browserless_podman_deploy.py").read_text()
        self.assertIn("/usr/bin/podman", source)
        self.assertNotIn("/usr/bin/docker", source)
        self.assertNotIn("/usr/bin/containerd", source)


if __name__ == "__main__":
    unittest.main()
