"""Bounded exact-Git input contract shared by repository selector consumers.

Only known source bytes, modes and membership/presence are qualified.
No dynamic tool closure, installed state, external assumptions or proof
reuse is established. The CI consumer executes the committed script.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
import json
import os
import stat
import subprocess
import tomllib
from pathlib import Path

SELECTOR_INPUTS = (
    "tools/repo/selector_source_contract.py",
    "tools/repo/convergence_plan.py",
    "tools/repo/affected_owners.py", "tools/repo/ci_mise_source_witness.py",
    "tools/repo/pg_issuer_consumer.py",
    "tools/repo/owners.toml",
    "tools/repo/dependency_contracts.toml",
    "tools/formal/verify.py", "tools/formal/source-files.json",
    "docs/architecture/structure-r2-transition-r1.json",
    "mise.toml",
)

SOURCE_HISTORY_INPUTS = ("tools/repo/source_history_legos.py", "tools/repo/source_content_facets.py")

SCOPE_INPUTS = {
    "ci": (".github/workflows/ci.yml", "tools/repo/ci_owner_shards.py", "tools/repo/ci_pr_execution_range.py"),
    "projection": ("tools/repo/exhaustive_coverage.py", *SOURCE_HISTORY_INPUTS),
    "evidence": (
        "tools/repo/evidence_validity.py",
        "tools/repo/evidence_github_checks.py", "tools/repo/evidence_check_decision.py",
        "tools/repo/evidence_formal_archive.py",
        "tools/repo/formal_github_origin.py",
        *SOURCE_HISTORY_INPUTS, "tools/repo/ci_telemetry.py",
        "tools/repo/github_workflow_observation.py",
    ),
}


def control_inputs(scope: str) -> tuple[str, ...]:
    if scope not in SCOPE_INPUTS:
        raise ValueError("unknown selector source qualification scope")
    return SELECTOR_INPUTS + SCOPE_INPUTS[scope]


def _native(repo: Path, *args: str, input: bytes | None = None) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_GRAFT_FILE"] = os.devnull
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(repo), *args],
        env=env, input=input, stderr=subprocess.PIPE,
    )


def _canonical(relative: object) -> str:
    if not isinstance(relative, str) or not relative:
        raise ValueError("invalid selector source path")
    value = relative.removesuffix("/")
    if (not value or value.startswith("/") or chr(92) in value
            or any(part in ("", ".", "..") for part in value.split("/"))
            or any(char in value for char in "*?[]")):
        raise ValueError("noncanonical selector source path: " + relative)
    return value


class SelectorManifestShapeError(ValueError):
    """Parsed manifest bytes do not have the required source-witness shape."""


def object_rows(document: object, field: str) -> list[dict[str, object]]:
    """Validate container shape before selecting exact declared witnesses."""
    if not isinstance(document, dict):
        raise SelectorManifestShapeError(f"selector manifest containing {field} must be an object")
    rows = document.get(field, [])
    if not isinstance(rows, list):
        raise SelectorManifestShapeError(f"selector manifest {field} must be a list")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise SelectorManifestShapeError(f"selector manifest {field} row {index} must be an object")
    return rows


def source_regions(manifest: dict) -> list[dict]:
    rows = object_rows(manifest, "source_regions")
    for index, row in enumerate(rows):
        name = row.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SelectorManifestShapeError(f"source_regions row {index} requires a name")
        for field, items in (("paths", row.get("paths")), ("exclude", row.get("exclude", []))):
            if not isinstance(items, list) or not all(isinstance(x, str) and x.strip() for x in items):
                raise SelectorManifestShapeError(f"source_regions row {index} requires a string list for {field}")
    return rows


def matches_source_path(path: str, source: str) -> bool:
    """A trailing slash denotes a subtree. Other Git locators name one entry."""
    return path.startswith(source) if source.endswith("/") else path == source


def source_matches(path: str, policy: dict) -> list[tuple[str, str]]:
    hit = [("ROOT", o["name"]) for o in policy.get("owners", [])
           if path.startswith(o["root"])]
    # Owner roots are strictly unique physical partitions. A source region
    # may overlap an owner rule, but never grants additional verification rights.
    if len(hit) > 1:
        raise ValueError(f"overlapping registered owner roots for {path}")
    if hit:
        return hit
    return [("REGION", region["name"])
            for region in policy.get("source_regions", [])
            if any(matches_source_path(path, rule) for rule in region["paths"])
            and not any(matches_source_path(path, rule) for rule in region.get("exclude", []))]


def source_partition(path: str, policy: dict) -> dict:
    found = source_matches(path, policy)
    return {"standing": "CLASSIFIED" if len(found) == 1 else
            "UNASSIGNED" if not found else "AMBIGUOUS",
            "classification": f"{found[0][0]}:{found[0][1]}" if len(found) == 1 else None,
            "matches": [f"{kind}:{name}" for kind, name in found]}


def registration_gaps(paths: tuple[str, ...], policy: dict) -> list[dict]:
    """Path coverage only. A source region never grants execution ownership."""
    return [
        {"path": path, "standing": row["standing"], "matches": row["matches"]}
        for path in paths
        if (row := source_partition(path, policy))["standing"] != "CLASSIFIED"
    ]


def deployed_source_moves(row: dict) -> tuple[tuple[str, str], ...]:
    """Resolve a same-parent owner rename separately from the planned R2 move."""
    sources, targets = row.get("sourcePaths"), row.get("targetPaths")
    deployed = row.get("mode") == "move" and row.get("standing") == "DEPLOYED"
    moves = ()
    if (deployed and isinstance(sources, list) and isinstance(targets, list)
            and len(sources) == len(targets) == 1
            and isinstance(sources[0], str) and isinstance(targets[0], str)):
        moves = ((sources[0], targets[0]),)
    if "renamedFrom" not in row:
        return moves

    former = row["renamedFrom"]
    parent, _, name = _canonical(former).rpartition("/")
    owner = _canonical(row.get("owner"))
    current = f"{parent}/{owner}/"
    if (row.get("mode") != "move" or not parent or owner != row["owner"] or "/" in owner
            or former != f"{parent}/{name}/" or former == current
            or not isinstance(sources, list) or current not in sources
            or not isinstance(targets, list) or len(targets) != 1
            or (deployed and not moves)):
        raise ValueError("renamedFrom must be a distinct sibling of the current owner root")
    # Once the planned move lands, both retired locations resolve directly
    # to the final target. The intermediate source must then be absent.
    return (*moves, (former, targets[0] if deployed else current))


def qualify_selector_source(
    repo: Path, source_cut: str, *, scope: str, manifests: tuple[str, ...] = (),
) -> None:
    """Reject a mixed checkout before/after a known selector operation."""
    repo = repo.resolve()
    head = _native(repo, "rev-parse", "HEAD").decode().strip()
    root = Path(os.fsdecode(_native(repo, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    if root.resolve() != repo or head != source_cut:
        raise ValueError("SourceCut mismatch with active native verification contract")
    raw = _native(repo, "ls-tree", "-rz", "--full-tree", source_cut)
    tree: dict[str, tuple[str, str, str]] = {}
    for entry in raw.split(b"\x00"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            mode, kind, oid = metadata.decode("ascii").split()
            tree[os.fsdecode(name)] = (mode, kind, oid)

    tree_names = sorted(tree)

    def has_descendant(relative: str) -> bool:
        # All names with the exact directory prefix are contiguous in this
        # order; the lower bound is sufficient to witness their existence.
        prefix = relative + "/"
        index = bisect_left(tree_names, prefix)
        return index < len(tree_names) and tree_names[index].startswith(prefix)

    # Keep one ordered readset for this observation only. Paths are raw argv
    # items, not lines: tabs, Unicode and newlines remain single Git inputs.
    pending: dict[str, tuple[str, str]] = {}

    def verify_file(relative: object) -> None:
        rel = _canonical(relative)
        if rel in pending:
            return
        path = repo / rel
        identity = tree.get(rel)
        category = "executed producer source" if rel.endswith(".py") else "verification contract"
        if (identity is None or identity[0] not in ("100644", "100755")
                or identity[1] != "blob" or not path.is_file()
                or path.is_symlink() or path.resolve() != path):
            raise ValueError(f"{category} is not a regular Git file: {rel}")
        mode = "100755" if path.stat().st_mode & stat.S_IXUSR else "100644"
        if mode != identity[0]:
            raise ValueError(f"{category} differs from exact Git SourceCut: {rel}")
        pending[rel] = (identity[2], category)

    def presence(relative: object) -> None:
        rel = _canonical(relative)
        path = repo / rel
        if rel in tree:
            verify_file(rel)
        elif has_descendant(rel):
            if not path.is_dir() or path.is_symlink() or path.resolve() != path:
                raise ValueError(f"selector source directory differs from exact Git SourceCut: {rel}")
        elif path.exists() or path.is_symlink():
            raise ValueError(f"selector source presence differs from exact Git SourceCut: {rel}")

    for rel in control_inputs(scope):
        verify_file(rel)
    for rel in manifests:
        presence(rel)

    # Derive witnesses from the existing dependency contract, not a new
    # registry. Discover dependencies from immutable Git bytes, not the checkout.
    contracts = tomllib.loads(_native(
        repo, "show", f"{source_cut}:tools/repo/dependency_contracts.toml"
    ).decode("utf-8"))
    scanned: set[str] = set()
    for seam in object_rows(contracts, "seams"):
        kind = seam.get("kind")
        if kind not in ("TEST_ONLY_SOURCE_CONTRACT", "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"):
            continue
        source = seam.get("source_glob")
        rel = _canonical(source)
        verify_file(seam.get("contract_ref"))
        if source.endswith("/"):
            # This reader also runs standalone from a committed blob on stdin.
            # Direct project identities must bind the exact Runtime scanner.
            if (kind, seam.get("from_owner"), seam.get("to_owner"), source, seam.get("contract_ref")) != (
                "TEST_ONLY_NATIVE_RUNTIME_CONSUMER", "//services/runtime", "//services/harness",
                "services/runtime/crates/ordivon-runtime-core/src/pg_admission/",
                "services/harness/tests/original_pg_issuer_native_fixture.py",
            ):
                raise ValueError("unqualified selector directory readset")
            if rel in scanned:
                continue
            presence(rel)
            prefix = rel + "/"
            # The existing locator scans all Rust members, including absence
            # of another matching consumer. Qualify membership as well as bytes.
            expected = {
                key for key in tree if key.startswith(prefix) and key.endswith(".rs")
            }
            actual = {
                path.relative_to(repo).as_posix()
                for path in (repo / rel).rglob("*.rs")
            }
            if not expected or actual != expected:
                raise ValueError(f"selector Rust membership differs from exact Git SourceCut: {rel}")
            for member in sorted(expected):
                verify_file(member)
            scanned.add(rel)
        else:
            verify_file(rel)
        if kind == "TEST_ONLY_SOURCE_CONTRACT":
            provider = _canonical(seam.get("allowed_fragment"))
            if provider not in tree and not has_descendant(provider):
                raise ValueError("selector provider path absent from SourceCut: " + provider)
            presence(provider)

    # The relocation mapper consumes live existence and directory checks.
    # Untracked resurrection of an old source root changes that result.
    relocation = json.loads(_native(
        repo, "show", f"{source_cut}:docs/architecture/structure-r2-transition-r1.json"
    ))
    for row in object_rows(relocation, "mappings"):
        for old, new in deployed_source_moves(row):
            presence(old)
            presence(new)

    # Only Git supplies the blob identities; bypass filters for actual bytes.
    # Rebuild and rehash independently on the post-observation call.
    files = list(pending)
    for start in range(0, len(files), 64):
        batch = files[start:start + 64]
        actual = _native(repo, "hash-object", "--no-filters", "--", *batch).decode().splitlines()
        if len(actual) != len(batch):
            raise ValueError("incomplete Git selector source identity batch")
        for rel, oid in zip(batch, actual, strict=True):
            expected_oid, category = pending[rel]
            if oid != expected_oid:
                raise ValueError(f"{category} differs from exact Git SourceCut: {rel}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-cut", required=True)
    parser.add_argument("--scope", required=True, choices=tuple(SCOPE_INPUTS))
    args = parser.parse_args()
    try:
        qualify_selector_source(Path.cwd(), args.source_cut, scope=args.scope)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, str(exc) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
