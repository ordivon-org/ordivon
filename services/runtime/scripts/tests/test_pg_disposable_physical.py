"""Contract tests for disposable PG18 launcher; no installed PG service touched."""

from __future__ import annotations

import importlib.util
import os
import tempfile
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "pg_disposable_physical.py"
spec = importlib.util.spec_from_file_location("pg_disposable_physical", SOURCE)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


class DisposablePg18Contract(unittest.TestCase):
    def test_cache_retirement_failure_diagnostic_is_bounded_and_not_a_receipt(self) -> None:
        classes = (
            "REGISTRY_UNAVAILABLE", "REGISTRY_BUSY", "WORKSPACE_BUSY", "IO_ERROR", "OTHER",
            "CACHE_OS_OBSERVATION_PERMISSION_DENIED", "CACHE_OS_OBSERVATION_IO",
        )
        messages = [f"PG_CACHE_RETIRE_AFTER_DROP_FAILURE: {value}" for value in classes]
        rejected = [
            "PG_CACHE_RETIRE_AFTER_DROP_FAILURE: PRIVATE_FIXTURE",
            messages[0] + " extra raw error",
            "raw panic payload with private fixture bytes",
            "test result: FAILED. 0 passed; 1 failed; 0 ignored;",
        ]
        self.assertEqual(module.failure_diagnostics("\n".join(messages + rejected)), messages)
        self.assertEqual(module.failure_diagnostics(""), [])

    def test_quint_explicit_lane_selects_only_dynamic_native_case(self) -> None:
        from unittest.mock import call

        original = {
            "ORDIVON_PG_TEST_DSN": "fixture-only",
            "ORDIVON_PG_STAGE_TEST_DSN": "unrelated-stage",
            "PATH": "/qualified",
        }
        with (
            patch.dict(module.os.environ, original, clear=True),
            patch.object(module.shutil, "which", side_effect=lambda name, **_: "/qualified/" + name),
            patch.object(module, "compile_pg_test_binary", return_value=(Path("/native"), "digest")) as compile_binary,
            patch.object(module, "verify_native_selection", return_value=1) as verify,
        ):
            self.assertEqual(module.explicit_lane("--quint-physical"), 0)
        env = {"ORDIVON_PG_TEST_DSN": "fixture-only", "PATH": "/qualified"}
        self.assertEqual(compile_binary.call_args, call("/qualified/cargo", env, quint=True))
        self.assertEqual(verify.call_args, call((Path("/native"), "digest"), env, identity=module.QUINT_CASE))

    def test_full_explicit_lane_prepares_existing_harness_source_consumer(self) -> None:
        original = {"ORDIVON_PG_TEST_DSN": "test-only", "PATH": "/qualified"}
        def prepare(env, _private):
            return {**env, "HARNESS_PG_PYTHON": "/qualified/harness-python"}
        with (
            patch.dict(module.os.environ, original, clear=True),
            patch.object(module.shutil, "which", return_value="/qualified/cargo"),
            patch.object(module, "prepare_harness_python", side_effect=prepare) as preparation,
            patch.object(module, "compile_pg_test_binary", return_value=(Path("/native"), "digest")),
            patch.object(module, "verify_native_selection", return_value=6) as verify,
        ):
            self.assertEqual(module.explicit_lane("--physical"), 0)
        preparation.assert_called_once()
        self.assertEqual(verify.call_args.args[1]["HARNESS_PG_PYTHON"], "/qualified/harness-python")
        self.assertEqual(verify.call_args.args[1]["ORDIVON_PG_TEST_DSN"], "test-only")
        self.assertIsNone(verify.call_args.kwargs["identity"])

    def test_quint_explicit_lane_requires_test_dsn_before_compile(self) -> None:
        with patch.dict(module.os.environ, {}, clear=True), patch.object(module, "compile_pg_test_binary") as compile_binary:
            self.assertEqual(module.explicit_lane("--quint-physical"), 2)
        compile_binary.assert_not_called()

    def test_external_dsn_is_overridden_and_stage_removed(self) -> None:
        env = module.fixture_environment(
            {"ORDIVON_PG_TEST_DSN": "host=PRODUCTION", "ORDIVON_PG_STAGE_TEST_DSN": "stage", "EXISTING": "keep"},
            Path("/var/tmp/isolated-pg"),
            54321,
        )
        self.assertEqual(env["EXISTING"], "keep")
        self.assertEqual(
            env["ORDIVON_PG_TEST_DSN"],
            "host=/var/tmp/isolated-pg port=54321 user=postgres dbname=postgres",
        )
        self.assertNotIn("ORDIVON_PG_STAGE_TEST_DSN", env)

    @unittest.skipUnless(sys.platform == "linux", "Linux Runtime FD-backed cache only")
    def test_fd_backed_cargo_cache_survives_child_fd_closure(self) -> None:
        with tempfile.TemporaryDirectory() as location:
            fd = os.open(location, os.O_RDONLY | os.O_DIRECTORY)
            try:
                env = module.fixture_environment(
                    {"CARGO_TARGET_DIR": f"/proc/self/fd/{fd}"},
                    Path("/var/tmp/isolated-pg"),
                    54321,
                )
                self.assertEqual(Path(env["CARGO_TARGET_DIR"]), Path(location).resolve())
                self.assertTrue(Path(env["CARGO_TARGET_DIR"]).is_dir())
            finally:
                os.close(fd)

    def test_disposable_harness_fixture_uses_locked_minimal_private_environment(self) -> None:
        original = {"PATH": "/test", "UV_PROJECT_ENVIRONMENT": "/unrelated"}
        root = Path("/var/tmp/owned-fixture")
        with patch.object(module.shutil, "which", return_value="/test/uv"), patch.object(
            module.subprocess, "run"
        ) as run:
            run.return_value.returncode = 0
            env = module.prepare_harness_python(original, root)
        self.assertEqual(original["UV_PROJECT_ENVIRONMENT"], "/unrelated")
        self.assertEqual(env["HARNESS_PG_PYTHON"], str(root / "venv/bin/python"))
        sync, probe = run.call_args_list
        self.assertEqual(sync.args[0][1:],
            ["sync", "--project", str(module.ROOT.parent / "harness"), "--locked",
             "--no-default-groups", "--no-install-project"])
        self.assertEqual(sync.kwargs["env"]["UV_PROJECT_ENVIRONMENT"], str(root / "venv"))
        self.assertEqual(probe.args[0][:2], [env["HARNESS_PG_PYTHON"], "-I"])

    def test_disposable_harness_fixture_preserves_explicit_interpreter_and_fails_closed(self) -> None:
        original = {"HARNESS_PG_PYTHON": "/qualified/python"}
        with patch.object(module.shutil, "which") as which, patch.object(
            module.subprocess, "run"
        ) as run:
            run.return_value.returncode = 0
            self.assertEqual(module.prepare_harness_python(original, Path("/unused")), original)
            which.assert_not_called()
            run.return_value.returncode = 1
            run.return_value.stderr = "missing dependency"
            with self.assertRaisesRegex(RuntimeError, "dependencies unavailable"):
                module.prepare_harness_python(original, Path("/unused"))

    def test_pg18_extended_owner_inventory_is_not_a_stale_literal_count(self) -> None:
        names = [
            *[f"pg_admission::live_pg_tests::pg18_case_{i}" for i in range(22)],
            "pg_windows_evidence::qualified_pg18_preflight_tests::native_check",
        ]
        listing = "\n".join(f"{name}: test" for name in names) + "\n23 tests, 0 benchmarks\n"
        expected = module.listed_pg18_tests(listing)
        self.assertEqual(expected, frozenset(names))
        completed = (
            "\n".join(f"test {name} ... ok" for name in names) + "\ntest result: ok. 23 passed; 0 failed; 0 ignored;"
        )
        self.assertEqual(module.exact_test_count(completed, expected), 23)

    def test_positive_execution_receipts_reject_vacuous_green(self) -> None:
        expected = frozenset(
            (
                "pg_admission::live_pg_tests::pg18_transaction",
                "pg_windows_evidence::qualified_pg18_preflight_tests::preflight",
            )
        )
        good = (
            "\n".join(f"test {name} ... ok" for name in sorted(expected))
            + "\ntest result: ok. 2 passed; 0 failed; 0 ignored;"
        )
        self.assertEqual(module.exact_test_count(good, expected), 2)
        for false_green in (
            "test result: ok. 0 passed; 0 failed; 2 ignored;",
            "test result: ok. 2 passed; 0 failed; 0 ignored;",
            good.replace("pg18_transaction ... ok", "pg18_transaction ... FAILED"),
            good.replace("2 passed; 0 failed", "1 passed; 1 failed"),
            good.replace("pg18_transaction ... ok", "pg18_mismatched ... ok"),
            good + "\ntest pg_admission::live_pg_tests::pg18_transaction ... ok",
        ):
            with self.subTest(false_green=false_green[-48:]):
                with self.assertRaises(ValueError):
                    module.exact_test_count(false_green, expected)

    def test_single_witness_accepts_moved_module_but_not_changed_execution(self) -> None:
        for identity in (module.WINDOWS_PG_WITNESS_CASE, module.STAGE_CASE):
            for namespace in ("old_module", "new_pg_core::physical"):
                name = f"{namespace}::{identity}"
                expected = module.listed_single_case(f"{name}: test", identity)
                evidence = f"test {name} ... ok\ntest result: ok. 1 passed; 0 failed; 0 ignored;"
                self.assertEqual(module.exact_test_count(evidence, expected), 1)
                for bad in (
                    "test result: ok. 0 passed; 0 failed; 0 ignored;",
                    evidence.replace(name, f"other_module::{identity}"),
                    evidence.replace("... ok", "... FAILED"),
                    evidence + "\ntest result: ok. 0 passed; 0 failed; 0 ignored;",
                ):
                    with self.subTest(identity=identity, output=bad):
                        with self.assertRaises(ValueError):
                            module.exact_test_count(bad, expected)
            for invalid in ("0 tests, 0 benchmarks", f"{identity}_suffix: test",
                            f"a::{identity}: test\nb::{identity}: test"):
                with self.subTest(identity=identity, inventory=invalid):
                    with self.assertRaises(ValueError):
                        module.listed_single_case(invalid, identity)

    def test_inventory_admits_renamed_and_new_native_cases_but_separates_other_lanes(self) -> None:
        original = "pg_admission::live_pg_tests::pg18_existing"
        renamed = "runtime::recovery::native_postgres_current_identity"
        new = "new_module::native_claim_consumer"
        excluded = [f"moved_module::{name}" for name in module.SEPARATE_LANES]
        listing = "\n".join(f"{name}: test" for name in [original, renamed, new, *excluded])
        self.assertEqual(module.listed_pg18_tests(listing), {original, renamed, new})
        for source in (
            "0 tests, 0 benchmarks\n",
            f"{original}: test\n{original}: test\n",
            "\n".join(f"{name}: test" for name in excluded),
            listing + f"\nother::{module.STAGE_CASE}: test",
        ):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    module.listed_pg18_tests(source)


if __name__ == "__main__":
    unittest.main()
