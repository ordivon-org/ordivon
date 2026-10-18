#!/usr/bin/env python3
"""Compatibility CLI for the Workstation-owned Artifact OpenXML carrier materializer."""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKSTATION_SOURCE = REPO_ROOT / "platform/workstation"
if str(WORKSTATION_SOURCE) not in sys.path:
    sys.path.insert(0, str(WORKSTATION_SOURCE))

from workstation.providers.artifact_toolchain.openxml_environment import (
    ARTIFACT_ROOT,
    CANONICAL_REPO,
    DOTNET_WRAPPER,
    EXTERNAL_EVIDENCE,
    LOCK_PATH,
    MAIN,
    NATURAL_OWNER,
    NIX,
    NIX_FEATURES,
    NIX_FLAKE,
    ROOT,
    SEMANTIC_OWNER,
    SYSTEM_PYTHON,
    VALIDATOR_WRAPPER,
    apply,
    build_generation,
    canonical,
    generation_spec,
    load_lock,
    main,
    make_read_only,
    nix_dotnet_status,
    nuget_sources,
    plan,
    run,
    sha,
    source_digests,
    status,
    tree_digest,
    verify_external_evidence,
)

__all__ = (
    "ARTIFACT_ROOT", "CANONICAL_REPO", "DOTNET_WRAPPER", "EXTERNAL_EVIDENCE",
    "LOCK_PATH", "MAIN", "NATURAL_OWNER", "NIX", "NIX_FEATURES", "NIX_FLAKE", "ROOT",
    "SEMANTIC_OWNER", "SYSTEM_PYTHON", "VALIDATOR_WRAPPER", "apply", "build_generation", "canonical",
    "generation_spec", "load_lock", "main", "make_read_only", "nix_dotnet_status",
    "nuget_sources", "plan", "run", "sha", "source_digests", "status", "tree_digest",
    "verify_external_evidence",
)

if __name__ == "__main__":
    raise SystemExit(main())
