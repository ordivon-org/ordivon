from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".agents" / "skills" / "web-provider-routing" / "scripts" / "route.py"
SPEC = importlib.util.spec_from_file_location("web_provider_route", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
R = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = R
SPEC.loader.exec_module(R)

AVAILABLE = {
    "native_connector": {"state": "caller_bound", "reason": "x"},
    "direct_http": {"state": "available", "reason": "x"},
    "firecrawl": {"state": "unavailable", "reason": "x"},
    "windows_real_chrome": {"state": "caller_bound", "reason": "x"},
    "playwright": {"state": "available", "reason": "x"},
    "browser_use": {"state": "available", "reason": "x"},
    "computer_use": {"state": "caller_bound", "reason": "x"},
}


class WebInteractionRouteTests(unittest.TestCase):
    def resolve(self, needs, caller=()):
        with mock.patch.object(R, "census", return_value=AVAILABLE):
            return R.resolve(needs, caller_available=caller)

    def test_plain_read_uses_http_not_browser(self):
        d = self.resolve(R.TaskNeeds())
        self.assertEqual(d["selectedRoute"], "direct_http")

    def test_native_connector_precedes_other_routes_when_caller_proves_it(self):
        d = self.resolve(
            R.TaskNeeds(native_provider_available=True), ("native_connector",)
        )
        self.assertEqual(d["selectedRoute"], "native_connector")

    def test_site_scale_prefers_firecrawl_only_when_actually_available(self):
        a = dict(AVAILABLE)
        a["firecrawl"] = {"state": "available", "reason": "x"}
        with mock.patch.object(R, "census", return_value=a):
            d = R.resolve(R.TaskNeeds(site_scale_web_acquisition=True))
        self.assertEqual(d["selectedRoute"], "firecrawl")

    def test_studied_but_unavailable_firecrawl_does_not_silently_shrink_site_scale_task(
        self,
    ):
        d = self.resolve(R.TaskNeeds(site_scale_web_acquisition=True))
        self.assertIsNone(d["selectedRoute"])
        self.assertEqual(d["standing"], "NO_ADMITTED_PROVIDER")
        self.assertEqual(d["considered"][0]["route"], "firecrawl")
        self.assertEqual(d["considered"][0]["standing"], "not_available")

    def test_existing_user_session_requires_interaction(self):
        with self.assertRaises(ValueError):
            R.TaskNeeds(requires_existing_user_session=True)

    def test_existing_user_session_requires_fresh_caller_proof(self):
        needs = R.TaskNeeds(
            requires_interaction=True, requires_existing_user_session=True
        )
        d = self.resolve(needs)
        self.assertEqual(d["standing"], "NO_ADMITTED_PROVIDER")
        self.assertIsNone(d["selectedRoute"])
        d = self.resolve(needs, ("windows_real_chrome",))
        self.assertEqual(d["selectedRoute"], "windows_real_chrome")

    def test_existing_user_session_skill_exposes_bounded_real_chrome_control(self):
        skill = (
            ROOT / ".agents" / "skills" / "web-provider-routing" / "SKILL.md"
        ).read_text(encoding="utf-8")
        for helper in (
            "click_at_xy",
            "type_text",
            "goto_url",
            "window.scrollBy",
            "page.back",
        ):
            self.assertIn(helper, skill)
        self.assertIn("re-observe", skill.lower())
        self.assertIn("provider.commit", skill)
        self.assertIn("not", skill[skill.index("provider.commit") - 120 : skill.index("provider.commit") + 160].lower())

    def test_known_browser_flow_uses_available_playwright(self):
        d = self.resolve(
            R.TaskNeeds(requires_interaction=True, deterministic_browser_flow=True)
        )
        self.assertEqual(d["selectedRoute"], "playwright")

    def test_known_browser_flow_accepts_caller_admitted_playwright(self):
        a = dict(AVAILABLE)
        a["playwright"] = {"state": "task_local", "reason": "x"}
        with mock.patch.object(R, "census", return_value=a):
            d = R.resolve(
                R.TaskNeeds(requires_interaction=True, deterministic_browser_flow=True),
                caller_available=("playwright",),
            )
        self.assertEqual(d["selectedRoute"], "playwright")

    def test_known_browser_flow_falls_to_browser_use_when_playwright_unavailable(self):
        a = dict(AVAILABLE)
        a["playwright"] = {"state": "unavailable", "reason": "x"}
        with mock.patch.object(R, "census", return_value=a):
            d = R.resolve(
                R.TaskNeeds(requires_interaction=True, deterministic_browser_flow=True)
            )
        self.assertEqual(d["selectedRoute"], "browser_use")

    def test_unknown_interactive_browser_uses_browser_use(self):
        d = self.resolve(
            R.TaskNeeds(requires_interaction=True, adaptive_browser_reasoning=True)
        )
        self.assertEqual(d["selectedRoute"], "browser_use")

    def test_desktop_requires_explicit_caller_capability(self):
        needs = R.TaskNeeds(requires_interaction=True, requires_desktop_gui=True)
        d = self.resolve(needs)
        self.assertEqual(d["standing"], "NO_ADMITTED_PROVIDER")
        d = self.resolve(needs, ("computer_use",))
        self.assertEqual(d["selectedRoute"], "computer_use")

    def test_playwright_health_accepts_complete_workstation_binding(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            tool = Path(td) / "binding"
            tool.write_text(
                '#!/bin/sh\necho \'{"state":"AVAILABLE","bindingDigest":"sha256:x","commandPrefix":["/usr/bin/node","/opt/pw.js"],"environment":{"PLAYWRIGHT_BROWSERS_PATH":"/cache"},"identity":{"browserExecutableDigest":"sha256:b","cliEntrypointDigest":"sha256:c"}}\'\n'
            )
            tool.chmod(0o755)
            with mock.patch.object(R, "PLAYWRIGHT_BINDING", tool):
                value = R._playwright_health()
        self.assertEqual(value["state"], "available")
        self.assertEqual(value["bindingTool"], str(tool))

    def test_browser_use_health_accepts_cold_on_demand_doctor(self):
        import json
        import tempfile

        doctor = {
            "browserlessEndpointId": "browser-agent-22",
            "browserlessHealth": {"healthy": False, "detail": "curl-rc-7"},
            "browserlessStanding": "READY_ON_DEMAND",
            "activeBrowserlessSessions": None,
            "credentialsExposed": False,
            "arbitraryPythonExposed": False,
            "controlImplementation": "browser-use-cli/browser-harness",
            "browserInstanceOwner": "browserless",
            "nextActionDecisionOwner": "caller-agent",
            "autonomousPythonAgentDispatched": False,
            "browserHarnessVersion": "0.1.13",
        }
        proc = mock.Mock(returncode=0, stdout=json.dumps(doctor) + "\n", stderr="")
        config = {
            "browserSubstrate": {
                "endpoints": [{"id": "browser-agent-22"}]
            }
        }
        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "browser-use.json"
            action_path = Path(td) / "browser_use_browserless.py"
            config_path.write_text(json.dumps(config))
            action_path.write_text("#!/usr/bin/env python3\n")
            with (
                mock.patch.object(R, "BROWSER_USE_CONFIG", config_path),
                mock.patch.object(R, "BROWSER_USE_ACTION", action_path),
                mock.patch.object(R.subprocess, "run", return_value=proc),
            ):
                value = R._browser_use_health()
        self.assertEqual(value["state"], "available")
        self.assertEqual(value["lifecycleStanding"], "READY_ON_DEMAND")
        self.assertEqual(value["controlImplementation"], "browser-use-cli/browser-harness")
        self.assertEqual(value["browserInstanceOwner"], "browserless")
        self.assertEqual(value["nextActionDecisionOwner"], "caller-agent")
        self.assertFalse(value["autonomousPythonAgentDispatched"])
        self.assertEqual(value["browserHarnessVersion"], "0.1.13")

    def test_browser_use_health_falls_back_to_cold_activation_when_legacy_doctor_fails(self):
        import json
        import tempfile

        config = {
            "browserSubstrate": {
                "endpoints": [
                    {
                        "id": "browser-agent-22",
                        "serviceUnit": "ordivon-browserless@22.service",
                        "activationUnit": "ordivon-browser-agent.target",
                    }
                ]
            }
        }

        def run(args, **_kwargs):
            if args[:2] == ["/usr/bin/python3", str(R.BROWSER_USE_ACTION)]:
                return mock.Mock(returncode=1, stdout="", stderr="curl-rc-7")
            if args[:2] == ["/usr/bin/systemctl", "is-enabled"]:
                return mock.Mock(returncode=0, stdout="disabled\n", stderr="")
            if args[:4] == ["/usr/bin/systemctl", "show", "-p", "LoadState"]:
                return mock.Mock(returncode=0, stdout="loaded\n", stderr="")
            raise AssertionError(args)

        with tempfile.TemporaryDirectory() as td:
            config_path = Path(td) / "browser-use.json"
            action_path = Path(td) / "browser_use_browserless.py"
            config_path.write_text(json.dumps(config))
            action_path.write_text("#!/usr/bin/env python3\n")
            with (
                mock.patch.object(R, "BROWSER_USE_CONFIG", config_path),
                mock.patch.object(R, "BROWSER_USE_ACTION", action_path),
                mock.patch.object(R.subprocess, "run", side_effect=run),
            ):
                value = R._browser_use_health()

        self.assertEqual(value["state"], "available")
        self.assertEqual(value["lifecycleStanding"], "READY_ON_DEMAND")
        self.assertEqual(value["endpointId"], "browser-agent-22")

    def test_invalid_mixed_browser_semantics_rejected(self):
        with self.assertRaises(ValueError):
            R.TaskNeeds(
                requires_interaction=True,
                deterministic_browser_flow=True,
                adaptive_browser_reasoning=True,
            )

    def test_caller_cannot_invent_browser_use_availability(self):
        with self.assertRaises(ValueError):
            self.resolve(R.TaskNeeds(), ("browser_use",))


if __name__ == "__main__":
    unittest.main()


def test_canonical_browser_route_skill_distinguishes_cli_harness_from_python_agent():
    skill = (ROOT / '.agents/skills/web-provider-routing/SKILL.md').read_text()
    assert 'Browser Use CLI' in skill
    assert 'Browser Harness' in skill
    assert 'Browserless' in skill
    assert 'Python Agent' in skill
    assert 'browser-agent-22' in skill
    assert 'windows_real_chrome' in skill
    assert 'caller' in skill.lower()
    assert 'authenticated' in skill.lower()
    assert 'catalogs/capabilities/providers/browser-use.md' in skill


def test_catalog_identifies_installed_execution_layers_without_equating_lanes():
    catalog = (ROOT / 'catalogs/capabilities/providers/browser-use.md').read_text()
    assert 'Browser Use CLI' in catalog
    assert 'Browser Harness 0.1.13' in catalog
    assert 'Browserless' in catalog
    assert 'Python Agent' in catalog
    assert 'browser-agent-22' in catalog
    assert 'chatgpt-carrier-11/12/13' in catalog


def test_structured_browser_use_profile_never_claims_logged_in_real_chrome_or_autonomous_python_agent():
    import json
    data = json.loads((ROOT / '.agents/skills/web-provider-routing/references/web-interaction-r1.json').read_text())
    routes = {r['id']: r for r in data['routes']}
    isolated = routes['browser_use']
    real = routes['windows_real_chrome']
    assert 'Browser Harness' in isolated['semanticObject']
    assert 'Browserless' in isolated['semanticObject']
    assert any('existing authenticated Chrome profile' in x for x in isolated['escalateWhen'])
    assert any('Python Agent' in x for x in isolated['escalateWhen'])
    assert any('existing user-owned login/profile' in x for x in real['useWhen'])
