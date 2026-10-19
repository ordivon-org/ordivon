from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location(
    "browser_capability_router", ROOT / "scripts/browser_capability_router.py"
)
assert SPEC and SPEC.loader
R = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R)


class BrowserCapabilityRouterTests(unittest.TestCase):
    def policy(self):
        return R.load_policy(ROOT / "config/browser-capability-routes.json")

    def req(self, **extra):
        value = {
            "schemaVersion": 1,
            "requestId": "route:test:1",
            "providerFlow": "generic",
            "requiredFeatures": [],
            "preferredFeatures": [],
        }
        value.update(extra)
        return value

    def ready(self, *route_ids):
        return {
            route["routeId"]: {"ready": route["routeId"] in route_ids, "standing": "FIXTURE"}
            for route in self.policy()["routes"]
        }

    def test_generic_prefers_jev_when_ready(self):
        value = R.plan_route(
            self.req(preferredFeatures=["low-latency"]),
            policy=self.policy(),
            readiness_overrides=self.ready("jev-fast-windows-v1", "browser-use-browserless-v1"),
        )
        self.assertEqual(value["standing"], "SELECTED")
        self.assertEqual(value["selectedRoute"]["routeId"], "jev-fast-windows-v1")
        self.assertEqual(value["selectedRoute"]["executor"], "jev_fast")
        self.assertEqual(value["selectedRoute"]["substrate"], "windows_chrome")


    def test_windows_real_chrome_route_is_after_browserless_for_generic_control(self):
        policy = json.loads((ROOT / "config/browser-capability-routes.json").read_text())
        rows = {r["routeId"]: r for r in policy["routes"]}
        real = rows["browser-harness-windows-real-chrome-v1"]
        self.assertEqual(real["substrate"], "windows_real_chrome")
        self.assertEqual(real["executor"], "browser_harness_windows_real_chrome")
        self.assertEqual(real["execution"]["target"], "windows_native")
        self.assertEqual(real["execution"]["windowsAuthority"], "active_user")
        self.assertEqual(real["execution"]["toolOwner"], "workstation-windows-jev-provider")
        self.assertFalse(real["authorityBoundary"]["routeSelectionGrantsAuthority"])
        self.assertIn("observe-structured", real["provides"])
        self.assertIn("authenticated-profile", real["provides"])
        for feature in ("navigate", "click", "text-entry", "scroll", "back"):
            self.assertIn(feature, real["provides"])
        self.assertLess(rows["browser-use-browserless-v1"]["priority"], real["priority"])
        self.assertLess(real["priority"], rows["cft-human-session-v1"]["priority"])

    def test_explicit_windows_real_chrome_holds_until_human_remote_debugging(self):
        route_id = "browser-harness-windows-real-chrome-v1"
        value = R.plan_route(
            self.req(explicitRouteId=route_id),
            readiness_overrides={
                route_id: {
                    "ready": False,
                    "standing": "HUMAN_REMOTE_DEBUGGING_REQUIRED",
                }
            },
        )
        self.assertEqual(value["standing"], "HOLD_EXPLICIT_ROUTE_NOT_READY")
        row = next(r for r in value["candidates"] if r["routeId"] == route_id)
        self.assertEqual(row["readiness"]["standing"], "HUMAN_REMOTE_DEBUGGING_REQUIRED")

    def test_authenticated_profile_selects_real_chrome_not_jev(self):
        route_id = "browser-harness-windows-real-chrome-v1"
        value = R.plan_route(
            self.req(requiredFeatures=["authenticated-profile", "click"]),
            policy=self.policy(),
            readiness_overrides=self.ready("jev-fast-windows-v1", route_id),
        )
        self.assertEqual(value["standing"], "SELECTED")
        self.assertEqual(value["selectedRoute"]["routeId"], route_id)
        self.assertEqual(value["selectedRoute"]["execution"]["target"], "windows_native")
        self.assertEqual(
            value["selectedRoute"]["execution"]["windowsAuthority"], "active_user"
        )
        self.assertFalse(
            value["selectedRoute"]["authorityBoundary"]["routeSelectionGrantsAuthority"]
        )

    def test_generic_click_prefers_browserless_over_real_chrome(self):
        value = R.plan_route(
            self.req(requiredFeatures=["click"]),
            policy=self.policy(),
            readiness_overrides=self.ready(
                "browser-harness-windows-real-chrome-v1",
                "browser-use-browserless-v1",
            ),
        )
        self.assertEqual(value["standing"], "SELECTED")
        self.assertEqual(value["selectedRoute"]["routeId"], "browser-use-browserless-v1")

    def test_browser_use_is_fallback_when_jev_is_not_ready(self):
        value = R.plan_route(
            self.req(preferredFeatures=["low-latency"]),
            policy=self.policy(),
            readiness_overrides=self.ready("browser-use-browserless-v1"),
        )
        self.assertEqual(value["standing"], "SELECTED")
        self.assertEqual(value["selectedRoute"]["routeId"], "browser-use-browserless-v1")

    def test_generic_human_handoff_selects_dedicated_cft_session_route(self):
        value = R.plan_route(
            self.req(requiredFeatures=["human-handoff"]),
            policy=self.policy(),
            readiness_overrides=self.ready("cft-human-session-v1"),
        )
        self.assertEqual(value["standing"], "SELECTED")
        self.assertEqual(value["selectedRoute"]["routeId"], "cft-human-session-v1")
        self.assertEqual(value["selectedRoute"]["executor"], "cft_human_session")
        self.assertEqual(value["selectedRoute"]["substrate"], "systemd_cft")


    def test_cft_human_handoff_route_does_not_claim_programmatic_browser_control(self):
        route = next(x for x in self.policy()["routes"] if x["routeId"] == "cft-human-session-v1")
        assert set(route["provides"]) == {
            "persistent-profile",
            "caller-directed",
            "human-handoff",
            "headful",
        }
        for forbidden in (
            "navigate", "observe-dom", "click", "text-entry", "scroll", "tabs", "back"
        ):
            assert forbidden not in route["provides"]

    def test_visual_requirement_holds_when_visual_provider_is_not_materialized(self):
        value = R.plan_route(
            self.req(requiredFeatures=["visual-understanding"]),
            policy=self.policy(),
            readiness_overrides=self.ready(),
        )
        self.assertEqual(value["standing"], "HOLD_NO_READY_ROUTE")
        self.assertIsNone(value["selectedRoute"])

    def test_chatgpt_windows_user_browser_carrier_does_not_claim_browserless_isolation(self):
        value = R.plan_route(
            self.req(
                providerFlow="chatgpt_agent_automation",
                requiredFeatures=["browserless-isolation"],
            ),
            policy=self.policy(),
            readiness_overrides=self.ready("chatgpt-agent-automation-browserless-v1"),
        )
        self.assertEqual(value["standing"], "HOLD_NO_COMPATIBLE_ROUTE")
        self.assertIsNone(value["selectedRoute"])
        self.assertEqual(len(value["candidates"]), 1)
        self.assertEqual(
            value["candidates"][0]["readiness"]["standing"],
            "NOT_PROBED_STATIC_INCOMPATIBLE",
        )

    def test_chatgpt_flow_does_not_mix_with_generic_routes(self):
        request = self.req(
            providerFlow="chatgpt_agent_automation",
            requiredFeatures=["provider-send-fence"],
        )
        value = R.plan_route(
            request,
            policy=self.policy(),
            readiness_overrides=self.ready("chatgpt-agent-automation-browserless-v1"),
        )
        self.assertEqual(
            value["selectedRoute"]["routeId"], "chatgpt-agent-automation-browserless-v1"
        )
        self.assertEqual(len(value["candidates"]), 1)

    def test_explicit_route_probes_only_the_exact_route(self):
        policy = self.policy()
        calls = []

        def probe(route, required):
            calls.append((route["routeId"], set(required)))
            if route["routeId"] == "jev-fast-windows-v1":
                raise AssertionError("sibling Jev route must not be probed")
            return {"ready": True, "standing": "READY"}

        with mock.patch.object(R, "probe_route", side_effect=probe):
            value = R.plan_route(
                self.req(explicitRouteId="browser-use-browserless-v1"),
                policy=policy,
            )
        self.assertEqual(value["standing"], "SELECTED")
        self.assertEqual(value["selectedRoute"]["routeId"], "browser-use-browserless-v1")
        self.assertEqual(
            calls,
            [("browser-use-browserless-v1", set())],
        )
        self.assertEqual(
            [row["routeId"] for row in value["candidates"]],
            ["browser-use-browserless-v1"],
        )

    def test_retired_windows_cdp_readiness_kind_is_not_dispatchable(self):
        value = R.probe_route(
            {
                "readiness": {
                    "kind": "browser_use_windows_cdp",
                    "scriptPath": "scripts/browser_use_windows_cdp.py",
                }
            },
            set(),
        )
        self.assertEqual(value, {"ready": False, "standing": "UNKNOWN_READINESS_KIND"})

    def test_static_incompatible_exact_route_is_not_readiness_probed(self):
        with mock.patch.object(
            R,
            "probe_route",
            side_effect=AssertionError("incompatible route must not be probed"),
        ):
            value = R.plan_route(
                self.req(
                    requiredFeatures=["tabs"],
                    explicitRouteId="jev-fast-windows-v1",
                ),
                policy=self.policy(),
            )
        self.assertEqual(value["standing"], "HOLD_EXPLICIT_ROUTE_INCOMPATIBLE")
        self.assertEqual(len(value["candidates"]), 1)
        self.assertEqual(
            value["candidates"][0]["readiness"]["standing"],
            "NOT_PROBED_STATIC_INCOMPATIBLE",
        )

    def test_explicit_route_never_silently_falls_back(self):
        value = R.plan_route(
            self.req(explicitRouteId="jev-fast-windows-v1"),
            policy=self.policy(),
            readiness_overrides=self.ready("browser-use-browserless-v1"),
        )
        self.assertEqual(value["standing"], "HOLD_EXPLICIT_ROUTE_NOT_READY")
        self.assertIsNone(value["selectedRoute"])

    def test_incompatible_route_is_not_selected_even_if_ready(self):
        value = R.plan_route(
            self.req(requiredFeatures=["tabs"], explicitRouteId="jev-fast-windows-v1"),
            policy=self.policy(),
            readiness_overrides=self.ready("jev-fast-windows-v1"),
        )
        self.assertEqual(value["standing"], "HOLD_EXPLICIT_ROUTE_INCOMPATIBLE")

    def test_unknown_features_are_rejected_not_guessed(self):
        with self.assertRaisesRegex(ValueError, "unknown browser routing features"):
            R.plan_route(
                self.req(requiredFeatures=["magic-site-understanding"]),
                policy=self.policy(),
                readiness_overrides=self.ready(),
            )

    def test_typed_readiness_receipt_overrides_only_matching_route(self):
        route_id = "browser-harness-windows-real-chrome-v1"
        receipt = {
            "schemaVersion": 1,
            "kind": "ordivon.browser-route-readiness-receipt",
            "routeId": route_id,
            "observerAuthority": "windows_runtime.active_user",
            "readiness": {"ready": True, "standing": "READY"},
            "browserEffectAttempted": False,
            "providerEffectAttempted": False,
        }
        value = R.plan_route_with_receipts(
            self.req(
                requiredFeatures=["observe-structured", "existing-user-session"],
                explicitRouteId=route_id,
            ),
            [receipt],
            policy=self.policy(),
        )
        self.assertEqual(value["standing"], "SELECTED")
        row = value["candidates"][0]
        self.assertEqual(row["readiness"]["observerAuthority"], "windows_runtime.active_user")
        self.assertTrue(row["readiness"]["externalReceipt"])
        self.assertFalse(value["authorityGranted"])
        self.assertFalse(value["executionDispatched"])

    def test_typed_readiness_receipt_rejects_effectful_or_duplicate_evidence(self):
        route_id = "browser-harness-windows-real-chrome-v1"
        base = {
            "schemaVersion": 1,
            "kind": "ordivon.browser-route-readiness-receipt",
            "routeId": route_id,
            "observerAuthority": "windows_runtime.active_user",
            "readiness": {"ready": False, "standing": "DEVTOOLS_ENDPOINT_UNAVAILABLE"},
            "browserEffectAttempted": False,
            "providerEffectAttempted": False,
        }
        effectful = dict(base)
        effectful["browserEffectAttempted"] = True
        with self.assertRaisesRegex(ValueError, "effect-free"):
            R.plan_route_with_receipts(self.req(), [effectful], policy=self.policy())
        with self.assertRaisesRegex(ValueError, "duplicate readiness receipt"):
            R.plan_route_with_receipts(self.req(), [base, dict(base)], policy=self.policy())

    def test_plan_is_digest_stable_for_same_inputs(self):
        a = R.plan_route(
            self.req(),
            policy=self.policy(),
            readiness_overrides=self.ready("browser-use-browserless-v1"),
        )
        b = R.plan_route(
            self.req(),
            policy=self.policy(),
            readiness_overrides=self.ready("browser-use-browserless-v1"),
        )
        self.assertEqual(a["planDigest"], b["planDigest"])
        self.assertEqual(a["requestDigest"], b["requestDigest"])

    def test_cft_human_session_probe_consumes_read_only_adapter_doctor(self):
        route = next(x for x in self.policy()["routes"] if x["routeId"] == "cft-human-session-v1")
        doctor = {
            "healthy": True,
            "standing": "READY",
            "browserEquipment": {
                "equipmentId": "browser:playwright-chromium",
                "executableDigest": "sha256:" + "8" * 64,
                "bindingDigest": "sha256:" + "c" * 64,
            },
            "sessionOwner": "systemd",
            "cdpAuthority": "loopback",
            "humanSurface": "xvfb-x11vnc-novnc",
        }
        calls = []

        def run(args, **_kwargs):
            calls.append(args)
            return (0, doctor, "")

        with mock.patch.object(R, "_subprocess_json", side_effect=run):
            value = R.probe_route(route, {"human-handoff"})
        self.assertTrue(value["ready"])
        self.assertEqual(value["standing"], "READY")
        self.assertEqual(value["sessionOwner"], "systemd")
        self.assertEqual(value["browserEquipmentDigest"], "sha256:" + "8" * 64)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-1], "doctor")
        self.assertNotIn("token", json.dumps(value).lower())

    def test_jev_probe_requires_declared_credentials_without_exposing_values(self):
        route = next(x for x in self.policy()["routes"] if x["routeId"] == "jev-fast-windows-v1")
        fake_status = {
            "healthy": True,
            "chrome": {"version": "152"},
            "packages": {"jevVersion": "0.1.0", "browserHarnessVersion": "0.1.13"},
        }
        with (
            mock.patch.object(R, "_subprocess_json", return_value=(0, fake_status, "")),
            mock.patch.object(R.Path, "is_file", return_value=True),
            mock.patch.dict(R.os.environ, {}, clear=True),
        ):
            value = R._probe_jev(route, {"text-entry"})
        self.assertFalse(value["ready"])
        self.assertEqual(
            value["missingEnvironment"], ["TEXT_MODEL_API_KEY", "TYPESAFE_API_KEY"]
        )
        self.assertNotIn("secret", json.dumps(value).lower())

    def test_jev_probe_accepts_workstation_dpapi_bindings_without_ambient_secrets(self):
        route = next(x for x in self.policy()["routes"] if x["routeId"] == "jev-fast-windows-v1")
        fake_status = {
            "healthy": True,
            "chrome": {"version": "153"},
            "packages": {"jevVersion": "0.1.0", "browserHarnessVersion": "0.1.13"},
            "consumerCredentials": {
                "typesafePresent": True,
                "typesafeDecryptable": True,
                "textModelPresent": True,
                "textModelDecryptable": True,
                "secretValuesReturned": False,
            },
        }
        with (
            mock.patch.object(R, "_subprocess_json", return_value=(0, fake_status, "")),
            mock.patch.object(R.Path, "is_file", return_value=True),
            mock.patch.dict(R.os.environ, {}, clear=True),
        ):
            value = R._probe_jev(route, {"text-entry"})
        self.assertTrue(value["ready"])
        self.assertEqual(value["standing"], "READY")
        self.assertEqual(value["missingEnvironment"], [])
        self.assertNotIn("typesafe-value", json.dumps(value).lower())

    def test_jev_probe_rejects_present_but_undecryptable_dpapi_binding(self):
        route = next(x for x in self.policy()["routes"] if x["routeId"] == "jev-fast-windows-v1")
        fake_status = {
            "healthy": True,
            "chrome": {"version": "153"},
            "packages": {"jevVersion": "0.1.0", "browserHarnessVersion": "0.1.13"},
            "consumerCredentials": {
                "typesafePresent": True,
                "typesafeDecryptable": False,
                "textModelPresent": True,
                "textModelDecryptable": True,
            },
        }
        with (
            mock.patch.object(R, "_subprocess_json", return_value=(0, fake_status, "")),
            mock.patch.object(R.Path, "is_file", return_value=True),
            mock.patch.dict(R.os.environ, {}, clear=True),
        ):
            value = R._probe_jev(route, {"navigate", "click"})
        self.assertFalse(value["ready"])
        self.assertEqual(value["standing"], "CREDENTIAL_MISSING")
        self.assertEqual(value["missingEnvironment"], ["TYPESAFE_API_KEY"])

    def test_policy_is_browser_domain_local_not_global_registry(self):
        text = (ROOT / "scripts/browser_capability_router.py").read_text()
        self.assertIn("global_capability_registry", text)
        self.assertNotIn("HarnessProviderUsePolicy", text)


    def test_cold_browser_use_endpoint_is_ready_on_demand_without_starting_it(self):
        route = {
            "readiness": {
                "kind": "browser_use_browserless",
                "configPath": "/tmp/fake-browser-use.json",
            }
        }

        class Endpoint:
            endpoint_id = "browser-agent-22"
            service_unit = "ordivon-browserless@22.service"
            activation_unit = "ordivon-browser-agent.target"

            def health(self):
                raise AssertionError("cold activatable route must not health-probe inactive carrier")

        class Pool:
            endpoints = (Endpoint(),)

            @classmethod
            def from_dict(cls, _value):
                return cls()

        fake_config = {
            "browserUseExecutable": "/bin/true",
            "browserSubstrate": {"kind": "browserless", "endpoints": []},
        }

        def run(args, **_kwargs):
            if args[:2] == ["/usr/bin/systemctl", "is-enabled"]:
                return __import__("subprocess").CompletedProcess(args, 0, stdout="generated\n", stderr="")
            if args[:3] == ["/usr/bin/systemctl", "is-active", "--quiet"]:
                return __import__("subprocess").CompletedProcess(args, 3, stdout="", stderr="")
            if args[:4] == ["/usr/bin/systemctl", "show", "-p", "LoadState"]:
                return __import__("subprocess").CompletedProcess(args, 0, stdout="loaded\n", stderr="")
            raise AssertionError(args)

        with (
            mock.patch.object(R.Path, "is_file", return_value=True),
            mock.patch.object(R.os, "access", return_value=True),
            mock.patch.object(R, "_read_json", return_value=fake_config),
            mock.patch.dict(
                sys.modules,
                {"browserless_substrate": mock.Mock(BrowserlessPool=Pool)},
            ),
            mock.patch.object(R.subprocess, "run", side_effect=run),
        ):
            value = R._probe_browser_use(route)
        self.assertTrue(value["ready"])
        self.assertEqual(value["standing"], "READY_ON_DEMAND")
        self.assertEqual(value["activatableEndpointIds"], ["browser-agent-22"])
        self.assertEqual(value["healthyEndpointIds"], [])

