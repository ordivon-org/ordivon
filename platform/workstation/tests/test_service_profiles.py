import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ServiceProfileTests(unittest.TestCase):
    def test_heavy_observability_profile_is_opt_in_and_groups_expensive_services(self) -> None:
        target = (ROOT / "systemd/ordivon-observability-heavy.target").read_text()
        self.assertIn("Wants=netdata.service loki.service vector.service ordivon-grafana.service", target)
        self.assertNotIn("WantedBy=multi-user.target", target)

        for service in ("netdata", "loki", "vector"):
            dropin = (
                ROOT
                / f"systemd/service-profiles/{service}.service.d/20-ordivon-observability-heavy.conf"
            ).read_text()
            self.assertIn("PartOf=ordivon-observability-heavy.target", dropin)

    def test_grafana_is_profile_owned_not_boot_owned(self) -> None:
        quadlet = (ROOT / "grafana/ordivon-grafana.container").read_text()
        self.assertIn("PartOf=ordivon-observability-heavy.target", quadlet)
        self.assertNotIn("WantedBy=multi-user.target", quadlet)

    def test_profile_desired_state_keeps_heavy_services_cold_and_docker_socket_ready(self) -> None:
        playbook = (ROOT / "ansible/workstation-service-profiles.yml").read_text()
        self.assertIn("ordivon-observability-heavy.target", playbook)
        self.assertIn("docker.socket", playbook)
        self.assertIn("docker.service", playbook)
        self.assertIn("enabled: true", playbook)
        self.assertIn("enabled: false", playbook)
        self.assertIn("state: stopped", playbook)
        self.assertGreaterEqual(playbook.count("not ansible_check_mode"), 7)
        for service in (
            "netdata.service",
            "loki.service",
            "vector.service",
            "ordivon-grafana.service",
            "ordivon-tempo.service",
            "prometheus.service",
            "prometheus-node-exporter.service",
            "ordivon-gatus.service",
        ):
            self.assertIn(service, playbook)

    def test_active_playbooks_do_not_present_operations_as_current_owner(self) -> None:
        text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (ROOT / "ansible").glob("*.yml")
        )
        self.assertNotIn("Operations v2", text)
        self.assertNotIn("Operations Prometheus", text)
        self.assertNotIn("routine Operations", text)

    def test_observability_documentation_is_not_a_live_state_oracle(self) -> None:
        text = (ROOT / "observability/README.md").read_text(encoding="utf-8")
        self.assertIn("not a live probe", text)
        self.assertNotIn("Current live shared slices", text)

    def test_slice_playbooks_do_not_reintroduce_boot_autostart(self) -> None:
        metrics = (ROOT / "ansible/observability-metrics.yml").read_text()
        logs = (ROOT / "ansible/observability-logs.yml").read_text()
        grafana = (ROOT / "ansible/observability-grafana.yml").read_text()

        self.assertIn("Keep Netdata cold by default", metrics)
        self.assertIn("Keep node exporter cold by default", metrics)
        self.assertIn("Keep Workstation Prometheus cold by default", metrics)
        self.assertNotIn("Enable and start Netdata", metrics)
        self.assertNotIn("Enable and start node exporter", metrics)
        self.assertNotIn("Enable and start Workstation Prometheus", metrics)
        self.assertIn("try-restart, prometheus-node-exporter.service", metrics)
        self.assertIn("try-restart, prometheus.service", metrics)
        self.assertIn("Keep Loki cold by default", logs)
        self.assertIn("Keep Vector cold by default", logs)
        self.assertNotIn("Enable and start Loki", logs)
        self.assertNotIn("Enable and start Vector", logs)
        self.assertIn("Keep Grafana cold by default", grafana)
        self.assertNotIn("Ensure Grafana OCI service remains started", grafana)


if __name__ == "__main__":
    unittest.main()
