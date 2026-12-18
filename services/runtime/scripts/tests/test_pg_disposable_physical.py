"""Contract tests for disposable PG18 launcher; no installed PG service touched."""

from __future__ import annotations

from itertools import permutations, product
import os
import tempfile
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]):
    from scripts import pg_disposable_physical as module


def inventory(*names: str) -> str:
    rows = [f"{name}: test" for name in names]
    unit = "test" if len(names) == 1 else "tests"
    return "\n".join([*rows, "", f"{len(names)} {unit}, 0 benchmarks", ""])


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

    def test_disposable_runner_is_managed_but_windows_and_quint_are_direct(self) -> None:
        from contextlib import nullcontext
        from unittest.mock import call

        artifact = (Path("/native"), "digest")
        with (
            patch.dict(module.os.environ, {}, clear=True),
            patch.object(module.shutil, "which", return_value="/qualified/tool"),
            patch.object(module, "disposable_postgres", side_effect=lambda: nullcontext((Path("/fixture"), 1234))),
            patch.object(module, "prepare_harness_python", return_value={}),
            patch.object(module, "compile_pg_test_binary", return_value=artifact),
            patch.object(module.subprocess, "check_output", return_value=""),
            patch.object(module, "verify_native_selection", return_value=1) as verify,
        ):
            self.assertEqual(module.main(), 0)
            self.assertEqual(module.main(quint=True), 0)
        env = module.fixture_environment({}, Path("/fixture"), 1234)
        self.assertEqual(verify.call_args_list, [
            call(artifact, env, partition=module.SystemdPartition.DISPOSABLE),
            call(artifact, env, identity=module.WINDOWS_PG_WITNESS_CASE),
            call(artifact, env, identity=module.QUINT_CASE),
        ])

    def test_disposable_requires_one_unambiguous_runner_before_execution(self) -> None:
        import subprocess

        runner = module.ROOT_RUNNER_CASE
        for extra in ([], [f"first::{runner}", f"second::{runner}"]):
            listing = inventory("example::ordinary", *extra)
            with (
                self.subTest(extra=extra),
                patch.object(module.native, "sha256", return_value="digest"),
                patch.object(module, "required_pg_physical_witnesses", return_value=frozenset()),
                patch.object(module.subprocess, "run",
                             return_value=subprocess.CompletedProcess([], 0, listing, "")) as execute,
                patch.object(module, "run_systemd_witness") as managed,
                self.assertRaisesRegex(ValueError, "missing or ambiguous"),
            ):
                module.verify_native_selection(
                    (Path("/native"), "digest"), {}, partition=module.SystemdPartition.DISPOSABLE,
                )
            self.assertEqual(execute.call_args.args[0], [str(Path("/native")), "--ignored", "--list"])
            execute.assert_called_once()
            managed.assert_not_called()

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
        self.assertEqual(verify.call_args, call(
            (Path("/native"), "digest"), env, identity=module.QUINT_CASE, partition=module.SystemdPartition.DIRECT
        ))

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

    def test_stage_uses_the_disposable_socket_and_only_runs_its_exact_case(self) -> None:
        from contextlib import nullcontext
        from unittest.mock import call

        artifact = (Path("/native"), "digest")
        inherited = {
            "ORDIVON_PG_TEST_DSN": "wrong-physical-server",
            "ORDIVON_PG_STAGE_TEST_DSN": "wrong-stage-server",
        }
        with (
            patch.dict(module.os.environ, inherited, clear=True),
            patch.object(module.shutil, "which", return_value="/qualified/cargo"),
            patch.object(module, "disposable_postgres", return_value=nullcontext((Path("/fixture"), 1234))) as fixture,
            patch.object(module, "prepare_harness_python") as harness,
            patch.object(module, "compile_pg_test_binary", return_value=artifact) as compile_binary,
            patch.object(module.subprocess, "check_output", return_value=""),
            patch.object(module, "verify_native_selection", return_value=1) as verify,
        ):
            self.assertEqual(module.main(stage=True), 0)
        fixture.assert_called_once_with()
        harness.assert_not_called()
        env = {"ORDIVON_PG_TEST_DSN": "host=/fixture port=1234 user=postgres dbname=postgres"}
        self.assertEqual(compile_binary.call_args, call("/qualified/cargo", env, quint=False))
        self.assertEqual(verify.call_args, call(artifact, env, identity=module.STAGE_CASE))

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

    def test_explicit_interpreter_checks_actual_issuer_imports_without_running_it(self) -> None:
        env = {"HARNESS_PG_PYTHON": sys.executable}
        with tempfile.TemporaryDirectory() as raw, patch.object(module, "ROOT", Path(raw) / "runtime"):
            harness = Path(raw) / "harness"
            (harness / "tests").mkdir(parents=True)
            (harness / "src").mkdir()
            (harness / "tests/original_pg_issuer_native_fixture.py").write_text(
                "import fixture_only_dependency\nif __name__ == '__main__': raise RuntimeError('ran issuer')\n"
            )
            with self.assertRaisesRegex(RuntimeError, "fixture_only_dependency"):
                module.prepare_harness_python(env, Path(raw))
            (harness / "src/fixture_only_dependency.py").touch()
            self.assertEqual(module.prepare_harness_python(env, Path(raw)), env)

    def test_pg18_extended_owner_inventory_is_not_a_stale_literal_count(self) -> None:
        names = [
            *[f"pg_admission::live_pg_tests::pg18_case_{i}" for i in range(22)],
            "pg_windows_evidence::qualified_pg18_preflight_tests::native_check",
        ]
        listing = "\n".join(f"{name}: test" for name in names) + "\n23 tests, 0 benchmarks\n"
        expected = module.listed_pg18_tests(listing)
        self.assertEqual(expected, frozenset(names))
        completed = (
            "\n".join(f"test {name} ... ok" for name in names) + "\ntest result: ok. 23 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s"
        )
        self.assertEqual(module.native.exact_test_count(completed, expected), 23)

    def test_exact_receipt_is_a_permutation_of_successes_and_one_clean_summary(self) -> None:
        # Independent, finite oracle: every possible row word of length 0..n+1.
        for names in (("old::a",), ("old::a", "new::b")):
            good = tuple(f"test {name} ... ok" for name in names)
            rows = (*good, "test moved::a ... ok", "test old::a ... FAILED", "test old::a ... ignored")
            summary = f"test result: ok. {len(names)} passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s"
            failed = "test result: FAILED. 0 passed; 1 failed; 0 ignored;"
            zero = "test result: ok. 0 passed; 0 failed; 2 ignored;"
            wrong = "test result: ok. 0 passed; 0 failed; 0 ignored;"
            partial = "test result: ok. 1 passed; 1 failed; 0 ignored;"
            suffixes = ((summary,), (), (zero,), (wrong,), (partial,), (failed,), (summary, summary), (summary, failed))
            accepted = set(permutations(good))
            for length in range(len(names) + 2):
                for word in product(rows, repeat=length):
                    for suffix in suffixes:
                        output = "\n".join((*word, *suffix))
                        with self.subTest(names=names, word=word, summaries=suffix):
                            if word in accepted and suffix == (summary,):
                                self.assertEqual(module.native.exact_test_count(output, frozenset(names)), len(names))
                            else:
                                with self.assertRaises(ValueError):
                                    module.native.exact_test_count(output, frozenset(names))

    def test_single_witness_accepts_moved_module_but_not_ambiguous_leaf(self) -> None:
        for identity in (module.WINDOWS_PG_WITNESS_CASE, module.STAGE_CASE, module.QUINT_CASE):
            for namespace in ("old_module", "new_pg_core::physical"):
                name = f"{namespace}::{identity}"
                self.assertEqual(module.listed_single_case(inventory(name), identity), {name})
            for invalid in (inventory(), inventory(f"{identity}_suffix"),
                            inventory(f"a::{identity}", f"b::{identity}")):
                with self.subTest(identity=identity, inventory=invalid):
                    with self.assertRaises(ValueError):
                        module.listed_single_case(invalid, identity)

    def test_inventory_partition_is_order_independent_and_requires_complete_listing(self) -> None:
        windows = f"moved::{module.WINDOWS_PG_WITNESS_CASE}"
        stage = f"moved::{module.STAGE_CASE}"
        ordinary = (f"{windows}_extended", stage)
        for order in permutations((windows, *ordinary)):
            listing = inventory(*order)
            with self.subTest(order=order):
                self.assertEqual(module.listed_pg18_tests(listing), set(ordinary))
                self.assertEqual(module.listed_single_case(listing, module.STAGE_CASE), {stage})
                for incomplete in (
                    listing.split("\n\n")[0],
                    listing.replace(f"{ordinary[0]}: test\n", ""),
                    listing + "3 tests, 0 benchmarks\n",
                    listing.replace(ordinary[0], ordinary[1]),
                ):
                    with self.assertRaises(ValueError):
                        module.listed_pg18_tests(incomplete)
                    with self.assertRaises(ValueError):
                        module.listed_single_case(incomplete, module.STAGE_CASE)

    def test_inventory_admits_renamed_and_new_native_cases_but_separates_other_lanes(self) -> None:
        original = "pg_admission::live_pg_tests::pg18_existing"
        renamed = "runtime::recovery::native_postgres_current_identity"
        new = "new_module::native_claim_consumer"
        excluded = [f"moved_module::{name}" for name in module.SEPARATE_LANES]
        listing = inventory(original, renamed, new, *excluded)
        self.assertEqual(module.listed_pg18_tests(listing), {original, renamed, new})
        for source in (
            inventory(),
            inventory(original, original),
            inventory(*excluded),
            inventory(original, *excluded, f"other::{module.WINDOWS_PG_WITNESS_CASE}"),
        ):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    module.listed_pg18_tests(source)


if __name__ == "__main__":
    unittest.main()
