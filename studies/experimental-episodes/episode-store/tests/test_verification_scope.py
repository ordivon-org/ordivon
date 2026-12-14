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
