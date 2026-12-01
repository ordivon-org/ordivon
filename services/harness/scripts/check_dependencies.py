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


# These names identify other owners, not versions or an allow-list of
# implementations. uv owns resolution and lock freshness.
FORBIDDEN_OWNERS = {"ordivon-host", "ordivon-protocol", "ordivon-computing"}


def normalized_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def reject_foreign_owners(requirements) -> None:
    for requirement in requirements:
        # Only extract the distribution name for the owner boundary.
        # Full requirement syntax and resolution are checked by uv.
        if isinstance(requirement, str):
            match = re.match(r"\s*([a-zA-Z0-9_.-]+)", requirement)
            if match and normalized_name(match.group(1)) in FORBIDDEN_OWNERS:
                fail("Harness must not depend on foreign owner: " + match.group(1))


def validate_manifest(raw: dict, temporal_requirements: list[str]) -> None:
    project = raw["project"]
    groups = raw.get("dependency-groups", {})
    extras = project.get("optional-dependencies", {})
    for requirements in (project.get("dependencies", []), *extras.values(), *groups.values()):
        reject_foreign_owners(requirements)

    build_requirements = (raw.get("build-system") or {}).get("requires") or []
    if not build_requirements or set(groups.get("build", [])) != set(build_requirements):
        fail("locked build group must match the PEP 517 backend requirements")
    defaults = (raw.get("tool") or {}).get("uv", {}).get("default-groups", [])
    if set(defaults) != {"dev", "test"} or not set(defaults) <= groups.keys():
        fail("Harness owner environment must default to dev + test, not build/formal")

    # MCP is an existing public optional adapter and a separate Temporal
    # consumer. Their exact declared version must agree; it need not be a
    # historical version. Base-only install and the adapter are smoke-tested.
    mcp = extras.get("mcp", [])
    if len(mcp) != 1 or not re.fullmatch(r"mcp==[^\s<>=!~;#]+", mcp[0]):
        fail("official MCP adapter requires one exact owner pin")
    owner_mcp = mcp[0]
    if [line.strip() for line in temporal_requirements if line.strip().startswith("mcp==")] != [owner_mcp]:
        fail("Temporal MCP carrier must match exact Harness owner SDK pin")
    if [line for line in groups.get("test", []) if isinstance(line, str) and line.startswith("mcp==")] != [owner_mcp]:
        fail("test MCP adapter must match exact Harness owner SDK pin")


def main() -> int:
    raw = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    temporal_requirements = (
        ROOT / "config/agent-automation-temporal-requirements.txt"
    ).read_text(encoding="utf-8").splitlines()
    validate_manifest(raw, temporal_requirements)

    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    reject_foreign_owners(package["name"] for package in lock["package"])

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

    print(
        "dependency contract: valid host=absent manifest=owner-declared "
        "adapter=shared-pin build=isolated"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
