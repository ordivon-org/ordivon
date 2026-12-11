"""Shared synthetic Git fixture for source-history consumer tests."""

import subprocess
from pathlib import Path

CANONICAL_OWNER_HEADER = (
    'schema_version = 1\n'
    'truth_role = "repository-mechanics-only-not-domain-authority"\n'
)


def git(p: Path, *args: str) -> str:
    # Synthetic repositories must not spawn background maintenance while
    # TemporaryDirectory is removing their .git trees (Python 3.15).
    return subprocess.check_output(
        ["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0", "-C", str(p), *args],
        text=True,
    ).strip()