class BrowserUseBindingTests(unittest.TestCase):
    def test_renderer_accepts_resolved_browser_use_executable(self):
        import browserless_podman_deploy as deploy

        binding = {
            "kind": "network-v2",
            "name": "browserless-prod",
            "namespace": "nv2-browserless-prod",
            "generationDigest": "sha256:" + "3" * 64,
            "serviceUnit": "network-v2-browserless.target",
            "receiptPath": "/receipt",
        }
        value = deploy.render_browser_use_config(
            binding, browser_use_executable="/opt/browser-use/bin/browser-use"
        )
        self.assertEqual(
            value["browserUseExecutable"], "/opt/browser-use/bin/browser-use"
        )

    def test_resolver_falls_back_to_uv_tool_environment(self):
        import browserless_podman_deploy as deploy

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            executable = root / "browser-use"
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
            with (
                mock.patch.object(deploy.shutil, "which", return_value=None),
                mock.patch.object(Path, "home", return_value=root / "home"),
            ):
                expected = root / "home/.local/share/uv/tools/browser-use/bin/browser-use"
                expected.parent.mkdir(parents=True)
                expected.write_bytes(executable.read_bytes())
                expected.chmod(0o755)
                self.assertEqual(deploy.resolve_browser_use_executable(), str(expected.resolve()))


