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

def init_git(p: Path, name: str = "Ordivon Test", email: str = "test@example.invalid",
             *, init_args: tuple[str, ...] = ("-q", "-b", "main")) -> None:
    """Fresh native repository with case-local identity; never share mutable Git state."""
    git(p, "init", *init_args)
    git(p, "config", "user.name", name)
    git(p, "config", "user.email", email)


def write_runtime_owner(path: Path) -> None:
    """Exact common manifest; tests with different owner universes stay explicit."""
    path.parent.mkdir(parents=True)
    path.write_text(
        CANONICAL_OWNER_HEADER
        + '[[owners]]\nname = "runtime"\nroot = "services/runtime/"\n'
        + 'verify_task = "runtime:verify"\n'
    )
