import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "observability/prometheus.yml"


class PrometheusDesiredStateTests(unittest.TestCase):
    def test_external_owner_rule_files_are_preserved_without_copying_rule_semantics(self):
        config = yaml.safe_load(CONFIG.read_text())
        self.assertIn("/etc/prometheus/rules/*.yml", config["rule_files"])
        self.assertNotIn("groups", config)

    def test_network_systemd_exporter_is_not_scraped_as_generic_node_facts(self):
        for job in yaml.safe_load(CONFIG.read_text())["scrape_configs"]:
            for mapping in job.get("static_configs", []):
                self.assertNotIn("127.0.0.1:29100", mapping["targets"], job)

    def test_cloudflared_a_b_metrics_are_scraped_as_provider_telemetry(self):
        config = yaml.safe_load(CONFIG.read_text())
        jobs = [
            job for job in config["scrape_configs"]
            if job["job_name"] == "operations-v2-cloudflared-production"
        ]
        self.assertEqual(len(jobs), 1)
        mappings = jobs[0]["static_configs"]
        self.assertEqual(len(mappings), 2)
        observed = {}
        for mapping in mappings:
            labels = mapping["labels"]
            self.assertEqual(labels["ordivon_owner"], "operations-v2")
            self.assertEqual(labels["ordivon_scope"], "cloudflare-connector-metrics")
            profile = labels["connector_profile"]
            self.assertNotIn(profile, observed)
            observed[profile] = mapping["targets"]
        self.assertEqual(observed, {
            "A": ["127.0.0.1:20243"],
            "B": ["127.0.0.1:20244"],
        })


if __name__ == "__main__":
    unittest.main()
