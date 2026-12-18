"""Owner-native TEST-RUNTIME-PYTHON-OWNER-PIN-001: cold Python selection uses one mise pin."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "owner-environment"


class OwnerPythonPinContract(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="runtime-pin-cdc-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "scripts").mkdir()
        shutil.copyfile(SOURCE, self.root / "scripts/owner-environment")
        self.script = self.root / "scripts/owner-environment"
        (self.root / "Cargo.lock").write_text("# offline test dummy\n", encoding="utf-8")
        (self.root / "requirements-tooling.lock.txt").write_text("", encoding="utf-8")
        self.bin = self.root / "fake-bin"
        self.bin.mkdir()
        self._exe("uv", """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["UV_RECORD"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args and args[0] == "venv":
    python = Path(args[-1]) / "bin/python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.symlink_to(os.environ["REAL_PYTHON"])
""")
        self._exe("cargo", '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "cargo 1.99.1"; fi\n')
        self._exe("rustc", '#!/bin/sh\necho "rustc 1.99.1"\n')
        self.record = self.root / "uv-record.jsonl"

    def _exe(self, name, body):
        target = self.bin / name
        target.write_text(body, encoding="utf-8")
        target.chmod(0o755)

    def run_owner(self, version, action="bootstrap", override=None):
        (self.root / "mise.toml").write_text(
            '[tools]\npython = "' + version + '"\n', encoding="utf-8"
        )
        env = os.environ.copy()
        env.update({
            "UV_BIN": str(self.bin / "uv"),
            "CARGO_BIN": str(self.bin / "cargo"),
            "RUSTC_BIN": str(self.bin / "rustc"),
            "UV_RECORD": str(self.record),
            "REAL_PYTHON": sys.executable,
        })
        env.pop("ORDIVON_OWNER_ENV_DIR", None)
        env.pop("ORDIVON_OWNER_PYTHON", None)
        if override is not None:
            env["ORDIVON_OWNER_PYTHON"] = override
        return subprocess.run(
            ["bash", str(self.script), action],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )

    def read_uv(self):
        return [json.loads(line) for line in self.record.read_text(encoding="utf-8").splitlines()]

    def test_lifecycle_and_full_test_build_only_their_consumed_carriers(self):
        # Exercise the real Bash dispatch without building backends or starting Jobs.
        # The fake cargo only records arguments and presents distinct immutable images.
        shell = r"""
            source "$OWNER_SOURCE" --help >/dev/null
            repo="$FIXTURE"; env_dir="$FIXTURE/env-$MODE"; python_bin=python_stub; cargo_bin=cargo_stub
            unset ORDIVON_RUNTIME_INSPECT ORDIVON_RUNTIME_PG
            bootstrap() { :; }; doctor() { :; }; ensure_materialized_environment() { :; }
            lint_python_sources() { :; }
            python_stub() { if [[ "$1" == -c ]]; then "$REAL_PYTHON" "$@"; fi; }
            cargo_stub() {
                if [[ "$1" == metadata ]]; then printf '{"target_directory":"%s/target"}\n' "$FIXTURE"; fi
                if [[ "$1" == build ]]; then printf '%s\n' "$*" >> "$BUILD_LOG"; fi
            }
            if [[ "${CORRUPT_INSTALL:-0}" == 1 ]]; then
                install() { command install "$@"; printf corrupt > "${@: -1}"; }
            fi
            if [[ "$MODE" == full ]]; then run_tests; else run_lifecycle_tests; fi
            printf '%s\n' "${ORDIVON_RUNTIME_INSPECT:-}" "${ORDIVON_RUNTIME_PG:-}" > "$BINDING_LOG"
        """
        target = self.root / "target/debug"
        target.mkdir(parents=True)
        names = ("ordivon-runtime-inspect", "ordivon-runtime-pg")
        for name in names:
            (target / name).write_text(name)
            (target / name).chmod(0o755)
        (self.root / "scripts/local-acceptance").write_text("#!/bin/sh\nexit 0\n")
        (self.root / "scripts/local-acceptance").chmod(0o755)
        for mode in ("lifecycle", "full"):
            with self.subTest(mode=mode):
                log = self.root / mode
                log.write_text("")
                binding_log = self.root / (mode + "-bindings")
                env = dict(os.environ, FIXTURE=str(self.root), OWNER_SOURCE=str(SOURCE),
                           REAL_PYTHON=sys.executable, MODE=mode, BUILD_LOG=str(log),
                           BINDING_LOG=str(binding_log))
                subprocess.run(["bash", "-ec", shell], env=env, cwd=self.root, check=True)
                calls = [line.split() for line in log.read_text().splitlines()]
                # Historical registry inspection is a full-suite consumer;
                # the focused lifecycle lane consumes only native PG on Linux.
                expected = ([names[0]] if mode == "full" else []) + (
                    [names[1]] if sys.platform.startswith("linux") else []
                )
                self.assertEqual([args[args.index("--bin")+1] for args in calls], expected)
                destination = self.root / ("env-" + mode) / "runtime-bin"
                contracts = {
                    names[0]: ("ordivon-runtime-core", "operator-tools"),
                    names[1]: ("ordivon-runtime-mcp", "postgres-runtime"),
                }
                for args, name in zip(calls, expected):
                    package, features = contracts[name]
                    self.assertEqual(args, ["build", "--locked", "-p", package,
                                           "--no-default-features", "--features", features,
                                           "--bin", name])
                    self.assertEqual((destination / name).read_bytes(), (target / name).read_bytes())
                    self.assertEqual((destination / name).stat().st_mode & 0o777, 0o755)
                self.assertEqual(binding_log.read_text().splitlines(),
                                 [str(destination / name) if name in expected else "" for name in names])
                if expected:
                    for fault in ("missing", "corrupt"):
                        with self.subTest(mode=mode, fault=fault):
                            source = target / expected[0]
                            if fault == "missing":
                                source.chmod(0o644)
                            try:
                                failed = subprocess.run(
                                    ["bash", "-ec", shell], env=dict(env, CORRUPT_INSTALL=str(int(fault == "corrupt"))),
                                    cwd=self.root, text=True, capture_output=True,
                                )
                                self.assertNotEqual(failed.returncode, 0)
                                self.assertIn("build is unavailable" if fault == "missing"
                                              else "differs from Cargo build bytes", failed.stderr)
                            finally:
                                source.chmod(0o755)

    def test_default_bootstrap_consumes_owner_mise_patch_pin(self):
        result = self.run_owner("3.15.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_uv()[0][:3], ["venv", "--python", "3.15.1"])
        self.assertTrue((self.root / ".venv-py3.15.1/bin/python").exists())

    def test_explicit_owner_python_override_is_preserved(self):
        result = self.run_owner("3.15.1", override="3.14.9")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_uv()[0][:3], ["venv", "--python", "3.14.9"])
        self.assertTrue((self.root / ".venv-py3.14.9/bin/python").exists())

    def test_unpinned_owner_mise_version_fails_closed(self):
        result = self.run_owner("3.15")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must pin an exact Python patch release", result.stderr)
        self.assertFalse(self.record.exists())

    def test_doctor_rejects_actual_interpreter_mismatch(self):
        prepare = self.run_owner("9.99.99")
        self.assertEqual(prepare.returncode, 0, prepare.stderr)
        result = self.run_owner("9.99.99", action="doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expects Python 9.99.99", result.stderr)

    def test_doctor_fails_closed_when_ruff_hash_lock_is_missing(self):
        python = ".".join(str(part) for part in sys.version_info[:3])
        prepare = self.run_owner(python)
        self.assertEqual(prepare.returncode, 0, prepare.stderr)
        result = self.run_owner(python, action="doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Ruff hash lock must pin exactly one version", result.stderr)


if __name__ == "__main__":
    unittest.main()
