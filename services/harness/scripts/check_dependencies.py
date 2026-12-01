#!/usr/bin/env python3
"""Validate the exact Host-free Harness dependency graph and lockfile truth."""

from __future__ import annotations

import re
import sys
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def fail(message: str) -> None:
    print(f"dependencies: {message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> int:
    raw = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = raw["project"]
    # uv lock --check owns manifest/lock resolution. This gate protects
    # actual owner boundaries rather than freezing an independent dependency list.
    requirements = project.get("dependencies", [])
    extras = project.get("optional-dependencies", {})
    groups = raw.get("dependency-groups", {})
    build_requirements = (raw.get("build-system") or {}).get("requires", [])
    if not build_requirements or groups.get("build") != build_requirements:
        fail("build group must match the declared PEP 517 backend")
    defaults = set((raw.get("tool") or {}).get("uv", {}).get("default-groups", []))
    if not {"dev", "test"} <= defaults or defaults & {"build", "formal"}:
        fail("default owner environment must include dev/test, not build/formal")
    forbidden = {"ordivon-host", "ordivon-protocol", "ordivon-computing"}

    def name(requirement: str) -> str:
        # Only the distribution name is relevant here; uv validates the full
        # PEP 508 expression and resolves the graph.
        match = re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*", requirement.strip())
        return re.sub(r"[-_.]+", "-", match.group(0)).lower() if match else ""

    declared = [*requirements, *build_requirements]
    for values in (*extras.values(), *groups.values()):
        declared.extend(item for item in values if isinstance(item, str))
    if {name(item) for item in declared} & forbidden:
        fail("manifest declares a retired cross-owner dependency")
    if "mcp" in {name(item) for item in requirements}:
        fail("MCP must remain an optional adapter, not a base dependency")
    # The separate Temporal environment must use the same declared MCP pin.
    owner_mcp = [item for item in extras.get("mcp", []) if name(item) == "mcp"]
    if len(owner_mcp) != 1 or not re.fullmatch(r"mcp==[^\s,;*!~<>=]+", owner_mcp[0]):
        fail("MCP adapter requires one exact shared SDK pin")
    temporal_requirements = (
        ROOT / "config/agent-automation-temporal-requirements.txt"
    ).read_text(encoding="utf-8").splitlines()
    if [line for line in temporal_requirements if line.startswith("mcp==")] != owner_mcp:
        fail("Temporal MCP carrier must match exact Harness owner SDK pin")
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    if {name(pkg["name"]) for pkg in lock.get("package", [])} & forbidden:
        fail("uv.lock still contains a retired cross-owner dependency")

    version_match = re.search(
        r'^version = "([^"]+)"$',
        (ROOT / "pyproject.toml").read_text(),
        re.MULTILINE,
    )
    fallback_match = re.search(
        r'^_FALLBACK_VERSION = "([^"]+)"$',
        (ROOT / "src/ordivon_harness/version.py").read_text(),
        re.MULTILINE,
    )
    if (
        version_match is None
        or fallback_match is None
        or version_match.group(1) != fallback_match.group(1)
    ):
        fail("package version and source-checkout fallback differ")

    print("dependency contract: valid host=absent manifest-owned versions shared MCP pin")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
