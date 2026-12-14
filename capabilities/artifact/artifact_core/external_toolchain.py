"""Canonical external Artifact toolchain root selection."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ARTIFACT_TOOLCHAIN_ROOT_ENV = "ARTIFACT_TOOLCHAIN_ROOT"
DEFAULT_ARTIFACT_TOOLCHAIN_ROOT = Path("/opt/ordivon/external/artifact-toolchain")


def artifact_toolchain_root() -> Path:
    """Return the configured external toolchain root or its canonical default."""
    configured = os.environ.get(ARTIFACT_TOOLCHAIN_ROOT_ENV)
    return DEFAULT_ARTIFACT_TOOLCHAIN_ROOT if configured is None else Path(configured)


def selected_owner_tool(owner_root: Path, tool: str, override_env: str) -> Path:
    """Resolve an installed tool from the owning Mise project, without installing it."""
    override = os.environ.get(override_env)
    if override:
        selected = Path(override)
    else:
        mise = shutil.which("mise")
        if not mise:
            raise RuntimeError("Artifact owner mise executable unavailable on PATH")
        resolved = subprocess.run(
            [mise, "-C", str(owner_root), "which", tool],
            capture_output=True, text=True, check=False, timeout=15,
            env={**os.environ, "MISE_AUTO_INSTALL": "false", "MISE_OFFLINE": "1"},
        )
        if resolved.returncode:
            raise RuntimeError(f"Artifact owner mise {tool} unavailable: " + resolved.stderr[-1000:])
        selected = Path(resolved.stdout.strip())
    if not selected.is_absolute() or not selected.is_file() or not os.access(selected, os.X_OK):
        raise RuntimeError(f"Artifact owner {tool} path is unavailable or non-executable")
    return selected
