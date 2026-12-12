#!/usr/bin/env python3
"""Project current Git-tracked producer ODPS files into read-only DCAT metadata."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ordivon_data.git_sources import committed_owner_products, tracked_owner_products
from ordivon_data.local_evidence import LocalEvidenceBinding
from ordivon_data.odps_projection import project_catalog


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True, type=Path, help="Existing repository checkout for default producer discovery")
    parser.add_argument(
        "--product",
        action="append",
        type=Path,
        default=[],
        help="Explicit owner-supplied ODPS 1.1 file; repeatable",
    )
    parser.add_argument(
        "--bind-local",
        action="append",
        nargs=5,
        default=[],
        metavar=(
            "PRODUCT_ID",
            "PORT_NAME",
            "PATH_PROPERTY",
            "SHA_PROPERTY",
            "OWNER_ROOT",
        ),
        help=(
            "Optional exact owner-ODPS metadata and owner-root binding for a "
            "local file; checks declared SHA-256 against the current bytes. "
            "No source paths or port mappings are inferred."
        ),
    )
    parser.add_argument(
        "--at-commit",
        metavar="REVISION",
        help=(
            "Read ODPS metadata from one exact committed Git tree, ignoring "
            "uncommitted changes. The commit does not freeze separately bound "
            "local data file bytes."
        ),
    )
    parser.add_argument(
        "--source-repo", type=Path,
        help="Existing Git checkout containing --at-commit; no checkout is created.",
    )
    args = parser.parse_args()
    if args.source_repo is not None and not args.at_commit:
        parser.error("--source-repo requires --at-commit")
    if args.at_commit and args.product:
        parser.error("--at-commit and --product are mutually exclusive")
    bindings = tuple(
        LocalEvidenceBinding(
            product_id=product_id,
            port_name=port_name,
            path_property=path_property,
            digest_property=digest_property,
            owner_root=Path(owner_root),
        )
        for product_id, port_name, path_property, digest_property, owner_root in args.bind_local
    )
    try:
        if args.at_commit:
            revision, source_files = committed_owner_products(
                args.source_repo or args.repo_root, args.at_commit
            )
        else:
            revision = None
            source_files = args.product or tracked_owner_products(args.repo_root)
        projected = project_catalog(source_files, bindings=bindings)
    except (
        OSError,
        ValueError,
        TypeError,
        UnicodeError,
        json.JSONDecodeError,
    ) as error:
        print(f"ODPS discovery projection failed: {error}", file=sys.stderr)
        return 2
    print(json.dumps(projected, sort_keys=True, indent=2, ensure_ascii=False))
    if revision is not None:
        print(f"sourceCommit={revision} (metadata only)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
