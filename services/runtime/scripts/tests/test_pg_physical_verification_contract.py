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
                       exit_code: int = 0) -> subprocess.CompletedProcess[str]:
        """Exercise the real Owner task; Cargo stub cannot reach a database."""
        with MISE.open("rb") as stream:
            command = tomllib.load(stream)["tasks"][task]["run"]
        opposite = ("ORDIVON_PG_STAGE_TEST_DSN" if variable == "ORDIVON_PG_TEST_DSN"
                    else "ORDIVON_PG_TEST_DSN")
        with tempfile.TemporaryDirectory() as temp:
            cargo = Path(temp) / "cargo"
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
                f'printf "%s\n" {shlex.quote(inventory)};; '
                f'*) printf "%s\n" {shlex.quote(output)}; exit {exit_code};; esac\n',
                encoding="utf-8",
            )
            binary.chmod(0o700)
            cargo.write_text(
                '#!/bin/sh\n'
                f'[ -z "${variable}" ] && [ -z "${opposite}" ] || exit 98\n'
                'case " $* " in *" --no-run "*) '
                f'printf "%s\n" {shlex.quote(artifact)};; *) exit 96;; esac\n',
                encoding="utf-8",
            )
            cargo.chmod(0o700)
            env = {**os.environ, "PATH": temp + os.pathsep + os.environ["PATH"],
                   "CARGO_TARGET_DIR": temp, variable: dsn, opposite: "must-not-reach-child"}
            return subprocess.run(["bash", "-c", command], cwd=ROOT, env=env,
                                  capture_output=True, text=True, timeout=15)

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
            output = "\n".join(f"test {case} ... ok" for case in names) + f"\ntest result: ok. {len(names)} passed; 0 failed; 0 ignored;"
            for label, listed, observed, code in (
                ("positive", inventory, output, 0),
                ("empty", "0 tests, 0 benchmarks", output, 0),
                ("zero-executed", inventory, "test result: ok. 0 passed; 0 failed; 0 ignored;", 0),
                ("wrong-identity", inventory, output.replace("module::", "other::"), 0),
                ("duplicate", inventory, output + f"\ntest {qualified} ... ok", 0),
                ("native-failed", inventory, output, 101),
            ):
                with self.subTest(lane=lane, case=label):
                    result = self._run_stub_lane(task, variable, listed, observed, exit_code=code)
                    combined = result.stdout + result.stderr
                    if label == "positive":
                        self.assertEqual(result.returncode, 0, combined)
                        self.assertIn(f"{lane.upper()}_PG18_PASS={len(names)}/{len(names)}", combined)
                    else:
                        self.assertNotEqual(result.returncode, 0, combined)
                        self.assertNotIn("_PG18_PASS=", combined)
                        if label == "empty":
                            self.assertIn("inventory", result.stderr.lower())
            if required:
                with self.subTest(lane=lane, case="missing-required-but-green"):
                    remaining = names[1:]
                    listed = "\n".join(f"{case}: test" for case in remaining)
                    observed = "\n".join(f"test {case} ... ok" for case in remaining) + f"\ntest result: ok. {len(remaining)} passed; 0 failed; 0 ignored;"
                    result = self._run_stub_lane(task, variable, listed, observed)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertNotIn("PHYSICAL_PG18_PASS=", result.stdout)
            with self.subTest(lane=lane, case="blank-dsn"):
                result = self._run_stub_lane(task, variable, inventory, output, dsn="  ")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(variable, result.stderr)

    def test_stage_inventory_and_execution_use_one_compiler_selected_binary(self):
        """The real task must not ask Cargo to rebuild after listing."""
        with MISE.open("rb") as stream:
            command = tomllib.load(stream)["tasks"]["test:postgres-registry:stage"]["run"]
        with tempfile.TemporaryDirectory() as raw:
            temp = Path(raw)
            binary = temp / "ordivon_runtime_core-fixture"
            cargo = temp / "cargo"
            calls = temp / "cargo-calls"
            identity = "fixture::historical_pg_stage_is_not_an_admission_authority"
            artifact = json.dumps({
                "reason": "compiler-artifact",
                "target": {"name": "ordivon_runtime_core", "kind": ["lib"],
                           "src_path": str(ROOT / "crates/ordivon-runtime-core/src/lib.rs")},
                "profile": {"test": True},
                "features": ["postgres-registry-admission", "runtime-contract"],
                "executable": str(binary),
            })
            listing = f"{identity}: test"
            result = f"test {identity} ... ok\ntest result: ok. 1 passed; 0 failed; 0 ignored;"
            binary.write_text(
                "#!/bin/sh\n"
                '[ -n "$ORDIVON_PG_STAGE_TEST_DSN" ] && [ -z "$ORDIVON_PG_TEST_DSN" ] || exit 97\n'
                'case " $* " in *" --list "*) '
                f'printf "%s\n" {shlex.quote(listing)};; '
                f'*) printf "%s\n" {shlex.quote(result)};; esac\n'
            )
            binary.chmod(0o700)
            cargo.write_text(
                "#!/bin/sh\n"
                f'echo call >> {shlex.quote(str(calls))}\n'
                'case " $* " in *" --no-run "*) '
                '[ -z "$ORDIVON_PG_STAGE_TEST_DSN" ] && [ -z "$ORDIVON_PG_TEST_DSN" ] || exit 98; '
                f'printf "%s\n" {shlex.quote(artifact)};; '
                # Old two-Cargo implementation gets a green result despite
                # never selecting a single build artifact.
                f'*" --list "*) printf "%s\n" {shlex.quote(listing)};; '
                f'*) printf "%s\n" {shlex.quote(result)};; esac\n'
            )
            cargo.chmod(0o700)
            env = {**os.environ, "PATH": raw + os.pathsep + os.environ["PATH"],
                   "CARGO_TARGET_DIR": raw, "ORDIVON_PG_STAGE_TEST_DSN": "fixture",
                   "ORDIVON_PG_TEST_DSN": "must-not-reach-child"}
            observed = subprocess.run(["bash", "-c", command], cwd=ROOT, env=env,
                                      capture_output=True, text=True, timeout=15)
            self.assertEqual(observed.returncode, 0, observed.stdout + observed.stderr)
            self.assertEqual(calls.read_text().splitlines(), ["call"])
            # An on-disk executable change during listing cannot qualify.
            binary.write_text(binary.read_text().replace(
                'case " $* " in *" --list "*) ',
                'case " $* " in *" --list "*) echo "# drift" >> "$0"; ',
            ))
            changed = subprocess.run(["bash", "-c", command], cwd=ROOT, env=env,
                                     capture_output=True, text=True, timeout=15)
            self.assertNotEqual(changed.returncode, 0, changed.stdout + changed.stderr)
            self.assertNotIn("STAGE_PG18_PASS=", changed.stdout)
            self.assertIn("artifact", changed.stderr.lower())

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

    def test_independent_hosted_lanes_preserve_both_native_outcomes(self):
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
                + '() {assert!(std::env::var("ORDIVON_TEST_ROOT").unwrap() == "pass");}',
                encoding="utf-8",
            )
            subprocess.run(
                [os.environ.get("RUSTC_BIN") or "rustc", "--test", str(source), "-o", str(binary)],
                check=True, capture_output=True, text=True, timeout=45,
            )
            artifact = (binary, hashlib.sha256(binary.read_bytes()).hexdigest())
            for ordinary, root in (("pass", "pass"), ("fail", "pass"),
                                   ("pass", "fail"), ("fail", "fail")):
                with self.subTest(ordinary=ordinary, root=root):
                    env = {**os.environ, "ORDIVON_TEST_ORDINARY": ordinary,
                           "ORDIVON_TEST_ROOT": root}

                    def fixture_root(executable, case):
                        return subprocess.run(
                            [str(executable), case, "--exact", "--ignored", "--test-threads=1"],
                            env=env, capture_output=True, text=True, timeout=15,
                        )

                    # This is real libtest output from both independent cases,
                    # not a claim to have used the production system manager.
                    with (
                        patch.object(driver, "required_pg_physical_witnesses", return_value=frozenset()),
                        patch.object(driver, "run_root_runner_systemd", side_effect=fixture_root) as carrier,
                    ):
                        output = io.StringIO()
                        with redirect_stdout(output):
                            if ordinary == root == "pass":
                                self.assertEqual(driver.verify_native_selection(
                                    artifact, env, systemd_root=True), 2)
                            else:
                                with self.assertRaises(RuntimeError) as failed:
                                    driver.verify_native_selection(artifact, env, systemd_root=True)
                                self.assertEqual("ordinary:" in str(failed.exception), ordinary == "fail")
                                self.assertEqual("root:" in str(failed.exception), root == "fail")
                        self.assertEqual("PG_LIBTEST_ARTIFACT_SHA256=" in output.getvalue(),
                                         ordinary == root == "pass")
                        carrier.assert_called_once_with(binary, driver.ROOT_RUNNER_CASE)

            def drift_after_root(executable, case):
                result = fixture_root(executable, case)
                with executable.open("ab") as stream:
                    stream.write(b"drift")
                return result

            with (
                patch.object(driver, "required_pg_physical_witnesses", return_value=frozenset()),
                patch.object(driver, "run_root_runner_systemd", side_effect=drift_after_root),
                self.assertRaisesRegex(ValueError, "artifact changed"),
            ):
                driver.verify_native_selection(artifact, env, systemd_root=True)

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
