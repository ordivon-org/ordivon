#!/usr/bin/env python3
"""Compatibility CLI for the Workstation-owned local Artifact registry carrier doctor."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKSTATION_SOURCE = REPO_ROOT / "platform/workstation"
if str(WORKSTATION_SOURCE) not in sys.path:
    sys.path.insert(0, str(WORKSTATION_SOURCE))

from workstation.providers.artifact_registry.doctor import (
    ARTIFACT_ROOT,
    BASE_URL,
    CANONICAL_REPO,
    CONTAINER,
    IMAGE,
    IMAGE_DIGEST,
    MATERIALIZED_CONFIG,
    MATERIALIZED_QUADLET,
    NATURAL_OWNER,
    ORAS,
    ROOT,
    SEMANTIC_OWNER,
    SERVICE,
    SOURCE_CONFIG,
    SOURCE_QUADLET,
    STORAGE,
    check,
    http_json,
    main,
    run,
    runtime_checks,
    sha256_file,
    static_configuration_checks,
)

__all__ = (
    "ARTIFACT_ROOT",
    "BASE_URL",
    "CANONICAL_REPO",
    "CONTAINER",
    "IMAGE",
    "IMAGE_DIGEST",
    "MATERIALIZED_CONFIG",
    "MATERIALIZED_QUADLET",
    "NATURAL_OWNER",
    "ORAS",
    "ROOT",
    "SEMANTIC_OWNER",
    "SERVICE",
    "SOURCE_CONFIG",
    "SOURCE_QUADLET",
    "STORAGE",
    "check",
    "http_json",
    "main",
    "run",
    "runtime_checks",
    "sha256_file",
    "static_configuration_checks",
)

if __name__ == "__main__":
    raise SystemExit(main())
