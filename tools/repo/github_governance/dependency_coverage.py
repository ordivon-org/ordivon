from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath


def update_for(config: dict, ecosystem: str) -> dict:
    matches = [
        row
        for row in config.get("updates", [])
        if row.get("package-ecosystem") == ecosystem
    ]
    if len(matches) != 1:
        raise AssertionError(f"{ecosystem}: expected exactly one root update entry, got {len(matches)}")
    return matches[0]

def configured_dirs(row: dict) -> set[str]:
    if "directories" in row:
        return set(row["directories"])
    if "directory" in row:
        return {row["directory"]}
    return set()


G1_QUADLET = "platform/network/providers/gluetun/quadlet/network-v2-gluetun-owned.container"


def _native_regular_paths(root: Path, pathspec: str) -> set[str]:
    """Exact regular, stage-zero Git paths."""
    output = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "--stage", "-z", "--", pathspec],
    )
    manifests = set()
    for entry in output.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        mode, _, stage = meta.split()
        if mode in {b"100644", b"100755"} and stage == b"0":
            manifests.add(path.decode("utf-8", "surrogateescape"))
    return manifests


def _literal_paths(paths: object, *, kind: str) -> list[str]:
    if not isinstance(paths, list) or not paths or any(
        not isinstance(path, str) or not path or any(c in path for c in "*?[]{}!\\")
        for path in paths
    ):
        raise AssertionError(f"{kind}: expected nonempty exact Go paths, not unscoped discovery")
    if len(paths) != len(set(paths)):
        raise AssertionError(f"{kind}: duplicate configured Go paths")
    return paths


def validate_renovate_ownership(root: Path, dependabot: dict, renovate: dict) -> None:
    """Admit disjoint Go coverage and exact PEP 621, Mise and G1 roles."""
    native: list[str] = []
    for row in dependabot["updates"]:
        if row["package-ecosystem"] != "gomod":
            continue
        if ("directory" in row) == ("directories" in row):
            raise AssertionError("Dependabot Go: expected either directory or directories")
        paths = row["directories"] if "directories" in row else [row["directory"]]
        for path in _literal_paths(paths, kind="Dependabot Go"):
            directory = PurePosixPath(path)
            if directory.as_posix() != path or directory.anchor != "/" or ".." in directory.parts:
                raise AssertionError(f"Dependabot Go: expected canonical root directory: {path!r}")
            native.append((directory / "go.mod").as_posix()[1:])

    external = []
    if "gomod" in renovate:
        section = renovate["gomod"]
        if not isinstance(section, dict) or set(section) != {"includePaths"}:
            raise AssertionError("Renovate Go: only an exact includePaths scope is admitted")
        external = _literal_paths(section.get("includePaths"), kind="Renovate Go")
        for path in external:
            manifest = PurePosixPath(path)
            if path != manifest.as_posix() or manifest.is_absolute() or (
                ".." in manifest.parts or manifest.name != "go.mod"
            ):
                raise AssertionError(f"Renovate Go: expected canonical relative go.mod: {path!r}")

    quadlet = "quadlet" in renovate
    if quadlet:
        section = renovate["quadlet"]
        if (
            not isinstance(section, dict)
            or set(section) != {"includePaths", "pinDigests"}
            or section["includePaths"] != [G1_QUADLET]
            or section["pinDigests"] is not True
        ):
            raise AssertionError("Renovate Quadlet: expected exact G1 includePaths with pinDigests enabled")
        if _native_regular_paths(root, G1_QUADLET) != {G1_QUADLET}:
            raise AssertionError("Renovate Quadlet: expected one tracked regular G1 manifest")

    expected_managers = {"pep621", "mise"} | ({"gomod"} if external else set())
    if quadlet:
        expected_managers.add("quadlet")
    enabled = renovate.get("enabledManagers")
    if not isinstance(enabled, list) or not all(isinstance(value, str) for value in enabled):
        raise AssertionError("Renovate enabledManagers must be a list of unique manager names")
    if "pep621" not in enabled:
        raise AssertionError("Renovate must own Python PEP 621 manifests")
    if "mise" not in enabled:
        raise AssertionError("Renovate must own Mise toolchain version manifests")
    if set(enabled) & {"npm", "cargo", "nix"}:
        raise AssertionError("Renovate must not duplicate Dependabot npm/Cargo/Nix ownership")
    if len(enabled) != len(expected_managers) or set(enabled) != expected_managers:
        raise AssertionError("Renovate enabledManagers must match the assigned manifests")

    managed = [*native, *external]
    actual = set(managed)
    tracked = _native_regular_paths(root, ":(glob)**/go.mod")
    if actual != tracked or len(actual) != len(managed):
        raise AssertionError(
            f"Go updater ownership drift: missing={sorted(tracked - actual)} "
            f"untracked={sorted(actual - tracked)} duplicate={len(actual) != len(managed)}"
        )
