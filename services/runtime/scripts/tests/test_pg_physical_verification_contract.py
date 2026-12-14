"""Test PostgreSQL physical-test admission through behavior, not source-file positions.

Rust unit tests and the disposable PG18 task own the actual Job, Attempt,
cancel, terminal, and replay correctness claims.  This Python suite verifies
that neither physical lane can run without its explicit isolated-test DSN.
"""

import os
import json
from pathlib import Path
import subprocess
import tomllib
import tempfile
import shlex
import unittest


ROOT = Path(__file__).resolve().parents[2]
MISE = ROOT / "mise.toml"


class PgPhysicalVerificationContractTests(unittest.TestCase):
    def _assert_dsn_required(self, *, task: str, variable: str) -> None:
        with MISE.open("rb") as stream:
            command = tomllib.load(stream)["tasks"][task]["run"]

        env = dict(os.environ)
        env.pop(variable, None)
        # This is the real task's bash command, not an AST or a positional
        # source-file regex.  The missing DSN must stop BEFORE any Cargo/PG
        # process is started, regardless of future Rust file organization.
        result = subprocess.run(
            ["bash", "-c", command],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(variable, result.stderr)
        self.assertIn("required", result.stderr)
        self.assertNotIn("Compiling", result.stderr)
        self.assertNotIn("test result:", result.stdout)

    def _run_stub_lane(self, task: str, variable: str, inventory: str,
                       output: str, *, dsn: str = "fixture-only-no-database-contact",
                       exit_code: int = 0, drift: bool = False) -> subprocess.CompletedProcess[str]:
        """Exercise the real Owner task; Cargo stub cannot reach a database."""
        with MISE.open("rb") as stream:
            command = tomllib.load(stream)["tasks"][task]["run"]
        opposite = ("ORDIVON_PG_STAGE_TEST_DSN" if variable == "ORDIVON_PG_TEST_DSN"
                    else "ORDIVON_PG_TEST_DSN")
        with tempfile.TemporaryDirectory() as temp:
            cargo = Path(temp) / "cargo"
            calls = Path(temp) / "cargo-calls"
            on_list = 'echo "# drift" >> "$0"; ' if drift else ""
            binary = Path(temp) / "ordivon_runtime_core-fixture"
            artifact = json.dumps({
                "reason": "compiler-artifact",
                "target": {"name": "ordivon_runtime_core", "kind": ["lib"],
                           "src_path": str(ROOT / "crates/ordivon-runtime-core/src/lib.rs")},
                "profile": {"test": True},
                "features": ["postgres-registry-admission", "runtime-contract"],
                "executable": str(binary),
            })
            binary.write_text(
                '#!/bin/sh\n'
                f'[ -n "${variable}" ] && [ -z "${opposite}" ] || exit 97\n'
                'case " $* " in *" --list "*) '
                f'{on_list}printf "%s\n" {shlex.quote(inventory)};; '
                f'*) printf "%s\n" {shlex.quote(output)}; exit {exit_code};; esac\n',
                encoding="utf-8",
            )
            binary.chmod(0o700)
            cargo.write_text(
                '#!/bin/sh\n'
                f'echo call >> {shlex.quote(str(calls))}\n'
                f'[ -z "${variable}" ] && [ -z "${opposite}" ] || exit 98\n'
                'case " $* " in *" --no-run "*) '
                f'printf "%s\n" {shlex.quote(artifact)};; *) exit 96;; esac\n',
                encoding="utf-8",
            )
            cargo.chmod(0o700)
            env = {**os.environ, "PATH": temp + os.pathsep + os.environ["PATH"],
                   "CARGO_TARGET_DIR": temp, variable: dsn, opposite: "must-not-reach-child"}
            result = subprocess.run(["bash", "-c", command], cwd=ROOT, env=env,
                                    capture_output=True, text=True, timeout=15)
            if dsn.strip():
                self.assertEqual(calls.read_text().splitlines(), ["call"], result.stderr)
            else:
                self.assertFalse(calls.exists())
            return result

    def test_both_direct_lanes_require_nonempty_exact_executed_inventory(self) -> None:
        for lane, variable, name in (
            ("physical", "ORDIVON_PG_TEST_DSN", "native_recovery_without_pg18_prefix"),
            ("stage", "ORDIVON_PG_STAGE_TEST_DSN", "historical_pg_stage_is_not_an_admission_authority"),
        ):
            task = f"test:postgres-registry:{lane}"
            qualified = f"module::{name}"
            required = []
            if lane == "physical":
                trace = json.loads((ROOT / "formal/RuntimeDispatchR1.trace-r1.json").read_text())
                required = [
                    row["path"].split("/src/")[1][:-3].replace("/", "::") + "::" + row["symbol"]
                    for row in trace["pgNativeWitnesses"] if row["evidenceMode"] == "physical-opt-in"
                ]
            names = [*required, qualified]
            separate = (
                ["stage::historical_pg_stage_is_not_an_admission_authority",
                 "windows::windows_pg_bundle_consumer_reads_real_admission_without_claiming_process",
                 "linux::native_systemctl_missing_unit_is_explicit_negative_evidence"]
                if lane == "physical" else []
            )
            full_inventory = [*names, *separate]
            inventory = "\n".join(f"{case}: test" for case in full_inventory) + f"\n{len(full_inventory)} tests, 0 benchmarks"
            output = "\n".join(f"test {case} ... ok" for case in names) + f"\ntest result: ok. {len(names)} passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s"
            for label, listed, observed, code in (
                ("positive", inventory, output, 0),
                ("empty", "0 tests, 0 benchmarks", output, 0),
                ("missing-row", inventory.replace(f"{len(full_inventory)} tests,", f"{len(full_inventory)+1} tests,"), output, 0),
                ("zero-executed", inventory, "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s", 0),
                ("wrong-identity", inventory, output.replace("module::", "other::"), 0),
                ("duplicate", inventory, output + f"\ntest {qualified} ... ok", 0),
                ("extra-failure", inventory, output + f"\ntest {qualified} ... FAILED", 0),
                ("conflicting-result", inventory, output + "\ntest result: FAILED. 0 passed; 1 failed; 0 ignored;", 0),
                ("artifact-drift", inventory, output, 0),
                ("native-failed", inventory, output, 101),
            ):
                with self.subTest(lane=lane, case=label):
                    result = self._run_stub_lane(
                        task, variable, listed, observed, exit_code=code, drift=label == "artifact-drift"
                    )
                    combined = result.stdout + result.stderr
                    if label == "positive":
                        self.assertEqual(result.returncode, 0, combined)
                        self.assertIn(f"{lane.upper()}_PG18_PASS={len(names)}/{len(names)}", combined)
                    else:
                        self.assertNotEqual(result.returncode, 0, combined)
                        self.assertNotIn("_PG18_PASS=", combined)
                        if label == "empty":
                            self.assertIn("inventory", result.stderr.lower())
                        if label == "artifact-drift":
                            self.assertIn("artifact", result.stderr.lower())
            for omitted in required:
                with self.subTest(lane=lane, omitted=omitted):
                    remaining = [case for case in names if case != omitted]
                    listed = "\n".join(f"{case}: test" for case in remaining) + f"\n{len(remaining)} tests, 0 benchmarks"
                    observed = "\n".join(f"test {case} ... ok" for case in remaining) + f"\ntest result: ok. {len(remaining)} passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s"
                    result = self._run_stub_lane(task, variable, listed, observed)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertNotIn("PHYSICAL_PG18_PASS=", result.stdout)
            with self.subTest(lane=lane, case="blank-dsn"):
                result = self._run_stub_lane(task, variable, inventory, output, dsn="  ")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(variable, result.stderr)

    def test_actual_libtest_diagnostics_cannot_contaminate_execution_receipts(self):
        """Use upstream libtest, not a fake result parser or mock compiler."""
        import hashlib
        import sys
        from unittest.mock import patch

        # The existing Owner task executes this file directly; package discovery
        # instead starts at the Runtime root. Bind the same local driver in both.
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from scripts import pg_disposable_physical as driver

        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "noisy.rs"
            binary = Path(raw) / "noisy"
            source.write_text(
                '#[test] #[ignore] fn historical_pg_stage_is_not_an_admission_authority() {'
                'println!("diagnostic from test body");'
                'println!("test forged_identity ... ok");'
                '}'
                '#[test] #[ignore] fn historical_pg_stage_is_not_an_admission_authority_other() {'
                'panic!("a substring match must not execute");'
                '}', encoding="utf-8",
            )
            subprocess.run(
                [os.environ.get("RUSTC_BIN") or "rustc", "--test", str(source), "-o", str(binary)],
                check=True, capture_output=True, text=True, timeout=45,
            )
            artifact = (binary, hashlib.sha256(binary.read_bytes()).hexdigest())
            env = {**os.environ, "RUST_TEST_NOCAPTURE": "1"}
            self.assertEqual(
                driver.verify_native_selection(artifact, env, identity=driver.STAGE_CASE),
                1,
            )
            self.assertEqual(env["RUST_TEST_NOCAPTURE"], "1")

    def test_quint_physical_uses_a_private_verified_rust_evaluator_or_stops(self):
        import sys
        from unittest.mock import patch
        with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
            import pg_disposable_physical as pg

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            cli, evaluator = (root / name for name in ("quint", "quint_evaluator"))
            for path in (cli, evaluator):
                path.write_bytes(path.name.encode())
                path.chmod(0o755)
            original = {"PATH": raw, "QUINT_HOME": "/unused-inherited-home"}
            with patch.object(pg, "QUINT_CLI_SHA256", pg.native.sha256(cli)), \
                    patch.object(pg, "QUINT_EVALUATOR_SHA256", pg.native.sha256(evaluator)):
                with patch("builtins.print"), pg.quint_environment(original) as env:
                    isolated = Path(env["QUINT_HOME"])
                    staged = isolated / "rust-evaluator-v0.8.0/quint_evaluator"
                    self.assertEqual(staged.read_bytes(), evaluator.read_bytes())
                    self.assertTrue(os.access(staged, os.X_OK))
                    self.assertFalse(staged.is_symlink())
                self.assertFalse(isolated.exists())
                self.assertEqual(original["QUINT_HOME"], "/unused-inherited-home")
                for path in (cli, evaluator):
                    data = path.read_bytes()
                    for mode in ("different", "missing"):
                        if mode == "different":
                            path.write_bytes(data + b"!")
                        else:
                            path.unlink()
                        with self.subTest(tool=path.name, mode=mode), self.assertRaises(RuntimeError):
                            with pg.quint_environment(original):
                                self.fail("unverified Quint must not run")
                        path.write_bytes(data)
                        path.chmod(0o755)
        for output, expected in (("Quint returned non-zero code. private", "EVALUATOR"),
                                 ("QUINT_NATIVE_PG_STEP\nsecret", "REFINEMENT"),
                                 ("unclassified secret", "UNCLASSIFIED")):
            self.assertEqual(pg.quint_failure_class(output), expected)

    def test_cache_systemd_witness_has_private_pids_and_no_root_identity(self):
        import sys
        from unittest.mock import patch

        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from scripts import pg_disposable_physical as driver

        with (
            tempfile.TemporaryDirectory() as raw,
            patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}),
            patch.object(driver.shutil, "which", side_effect=lambda name: "/usr/bin/" + name),
            patch.object(driver.os, "geteuid", return_value=1001),
            patch.object(driver.os, "getegid", return_value=1002),
            patch.object(driver.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as invoke,
        ):
            artifact = Path(raw) / "test"
            artifact.write_bytes(b"Cargo test fixture")
            dsn = "dbname=postgres user=postgres host=/var/tmp/ordivon-runtime-ci-pg port=5432 connect_timeout=10"
            def check_cache(value):
                return driver.run_systemd_witness(
                    artifact, driver.CACHE_CASE, {"ORDIVON_PG_TEST_DSN": value},
                    partition=driver.SystemdPartition.HOSTED,
                )

            for value in ("", "dbname=other", dsn + " password=invalid"):
                with self.assertRaises(ValueError):
                    check_cache(value)
            with patch.object(driver.os, "geteuid", return_value=0), self.assertRaises(ValueError):
                check_cache(dsn)
            invoke.assert_not_called()
            check_cache(dsn)
            argv = invoke.call_args.args[0]
            self.assertTrue({"--property=User=1001", "--property=Group=1002", "--property=PrivatePIDs=yes",
                             "--property=NoNewPrivileges=yes", "--property=CapabilityBoundingSet=",
                             "--property=PrivateNetwork=yes", "--property=ProtectSystem=strict",
                             "--setenv=ORDIVON_TEST_PRIVATE_PID_UID=1001", "--setenv=ORDIVON_PG_TEST_DSN=" + dsn}
                            <= set(argv))
            self.assertEqual(argv[-4:], [driver.CACHE_CASE, "--exact", "--ignored", "--test-threads=1"])

            self.assertEqual(argv[:3], ["/usr/bin/sudo", "-n", "--"])
            # Ambient CI metadata must not select a hosted privilege path.
            driver.run_systemd_witness(artifact, driver.ROOT_RUNNER_CASE, {},
                                       partition=driver.SystemdPartition.DISPOSABLE)
            command = invoke.call_args.args[0]
            self.assertEqual(command[0], "/usr/bin/systemd-run")
            self.assertIn("--no-ask-password", command)
            self.assertFalse(any("DSN" in arg for arg in command))
            with self.assertRaisesRegex(ValueError, "unexpected native systemd witness"):
                driver.run_systemd_witness(artifact, driver.CACHE_CASE, {},
                                           partition=driver.SystemdPartition.DISPOSABLE)

    def test_independent_lanes_preserve_all_native_outcomes(self):
        from itertools import product
        import hashlib
        import io
        import sys
        from contextlib import redirect_stdout
        from unittest.mock import patch

        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from scripts import pg_disposable_physical as driver

        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / "independent.rs"
            binary = Path(raw) / "independent"
            source.write_text(
                '#[test] #[ignore] fn ordinary() {'
                'assert!(std::env::var("ORDIVON_TEST_ORDINARY").unwrap() == "pass");}'
                '#[test] #[ignore] fn '
                + driver.ROOT_RUNNER_CASE
                + '() {assert!(std::env::var("ORDIVON_TEST_ROOT").unwrap() == "pass");}'
                '#[test] #[ignore] fn '
                + driver.CACHE_CASE
                + '() {assert!(std::env::var("ORDIVON_TEST_CACHE").unwrap() == "pass");}',
                encoding="utf-8",
            )
            subprocess.run(
                [os.environ.get("RUSTC_BIN") or "rustc", "--test", str(source), "-o", str(binary)],
                check=True, capture_output=True, text=True, timeout=45,
            )
            artifact = (binary, hashlib.sha256(binary.read_bytes()).hexdigest())
            outcomes = ("pass", "fail")
            for partition, ordinary, root, cache in product(
                (driver.SystemdPartition.HOSTED, driver.SystemdPartition.DISPOSABLE),
                outcomes, outcomes, outcomes,
            ):
                with self.subTest(partition=partition, ordinary=ordinary, root=root, cache=cache):
                    env = {**os.environ, "ORDIVON_TEST_ORDINARY": ordinary,
                           "ORDIVON_TEST_ROOT": root, "ORDIVON_TEST_CACHE": cache}

                    def fixture_witness(executable, case, env, *, partition):
                        return subprocess.run(
                            [str(executable), case, "--exact", "--ignored", "--test-threads=1"],
                            env=env, capture_output=True, text=True, timeout=15,
                        )

                    # This is real libtest output from all three independent cases,
                    # not a claim to have used the production system manager.
                    with (
                        patch.object(driver, "required_pg_physical_witnesses", return_value=frozenset()),
                        patch.object(driver, "run_systemd_witness", side_effect=fixture_witness) as carrier,
                    ):
                        hosted = partition is driver.SystemdPartition.HOSTED
                        output = io.StringIO()
                        with redirect_stdout(output):
                            if ordinary == root == cache == "pass":
                                self.assertEqual(driver.verify_native_selection(
                                    artifact, env, partition=partition), 3)
                            else:
                                with self.assertRaises(RuntimeError) as failed:
                                    driver.verify_native_selection(artifact, env, partition=partition)
                                self.assertEqual("ordinary:" in str(failed.exception), ordinary == "fail" or (not hosted and cache == "fail"))
                                self.assertEqual("root:" in str(failed.exception), root == "fail")
                                self.assertEqual("cache:" in str(failed.exception), hosted and cache == "fail")
                        self.assertEqual("PG_LIBTEST_ARTIFACT_SHA256=" in output.getvalue(),
                                         ordinary == root == cache == "pass")
                        expected = [driver.ROOT_RUNNER_CASE]
                        if hosted:
                            expected.append(driver.CACHE_CASE)
                        self.assertEqual([call.args[1] for call in carrier.call_args_list], expected)
                        self.assertTrue(all(call.kwargs["partition"] is partition for call in carrier.call_args_list))

            def drift_after_root(executable, case, env, *, partition):
                result = fixture_witness(executable, case, env, partition=partition)
                with executable.open("ab") as stream:
                    stream.write(b"drift")
                return result

            with (
                patch.object(driver, "required_pg_physical_witnesses", return_value=frozenset()),
                patch.object(driver, "run_systemd_witness", side_effect=drift_after_root),
                self.assertRaisesRegex(ValueError, "artifact changed"),
            ):
                driver.verify_native_selection(artifact, env, partition=driver.SystemdPartition.HOSTED)

    def test_fresh_physical_lane_cannot_run_without_test_dsn(self) -> None:
        self._assert_dsn_required(
            task="test:postgres-registry:physical",
            variable="ORDIVON_PG_TEST_DSN",
        )

    def test_historical_stage_lane_cannot_run_without_stage_dsn(self) -> None:
        self._assert_dsn_required(
            task="test:postgres-registry:stage",
            variable="ORDIVON_PG_STAGE_TEST_DSN",
        )


if __name__ == "__main__":
    unittest.main()
