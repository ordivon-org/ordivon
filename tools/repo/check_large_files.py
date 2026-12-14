#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tomllib
from collections.abc import Collection
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).with_name("large_files_allowlist.toml")
RETENTION_BASES = frozenset({
    "manifest_member", "production_output", "production_input",
    "catalog_consumer", "scene_resource",
})


class AllowlistError(ValueError):
    pass


def tracked_sizes(root: Path) -> dict[str, int]:
    output = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"])
    sizes: dict[str, int] = {}
    for raw in output.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="surrogateescape")
        try:
            st = os.lstat(root / rel)
        except FileNotFoundError:
            continue
        if os.path.islink(root / rel) or not os.path.isfile(root / rel):
            continue
        sizes[rel] = st.st_size
    return sizes


def load_allowlist(
    path: Path, *, tracked_paths: Collection[str] | None = None, root: Path = ROOT,
) -> tuple[int, dict[str, int]]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if set(data) - {"limit_bytes", "file"}:
        raise AllowlistError("invalid allowlist fields")
    rows = data.get("file", [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise AllowlistError("file must be an array of tables")
    limit = data.get("limit_bytes")
    if type(limit) is not int or limit <= 0:
        raise AllowlistError("limit_bytes must be a positive integer")
    allowed: dict[str, int] = {}
    for row in rows:
        name = row.get("path")
        max_bytes = row.get("max_bytes")
        basis = row.get("basis")
        references = row.get("references")
        if not isinstance(name, str) or not name:
            raise AllowlistError("every [[file]] needs a path")
        if type(max_bytes) is not int or max_bytes <= 0:
            raise AllowlistError(f"{name}: max_bytes must be a positive integer")
        if set(row) != {"path", "max_bytes", "basis", "references"}:
            raise AllowlistError(f"{name}: invalid allowlist fields")
        if not isinstance(basis, str) or basis not in RETENTION_BASES:
            raise AllowlistError(f"{name}: invalid retention basis")
        if not isinstance(references, list) or not references:
            raise AllowlistError(f"{name}: references are required")
        for ref in references:
            if (
                not isinstance(ref, str) or not ref or ref == name
                or "\\" in ref or PurePosixPath(ref).is_absolute()
                or ".." in PurePosixPath(ref).parts
                or PurePosixPath(ref).as_posix() != ref
                or (tracked_paths is not None and ref not in tracked_paths)
            ):
                raise AllowlistError(f"{name}: invalid retention reference {ref!r}")
        if len(set(references)) != len(references):
            raise AllowlistError(f"{name}: duplicate retention reference")
        if basis == "manifest_member":
            target = root / name
            for ref in references:
                manifest = root / ref
                if not all(p.resolve().is_relative_to(root.resolve()) for p in (target, manifest)):
                    raise AllowlistError(f"{name}: manifest binding escapes repository")
                if not target.is_relative_to(manifest.parent):
                    raise AllowlistError(f"{name}: outside manifest scope")
                member = target.relative_to(manifest.parent).as_posix()
                matches = [
                    digest for line in manifest.read_text(encoding="utf-8").splitlines()
                    for digest, sep, relative in [line.partition("  ")]
                    if sep and relative == member
                ]
                with target.open("rb") as stream:
                    observed = hashlib.file_digest(stream, "sha256").hexdigest()
                if matches != [observed]:
                    raise AllowlistError(f"{name}: manifest membership or digest mismatch")
        if name in allowed:
            raise AllowlistError(f"{name}: listed more than once")
        allowed[name] = max_bytes
    return limit, allowed


class SizeViolationKind(Enum):
    UNLISTED = "unlisted"
    GROWTH = "growth"
    MISSING = "missing"
    WITHIN_LIMIT = "within_limit"


class SizeViolation(NamedTuple):
    kind: SizeViolationKind
    path: str
    actual: int | None
    bound: int


def check(sizes: dict[str, int], limit: int, allowed: dict[str, int]) -> list[SizeViolation]:
    errors: list[SizeViolation] = []
    for name, size in sorted(sizes.items()):
        if size <= limit:
            continue
        if name not in allowed:
            errors.append(SizeViolation(SizeViolationKind.UNLISTED, name, size, limit))
        elif size > allowed[name]:
            errors.append(SizeViolation(SizeViolationKind.GROWTH, name, size, allowed[name]))
    for name in sorted(allowed):
        if name not in sizes:
            errors.append(SizeViolation(SizeViolationKind.MISSING, name, None, allowed[name]))
        elif sizes[name] <= limit:
            errors.append(SizeViolation(SizeViolationKind.WITHIN_LIMIT, name, sizes[name], limit))
    return errors


def render_violation(error: SizeViolation) -> str:
    name, size, bound = error.path, error.actual, error.bound
    match error.kind:
        case SizeViolationKind.UNLISTED:
            return (
                f"{name}: {size} bytes exceeds {bound}; keep large files out of Git "
                "(artifact store or release asset) or add a typed allowlist entry"
            )
        case SizeViolationKind.GROWTH:
            return f"{name}: grew to {size} bytes, allowlisted up to {bound}"
        case SizeViolationKind.MISSING:
            return f"{name}: allowlist entry is stale (file is not tracked)"
        case SizeViolationKind.WITHIN_LIMIT:
            return f"{name}: allowlist entry is stale (file is within {bound} bytes)"
    raise AssertionError(error.kind)


def main() -> int:
    try:
        sizes = tracked_sizes(ROOT)
        limit, allowed = load_allowlist(ALLOWLIST, tracked_paths=sizes)
    except (AllowlistError, tomllib.TOMLDecodeError, OSError) as exc:
        print(f"large-file check: invalid allowlist: {exc}", file=sys.stderr)
        return 1
    errors = check(sizes, limit, allowed)
    for error in errors:
        print(f"large-file check: {render_violation(error)}", file=sys.stderr)
    if errors:
        return 1
    print(f"large-file check passed: limit {limit} bytes, {len(allowed)} allowlisted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
