from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

RUNTIME_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RUNTIME_ROOT / "scripts"))
from qualify_focused_evidence import qualified_report, selected_tests, unique_object  # noqa: E402

TAXONOMY = RUNTIME_ROOT / "planning" / "test-taxonomy-r1.json"
POSITIVE_TEST = "settlement_refines_the_product_of_lifecycle_custody_and_result"
LEGACY_TEST = "public_requests_reject_unknown_fields_and_path_escape"
LIB = "ordivon-runtime-core"
PG_CASE = "runtime::pg_runtime::reconciliation::tests::recovery_projection_contract_tests::" + POSITIVE_TEST
ZERO_MATCH_TEST = "ordivon_zero_match_probe_must_not_exist"


class FocusedVerificationContractTests(unittest.TestCase):
    def test_taxonomy_declares_fail_closed_focused_verifier(self) -> None:
        data = json.loads(TAXONOMY.read_text(encoding="utf-8"))
        contract = data["focusedVerification"]
        self.assertEqual(contract["id"], "R01-V1")
        self.assertEqual(contract["provider"], "cargo-nextest")
        self.assertEqual(contract["entrypoint"], "mise run test:focused")
        self.assertEqual(contract["selectorEnv"], "RUNTIME_TEST_EXPR")
        self.assertEqual(contract["zeroMatchStanding"], "FAIL_CLOSED")
        self.assertIn("matched(selector) >= 1", contract["formalObligation"])

    def test_nextest_source_is_official_version_matched_and_checksum_pinned(self) -> None:
        """The root CI toolchain must not require a third-party release proxy."""
        mise = tomllib.loads((RUNTIME_ROOT / "mise.toml").read_text(encoding="utf-8"))
        nextest = mise["tools"]["http:cargo-nextest"]
        version = nextest["version"]
        expected_assets = {
            "linux-x64": "x86_64-unknown-linux-gnu.tar.gz",
            "windows-x64": "x86_64-pc-windows-msvc.zip",
        }
        self.assertEqual(set(nextest["platforms"]), set(expected_assets))
        for platform, suffix in expected_assets.items():
            with self.subTest(platform=platform):
                artifact = nextest["platforms"][platform]
                expected_url = (
                    "https://github.com/nextest-rs/nextest/releases/download/"
                    f"cargo-nextest-{version}/cargo-nextest-{version}-{suffix}"
                )
                self.assertEqual(artifact["url"], expected_url)
                self.assertRegex(artifact["checksum"], r"^sha256:[0-9a-f]{64}$")
                self.assertIs(type(artifact["size"]), int)
                self.assertGreater(artifact["size"], 0)

    @staticmethod
    def run_focused(selector=None, profile=None, *, batch=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNTIME_TEST_")}
        if selector is not None:
            env["RUNTIME_TEST_EXPR"] = selector
        if batch is not None:
            env["RUNTIME_TEST_EXPR_BATCH"] = "\n".join(batch)
        if profile is not None:
            env["RUNTIME_TEST_PROFILE"] = profile
        return subprocess.run(
            ["mise", "run", "test:focused"], cwd=RUNTIME_ROOT, env=env,
            text=True, capture_output=True, timeout=180 if batch is not None else 120, close_fds=False,
        )

    def receipts(self, result, code=0):
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        receipts = [row for row in rows if row.get("standing") == "QUALIFIED_FOCUSED_PASS"]
        self.assertEqual(bool(receipts), code == 0, result.stdout + result.stderr)
        for row in receipts:
            self.assertEqual(sum(map(len, row["executedByBinary"].values())), row["tests"])
            self.assertGreaterEqual(row["registeredCount"], row["tests"])
            self.assertTrue(row["buildHostTriple"])
            for field in ("inventorySha256", "junitSha256", "archiveSha256"):
                self.assertRegex(row[field], r"^[0-9a-f]{64}$")
        return receipts

    def test_zero_matches_fail_with_native_no_tests_exit(self):
        for profile, case in ((None, ZERO_MATCH_TEST), ("legacy", POSITIVE_TEST), ("archive", LEGACY_TEST)):
            with self.subTest(profile=profile):
                self.receipts(self.run_focused(f"test({case})", profile), code=4)

    def test_default_pg_and_explicit_legacy_consumer(self):
        expected = tomllib.loads((RUNTIME_ROOT / "mise.toml").read_text(encoding="utf-8"))[
            "tools"
        ]["http:cargo-nextest"]["version"]
        for profile, feature, case in (
            (None, "postgres-registry-admission", PG_CASE),
            ("legacy", "transactional-runtime", "universal::tests::" + LEGACY_TEST),
        ):
            with self.subTest(profile=profile):
                result = self.run_focused(profile=profile)
                receipt, = self.receipts(result)
                self.assertEqual(receipt["executedByBinary"], {LIB: [case]})
                self.assertIn(f"qualified cargo-nextest {expected}", result.stdout)
                if profile == "legacy":
                    self.assertIn("reused installed cargo-nextest", result.stdout)
                self.assertIn(f"Runtime focused feature: {feature}", result.stdout)

    def test_batch_reuses_one_archive_but_runs_distinct_consumers(self):
        first, second = self.receipts(self.run_focused(
            batch=[f"test({POSITIVE_TEST})", "test(source_identity_must_be_present)"]
        ))
        self.assertEqual(first["executedByBinary"], {LIB: [PG_CASE]})
        self.assertEqual(second["executedByBinary"], {LIB: ["pg_admission::contract_tests::source_identity_must_be_present"]})
        self.assertEqual(first["archiveSha256"], second["archiveSha256"])
        for field in ("runId", "inventorySha256", "junitSha256"):
            self.assertNotEqual(first[field], second[field])

    def test_archive_profile_runs_real_integration_binary(self):
        receipt, = self.receipts(self.run_focused(profile="archive"))
        self.assertEqual(receipt["executedByBinary"], {LIB + "::archive_migration_properties": [
            "migrated_unknown_recovery_cannot_become_absent",
            "real_migration_archive_refinement",
            "stateful::archive_stateful_transaction_refinement",
            "stateful::archive_wal_abrupt_process_exit_refinement",
        ]})

    def test_same_name_in_two_real_binaries_and_truncated_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Cargo.toml").write_text('[package]\nname="twins"\nversion="0.1.0"\nedition="2021"\n')
            (root / ".config").mkdir()
            (root / ".config/nextest.toml").write_text('[profile.ci.junit]\npath="junit.xml"\n')
            (root / "tests").mkdir()
            for binary in ("a", "b"):
                (root / f"tests/{binary}.rs").write_text("#[test] fn same() {} #[ignore] #[test] fn held() {}")

            def nextest(command, *args):
                return subprocess.check_output([
                    "mise", "exec", "--", "cargo", "nextest", command, "--offline", "-P", "ci",
                    "--manifest-path", str(root / "Cargo.toml"), "--user-config-file", "none", *args,
                ], cwd=RUNTIME_ROOT, env=dict(os.environ, CARGO_TARGET_DIR=str(root / "target")), timeout=90)

            cases = json.loads(nextest("list", "--run-ignored", "all", "--message-format", "json",
                                      "-E", "test(=same)"), object_pairs_hook=unique_object)
            self.assertEqual(cases["test-count"], 4)  # includes both filtered ignored tests
            expected = selected_tests(cases)
            self.assertEqual(expected, {("twins::a", "same"), ("twins::b", "same")})
            nextest("run", "--retries", "0", "-E", "binary(=a) & test(=same)")
            root_xml = ET.parse(root / "target/nextest/ci/junit.xml").getroot()
            self.assertEqual(qualified_report({("twins::a", "same")}, root_xml)[1], {"twins::a": ["same"]})
            for required in (expected, {("twins::b", "same")}):
                with self.assertRaises(ValueError):
                    qualified_report(required, root_xml)
            del cases["rust-suites"]["twins::b"]["testcases"]["same"]
            with self.assertRaisesRegex(ValueError, "test-count"):
                selected_tests(cases)

    # This run-only option would make Nextest exit 2 before starting a test.
    # Admission must fail first (1), without depending on human progress text.
    @patch.dict(os.environ, NEXTEST_TEST_THREADS="invalid-if-run-before-admission")
    def test_mixed_selection_cannot_silently_skip_physical_test(self):
        result = self.run_focused(
            f"test({POSITIVE_TEST}) | test(pg18_native_atomic_admission_replay_fence_and_rollback)"
        )
        self.receipts(result, code=1)
        self.assertIn("1 selected ignored tests", result.stderr)

    def test_unknown_profile_fails_before_test_execution(self):
        result = self.run_focused(profile="typo")
        self.receipts(result, code=2)
        self.assertIn("Invalid RUNTIME_TEST_PROFILE", result.stderr)


if __name__ == "__main__":
    unittest.main()
