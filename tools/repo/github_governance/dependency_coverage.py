from __future__ import annotations

import json
import re
import subprocess
import tomllib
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


_WORKSTATION_GALAXY_REQUIREMENTS = "platform/workstation/ansible/requirements.ansible.yml"


def _native_regular_paths(root: Path, *pathspecs: str) -> set[str]:
    """Exact regular, stage-zero Git paths."""
    output = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "--stage", "-z", "--", *pathspecs],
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


_ARTIFACT_DELIVERY = "capabilities/artifact/artifact-delivery"
_MEDIA = "capabilities/media"
_WEB = "apps/web"
_SECURITY = "platform/security"
_WORKSTATION = "platform/workstation"
_NODE_MISE_MANIFESTS = [
    f"{owner}/mise.toml" for owner in (_WEB, _ARTIFACT_DELIVERY, _MEDIA, _SECURITY, _WORKSTATION)
]
_NODE_NPM_MANIFESTS = [
    f"{_WEB}/package.json",
    f"{_ARTIFACT_DELIVERY}/node/package.json",
    f"{_MEDIA}/package.json",
    f"{_SECURITY}/contracts/agent-request-verifier-v1/package.json",
    f"{_SECURITY}/labs/agent-admission-rs/package.json",
    f"{_WORKSTATION}/providers/cloudflare/package.json",
]
_NODE_VERSION_FILE = f"{_MEDIA}/.node-version"
_NODE_SELECTORS = sorted([*_NODE_MISE_MANIFESTS, *_NODE_NPM_MANIFESTS, _NODE_VERSION_FILE])


def _validate_node_updater(
    root: Path, dependabot: dict, renovate: dict, tracked: set[str], rules: list[dict],
) -> list[dict]:
    if renovate.get("nodenv") != {"includePaths": [_NODE_VERSION_FILE]}:
        raise AssertionError("Renovate nodenv: expected exactly the Media version file")
    expected_npm = {
        "includePaths": _NODE_NPM_MANIFESTS,
        "lockFileMaintenance": {"enabled": False},
        "skipArtifactsUpdate": True,
    }
    npm = renovate.get("npm")
    if npm != expected_npm or (
        npm["lockFileMaintenance"]["enabled"] is not False
        or npm["skipArtifactsUpdate"] is not True
    ):
        raise AssertionError("Renovate npm: expected exact engine scope without lock or artifact writes")
    # Renovate merges matched rules in order and skips artifacts only if every grouped upgrade does.
    expected_tail = [
        {"matchManagers": ["npm"], "enabled": False},
        {
            "matchManagers": ["npm"],
            "matchFileNames": _NODE_NPM_MANIFESTS,
            "matchDepTypes": ["engines"],
            "matchDatasources": ["node-version"],
            "matchPackageNames": ["node"],
            "enabled": True,
        },
        {
            "matchManagers": ["mise", "nodenv", "npm"],
            "matchDatasources": ["node-version"],
            "matchPackageNames": ["node"],
            "matchFileNames": _NODE_SELECTORS,
            "groupName": "Ordivon Node.js toolchain",
            "groupSlug": "node-artifact-delivery-media",
            "skipArtifactsUpdate": True,
        },
    ]
    if rules[-3:] != expected_tail or (
        rules[-3]["enabled"] is not False
        or rules[-2]["enabled"] is not True
        or rules[-1]["skipArtifactsUpdate"] is not True
    ):
        raise AssertionError("Renovate Node: expected ordered npm deny, engine-only allow and lock-free group")
    native_npm = [row for row in dependabot["updates"] if row["package-ecosystem"] == "npm"]
    required_dirs = {"/" + PurePosixPath(path).parent.as_posix() for path in _NODE_NPM_MANIFESTS}
    if len(native_npm) != 1 or not required_dirs <= configured_dirs(native_npm[0]):
        raise AssertionError("Dependabot must retain npm lock ownership for every grouped Node project")
    if tracked != set(_NODE_SELECTORS):
        raise AssertionError("Renovate Node: all grouped selectors must be tracked regular files")
    try:
        versions = [
            *(tomllib.loads((root / path).read_text(encoding="utf-8"))["tools"]["node"]
              for path in _NODE_MISE_MANIFESTS),
            *(json.loads((root / path).read_text(encoding="utf-8"))["engines"]["node"]
              for path in _NODE_NPM_MANIFESTS),
            (root / _NODE_VERSION_FILE).read_text(encoding="utf-8").strip(),
        ]
    except (KeyError, ValueError, TypeError) as exc:
        raise AssertionError("Renovate Node: cannot read the exact Node selectors") from exc
    if not all(
        isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        and version == versions[0]
        for version in versions
    ):
        raise AssertionError("Renovate Node: all grouped selectors must agree on the same exact version")
    return rules[:-len(expected_tail)]


def validate_renovate_ownership(root: Path, dependabot: dict, renovate: dict) -> list[dict]:
    """Validate updater roles and return rules outside the verified Node-only group."""
    rules = renovate.get("packageRules", [])
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise AssertionError("Renovate packageRules must be a list of mappings")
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
    if len(set(enabled)) != len(enabled):
        raise AssertionError("Renovate enabledManagers must not repeat a manager")
    if "pep621" not in enabled:
        raise AssertionError("Renovate must own Python PEP 621 manifests")
    if "mise" not in enabled:
        raise AssertionError("Renovate must own Mise toolchain version manifests")
    if set(enabled) & {"cargo", "nix"}:
        raise AssertionError("Renovate must not duplicate Dependabot Cargo/Nix ownership")
    node_managers = {"nodenv", "npm"}
    tracked_selectors = _native_regular_paths(root, *_NODE_SELECTORS)
    if tracked_selectors or node_managers & (set(enabled) | set(renovate)):
        rules = _validate_node_updater(root, dependabot, renovate, tracked_selectors, rules)
        expected_managers |= node_managers
    galaxy = "ansible-galaxy"
    tracked_galaxy = _WORKSTATION_GALAXY_REQUIREMENTS in _native_regular_paths(
        root, _WORKSTATION_GALAXY_REQUIREMENTS,
    )
    if tracked_galaxy or galaxy in enabled or galaxy in renovate:
        if renovate.get(galaxy) != {"includePaths": [_WORKSTATION_GALAXY_REQUIREMENTS]}:
            raise AssertionError("Renovate Galaxy: expected the exact Workstation requirements path")
        if not tracked_galaxy:
            raise AssertionError("Renovate Galaxy: expected one tracked regular Workstation manifest")
        expected_managers.add(galaxy)
    if set(enabled) != expected_managers:
        raise AssertionError("Renovate enabledManagers must match the assigned manifests")

    managed = [*native, *external]
    actual = set(managed)
    tracked = _native_regular_paths(root, ":(glob)**/go.mod")
    if actual != tracked or len(actual) != len(managed):
        raise AssertionError(
            f"Go updater ownership drift: missing={sorted(tracked - actual)} "
            f"untracked={sorted(actual - tracked)} duplicate={len(actual) != len(managed)}"
        )
    return rules
