"""Shared native pytest subprocess fixture for receipt producer and consumer tests."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

HOST = Path(__file__).resolve().parents[1]


def create_probe_repo(tmp_path: Path, source: str) -> Path:
    repo = tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "tests").mkdir()
    shutil.copy2(HOST / "tools/host_attempt_evidence.py", repo / "tools")
    shutil.copy2(HOST / "tests/conftest.py", repo / "tests")
    (repo / "tests/test_probe.py").write_text(source, encoding="utf-8")
    (repo / "uv.lock").write_text("fixture lock\n", encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=Probe",
            "-c",
            "user.email=probe@local.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, timeout=10)
    return repo


def run_probe(repo: Path, directory: Path, *, fail=False, extras=(), provider=None):
    env = dict(os.environ)
    for key in (
        "PYTEST_ADDOPTS",
        "PYTEST_PLUGINS",
        "GITHUB_ACTIONS",
        "ORDIVON_HOST_QUEUE_EVIDENCE_DIR",
    ):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PROBE_FAIL"] = "1" if fail else "0"
    if provider:
        env.update(provider)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "tools.host_attempt_evidence",
            "--host-require-complete-suite",
            "--host-evidence-dir",
            str(directory),
            "--junitxml",
            str(directory / "junit.xml"),
            *extras,
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
