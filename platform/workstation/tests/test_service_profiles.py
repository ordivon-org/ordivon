import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]


class ServiceProfileTests(unittest.TestCase):
    def test_heavy_observability_profile_is_opt_in_and_groups_expensive_services(self) -> None:
        target = (ROOT / "systemd/ordivon-observability-heavy.target").read_text()
        self.assertIn("Requires=netdata.service loki.service vector.service", target)
        self.assertIn("Wants=ordivon-grafana.service ordivon-tempo.service", target)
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

        play = _play_with_tasks(ROOT / "ansible/workstation-service-profiles.yml")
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
        optional_packages = {"netdata.service", "vector.service", "loki.service"}
        for check_mode, target_changed, dropins_changed, has_packages in product(
            (False, True), repeat=4,
        ):
            context = {
                **play["vars"],
                "ansible_check_mode": check_mode,
                "ansible_facts": {"services": {
                    name: {"status": "disabled"}
                    for name in cold if has_packages or name not in optional_packages
                }},
                "heavy_observability_target": {"changed": target_changed},
                "heavy_observability_dropins": {"changed": dropins_changed},
            }
            effects = {}
            for task in play["tasks"]:
                service = task.get("ansible.builtin.systemd_service")
                if service is None or "never" in task.get("tags", []):
                    continue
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
                    if not _selected(env, task, {**context, "item": name}):
                        continue
                    self.assertFalse(check_mode, task)
                    self.assertNotIn(name, effects)
                    enabled = service.get("enabled")
                    self.assertTrue(enabled is None or type(enabled) is bool)
                    effects[name] = (service.get("state"), enabled)
            desired = {n: value for n, value in expected.items()
                       if has_packages or n not in optional_packages}
            self.assertEqual(effects, {} if check_mode else desired)

    def test_network_exporter_is_installed_but_not_reconfigured_by_workstation(self) -> None:
        ansible = ROOT / "ansible"
        bootstrap = yaml.safe_load((ansible / "bootstrap.yml").read_text())[0]
        self.assertIn("prometheus-node-exporter", bootstrap["vars"]["operations_v2_packages"])
        for filename in ("workstation-service-profiles.yml", "observability-metrics.yml"):
            play = _play_with_tasks(ansible / filename)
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



    def test_cold_packages_are_provisioned_only_by_their_explicit_slice(self) -> None:
        ansible = ROOT / "ansible"
        optional = {
            "observability-metrics.yml": {"netdata"},
            "observability-logs.yml": {"loki", "vector"},
        }
        base = yaml.safe_load((ansible / "bootstrap.yml").read_text())[0]
        core = set(base["vars"]["operations_v2_packages"])
        self.assertFalse(core.intersection(set().union(*optional.values())))
        self.assertIn("prometheus-node-exporter", core)
        for name, expected in optional.items():
            with self.subTest(slice=name):
                play = yaml.safe_load((ansible / name).read_text())[0]
                installs = [
                    task["community.general.pacman"]
                    for task in play.get("pre_tasks", [])
                    if "community.general.pacman" in task
                ]
                self.assertEqual(len(installs), 1)
                self.assertEqual(set(installs[0]["name"]), expected)
                self.assertEqual(installs[0]["state"], "present")
                self.assertIs(installs[0].get("update_cache", False), False)

    def test_explicit_heavy_profile_has_native_provision_then_start(self) -> None:
        roles = yaml.safe_load(
            (ROOT / "ansible/workstation-service-profiles.yml").read_text()
        )
        marked = {"never", "observability-heavy"}
        imports = [item for item in roles if "ansible.builtin.import_playbook" in item]
        self.assertEqual(
            [item["ansible.builtin.import_playbook"] for item in imports],
            ["observability-logs.yml", "observability-metrics.yml"],
        )
        self.assertTrue(all(set(item["tags"]) == marked for item in imports))
        self.assertTrue(all(
            item["vars"]["ordivon_observability_scope"] == "heavy-profile"
            for item in imports
        ))
        start = [
            row for row in roles[-1]["tasks"]
            if row.get("ansible.builtin.systemd_service", {}).get("name")
            == "ordivon-observability-heavy.target"
            and row.get("ansible.builtin.systemd_service", {}).get("state") == "started"
        ]
        self.assertEqual(len(start), 1)
        self.assertEqual(set(start[0]["tags"]), marked)
        self.assertNotIn("enabled", start[0]["ansible.builtin.systemd_service"])
        unit = (ROOT / "systemd/ordivon-observability-heavy.target").read_text()
        hard_gate = next((row.split("=", 1)[1].split() for row in unit.splitlines()
                          if row.startswith("Requires=")), [])
        self.assertEqual(set(hard_gate), {"netdata.service", "loki.service", "vector.service"})



    def test_heavy_provision_does_not_rewrite_operations_prometheus_or_stop_existing_slice(self) -> None:
        context = {"ordivon_observability_scope": "heavy-profile"}
        env = Environment(undefined=StrictUndefined)
        for filename in ("observability-logs.yml", "observability-metrics.yml"):
            passive = []
            play = _play_with_tasks(ROOT / "ansible" / filename)
            for task in play["tasks"]:
                if not _selected(env, task, context):
                    continue
                if "ansible.builtin.systemd_service" in task:
                    passive.append(task["ansible.builtin.systemd_service"].get("state"))
                if "ansible.builtin.copy" in task:
                    self.assertNotIn(task["ansible.builtin.copy"]["dest"], {
                        "/etc/prometheus/prometheus.yml", "/etc/conf.d/prometheus",
                    })
            self.assertNotIn("stopped", passive)


def _play_with_tasks(path):
    return next(play for play in yaml.safe_load(path.read_text()) if "tasks" in play)


def _selected(env, task, context):
    conditions = task.get("when", [])
    if isinstance(conditions, str):
        conditions = [conditions]
    return all(bool(env.compile_expression(condition)(**context)) for condition in conditions)


if __name__ == "__main__":
    unittest.main()
