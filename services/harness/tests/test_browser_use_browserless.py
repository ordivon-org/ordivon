from __future__ import annotations
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


class BrowserUseBrowserlessTests(unittest.TestCase):
    def binding(self):
        return {
            "kind": "network-v2",
            "name": "browserless-prod",
            "namespace": "nv2-browserless-prod",
            "generationDigest": "sha256:" + "3" * 64,
            "serviceUnit": "network-v2-browserless.target",
            "receiptPath": "/receipt",
        }

    def test_browser_use_pool_is_separate_from_agent_birth_pool(self):
        import browserless_podman_deploy as deploy

        birth = deploy.render_config(self.binding())
        browser = deploy.render_browser_use_config(self.binding(), browser_use_executable="/bin/true")
        self.assertEqual(
            [x["id"] for x in birth["browserSubstrate"]["endpoints"]],
            ["chatgpt-carrier-11", "chatgpt-carrier-12", "chatgpt-carrier-13"],
        )
        self.assertEqual(
            [x["id"] for x in browser["browserSubstrate"]["endpoints"]], ["browser-agent-22"]
        )
        self.assertTrue(
            set(x["id"] for x in birth["browserSubstrate"]["endpoints"]).isdisjoint(
                x["id"] for x in browser["browserSubstrate"]["endpoints"]
            )
        )

    def test_launcher_rejects_non_browser_agent_endpoint(self):
        import browser_use_browserless as launcher

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            token = root / "token"
            token.write_text("x" * 32)
            cfg = root / "cfg.json"
            cfg.write_text(
                json.dumps(
                    {
                        "kind": "ordivon.browser-use-browserless-pool",
                        "browserUseExecutable": "/bin/true",
                        "browserSubstrate": {
                            "kind": "browserless",
                            "endpoints": [
                                {
                                    "id": "chatgpt-carrier-11",
                                    "websocketEndpoint": "ws://127.0.0.1:1/chromium",
                                    "httpEndpoint": "http://127.0.0.1:1",
                                    "tokenFile": str(token),
                                }
                            ],
                        },
                    }
                )
            )
            with self.assertRaisesRegex(ValueError, "browser-agent"):
                launcher.load_config(cfg)

    def test_generated_action_process_does_not_receive_token_bearing_cdp_env(self):
        import browser_use_browserless as launcher

        class Endpoint:
            endpoint_id = "browser-agent-21"

            def authenticated_operator_connection_endpoint(self, timeout_ms=None):
                return "ws://secret.example/chromium?token=TOPSECRET"

        calls = []

        def fake_run(executable, program, env, timeout=90):
            calls.append((program, env))
            return mock.Mock(returncode=0, stdout="ok\n", stderr="")

        with mock.patch.object(launcher, "_run_browser_use", side_effect=fake_run):
            rc = launcher._execute_generated(
                "/bin/browser-use", Endpoint(), "task:1", launcher.program_tabs()
            )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 2)
        self.assertIn("TOPSECRET", calls[0][1]["BU_CDP_WS"])
        self.assertNotIn("BU_CDP_WS", calls[1][1])
        self.assertNotIn("BU_CDP_URL", calls[1][1])
        self.assertEqual(calls[1][1]["BH_REQUIRE_EXISTING_DAEMON"], "1")

    def test_ensure_daemon_activates_explicit_cold_lane_before_cdp(self):
        import browser_use_browserless as launcher

        class Endpoint:
            endpoint_id = "browser-agent-22"
            activation_unit = "ordivon-browser-agent.target"

            def ensure_active(self, start_timeout_seconds=20.0):
                self.timeout = start_timeout_seconds
                return {"healthy": True, "lifecycleStarted": True}

            def authenticated_operator_connection_endpoint(self, timeout_ms=None):
                return "ws://127.0.0.1:13122/chromium?token=secret"

        endpoint = Endpoint()
        with mock.patch.object(
            launcher,
            "_run_browser_use",
            return_value=mock.Mock(returncode=0, stdout="{}", stderr=""),
        ) as run:
            launcher.ensure_daemon("/bin/browser-use", endpoint, "task:1")
        self.assertEqual(endpoint.timeout, 20.0)
        self.assertEqual(run.call_count, 1)


    def test_systemd_owner_unit_escapes_runtime_attempt_lifetime(self):
        import browser_use_browserless as launcher

        endpoint = mock.Mock()
        started = mock.Mock(returncode=0, stdout="", stderr="")
        ready = mock.Mock(returncode=0, stdout='{"standing":"DAEMON_READY"}\n', stderr="")
        with (
            mock.patch.object(launcher.subprocess, "run", return_value=started) as systemd,
            mock.patch.object(launcher, "_run_browser_use", return_value=ready) as run,
        ):
            launcher.ensure_daemon(
                "/bin/browser-use",
                endpoint,
                "task:cross-job",
                "ordivon-browser-use-daemon@.service",
            )
        unit = launcher.daemon_owner_unit(
            "ordivon-browser-use-daemon@.service", "task:cross-job"
        )
        systemd.assert_called_once_with(
            ["/usr/bin/systemctl", "start", unit],
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[2]["BH_REQUIRE_EXISTING_DAEMON"], "1")
        self.assertNotIn("BU_CDP_WS", run.call_args.args[2])

    def test_daemon_owner_unit_is_digest_named_and_bounded(self):
        import browser_use_browserless as launcher

        unit = launcher.daemon_owner_unit(
            "ordivon-browser-use-daemon@.service", "task:paper3"
        )
        self.assertRegex(
            unit, r"^ordivon-browser-use-daemon@ordivon-bu-[0-9a-f]{24}\.service$"
        )
        with self.assertRaisesRegex(ValueError, "invalid"):
            launcher.daemon_owner_unit("../../bad@.service", "task:paper3")

    def test_close_reclaims_explicit_cold_lane_only_after_session_close(self):
        import browser_use_browserless as launcher

        class Endpoint:
            endpoint_id = "browser-agent-22"
            idle_stop_units = (
                "ordivon-browser-agent.target",
                "ordivon-browserless@22.service",
            )

            def authenticated_operator_connection_endpoint(self, timeout_ms=None):
                return "ws://127.0.0.1:13122/chromium?token=secret"

            def release_if_idle(self):
                return {
                    "standing": "COLD",
                    "stoppedUnits": list(self.idle_stop_units),
                }

        with mock.patch.object(
            launcher.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout="", stderr=""),
        ):
            value = launcher.close_session("/bin/browser-use", Endpoint(), "task:1")
        self.assertEqual(value["standing"], "CLOSED")
        self.assertEqual(value["lifecycle"]["standing"], "COLD")

    def test_doctor_reports_cold_lane_ready_on_demand_without_session_probe(self):
        import browser_use_browserless as launcher

        class Endpoint:
            endpoint_id = "browser-agent-22"
            service_unit = "ordivon-browserless@22.service"
            activation_unit = "ordivon-browser-agent.target"

            def health(self):
                return {"id": self.endpoint_id, "healthy": False, "detail": "curl-rc-7"}

            def sessions(self):
                raise AssertionError("cold doctor must not query sessions")

        def run(args, **_kwargs):
            if args == ["/bin/browser-use", "--version"]:
                return __import__("subprocess").CompletedProcess(
                    args, 0, stdout="browser-use 0.test\n", stderr=""
                )
            if args[:2] == ["/usr/bin/systemctl", "is-enabled"]:
                return __import__("subprocess").CompletedProcess(
                    args, 0, stdout="disabled\n", stderr=""
                )
            if args[:4] == ["/usr/bin/systemctl", "show", "-p", "LoadState"]:
                return __import__("subprocess").CompletedProcess(
                    args, 0, stdout="loaded\n", stderr=""
                )
            raise AssertionError(args)

        with mock.patch.object(launcher.subprocess, "run", side_effect=run):
            value = launcher.doctor("/bin/browser-use", Endpoint(), "task:cold")

        self.assertEqual(value["browserlessStanding"], "READY_ON_DEMAND")
        self.assertEqual(value["controlImplementation"], "browser-use-cli/browser-harness")
        self.assertEqual(value["browserInstanceOwner"], "browserless")
        self.assertEqual(value["nextActionDecisionOwner"], "caller-agent")
        self.assertFalse(value["autonomousPythonAgentDispatched"])
        self.assertEqual(value["browserHarnessVersion"], "browser-use 0.test")
        self.assertIsNone(value["activeBrowserlessSessions"])
        self.assertFalse(value["browserlessHealth"]["healthy"])

    def test_doctor_preserves_browserless_health_when_session_observation_fails(self):
        import browser_use_browserless as launcher

        class Endpoint:
            endpoint_id = "browser-agent-22"

            def health(self):
                return {"id": self.endpoint_id, "healthy": True, "status": 204}

            def sessions(self):
                from browserless_substrate import BrowserlessUnavailable

                raise BrowserlessUnavailable(
                    "Browserless sessions observation failed: curl-rc-7"
                )

        with mock.patch.object(
            launcher.subprocess,
            "run",
            return_value=__import__("subprocess").CompletedProcess(
                ["/bin/browser-use", "--version"],
                0,
                stdout="browser-use 0.test\n",
                stderr="",
            ),
        ):
            value = launcher.doctor("/bin/browser-use", Endpoint(), "task:session-race")

        self.assertEqual(value["browserlessStanding"], "READY")
        self.assertIsNone(value["activeBrowserlessSessions"])
        self.assertEqual(value["sessionObservationStanding"], "UNAVAILABLE")
        self.assertEqual(
            value["sessionObservationDetail"],
            "Browserless sessions observation failed: curl-rc-7",
        )
        self.assertTrue(value["browserlessHealth"]["healthy"])


    def test_public_surface_is_structured_not_arbitrary_python(self):
        import browser_use_browserless as launcher

        text = (ROOT / "scripts/browser_use_browserless.py").read_text()
        self.assertNotIn("sys.stdin.read()", text)
        self.assertNotIn('sub.add_parser("run")', text)
        for action in (
            "open",
            "observe",
            "click",
            "input",
            "scroll",
            "back",
            "tabs",
            "close",
            "doctor",
        ):
            self.assertIn(f'add_parser("{action}")', text)
        click = launcher.program_click(2, "button", "Submit")
        self.assertIn("affordance-changed", click)
        self.assertIn("Submit", click)
        scroll = launcher.program_scroll(850)
        self.assertIn("window.scrollBy", scroll)
        self.assertIn("window.scrollY", scroll)
        self.assertNotIn("\nscroll(", scroll)
        with self.assertRaisesRegex(ValueError, "permits only"):
            launcher.program_open("file:///etc/passwd")

    def test_target_program_scrolls_exact_affordance_into_view_and_recomputes_box_before_effect(self):
        import browser_use_browserless as launcher

        click = launcher.program_click(0, "link", "Learn more")
        scroll = 'cdp("DOM.scrollIntoViewIfNeeded", backendNodeId=row["backendDOMNodeId"])'
        recompute = 'cdp("DOM.getBoxModel", backendNodeId=row["backendDOMNodeId"])'
        effect = 'click_at_xy(row["x"],row["y"])'
        self.assertIn(scroll, click)
        self.assertGreaterEqual(click.count(recompute), 1)
        self.assertLess(click.index(scroll), click.index(effect))
        self.assertLess(click.rindex(recompute), click.index(effect))

    def test_session_name_is_deterministic_and_safe(self):
        import browser_use_browserless as launcher

        a = launcher.session_name("task:paper1-A01")
        b = launcher.session_name("task:paper1-A01")
        self.assertEqual(a, b)
        self.assertRegex(a, r"^ordivon-bu-[0-9a-f]{24}$")
        with self.assertRaises(ValueError):
            launcher.session_name("../bad")


if __name__ == "__main__":
    unittest.main()
