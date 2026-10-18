#!/usr/bin/env python3
"""Compatibility CLI for the Workstation-owned Artifact Python carrier materializer."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKSTATION_SOURCE = REPO_ROOT / "platform/workstation"
if str(WORKSTATION_SOURCE) not in sys.path:
    sys.path.insert(0, str(WORKSTATION_SOURCE))

from workstation.providers.artifact_toolchain.python_environment import (
    ARTIFACT_ROOT,
    CANONICAL_REPO,
    LOCK_PATH,
    MAIN,
    NATURAL_OWNER,
    ROOT,
    SEMANTIC_OWNER,
    SYSTEM_PYTHON,
    UV,
    WRAPPER_SOURCE,
    apply,
    build_generation,
    canonical,
    dependency_probe,
    generation_spec,
    load_lock,
    main,
    make_read_only,
    plan,
    probe_wrapper,
    project_status,
    python_status,
    run,
    sha,
    status,
    tree_digest,
)

__all__ = (
    "ARTIFACT_ROOT", "CANONICAL_REPO", "LOCK_PATH", "MAIN", "NATURAL_OWNER", "ROOT",
    "SEMANTIC_OWNER", "SYSTEM_PYTHON", "UV", "WRAPPER_SOURCE", "apply", "build_generation",
    "canonical", "dependency_probe", "generation_spec", "load_lock", "main",
    "make_read_only", "plan", "probe_wrapper", "project_status", "python_status",
    "run", "sha", "status", "tree_digest",
)

if __name__ == "__main__":
    raise SystemExit(main())
