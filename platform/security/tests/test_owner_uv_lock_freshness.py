"""Owner-native regression for editable manifest / frozen lock divergence."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = (ROOT / ".python-version").read_text(encoding="utf-8").strip()


class OwnerUvLockFreshness(unittest.TestCase):
    def test_verify_uses_one_freshness_aware_sync(self) -> None:
        data = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))
        script = data["tasks"]["verify"]["run"]
        commands = [shlex.split(line, comments=True) for line in script.splitlines()]
        sync = ["uv", "sync", "--locked"]
        (project_sync,) = [command for command in commands if command[:2] == sync[:2]]
        self.assertEqual(project_sync, sync)
        self.assertEqual(data["tools"]["python"], PYTHON)
        self.assertFalse(any(
            arg == "--python" or arg.startswith("--python=")
            for command in commands if command[:1] == ["uv"]
            for arg in command
        ))
        self.assertNotIn("uv lock --check", script)
        self.assertLess(commands.index(sync), commands.index(
            ["uv", "run", "--frozen", "ruff", "check", "."]
        ))

    def test_s03_plan_binds_real_lock_consumer_without_formal_or_installed_promotion(self) -> None:
        plan = json.loads(
            (ROOT / "planning" / "lego-plan-r1.json").read_text(encoding="utf-8")
        )
        s03 = next(n for n in plan["nodes"] if n["id"] == "S03")
        task = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))[
            "tasks"
        ]["verify"]["run"]
        bindings = s03["consumerBindings"]
        (binding,) = [
            row for row in bindings
            if row["path"] == "mise.toml" and row["symbol"] == "tasks.verify.run"
        ]
        self.assertEqual(binding["standing"], "SOURCE_DECLARED_NATIVE_TASK_NOT_INSTALLED")
        operation = binding["operation"]
        sync = ["uv", "sync", "--locked"]
        lint = ["uv", "run", "--frozen", "ruff", "check", "."]
        self.assertEqual(operation, {"argv": sync, "precedesArgv": lint})
        # This native task declares both commands as stand-alone simple commands.
        commands = [shlex.split(line, comments=True) for line in task.splitlines()]
        self.assertEqual(commands.count(sync), 1)
        self.assertEqual(commands.count(lint), 1)
        self.assertLess(commands.index(sync), commands.index(lint))
        assert any(
            b["path"] == "tests/test_owner_uv_lock_freshness.py"
            and b["symbol"] == "OwnerUvLockFreshness"
            and b["standing"] == "SOURCE_EXECUTABLE_TEST_CONSUMER"
            for b in bindings
        )
        self.assertEqual(s03["behavioralContract"], {
            "scope": "SOURCE_MANIFEST_LOCK",
            "manifestLockMismatch": "REJECT_BEFORE_FROZEN_CONSUMERS",
            "frozenSyncProvesFreshness": False,
        })
        self.assertIs(s03["behavioralContract"]["frozenSyncProvesFreshness"], False)
        self.assertIn("uv.lock", s03["inputs"][0])
        self.assertTrue(s03["formalObligations"])
        self.assertTrue(all(x.startswith("OPEN:") for x in s03["formalObligations"]))
        self.assertIn("no installed or policy admission authority", s03["outputs"][0])

    def test_frozen_sync_alone_accepts_stale_lock(self) -> None:
        original = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        script = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))[
            "tasks"
        ]["verify"]["run"]
        commands = [shlex.split(line, comments=True) for line in script.splitlines()]
        (project_sync,) = [command for command in commands if command[:2] == ["uv", "sync"]]
        # Remove owner dev requirements and generate a legitimate small lock.
        without_dev, changed = re.subn(
            r'(?m)^dev = \[\n(?:  "[^"]+",?\n)+\]',
            "dev = []",
            original,
            count=1,
        )
        self.assertEqual(changed, 1)
        with tempfile.TemporaryDirectory(prefix="ordivon-lock-drift-") as directory:
            temp = Path(directory)
            (temp / "pyproject.toml").write_text(without_dev, encoding="utf-8")
            shutil.copy2(ROOT / "uv.lock", temp / "uv.lock")
            shutil.copy2(ROOT / ".python-version", temp / ".python-version")
            # Only the scoped source selector, not an inherited virtualenv
            # or a CLI patch constant, should choose the exact interpreter.
            env = {
                k: v for k, v in os.environ.items()
                if k not in {"VIRTUAL_ENV", "UV_PYTHON", "UV_PROJECT_ENVIRONMENT"}
            }
            env["UV_CACHE_DIR"] = str(temp / "isolated-cache")
            env["UV_NO_PYTHON_DOWNLOADS"] = "1"

            def uv(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["uv", *args], cwd=temp, env=env, text=True,
                    capture_output=True, timeout=40, check=False,
                )

            base = uv("lock", "--offline")
            self.assertEqual(base.returncode, 0, base.stderr)
            fresh = uv(
                *project_sync[1:], "--offline", "--no-dev", "--no-install-project",
            )
            self.assertEqual(fresh.returncode, 0, fresh.stderr)
            # Change only the local project identity: no registry packages
            # need to be downloaded to prove lock drift.
            stale = without_dev.replace('version = "0.1.0"', 'version = "0.1.1"', 1)
            self.assertNotEqual(stale, without_dev)
            (temp / "pyproject.toml").write_text(stale, encoding="utf-8")
            frozen = uv(
                "sync", "--frozen", "--offline", "--no-dev", "--no-install-project",
            )
            self.assertEqual(frozen.returncode, 0, frozen.stderr)
            strict = uv(
                *project_sync[1:], "--offline", "--no-dev", "--no-install-project",
            )
            self.assertNotEqual(strict.returncode, 0, strict.stderr)
            self.assertIn("lockfile", strict.stderr.lower())


if __name__ == "__main__":
    unittest.main()
