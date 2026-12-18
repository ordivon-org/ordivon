"""Check actual dependency admission, separate from installed PG cutover."""
import importlib.metadata as metadata
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _run_check(tmp_path, case):
    # Only the sync carrier is stubbed: the real check executes under the real
    # installed interpreter against the copied exact or deliberately changed lock.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    check = scripts / "check-capabilities"
    shutil.copy2(ROOT / "scripts/check-capabilities", check)
    shutil.copy2(ROOT / "scripts/check_capabilities.py", scripts / "check_capabilities.py")
    sync = tmp_path / "mise"
    sync.write_text("#!/bin/sh\nexit 0\n")
    sync.chmod(0o755)
    lock = (ROOT / "uv.lock").read_text()
    entry = 'name = "pytest"\nversion = "' + metadata.version("pytest") + '"'
    assert entry in lock
    if case == "drift":
        lock = lock.replace(entry, 'name = "pytest"\nversion = "0.0.0"', 1)
    elif case == "missing":
        lock = lock.replace(entry, 'name = "not-pytest"\nversion = "0.0.0"', 1)
    elif case == "ambiguous":
        lock += '\n[[package]]\nname = "pytest"\nversion = "0.0.0"\n'
    elif case == "python-drift":
        declared = tomllib.loads(lock)["requires-python"]
        known = f'requires-python = "{declared}"'
        assert lock.count(known) == 1
        lock = lock.replace(known, 'requires-python = "==0.0.0"', 1)
    if case != "absent":
        (tmp_path / "uv.lock").write_text(lock)
    command = [sys.executable, str(scripts / "check_capabilities.py")] if os.name == "nt" else [str(check)]
    return subprocess.run(
        command, cwd=tmp_path, capture_output=True, text=True, check=False,
        env={**os.environ, "ORDIVON_CAPITAL_MISE": str(sync),
             "ORDIVON_CAPITAL_PYTHON": sys.executable},
    )


def test_capabilities_reports_actual_versions_and_pending_cutover(tmp_path):
    result = _run_check(tmp_path, "valid")
    assert result.returncode == 0, result.stderr
    first, second = map(json.loads, result.stdout.splitlines())
    assert first["versions"]["pyarrow"] == metadata.version("pyarrow")
    assert first["versions"]["psycopg"] == metadata.version("psycopg")
    assert second["databaseOwner"] == "PostgreSQL"
    assert second["installedCutover"] == "PENDING"


def test_capabilities_rejects_wrong_locked_python(tmp_path):
    result = _run_check(tmp_path, "python-drift")
    assert result.returncode != 0
    assert "unexpected Market Python version: required=0.0.0" in result.stderr


@pytest.mark.parametrize("case", ("drift", "missing", "ambiguous", "absent"))
def test_capabilities_rejects_unqualified_lock_identity(tmp_path, case):
    result = _run_check(tmp_path, case)
    assert result.returncode != 0, result.stdout


@pytest.mark.parametrize(
    ("entry", "options"),
    (
        ("scripts/check_capabilities.py", []),
        ("tools/qualification/websockets_owner_r17.py", ["--current-owner"]),
    ),
)
def test_capability_rejects_prerelease_before_provider_work(entry, options):
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    pin = lock["requires-python"].removeprefix("==")
    version = (*map(int, pin.split(".")), "candidate", 1)
    script = str(ROOT / entry)
    code = (
        "import asyncio, runpy, sys\n"
        "from collections import namedtuple\n"
        "def reject_start(*args, **kwargs):\n"
        "    raise AssertionError('wire reached before Python version admission')\n"
        "asyncio.start_server = reject_start\n"
        f"sys.version_info = namedtuple('version_info', 'major minor micro releaselevel serial')(*{version!r})\n"
        f"sys.version = {pin + 'rc1'!r} + ' ' + sys.version.partition(' ')[2]\n"
        f"sys.argv = {[script, *options]!r}\n"
        f"runpy.run_path({script!r}, run_name='__main__')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert f"required={pin} actual={pin}rc1" in result.stderr
    assert "wire reached" not in result.stderr
    assert "PASS" not in result.stdout
