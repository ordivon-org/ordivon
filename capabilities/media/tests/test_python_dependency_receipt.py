import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ordivon_studio.agent_dependencies import dependency_proposal

ROOT = Path(__file__).resolve().parents[1]


class ReceiptStateTests(unittest.TestCase):
    def test_acquisition_plan_requires_owner_toolchain(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for target, args in (
                ("python", ["exec", "--", "python3", "scripts/materialize-python.py"]),
                ("js", ["exec", "--", "pnpm", "install", "--frozen-lockfile"]),
            ):
                with (
                    self.subTest(target=target),
                    mock.patch("ordivon_studio.agent_dependencies.shutil.which", return_value=None),
                ):
                    missing = dependency_proposal(target, root)
                    self.assertEqual(missing["status"]["standing"], "not-ready")
                    self.assertIsNone(missing["effectRequired"])
                    self.assertIsNone(missing["plan"])
                    self.assertEqual(missing["acquisitionStanding"], "toolchain-unavailable")
                with (
                    self.subTest(target=target),
                    mock.patch(
                        "ordivon_studio.agent_dependencies.shutil.which",
                        return_value="/usr/bin/mise",
                    ),
                    mock.patch("ordivon_studio.agent_dependencies.subprocess.run") as effect,
                ):
                    proposal = dependency_proposal(target, root)
                    self.assertIs(proposal["effectRequired"], True)
                    self.assertEqual(proposal["plan"]["executable"], "/usr/bin/mise")
                    self.assertEqual(proposal["plan"]["args"], args)
                    effect.assert_not_called()

    def test_api_and_cli_recover_from_invalid_receipts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "scripts").mkdir()
            (root / ".venv/bin").mkdir(parents=True)
            for f in ("python_dependency_contract.py", "require-python-deps.py"):
                shutil.copyfile(ROOT / "scripts" / f, root / "scripts" / f)
            for f in ("pyproject.toml", "uv.lock", ".python-version"):
                shutil.copyfile(ROOT / f, root / f)
            # This executable is an explicit fixture for the environment-probe boundary.
            child = root / ".venv/bin/python"
            child.write_text("#!/bin/sh\nexit 0\n")
            child.chmod(0o755)
            receipt = root / ".venv/.ordivon-materialization.json"
            valid = {
                "schemaVersion": 1,
                "kind": "ordivon.studio-python-materialization-receipt",
                "inputs": {
                    f: "sha256:" + hashlib.sha256((root / f).read_bytes()).hexdigest()
                    for f in ("pyproject.toml", "uv.lock", ".python-version")
                },
            }
            cases = [
                ("invalid UTF-8", b"\xff", "PYTHON_RECEIPT_INVALID"),
                ("invalid JSON", b"{", "PYTHON_RECEIPT_INVALID"),
                ("array", b"[]", "PYTHON_RECEIPT_INVALID"),
                ("null", b"null", "PYTHON_RECEIPT_INVALID"),
                (
                    "boolean version",
                    json.dumps(dict(valid, schemaVersion=True)).encode(),
                    "PYTHON_RECEIPT_INVALID",
                ),
                (
                    "float version",
                    json.dumps(dict(valid, schemaVersion=1.0)).encode(),
                    "PYTHON_RECEIPT_INVALID",
                ),
                (
                    "stale inputs",
                    json.dumps(dict(valid, inputs={})).encode(),
                    "PYTHON_RECEIPT_STALE",
                ),
            ]

            def observe():
                api = dependency_proposal("python", root)
                cli = subprocess.run(
                    [sys.executable, str(root / "scripts/require-python-deps.py")],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                return api, cli

            for label, raw, reason in cases:
                receipt.write_bytes(raw)
                with self.subTest(case=label):
                    api, cli = observe()
                    self.assertEqual(
                        (api["status"]["reason"], api["status"]["standing"], api["effectRequired"]),
                        (reason, "not-ready", True),
                    )
                    self.assertEqual(
                        api["plan"]["args"],
                        ["exec", "--", "python3", "scripts/materialize-python.py"],
                    )
                    self.assertEqual(cli.returncode, 2, cli.stderr)
                    self.assertNotIn("Traceback", cli.stderr)
                receipt.write_text(json.dumps(valid))
                with self.subTest(recovery=label):
                    api, cli = observe()
                    self.assertEqual(
                        (api["ready"], api["effectRequired"], api["plan"]), (True, False, None)
                    )
                    self.assertEqual(cli.returncode, 0, cli.stderr)
                    self.assertIn("studio_python_dependencies=ready", cli.stdout)


if __name__ == "__main__":
    unittest.main()
