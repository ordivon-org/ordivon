from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("source", "options", "configured", "expected"),
    [
        ("def test_a(): pass", [], False, 0),
        ("def test_a(): pass", ["--episode-require-complete-suite"], False, 4),
        ("def test_a(): pass", ["--episode-require-complete-suite"], True, 0),
        (
            "import pytest\n@pytest.mark.skip\ndef test_a(): pass",
            ["--episode-require-complete-suite"],
            True,
            1,
        ),
        (
            "def test_a(): pass\ndef test_b(): pass",
            ["--episode-require-complete-suite", "-k", "test_a"],
            True,
            1,
        ),
        ("def test_a(): assert False", ["--episode-require-complete-suite"], True, 1),
        (
            "def test_a(): pass",
            ["--episode-require-complete-suite", "--collect-only"],
            True,
            1,
        ),
    ],
)
def test_native_qualification(
    tmp_path: Path, source: str, options: list[str], configured: bool, expected: int
) -> None:
    shutil.copyfile(Path(__file__).with_name("conftest.py"), tmp_path / "conftest.py")
    (tmp_path / "test_probe.py").write_text(source, encoding="utf-8")
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("ORDIVON_EPISODE_PG_TEST_DSN", None)
    if configured:
        if shutil.which("7z") is None:
            pytest.skip("native 7z is required to exercise configured qualification")
        # No database is contacted by these synthetic pytest consumer probes.
        env["ORDIVON_EPISODE_PG_TEST_DSN"] = "synthetic-probe-not-a-connection"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *options],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == expected, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("plugin", "expected"),
    [
        ("def pytest_collection_modifyitems(items): items.pop()", 1),
        ("def pytest_collection_modifyitems(items): items.append(items[0])", 1),
        ("def pytest_collection_modifyitems(items): items.reverse()", 0),
    ],
    ids=["silent-drop", "duplicate-node", "reorder"],
)
def test_native_collection_identity(tmp_path: Path, plugin: str, expected: int) -> None:
    if shutil.which("7z") is None:
        pytest.skip("native 7z is required to exercise configured qualification")
    shutil.copyfile(Path(__file__).with_name("conftest.py"), tmp_path / "conftest.py")
    (tmp_path / "test_probe.py").write_text(
        "def test_a(): pass\ndef test_b(): pass\n", encoding="utf-8"
    )
    (tmp_path / "probe_plugin.py").write_text(plugin, encoding="utf-8")
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env["ORDIVON_EPISODE_PG_TEST_DSN"] = "synthetic-probe-not-a-connection"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "probe_plugin",
            "--episode-require-complete-suite",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    if expected:
        assert "EPISODE_COMPLETE_SUITE_INCOMPLETE" in result.stdout
