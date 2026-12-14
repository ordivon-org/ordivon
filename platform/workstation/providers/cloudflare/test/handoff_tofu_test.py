from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import pathlib
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODULE_PATH = ROOT / "scripts" / "ordivon_cloudflare_tofu_handoff.py"
SPEC = importlib.util.spec_from_file_location("ordivon_cloudflare_tofu_handoff", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Cannot load handoff OpenTofu controller")
controller = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = controller
SPEC.loader.exec_module(controller)


class HandoffTofuControllerTests(unittest.TestCase):
    def test_plan_summary_rejects_delete_and_replace(self) -> None:
        plan = {
            "resource_changes": [
                {"address": "safe.create", "change": {"actions": ["create"]}},
                {"address": "safe.update", "change": {"actions": ["update"]}},
                {"address": "bad.delete", "change": {"actions": ["delete"]}},
                {"address": "bad.replace", "change": {"actions": ["delete", "create"]}},
            ],
            "output_changes": {"gateway_mcp_audience": {}},
        }
        summary = controller._summarize_plan(plan)
        self.assertFalse(summary["safe_no_delete_replace"])
        self.assertEqual(summary["counts"]["delete"], 1)
        self.assertEqual(summary["counts"]["replace"], 1)
        self.assertEqual(
            [item["address"] for item in summary["dangerous"]],
            ["bad.delete", "bad.replace"],
        )

    def test_plan_summary_accepts_create_update_read_and_noop(self) -> None:
        plan = {
            "resource_changes": [
                {"address": "a", "change": {"actions": ["create"]}},
                {"address": "b", "change": {"actions": ["update"]}},
                {"address": "c", "change": {"actions": ["read"]}},
                {"address": "d", "change": {"actions": ["no-op"]}},
            ]
        }
        summary = controller._summarize_plan(plan)
        self.assertTrue(summary["safe_no_delete_replace"])
        self.assertEqual(summary["dangerous"], [])

    def test_private_credential_owner_rejects_group_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "cloudflare.json"
            path.write_text(json.dumps({"api_token": "x", "account_id": "a"}))
            os.chmod(path, 0o640)
            with self.assertRaises(controller.HandoffTofuError):
                controller._private_json(path)

    def test_load_receipt_requires_exact_plan_digest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            plan_dir = root / "plans"
            receipt_dir = root / "receipts"
            plan_dir.mkdir()
            receipt_dir.mkdir()
            plan = plan_dir / ("a" * 64 + ".tfplan")
            plan.write_bytes(b"not-the-matching-plan")
            receipt = receipt_dir / ("plan-" + "a" * 64 + ".json")
            receipt.write_text(json.dumps({"plan_sha256": "a" * 64}))
            with (
                mock.patch.object(controller, "PLAN_DIR", plan_dir),
                mock.patch.object(controller, "RECEIPT_DIR", receipt_dir),
                self.assertRaises(controller.HandoffTofuError, msg="digest mismatch"),
            ):
                controller.load_plan_receipt("a" * 64)

    def test_apply_refuses_unapproved_plan_before_cloudflare_environment(self) -> None:
        receipt = {
            "plan_sha256": "b" * 64,
            "eligible_for_apply": False,
        }
        with (
            mock.patch.object(controller, "load_plan_receipt", return_value=receipt),
            mock.patch.object(controller, "cloudflare_environment") as environment,
            self.assertRaises(controller.HandoffTofuError, msg="not eligible"),
        ):
            controller.apply_reviewed_plan("b" * 64)
        environment.assert_not_called()

    def test_source_identity_is_bound_to_operation_release(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / "handoff-tofu"
            commit = "a" * 40
            release = root / "releases" / commit
            release.mkdir(parents=True)
            for name, content in {
                "main.tf": "terraform {}\n",
                "versions.tf": "terraform {}\n",
                ".terraform.lock.hcl": "lock\n",
                "tofurc": "provider_installation {}\n",
            }.items():
                path = release / name
                path.write_text(content)
                os.chmod(path, 0o644)
            (root / "current").symlink_to(pathlib.Path("releases") / commit)
            with (
                mock.patch.object(controller, "TOFU_RELEASE_ROOT", root),
                mock.patch.object(controller, "TOFU_ROOT", root / "current"),
            ):
                observed_commit, digest = controller._source_identity()
            self.assertEqual(observed_commit, commit)
            self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")

    def test_fixed_authority_paths_are_not_cli_parameters(self) -> None:
        self.assertEqual(
            controller.TOFU_ROOT,
            pathlib.Path(
                "/usr/local/lib/ordivon-operations/cloudflare-provider/handoff-tofu/current"
            ),
        )
        self.assertEqual(
            controller.CLOUDFLARE_CONFIG,
            pathlib.Path("/root/.config/ordivon/secrets/cloudflare.json"),
        )

    def test_source_change_invalidates_an_otherwise_eligible_plan_before_external_access(self):
        receipt = {"eligible_for_apply": True, "source_commit": "a" * 40, "source_digest": "old"}
        with (
            mock.patch.object(controller, "load_plan_receipt", return_value=receipt),
            mock.patch.object(controller, "cloudflare_environment") as environment,
            mock.patch.object(controller, "_run") as tofu,
        ):
            for identity in (("a" * 40, "new"), ("b" * 40, "old")):
                with (
                    self.subTest(identity=identity),
                    mock.patch.object(controller, "_source_identity", return_value=identity),
                    self.assertRaisesRegex(controller.HandoffTofuError, "source changed"),
                ):
                    controller.apply_reviewed_plan("a" * 64)
            environment.assert_not_called()
            tofu.assert_not_called()


class HandoffInstallationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = pathlib.Path(directory.name)
        self.prefix = self.repo / "image"
        # Relocate the fixture, never add a configurable authority root to the real controller.
        source = (ROOT / "scripts/install-edge-operations").read_text()
        self.units = self.repo / "units"
        self.script = self.repo / "installer"
        self.script.write_text(source.replace("/usr/local", shlex.quote(str(self.prefix))).replace(
            "/etc/systemd/system", shlex.quote(str(self.units))))
        self.assertNotEqual(self.script.read_text(), source)
        self.entry = self.prefix / "sbin/ordivon-cloudflare-handoff-tofu"
        self.entry.parent.mkdir(parents=True)
        self.root = self.prefix / "lib/ordivon-operations/cloudflare-provider/handoff-tofu"
        self.current = self.root / "current"
        self.sources = self.repo / "platform/workstation/tofu/agent-birth-handoff"
        self.carrier = self.repo / MODULE_PATH.relative_to(ROOT.parents[3])
        self.carrier.parent.mkdir(parents=True)
        self.sources.mkdir(parents=True)
        self.env = {"PATH": os.environ["PATH"], "HOME": directory.name, "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q")
        for name in ("versions.tf", "variables.tf", "outputs.tf", ".terraform.lock.hcl", "tofurc", ".gitignore", "README.md"):
            (self.sources / name).write_text(".terraform/" if name == ".gitignore" else name)
        self.commit = self.generation("first")
        self.carrier.write_text("raise AssertionError('dirty controller was published')")
        (self.sources / "main.tf").write_text("dirty source")

    def git(self, *args):
        return subprocess.check_output(["git", *args], text=True, cwd=self.repo, env=self.env).strip()

    def generation(self, label):
        (self.sources / "main.tf").write_text(label)
        self.carrier.write_text(
            "from pathlib import Path\n"
            f"print({label!r}, (Path({str(self.current)!r}) / 'main.tf').read_text())\n"
        )
        self.git("add", "platform")
        self.git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--no-gpg-sign", "-qm", label)
        return self.git("rev-parse", "HEAD")

    def install(self, *args, expected=0, full=False):
        result = subprocess.run(
            ["bash", self.script, *(() if full else args or ["--handoff-only"])],
            cwd=self.repo if full else self.carrier.parent.parent, env=self.env,
            capture_output=True, text=True, timeout=8,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        return result

    def invoke(self):
        return subprocess.check_output([self.entry], text=True, timeout=5).strip()

    def test_narrow_committed_pair_replay_and_invalid_scope(self):
        self.install("--handof-only", expected=2)
        self.assertEqual(list(self.entry.parent.iterdir()), [])
        self.install()
        self.assertEqual(self.current.resolve().name, self.commit)
        self.assertEqual(self.invoke(), "first first")
        self.assertEqual(list(self.entry.parent.iterdir()), [self.entry])
        self.assertEqual(list(self.root.parent.iterdir()), [self.root])
        original = self.current.lstat().st_ino
        self.install()
        self.assertEqual(self.current.lstat().st_ino, original)

    def test_incomplete_release_and_reader_exclude_publication(self):
        self.install()
        new = self.generation("second")
        import fcntl

        lock = os.open(self.root, os.O_RDONLY)
        try:
            fcntl.flock(lock, fcntl.LOCK_SH)
            self.install(expected=75)
        finally:
            os.close(lock)
        partial = self.root / "releases" / new
        partial.mkdir()
        (partial / "main.tf").write_text("second")
        self.install(expected=1)
        self.assertEqual(self.invoke(), "first first")
        self.assertEqual(self.current.resolve().name, self.commit)

    @contextlib.contextmanager
    def active(self, path):
        with subprocess.Popen(
            [path, "hold"], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), "old legacy")
                yield
            finally:
                remaining, _ = process.communicate("\n", timeout=5)
                self.assertEqual(remaining.strip(), "legacy")

    def legacy(self):
        old = self.root / "releases" / ("a" * 40)
        shutil.copytree(self.sources, old)
        (old / "main.tf").write_text("legacy")
        self.current.symlink_to(old)
        self.entry.write_text(
            "#!/usr/bin/env python3\nimport sys\nfrom pathlib import Path\n"
            f"source = Path({str(self.current)!r}) / 'main.tf'\n"
            "print('old', source.read_text(), flush=True)\n"
            "if len(sys.argv)>1: input(); print(source.read_text())\n"
        )
        self.entry.chmod(0o750)
        return old

    def test_symlink_parent_refused_before_creation(self):
        outside = self.repo / "outside"
        outside.mkdir()
        (self.prefix / "lib").symlink_to(outside)
        self.install(expected=1)
        self.assertEqual(list(outside.iterdir()), [])

    def test_full_legacy_and_managed_scopes(self):
        (self.prefix / "bin").mkdir()
        self.units.mkdir()
        self.env["PATH"] = str(self.repo) + ":" + self.env["PATH"]
        control = self.repo / "systemctl"
        control.write_text('#!/bin/sh\necho "$@" >> operations\n')
        control.chmod(0o755)
        for name in ("ordivon_edge_client", "ordivon_edge_release", "ordivon_edge_gc",
                     "configure_r2_lifecycle", "ordivon_cloudflare_tofu_handoff"):
            path = self.repo / "scripts" / (name + ".py")
            path.parent.mkdir(exist_ok=True)
            path.write_text("#!/usr/bin/env python3\nprint('full')\n")
        for name in ("config/edge-policy.json", "deploy/systemd/ordivon-edge-gc.service",
                     "deploy/systemd/ordivon-edge-gc.timer"):
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(name)
        self.install(full=True)
        self.assertEqual(self.invoke(), "full")
        self.assertEqual(self.current.resolve().name, self.commit)
        self.generation("second")
        self.assertIn("drain_unproven", self.install(expected=75).stderr)
        managed = self.entry.read_bytes()
        (self.repo / "config/edge-policy.json").write_text("new")
        self.install(full=True, expected=75)
        self.assertEqual(self.entry.read_bytes(), managed)
        self.assertEqual((self.root.parent / "edge-policy.json").read_text(), "new")
        self.assertEqual(self.invoke(), "full")
        self.entry.write_bytes(managed[:65])
        self.install(full=True, expected=75)
        self.assertEqual(self.entry.read_bytes(), managed[:65])
        self.assertEqual((self.repo / "operations").read_text().splitlines(),
                         ["daemon-reload", "enable --now ordivon-edge-gc.timer"] * 3)

    def test_cold_first_entry_can_resume_a_complete_pair(self):
        script = self.script.read_text()
        self.script.write_text('mv() { command mv "$@"; [[ ${!#} != "$ENTRY" ]] || exit 42; }\n' + script)
        self.install(expected=42)
        self.assertTrue(self.entry.exists())
        self.script.write_text(script)
        self.install()
        self.assertEqual(self.invoke(), "first first")

    def test_interrupted_bridge_never_exposes_an_unwitnessed_entry(self):
        old = self.legacy()
        plain = self.entry.read_bytes()
        backup = self.root / ("legacy-" + old.name)
        original = self.script.read_text()
        for path in (backup, backup / "cut", self.entry):
            for side in ("before", "after"):
                with self.subTest(path=path, side=side):
                    fail = 'if [[ ${!#} == ' + shlex.quote(str(path)) + ' ]]; then exit 42; fi\n'
                    move = 'command mv "$@"\n'
                    body = fail + move if side == "before" else move + fail
                    self.script.write_text("mv() {\n" + body + "}\n" + original)
                    self.install(expected=42)
                    self.assertEqual(self.invoke(), "old legacy")
                    self.assertEqual(self.current.resolve(), old)
                    if path == self.entry and side == "after":
                        self.assertTrue((backup / "cut").is_file())
                    else:
                        self.assertEqual(self.entry.read_bytes(), plain)
                    self.script.write_text(original)
                    self.install(expected=75)
                    self.assertTrue((backup / "cut").is_file())
                    self.assertEqual(self.invoke(), "old legacy")
                    self.entry.write_bytes(plain)
                    shutil.rmtree(backup)

    def test_plain_controller_transition_requires_drain_independent_of_argv(self):
        old = self.legacy()
        before = {p.name: p.read_bytes() for p in old.iterdir()}
        alias = self.repo / "another-name"
        alias.symlink_to(self.entry)
        with self.active(alias):
            with self.active(self.entry):
                self.install(expected=75)
                self.assertIn("legacy_active", self.install(expected=75).stderr)
            self.assertIn("drain_unproven", self.install(expected=75).stderr)
        self.assertEqual(self.invoke(), "old legacy")
        self.assertEqual(before, {p.name: p.read_bytes() for p in old.iterdir()})
        probe = self.repo / "pgrep"
        probe.write_text("#!/bin/sh\nexit 3\n")
        probe.chmod(0o755)
        self.env["PATH"] = str(self.repo) + ":" + self.env["PATH"]
        self.assertIn("process_check_failed", self.install(expected=75).stderr)
        probe.unlink()
        backup = self.root / ("legacy-" + old.name)
        marker = backup / "cut"
        saved = marker.read_bytes()
        for invalid in (b"", b"malformed", saved[:-1] + b"X", saved):
            marker.unlink(missing_ok=True)
            if invalid:
                marker.write_bytes(invalid)
                marker.chmod(0o400)
            self.install(expected=75)
            self.assertEqual(self.current.resolve(), old)
            self.assertEqual(self.invoke(), "old legacy")


if __name__ == "__main__":
    unittest.main()


class CredentialAliasTests(unittest.TestCase):
    def test_private_same_directory_alias_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / "secrets"
            root.mkdir(mode=0o700)
            target = root / "cloudflare-account-api-token.json"
            target.write_text(json.dumps({"api_token": "x", "account_id": "a"}))
            os.chmod(target, 0o600)
            alias = root / "cloudflare.json"
            alias.symlink_to(target.name)
            self.assertEqual(controller._private_json(alias)["account_id"], "a")

    def test_cross_directory_alias_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory) / "secrets"
            other = pathlib.Path(directory) / "other"
            root.mkdir(mode=0o700)
            other.mkdir(mode=0o700)
            target = other / "cloudflare-account-api-token.json"
            target.write_text(json.dumps({"api_token": "x", "account_id": "a"}))
            os.chmod(target, 0o600)
            alias = root / "cloudflare.json"
            alias.symlink_to(pathlib.Path("..") / "other" / target.name)
            with self.assertRaises(controller.HandoffTofuError):
                controller._private_json(alias)


class PlanSemanticGateTests(unittest.TestCase):
    @staticmethod
    def _plan() -> dict[str, object]:
        prior_ingress = [
            {"hostname": "skills-mcp.ordivon.com", "service": "http://127.0.0.1:8896"},
            {"hostname": None, "service": "http_status:404"},
        ]
        planned_ingress = [
            *prior_ingress[:-1],
            {"hostname": "gateway-mcp.ordivon.com", "service": "http://127.0.0.1:8899"},
            prior_ingress[-1],
        ]
        native_prior_ingress = [
            {"hostname": "canary-mcp.ordivon.com", "service": "http://127.0.0.1:18997"},
            {"hostname": None, "service": "http_status:404"},
        ]
        native_planned_ingress = [
            native_prior_ingress[0],
            {"hostname": "gateway-mcp.ordivon.com", "service": "http://127.0.0.1:19000"},
            native_prior_ingress[-1],
        ]
        return {
            "prior_state": {
                "values": {
                    "root_module": {
                        "resources": [
                            {
                                "address": "cloudflare_zero_trust_tunnel_cloudflared_config.production",
                                "values": {"tunnel_id": "production-tunnel", "config": {"ingress": prior_ingress}},
                            },
                            {
                                "address": "cloudflare_zero_trust_tunnel_cloudflared_config.native",
                                "values": {
                                    "tunnel_id": "native-tunnel",
                                    "config": {"ingress": native_prior_ingress},
                                },
                            },
                        ]
                    }
                }
            },
            "planned_values": {
                "root_module": {
                    "resources": [
                        {
                            "address": "cloudflare_zero_trust_tunnel_cloudflared_config.production",
                            "values": {"tunnel_id": "production-tunnel", "config": {"ingress": planned_ingress}},
                        },
                        {
                            "address": "cloudflare_zero_trust_access_application.gateway_mcp",
                            "values": {
                                "type": "self_hosted",
                                "domain": "gateway-mcp.ordivon.com",
                                "allowed_idps": ["idp-1"],
                                "policies": [{"decision": "allow"}],
                                "oauth_configuration": {
                                    "enabled": True,
                                    "dynamic_client_registration": {
                                        "enabled": True,
                                        "allowed_uris": [
                                            "https://chatgpt.com/connector/oauth/*"
                                        ],
                                        "allow_any_on_localhost": True,
                                        "allow_any_on_loopback": True,
                                    },
                                    "grant": {
                                        "access_token_lifetime": "15m",
                                        "session_duration": "336h",
                                    },
                                },
                            },
                        },
                        {
                            "address": "cloudflare_dns_record.gateway_mcp",
                            "values": {
                                "name": "gateway-mcp.ordivon.com",
                                "content": "production-tunnel.cfargotunnel.com",
                                "type": "CNAME",
                                "proxied": True,
                            },
                        },
                        {
                            "address": "cloudflare_zero_trust_access_service_token.gateway_windows_runtime",
                            "values": {
                                "name": "Ordivon Gateway Windows Runtime",
                                "duration": "8760h",
                                "enabled": True,
                            },
                        },
                        {
                            "address": "cloudflare_zero_trust_tunnel_cloudflared_config.native",
                            "values": {
                                "tunnel_id": "native-tunnel",
                                "config": {"ingress": native_planned_ingress},
                            },
                        },
                    ]
                }
            },
            "resource_changes": [
                {
                    "address": "cloudflare_zero_trust_access_application.gateway_mcp",
                    "change": {"actions": ["create"]},
                },
                {
                    "address": "cloudflare_dns_record.gateway_mcp",
                    "change": {"actions": ["create"]},
                },
                {
                    "address": "cloudflare_zero_trust_tunnel_cloudflared_config.production",
                    "change": {"actions": ["update"]},
                },
                {
                    "address": "cloudflare_zero_trust_access_service_token.gateway_windows_runtime",
                    "change": {"actions": ["create"]},
                },
                {
                    "address": "cloudflare_zero_trust_tunnel_cloudflared_config.native",
                    "change": {"actions": ["update"]},
                },
            ],
        }

    def test_semantic_gate_accepts_exact_make_before_break_plan(self) -> None:
        semantics = controller._handoff_semantics(self._plan())
        self.assertTrue(semantics["semantic_gate"])
        self.assertEqual(semantics["details"]["unexpected_mutations"], [])

    def test_semantic_gate_rejects_disabled_local_oauth_callbacks(self) -> None:
        for field in ("allow_any_on_localhost", "allow_any_on_loopback"):
            with self.subTest(field=field):
                plan = self._plan()
                gateway = plan["planned_values"]["root_module"]["resources"][1]
                gateway["values"]["oauth_configuration"]["dynamic_client_registration"][
                    field
                ] = False
                semantics = controller._handoff_semantics(plan)
                self.assertFalse(semantics["semantic_gate"])
                check = (
                    "localhost_callbacks_enabled"
                    if field == "allow_any_on_localhost"
                    else "loopback_callbacks_enabled"
                )
                self.assertFalse(semantics["checks"][check])

    def test_semantic_gate_rejects_lost_chatgpt_callback_allowlist(self) -> None:
        plan = self._plan()
        gateway = plan["planned_values"]["root_module"]["resources"][1]
        gateway["values"]["oauth_configuration"]["dynamic_client_registration"][
            "allowed_uris"
        ] = []
        semantics = controller._handoff_semantics(plan)
        self.assertFalse(semantics["semantic_gate"])
        self.assertFalse(semantics["checks"]["chatgpt_callback_allowlist_retained"])

    def test_semantic_gate_rejects_lost_existing_ingress(self) -> None:
        plan = self._plan()
        tunnel = plan["planned_values"]["root_module"]["resources"][0]
        tunnel["values"]["config"]["ingress"] = [
            {"hostname": "gateway-mcp.ordivon.com", "service": "http://127.0.0.1:8899"},
            {"hostname": None, "service": "http_status:404"},
        ]
        semantics = controller._handoff_semantics(plan)
        self.assertFalse(semantics["semantic_gate"])
        self.assertFalse(semantics["checks"]["prior_named_ingress_preserved"])

    def test_semantic_gate_rejects_lost_native_runtime_canary(self) -> None:
        plan = self._plan()
        native = plan["planned_values"]["root_module"]["resources"][4]
        native["values"]["config"]["ingress"] = [
            {"hostname": "gateway-mcp.ordivon.com", "service": "http://127.0.0.1:19000"},
            {"hostname": None, "service": "http_status:404"},
        ]
        semantics = controller._handoff_semantics(plan)
        self.assertFalse(semantics["semantic_gate"])
        self.assertFalse(semantics["checks"]["native_runtime_canary_retained"])

    def test_source_gateway_primary_dns_is_wsl_until_native_qualified(self) -> None:
        """Catch accidental HCL-only cutover, not just Python plan-schema drift."""
        hcl = (
            pathlib.Path(__file__).resolve().parents[3]
            / "tofu"
            / "agent-birth-handoff"
            / "main.tf"
        ).read_text(encoding="utf-8")
        gateway_dns = hcl.split('resource "cloudflare_dns_record" "gateway_mcp" {', 1)[1]
        self.assertIn('content = "${local.production_tunnel_id}.cfargotunnel.com"', gateway_dns)
        self.assertNotIn('content = "${local.native_tunnel_id}.cfargotunnel.com"', gateway_dns)

    def test_semantic_gate_rejects_gateway_dns_not_on_production_tunnel(self) -> None:
        plan = self._plan()
        dns = plan["planned_values"]["root_module"]["resources"][2]
        dns["values"]["content"] = "native-tunnel.cfargotunnel.com"
        semantics = controller._handoff_semantics(plan)
        self.assertFalse(semantics["semantic_gate"])
        self.assertFalse(semantics["checks"]["gateway_dns_exact"])

    def test_semantic_gate_rejects_unexpected_mutation(self) -> None:
        plan = self._plan()
        plan["resource_changes"].append(
            {
                "address": "cloudflare_dns_record.unrelated",
                "change": {"actions": ["update"]},
            }
        )
        semantics = controller._handoff_semantics(plan)
        self.assertFalse(semantics["semantic_gate"])
        self.assertEqual(
            semantics["details"]["unexpected_mutations"],
            ["cloudflare_dns_record.unrelated"],
        )


class WindowsServiceAuthTests(unittest.TestCase):
    def test_census_accepts_clean_service_token_creation(self) -> None:
        plan = PlanSemanticGateTests._plan()
        with (
            mock.patch.object(
                controller,
                "_windows_runtime_access_application",
                return_value={
                    "id": "app-1",
                    "domain": controller.WINDOWS_RUNTIME_DOMAIN,
                    "type": "self_hosted",
                    "aud": "aud-1",
                },
            ),
            mock.patch.object(controller, "_service_tokens", return_value=[]),
            mock.patch.object(controller, "_windows_runtime_policies", return_value=[]),
        ):
            census = controller._windows_service_auth_census(plan)
        self.assertTrue(census["eligible"])
        self.assertEqual(census["service_token_actions"], ["create"])
        self.assertEqual(census["service_auth_policy_state"], "absent")

    def test_census_rejects_existing_unowned_token_name(self) -> None:
        plan = PlanSemanticGateTests._plan()
        with (
            mock.patch.object(
                controller,
                "_windows_runtime_access_application",
                return_value={
                    "id": "app-1",
                    "domain": controller.WINDOWS_RUNTIME_DOMAIN,
                    "type": "self_hosted",
                    "aud": "aud-1",
                },
            ),
            mock.patch.object(
                controller,
                "_service_tokens",
                return_value=[
                    {"id": "foreign-token", "name": controller.WINDOWS_SERVICE_TOKEN_NAME}
                ],
            ),
            mock.patch.object(controller, "_windows_runtime_policies", return_value=[]),
        ):
            census = controller._windows_service_auth_census(plan)
        self.assertFalse(census["eligible"])
        self.assertFalse(census["checks"]["service_token_remote_ownership_clean"])

    def test_private_value_materialization_is_atomic_and_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "gateway" / "client-secret"
            controller._write_private_value(path, "secret-value")
            self.assertEqual(path.read_text(encoding="utf-8"), "secret-value\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_exact_service_auth_policy_verification(self) -> None:
        policy = {
            "name": controller.WINDOWS_SERVICE_POLICY_NAME,
            "decision": "non_identity",
            "include": [{"service_token": {"token_id": "token-1"}}],
        }
        self.assertTrue(controller._verify_service_policy(policy, "token-1"))
        self.assertFalse(controller._verify_service_policy(policy, "token-2"))



def test_gateway_mcp_dns_stays_on_active_production_tunnel_and_preserves_native_standby() -> None:
    """A Native cutover needs a real Windows origin canary; WSL is active today."""
    tf = (ROOT.parents[1] / "tofu/agent-birth-handoff/main.tf").read_text()
    gateway = tf.split('resource "cloudflare_dns_record" "gateway_mcp" {', 1)[1].split("\n}", 1)[0]
    other = tf.split('resource "cloudflare_dns_record" "handoff" {', 1)[1].split("\n}", 1)[0]
    assert 'content = "${local.production_tunnel_id}.cfargotunnel.com"' in gateway
    assert 'content = "${local.native_tunnel_id}.cfargotunnel.com"' not in gateway
    assert 'content = "${local.production_tunnel_id}.cfargotunnel.com"' in other
    assert 'cloudflare_zero_trust_tunnel_cloudflared_config.native,' in gateway
    handoff = MODULE_PATH.read_text()
    assert 'prior[native_tunnel_address]["values"].get("config")' in handoff
    assert 'planned[native_data_address]' not in handoff
