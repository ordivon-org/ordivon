"""Native installed-version verification remains tied to the selected lock."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "python_dependency_contract", ROOT / "scripts/python_dependency_contract.py"
)
contract = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(contract)


class PythonDependencyContractTests(unittest.TestCase):
    def test_actual_versions_match_frozen_lock_even_under_optimization(self):
        result = subprocess.run(
            [sys.executable, "-I", "-O", "-c", contract.environment_probe()],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_readiness_requires_dependencies_in_its_own_environment(self):
        # Two real interpreter environments, one with the owner lock installed
        # and one empty. Ambient search paths are not installed dependencies.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "scripts").mkdir()
            for name in contract.INPUTS:
                shutil.copyfile(ROOT / name, root / name)
            for name in ("python_dependency_contract.py", "require-python-deps.py"):
                shutil.copyfile(ROOT / "scripts" / name, root / "scripts" / name)
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")],
                check=True, capture_output=True, timeout=30,
            )
            receipt = {
                "schemaVersion": 1,
                "kind": "ordivon.studio-python-materialization-receipt",
                "inputs": {name: contract.digest(root / name) for name in contract.INPUTS},
            }
            (root / ".venv/.ordivon-materialization.json").write_text(json.dumps(receipt))
            env = dict(os.environ)
            env["PYTHONPATH"] = os.pathsep.join(
                sorted({sysconfig.get_path("purelib"), sysconfig.get_path("platlib")})
            )
            result = subprocess.run(
                [sys.executable, str(root / "scripts/require-python-deps.py")],
                cwd=root, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertNotIn("studio_python_dependencies=ready", result.stdout)

    def test_wrong_and_ambiguous_locked_versions_fail_closed(self):
        original = contract.locked_runtime_versions()
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / "uv.lock"
            raw = (ROOT / "uv.lock").read_text()
            old = f'name = "jsonschema"\nversion = "{original["jsonschema"]}"'
            replacement = 'name = "jsonschema"\nversion = "999.0.0"'
            self.assertIn(old, raw)
            lock.write_text(raw.replace(old, replacement, 1))
            with patch.object(contract, "ROOT", Path(folder)):
                self.assertEqual(contract.locked_runtime_versions()["jsonschema"], "999.0.0")
                result = subprocess.run(
                    [sys.executable, "-I", "-O", "-c", contract.environment_probe()],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                with lock.open("a") as stream:
                    stream.write(f"\n[[package]]\n{old}\n")
                with self.assertRaises(ValueError):
                    contract.locked_runtime_versions()
