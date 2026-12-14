import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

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
        from itertools import product

        play = yaml.safe_load((ROOT / "ansible/workstation-service-profiles.yml").read_text())[0]
        env = Environment(undefined=StrictUndefined)
        cold = {
            "netdata.service", "loki.service", "vector.service",
            "prometheus.service",
            "ordivon-gatus.service", "ordivon-tempo.service",
        }
        expected = {name: ("stopped", False) for name in cold}
        expected.update({
            "ordivon-observability-heavy.target": ("stopped", None),
            "ordivon-grafana.service": ("stopped", None),
            "docker.socket": ("started", True),
            "docker.service": ("stopped", False),
        })
        for check_mode, target_changed, dropins_changed in product((False, True), repeat=3):
            context = {
                **play["vars"],
                "ansible_check_mode": check_mode,
                "heavy_observability_target": {"changed": target_changed},
                "heavy_observability_dropins": {"changed": dropins_changed},
            }
            effects = {}
            for task in play["tasks"]:
                service = task.get("ansible.builtin.systemd_service")
                if service is None or not _selected(env, task, context):
                    continue
                self.assertFalse(check_mode, task)
                if "state" not in service and "enabled" not in service:
                    continue
                name = service["name"]
                if name == "{{ item }}":
                    loop = task["loop"]
                    self.assertTrue(loop.startswith("{{") and loop.endswith("}}"))
                    names = env.compile_expression(loop[2:-2])(**context)
                else:
                    names = [name]
                for name in names:
                    self.assertNotIn(name, effects)
                    enabled = service.get("enabled")
                    self.assertTrue(enabled is None or type(enabled) is bool)
                    effects[name] = (service.get("state"), enabled)
            self.assertEqual(effects, {} if check_mode else expected)

    def test_network_exporter_is_installed_but_not_reconfigured_by_workstation(self) -> None:
        ansible = ROOT / "ansible"
        bootstrap = yaml.safe_load((ansible / "bootstrap.yml").read_text())[0]
        self.assertIn("prometheus-node-exporter", bootstrap["vars"]["operations_v2_packages"])
        for filename in ("workstation-service-profiles.yml", "observability-metrics.yml"):
            play = yaml.safe_load((ansible / filename).read_text())[0]
            for task in [*play["tasks"], *play.get("handlers", [])]:
                destination = task.get("ansible.builtin.copy", {}).get("dest")
                self.assertNotEqual(destination, "/etc/conf.d/prometheus-node-exporter", task)

    def test_observability_slice_playbooks_preserve_cold_lifecycle(self) -> None:
        slices = {
            "observability-metrics.yml": {
                "netdata.service", "prometheus.service",
            },
            "observability-logs.yml": {"loki.service", "vector.service"},
        }
        env = Environment(undefined=StrictUndefined)
        for filename, names in slices.items():
            play = yaml.safe_load((ROOT / "ansible" / filename).read_text())[0]
            actions = {}
            for task in play["tasks"]:
                effect = task.get("ansible.builtin.systemd_service", {})
                if not effect.get("name") or not _selected(env, task, {}):
                    continue
                self.assertNotIn(effect["name"], actions)
                self.assertIs(effect.get("enabled"), False)
                actions[effect["name"]] = (effect.get("state"), effect["enabled"])
            self.assertEqual(actions, {name: ("stopped", False) for name in names})
            # Handler names are navigation, not execution semantics.
            commands = [
                handler["ansible.builtin.command"]["argv"]
                for handler in play["handlers"] if "ansible.builtin.command" in handler
            ]
            self.assertCountEqual(
                commands, [["/usr/bin/systemctl", "try-restart", name] for name in names],
            )

    def test_grafana_explicit_acceptance_has_a_start_path(self) -> None:
        play = yaml.safe_load((ROOT / "ansible/observability-grafana.yml").read_text())[0]
        flag = "ordivon_heavy_observability_acceptance"
        self.assertIs(play["vars"][flag], False)
        env = Environment(undefined=StrictUndefined)
        env.filters["bool"] = bool
        tasks = play["tasks"]
        transitions = [
            (i, task, task["ansible.builtin.systemd_service"])
            for i, task in enumerate(tasks)
            if task.get("ansible.builtin.systemd_service", {}).get("name")
            == "ordivon-grafana.service"
        ]
        target_checks = [
            (i, task) for i, task in enumerate(tasks)
            if task.get("ansible.builtin.command", {}).get("argv")
            == ["/usr/bin/systemctl", "is-active", "--quiet",
                "ordivon-observability-heavy.target"]
        ]
        health_checks = [
            (i, task) for i, task in enumerate(tasks)
            if task.get("ansible.builtin.uri", {}).get("url")
            == "http://127.0.0.1:3000/api/health"
        ]
        for acceptance in (False, True):
            context = {flag: acceptance}
            active = [(i, effect) for i, task, effect in transitions
                      if _selected(env, task, context)]
            self.assertEqual(len(active), 1)
            index, effect = active[0]
            self.assertEqual(effect["state"], "started" if acceptance else "stopped")
            self.assertTrue(effect.get("enabled") is None or effect["enabled"] is False)
            targets = [i for i, task in target_checks if _selected(env, task, context)]
            health = [i for i, task in health_checks if _selected(env, task, context)]
            if acceptance:
                self.assertEqual(len(targets), 1)
                self.assertEqual(len(health), 2)
                self.assertLess(targets[0], index)
                self.assertTrue(all(index < i for i in health))
            else:
                self.assertFalse(targets or health)


def _selected(env, task, context):
    conditions = task.get("when", [])
    if isinstance(conditions, str):
        conditions = [conditions]
    return all(bool(env.compile_expression(condition)(**context)) for condition in conditions)


if __name__ == "__main__":
    unittest.main()
