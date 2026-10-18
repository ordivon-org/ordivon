#!/usr/bin/env python3
"""CLI adapter for the Artifact OCI package plugin.

The package mechanics live in artifact_packages.oci. This script only parses CLI
arguments, delegates one package operation, and emits the resulting receipt.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from artifact_packages.oci import (
    DEFAULT_OPA,
    DEFAULT_ORAS,
    DEFAULT_PROFILE_SCHEMA,
    DEFAULT_RELEASE_POLICY,
    DEFAULT_REQUEST_SCHEMA,
    FORMAT_MEDIA_TYPES,
    FORMAT_SUFFIXES,
    GATE_ARTIFACT_TYPE,
    OCI_REFERENCE,
    PROVENANCE_ARTIFACT_TYPE,
    RELEASE_ARTIFACT_TYPE,
    VERIFY_RUN_ARTIFACT_TYPE,
    copy_exact,
    evaluate_release_policy,
    execute_oci_package_stage,
    media_type,
    parse_named,
    required_companion_failures,
    run_oras,
    validate_delivery_request,
)

__all__ = (
    "DEFAULT_OPA",
    "DEFAULT_ORAS",
    "DEFAULT_PROFILE_SCHEMA",
    "DEFAULT_RELEASE_POLICY",
    "DEFAULT_REQUEST_SCHEMA",
    "FORMAT_MEDIA_TYPES",
    "FORMAT_SUFFIXES",
    "GATE_ARTIFACT_TYPE",
    "OCI_REFERENCE",
    "PROVENANCE_ARTIFACT_TYPE",
    "RELEASE_ARTIFACT_TYPE",
    "VERIFY_RUN_ARTIFACT_TYPE",
    "copy_exact",
    "evaluate_release_policy",
    "execute_oci_package_stage",
    "media_type",
    "parse_named",
    "required_companion_failures",
    "run_oras",
    "validate_delivery_request",
)


def emit(value: dict[str, object], path: Path | None) -> None:
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    if path is None:
        sys.stdout.write(text)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--primary", type=Path, required=True)
    parser.add_argument("--verify-report", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--companion", type=Path, action="append", default=[])
    parser.add_argument("--request", type=Path)
    parser.add_argument("--provenance", type=Path)
    parser.add_argument(
        "--gate-bundle",
        action="append",
        default=[],
        help="gateName=path/to/sigstore-bundle.json",
    )
    parser.add_argument(
        "--gate-signer",
        action="append",
        default=[],
        help="gateName=trusted-signer-id",
    )
    parser.add_argument("--trust-policy", type=Path)
    parser.add_argument("--allow-local-unsigned", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = execute_oci_package_stage(
            args.profile,
            args.primary,
            args.verify_report,
            args.output_directory,
            args.companion,
            args.request,
            args.provenance,
            args.allow_local_unsigned,
            parse_named(args.gate_bundle, "--gate-bundle", paths=True),
            args.trust_policy,
            parse_named(args.gate_signer, "--gate-signer"),
        )
        emit(result, args.output)
        return 0 if result.get("status") == "PASS" else 1
    except Exception as error:
        print(
            json.dumps({"status": "ERROR", "error": str(error)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