if __name__ == "__main__":
    unittest.main()


class BrowserUsePolicyReadinessTests(unittest.TestCase):
    def test_all_masked_browser_use_endpoints_are_policy_disabled_before_health_probe(self):
        route = {
            "readiness": {
                "kind": "browser_use_browserless",
                "configPath": "/tmp/fake-browser-use.json",
            }
        }

        class Endpoint:
            endpoint_id = "browser-agent-21"
            service_unit = "ordivon-browserless@21.service"

        class Pool:
            endpoints = (Endpoint(),)

            @classmethod
            def from_dict(cls, _value):
                return cls()

            def health(self):
                raise AssertionError("health probe must not run for operator-masked lane")

        fake_config = {
            "browserUseExecutable": "/bin/true",
            "browserSubstrate": {"kind": "browserless", "endpoints": []},
        }
        completed = __import__("subprocess").CompletedProcess(
            [], 1, stdout="masked\n", stderr=""
        )
        with (
            mock.patch.object(R.Path, "is_file", return_value=True),
            mock.patch.object(R, "_read_json", return_value=fake_config),
            mock.patch.dict(
                sys.modules,
                {"browserless_substrate": mock.Mock(BrowserlessPool=Pool)},
            ),
            mock.patch.object(R.subprocess, "run", return_value=completed),
        ):
            value = R._probe_browser_use(route)
        self.assertEqual(value["standing"], "POLICY_DISABLED")
        self.assertFalse(value["ready"])
        self.assertEqual(value["policyDisabledEndpointIds"], ["browser-agent-21"])


def test_selected_real_chrome_route_projects_control_port_adapter():
    policy = R.load_policy()
    request = {
        "schemaVersion": 1,
        "requestId": "control-port-adapter",
        "providerFlow": "generic",
        "requiredFeatures": ["observe-structured", "authenticated-profile"],
        "preferredFeatures": [],
        "explicitRouteId": "browser-harness-windows-real-chrome-v1",
    }
    result = R.plan_route(
        request,
        policy=policy,
        readiness_overrides={
            "browser-harness-windows-real-chrome-v1": {
                "ready": True,
                "standing": "READY",
            }
        },
    )
    assert result["standing"] == "SELECTED"
    assert result["selectedRoute"]["controlPortAdapter"] == "browser-harness-real-chrome-v1"
