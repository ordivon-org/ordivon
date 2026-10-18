import json
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from scripts.browser_security_witness_source import (
    _browser_binary_digest,
    _cloudflare_trace,
    _collect_host_facts,
    _collect_neutral_header_order,
    _loopback_probe_proxy,
    assemble_manifest,
    browserless_container_name,
    normalize_effective_launch_argv,
    normalize_execution_contexts,
    profile_cookie_metadata,
)


D_BROWSER = "sha256:" + "a" * 64
D_NETWORK = "sha256:" + "b" * 64


class BrowserSecurityWitnessSourceTests(unittest.TestCase):
    def test_browserless_container_name_uses_endpoint_suffix(self) -> None:
        self.assertEqual(browserless_container_name("chatgpt-carrier-11"), "ordivon-browserless-11")
        with self.assertRaisesRegex(ValueError, "numeric suffix"):
            browserless_container_name("chatgpt-carrier-primary")

    @patch("scripts.browser_security_witness_source.profile_cookie_metadata", return_value={"cookieRows": 3, "cookieHosts": 2})
    @patch("scripts.browser_security_witness_source._font_resolution", return_value="Font Family")
    @patch("scripts.browser_security_witness_source._browser_binary_digest", return_value=D_BROWSER)
    @patch("scripts.browser_security_witness_source._container_image_identity", return_value="sha256:image")
    def test_collect_host_facts_keeps_host_control_plane_outside_browser_netns(
        self, image, browser_digest, font_resolution, profile_metadata
    ) -> None:
        facts = _collect_host_facts("chatgpt-carrier-11")
        self.assertEqual(facts["containerImageIdentity"], "sha256:image")
        self.assertEqual(facts["browserBinaryDigest"], D_BROWSER)
        self.assertEqual(facts["profileMetadata"], {"cookieRows": 3, "cookieHosts": 2})
        self.assertEqual(facts["fontResolution"]["Arial"], "Font Family")

    @patch("scripts.browser_security_witness_source.subprocess.run")
    def test_browser_binary_digest_discovers_versioned_chromium_path(self, run) -> None:
        run.side_effect = [
            Mock(
                stdout="/usr/local/bin/playwright-browsers/chromium-9999/chrome-linux64/chrome\n",
                returncode=0,
            ),
            Mock(stdout=("c" * 64) + "  /path/chrome\n", returncode=0),
        ]
        self.assertEqual(_browser_binary_digest("ordivon-browserless-91"), "sha256:" + "c" * 64)
        self.assertIn("find /usr/local/bin/playwright-browsers", run.call_args_list[0].args[0][-1])
        self.assertEqual(
            run.call_args_list[1].args[0][-1],
            "/usr/local/bin/playwright-browsers/chromium-9999/chrome-linux64/chrome",
        )

    @patch("scripts.browser_security_witness_source.subprocess.run")
    def test_browser_binary_digest_rejects_ambiguous_chromium_layout(self, run) -> None:
        run.return_value = Mock(
            stdout=(
                "/usr/local/bin/playwright-browsers/chromium-a/chrome-linux64/chrome\n"
                "/usr/local/bin/playwright-browsers/chromium-b/chrome-linux64/chrome\n"
            ),
            returncode=0,
        )
        with self.assertRaisesRegex(RuntimeError, "exactly one Chromium"):
            _browser_binary_digest("ordivon-browserless-91")

    def test_loopback_probe_proxy_reuses_production_proxy_with_narrow_bypass(self) -> None:
        self.assertEqual(
            _loopback_probe_proxy(
                (
                    "--proxy-server=http://10.252.246.2:19680",
                    "--proxy-bypass-list=<-loopback>",
                    "--disable-quic",
                )
            ),
            {
                "server": "http://10.252.246.2:19680",
                "bypass": "127.0.0.1,localhost",
            },
        )
        with self.assertRaisesRegex(RuntimeError, "exactly one --proxy-server"):
            _loopback_probe_proxy(("--disable-quic",))

    def test_neutral_header_probe_uses_temporary_loopback_bypass_context(self) -> None:
        browser = Mock()
        probe_context = browser.new_context.return_value
        probe_page = probe_context.new_page.return_value
        server = Mock(server_port=32123, header_order=["Host", "Connection"])
        server.captured.wait.return_value = True

        value = _collect_neutral_header_order(
            browser,
            server,
            ("--proxy-server=http://10.252.246.2:19680",),
        )

        self.assertEqual(value, ["Host", "Connection"])
        browser.new_context.assert_called_once_with(
            proxy={
                "server": "http://10.252.246.2:19680",
                "bypass": "127.0.0.1,localhost",
            }
        )
        probe_page.goto.assert_called_once_with(
            "http://127.0.0.1:32123/probe",
            wait_until="domcontentloaded",
            timeout=30_000,
        )
        probe_context.close.assert_called_once_with()

    @patch("scripts.browser_security_witness_source.urllib.request.build_opener")
    def test_cloudflare_trace_uses_production_proxy(self, build_opener) -> None:
        response = build_opener.return_value.open.return_value
        response.__enter__.return_value.read.return_value = (
            b"loc=SG\ncolo=SIN\nhttp=http/1.1\ntls=TLSv1.3\nwarp=off\n"
        )

        value = _cloudflare_trace("http://10.252.246.2:19680")

        handler = build_opener.call_args.args[0]
        self.assertEqual(
            handler.proxies,
            {
                "http": "http://10.252.246.2:19680",
                "https": "http://10.252.246.2:19680",
            },
        )
        build_opener.return_value.open.assert_called_once_with(
            "https://www.cloudflare.com/cdn-cgi/trace", timeout=10
        )
        self.assertEqual(value["loc"], "SG")
        self.assertEqual(value["colo"], "SIN")
        self.assertEqual(value["observer"], "python-urllib")

    def test_profile_cookie_metadata_reads_counts_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Cookies"
            db = sqlite3.connect(path)
            try:
                db.execute("CREATE TABLE cookies(host_key TEXT, name TEXT, value TEXT)")
                db.executemany(
                    "INSERT INTO cookies(host_key,name,value) VALUES(?,?,?)",
                    [
                        ("a.example", "session", "secret-one"),
                        ("a.example", "prefs", "secret-two"),
                        ("b.example", "session", "secret-three"),
                    ],
                )
                db.commit()
            finally:
                db.close()
            value = profile_cookie_metadata(path)
            self.assertEqual(value, {"cookieRows": 3, "cookieHosts": 2})
            self.assertNotIn("secret", json.dumps(value).lower())

    def test_effective_launch_argv_normalizes_only_transient_debug_port(self) -> None:
        argv = [
            "/path/to/chrome",
            "--enable-automation",
            "--remote-debugging-port=34071",
            "--user-data-dir=/data",
            "--disable-features=Translate,MediaRouter",
            "about:blank",
        ]
        self.assertEqual(
            normalize_effective_launch_argv(argv),
            [
                "--enable-automation",
                "--remote-debugging-port=<ephemeral>",
                "--user-data-dir=/data",
                "--disable-features=Translate,MediaRouter",
                "about:blank",
            ],
        )

    def test_execution_context_normalization_erases_invocation_suffix(self) -> None:
        contexts = [
            {"name": "", "auxData": {"isDefault": True, "frameId": "main"}},
            {
                "name": "__playwright_utility_world_page@a1b2c3",
                "auxData": {"isDefault": False, "frameId": "main"},
            },
            {"name": "", "auxData": {"isDefault": True, "frameId": "child"}},
            {
                "name": "__playwright_utility_world_page@different",
                "auxData": {"isDefault": False, "frameId": "child"},
            },
        ]
        self.assertEqual(
            normalize_execution_contexts(contexts),
            ["default", "playwright-utility", "default", "playwright-utility"],
        )

    def test_manifest_is_security_collector_shape_and_has_no_challenge_oracle(self) -> None:
        manifest = assemble_manifest(
            witness_id="w-1",
            browser_binary_digest=D_BROWSER,
            control_layer={"routeFamily": "browserless/chromium"},
            network_authority={"generationDigest": D_NETWORK, "kind": "network-v2"},
            readings=[
                {
                    "detectorId": "cf04-browser-js-presentation",
                    "family": "CF04",
                    "detectorVersion": "harness-r1",
                    "coverage": "page-visible browser presentation",
                    "publicObservation": {"navigatorWebdriver": True},
                }
            ],
        )
        self.assertEqual(
            set(manifest),
            {
                "schemaVersion",
                "witnessId",
                "browserBinaryDigest",
                "controlLayer",
                "networkAuthority",
                "readings",
                "challengeStanding",
            },
        )
        self.assertIsNone(manifest["challengeStanding"])
        encoded = json.dumps(manifest, sort_keys=True)
        self.assertNotIn("sendAttempted", encoded)
        self.assertNotIn("providerEffectAttempted", encoded)


if __name__ == "__main__":
    unittest.main()
