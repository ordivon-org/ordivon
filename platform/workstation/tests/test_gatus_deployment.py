from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "observability/gatus/config.yaml"
UNIT = ROOT / "observability/gatus/ordivon-gatus.service"
DEPLOY = ROOT / "scripts/deploy-gatus"


class GatusDeploymentTests(unittest.TestCase):
    def test_operations_owns_config_unit_and_deploy_paths(self) -> None:
        deploy = DEPLOY.read_text()
        self.assertIn('$ROOT/observability/gatus/config.yaml', deploy)
        self.assertIn('$ROOT/observability/gatus/ordivon-gatus.service', deploy)
        self.assertNotIn('/root/workstation-lab', deploy)

    def test_reviewed_binary_identity_is_preserved(self) -> None:
        text = DEPLOY.read_text()
        self.assertIn('GATUS_EXPECTED_VERSION="${GATUS_EXPECTED_VERSION:-5.36.0}"', text)
        self.assertIn('99c60412a77edd1dd887e68a49754d4ba9e06a48e1812e32fde155fd092815f6', text)
        self.assertIn('github.com/TwiN/gatus/v5', text)
        self.assertIn('sha256:c5f210d095fa78e6efaa20ffeb14803f2ba4f10615e16a6d12087697149617f0', text)
        self.assertIn('ed1107b41a30e22047eecfb6dbc3be5e39829d5a', text)
        self.assertNotIn('curl ', text.split('== 1. 安装二进制 ==')[0])

    def test_default_deploy_preserves_cold_on_demand_lifecycle(self) -> None:
        text = DEPLOY.read_text()
        self.assertIn("--activate", text)
        self.assertIn("systemctl disable --now ordivon-gatus.service", text)
        self.assertIn("systemctl start ordivon-gatus.service", text)
        self.assertNotIn("systemctl enable ordivon-gatus.service", text)

    def test_service_remains_loopback_only_and_hardened(self) -> None:
        text = UNIT.read_text()
        self.assertIn('Environment=GATUS_ADDRESS=127.0.0.1', text)
        self.assertIn('Environment=GATUS_PORT=8080', text)
        self.assertIn('NoNewPrivileges=true', text)
        self.assertIn('ProtectSystem=strict', text)

    def test_transport_health_does_not_keep_legacy_or_duplicate_proxy_canaries(self) -> None:
        endpoints = yaml.safe_load(CONFIG.read_text())["endpoints"]
        retired = {f"http://127.0.0.1:{port}" for port in (19081, 19082, 19283, 19284)}
        for endpoint in endpoints:
            self.assertNotIn(endpoint.get("client", {}).get("proxy-url"), retired)
            self.assertNotIn(endpoint.get("group"), {"network-direct-profile", "network-v2-production-authority"})

    def test_proxy_oracle_distinguishes_config_semantics_from_spelling(self) -> None:
        original = CONFIG.read_text()
        with tempfile.TemporaryDirectory() as folder:
            fixture = Path(folder) / "config.yaml"
            with patch(f"{__name__}.CONFIG", fixture):
                # Comments do not create active endpoints.
                fixture.write_text(original + '\n# proxy-url: "http://127.0.0.1:19081"\n# network-direct-profile\n')
                self.test_transport_health_does_not_keep_legacy_or_duplicate_proxy_canaries()
                for port in (19081, 19082, 19283, 19284):
                    for quote in ("'", ""):
                        with self.subTest(port=port, quote=quote):
                            fixture.write_text(original + f"\n    client:\n      proxy-url: {quote}http://127.0.0.1:{port}{quote}\n")
                            with self.assertRaises(AssertionError):
                                self.test_transport_health_does_not_keep_legacy_or_duplicate_proxy_canaries()


if __name__ == '__main__':
    unittest.main()
