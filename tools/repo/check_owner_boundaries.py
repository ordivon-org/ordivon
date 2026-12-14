#!/usr/bin/env python3
from __future__ import annotations

import ast
import fnmatch
import glob
import json
import re
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pg_issuer_consumer
from affected_owners import MANIFEST_PATH, Owner, _task_sources, verification_projects
from selector_source_contract import registration_gaps

ROOT = Path(__file__).resolve().parents[2]
POLICY = Path(__file__).with_name("dependency_contracts.toml")

ACTIVE_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".mjs", ".rs", ".sh", ".ps1",
    ".tf", ".toml", ".json", ".yml", ".yaml",
}
IGNORED_COMPONENTS = {
    "docs", "evidence", "planning", "research", "experiments", "fixtures", "artifacts",
}
IGNORED_PREFIXES = (
    "catalogs/authorities/",
    "catalogs/knowledge/",
    "profiles/domains/",
)


@dataclass(frozen=True)
class Seam:
    from_owner: str
    to_owner: str
    source_glob: str
    allowed_fragment: str
    kind: str
    contract_ref: str


@dataclass(frozen=True)
class Finding:
    source_path: str
    line: int
    from_owner: str
    to_owner: str
    text: str
    import_module: str | None = None


def load_policy(path: Path = POLICY) -> tuple[Seam, ...]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError("dependency policy schema_version must be 1")
    if data.get("truth_role") != "repository-boundary-policy-not-domain-authority":
        raise ValueError("dependency policy truth_role must remain repository-boundary-only")
    if data.get("scan_mode") != "active-source-and-manifest-dependency-seams":
        raise ValueError("unexpected dependency policy scan_mode")
    rows = data.get("seams", [])
    if not isinstance(rows, list):
        raise ValueError("dependency policy seams must be an array")
    result: list[Seam] = []
    seen: set[Seam] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"seam {index} must be a table")
        values = {key: row.get(key) for key in (
            "from_owner", "to_owner", "source_glob", "allowed_fragment", "kind", "contract_ref"
        )}
        if not all(isinstance(value, str) and value for value in values.values()):
            raise ValueError(f"seam {index} has missing/empty fields")
        if values["from_owner"] == values["to_owner"]:
            raise ValueError(f"seam {index} cannot point to the same owner")
        seam = Seam(**values)
        if seam in seen:
            raise ValueError(f"duplicate dependency seam: {seam.from_owner}->{seam.to_owner}:{seam.source_glob}")
        seen.add(seam)
        result.append(seam)
    return tuple(result)


def owner_for_path(path: str, owners: tuple[Owner, ...]) -> Owner | None:
    return next((owner for owner in owners if path.startswith(owner.root)), None)


def is_active_path(path: str) -> bool:
    candidate = Path(path)
    if candidate.suffix not in ACTIVE_EXTENSIONS:
        return False
    if path == "catalogs/authorities/pyproject.toml":
        return True
    if any(path.startswith(prefix) for prefix in IGNORED_PREFIXES):
        return False
    if any(component in IGNORED_COMPONENTS for component in candidate.parts):
        return False
    return True


def tracked_files() -> tuple[str, ...]:
    # Git paths are byte strings: its default quoted presentation can hide
    # an active source file from the actual cross-Owner consumer scan.
    # NUL records preserve embedded newlines and non-UTF-8 path bytes.
    output = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-z"])
    return tuple(part.decode("utf-8", errors="surrogateescape")
                 for part in output.split(b"\0") if part)


@cache
def _source_pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(glob.translate(pattern, recursive=False, include_hidden=True, seps="/"))


def _matches_source_glob(path: str, pattern: str) -> bool:
    # Even a nonrecursive glob's [!x] and [.-0] can consume a Git path separator.
    if path.count("/") != pattern.count("/"):
        return False
    if not hasattr(glob, "translate"):  # Standalone Python 3.11 and 3.12.
        return all(map(fnmatch.fnmatchcase, path.split("/"), pattern.split("/")))
    return _source_pattern(pattern).fullmatch(path) is not None


def _locate_issuer_source() -> str | None:
    try:
        return pg_issuer_consumer.locate_original_harness_issuer_source(ROOT)
    except ValueError:
        return None


def _source_matches_registered_consumer(
    finding: Finding, seam: Seam, locate_issuer: Callable[[], str | None] = _locate_issuer_source,
) -> bool:
    """Resolve the sole PG18 Harness publisher by behavior, not source filename.

    Directory-wide exceptions are forbidden: this special test-only Source
    contract binds to the one genuine annotated and ignored native test,
    with all three original Harness publisher references verified.
    The ordinary file-level glob semantics remain unchanged.
    """
    if seam.source_glob == pg_issuer_consumer.RUNTIME_PG_CORE_ROOT:
        if not (
            seam.kind == "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"
            and (seam.from_owner, seam.to_owner) == ("//services/runtime", "//services/harness")
            and seam.contract_ref
            == "services/harness/tests/original_pg_issuer_native_fixture.py"
            and seam.allowed_fragment in {
                'root.join("services/harness/tests/original_pg_issuer_native_fixture.py")',
                'root.join("services/harness/src")',
                'root.join("services/harness")',
            }
        ):
            return False
        return finding.source_path == locate_issuer()
    return _matches_source_glob(finding.source_path, seam.source_glob)


def _matching_seams(
    finding: Finding,
    seams: tuple[Seam, ...],
    locate_issuer: Callable[[], str | None] = _locate_issuer_source,
) -> tuple[Seam, ...]:
    """Bind each exception to one exact source/consumer literal."""
    return tuple(
        seam for seam in seams
        if seam.from_owner == finding.from_owner
        and seam.to_owner == finding.to_owner
        and _source_matches_registered_consumer(finding, seam, locate_issuer)
        and (
            seam.allowed_fragment == finding.import_module
            if finding.import_module is not None
            else seam.allowed_fragment in finding.text
        )
    )


def _allowed(finding: Finding, seams: tuple[Seam, ...]) -> bool:
    return bool(_matching_seams(finding, seams))


def validate_consumed_seams(
    seams: tuple[Seam, ...],
    findings: tuple[Finding, ...],
    *,
    reject_unregistered: bool = False,
) -> dict[Seam, tuple[tuple[str, int], ...]]:
    """Reject ghost or overlapping Owner permissions via the existing policy.

    This establishes exact source-text use only, not runtime calls or
    consumer-domain safety; a referenced line may be dead/commented code.
    """
    # The source-only witness is scoped to this validation invocation, never
    # retained across a checkout or another call. Resolve lazily at most once.
    locate_issuer = cache(_locate_issuer_source)
    observations: dict[Seam, list[tuple[str, int]]] = {seam: [] for seam in seams}
    violations: list[Finding] = []
    first_ambiguous: Finding | None = None
    for finding in findings:
        matches = _matching_seams(finding, seams, locate_issuer)
        if not matches:
            if reject_unregistered:
                violations.append(finding)
        elif len(matches) > 1:
            if first_ambiguous is None:
                first_ambiguous = finding
        else:
            observations[matches[0]].append((finding.source_path, finding.line))
    if violations:
        rendered = "\n".join(
            f"{item.source_path}:{item.line}: "
            f"{item.from_owner}->{item.to_owner}: {item.text}"
            for item in violations
        )
        raise AssertionError(
            "undeclared active cross-owner source references detected:\n" + rendered
        )
    if first_ambiguous is not None:
        raise AssertionError(
            "ambiguous dependency seam: multiple exceptions match "
            f"{first_ambiguous.source_path}:{first_ambiguous.line}"
        )
    stale = [seam for seam, uses in observations.items() if not uses]
    if stale:
        rendered = ", ".join(
            f"{seam.from_owner}->{seam.to_owner}:{seam.source_glob} "
            f"[{seam.allowed_fragment}]"
            for seam in stale
        )
        raise AssertionError("stale dependency seam declarations: " + rendered)
    return {seam: tuple(uses) for seam, uses in observations.items()}


def _mentions_owner_path(line: str, root: str) -> bool:
    """Match a path component, not a similar-looking sibling name.

    services/gateway-authzen is outside services/gateway.
    services/gateway/src is a genuine gateway owner reference.
    """
    start = 0
    while (index := line.find(root, start)) >= 0:
        end = index + len(root)
        left_ok = index == 0 or not (line[index - 1].isalnum() or line[index - 1] in "_.-")
        right_ok = end == len(line) or not (line[end].isalnum() or line[end] in "_.-")
        if left_ok and right_ok:
            return True
        start = index + 1
    return False


def _verification_input_lines(path: str, text: str, owner: Owner) -> set[int]:
    """A task input triggers verification. It does not import the provider.

    Only remove a line when TOML parsing proves it contributes exactly one
    element to the selected task's committed sources. Identical script text,
    unselected tasks and unrelated config remain subject to the seam check.
    """
    roles = {task.rsplit(":", 1)[1] for task, manifest in (
        (owner.task, owner.task_source), (owner.queue_task, owner.queue_source)
    ) if task.startswith("//") and manifest == path}
    if not owner.sources or not roles or not path.endswith("mise.toml"):
        return set()
    lines = text.splitlines(keepends=True)
    document = tomllib.loads(text)
    inputs = set()
    for role in roles:
        task = document.get("tasks", {}).get(role)
        if not isinstance(task, dict) or not isinstance(task.get("sources"), list):
            continue
        values = task["sources"]
        for i, line in enumerate(lines):
            value = line.strip().removesuffix(",").strip()
            if not value.startswith(('"', "'")):
                continue
            try:
                literal = tomllib.loads("x = " + value)["x"]
            except tomllib.TOMLDecodeError:
                continue
            if literal not in values or not isinstance(literal, str):
                continue
            rule, = _task_sources(owner.root, {"sources": [literal]})
            if rule not in owner.sources:
                continue
            try:
                reduced = tomllib.loads("".join(lines[:i] + lines[i + 1:]))
            except tomllib.TOMLDecodeError:
                continue
            remaining = reduced.get("tasks", {}).get(role, {}).get("sources", [])
            if len(remaining) + 1 == len(values) and any(
                v == literal and values[:n] + values[n + 1:] == remaining
                for n, v in enumerate(values)
            ):
                inputs.add(i + 1)
    return inputs


def findings_for_text(
    source_path: str,
    text: str,
    owners: tuple[Owner, ...],
) -> tuple[Finding, ...]:
    source = owner_for_path(source_path, owners)
    if source is None:
        return ()
    # Negative-only file prefilter: a line cannot contain a root absent
    # from its complete source text. Keep the exact boundary matcher and
    # original line/Owner ordering for every remaining candidate.
    targets = tuple(
        (target, root)
        for target in owners
        if target.name != source.name
        and (root := target.root.rstrip("/")) in text
    )
    if not targets:
        return ()
    findings: list[Finding] = []
    inputs = _verification_input_lines(source_path, text, source)
    for line_number, line in enumerate(text.splitlines(), start=1):
        if line_number in inputs:
            continue
        for target, target_literal in targets:
            if _mentions_owner_path(line, target_literal):
                findings.append(
                    Finding(
                        source_path=source_path,
                        line=line_number,
                        from_owner=source.name,
                        to_owner=target.name,
                        text=line.strip(),
                    )
                )
    return tuple(findings)


def python_package_owners(
    tracked_paths: tuple[str, ...], owners: tuple[Owner, ...]
) -> dict[str, str]:
    """Derive the Python package-to-Owner map from existing checked-in source."""
    packages: dict[str, str] = {}
    for path in tracked_paths:
        owner = owner_for_path(path, owners)
        if owner is None or not path.startswith(owner.root + "src/"):
            continue
        parts = path[len(owner.root + "src/"):].split("/")
        if len(parts) != 2 or parts[1] != "__init__.py" or not parts[0].isidentifier():
            continue
        package = parts[0]
        previous = packages.get(package)
        if previous is not None and previous != owner.name:
            raise AssertionError(f"ambiguous Python package owner: {package}")
        packages[package] = owner.name
    return packages


def _record_package_owner(
    packages: dict[str, str],
    package_name: str,
    owner_name: str,
    *,
    ecosystem: str,
) -> None:
    previous = packages.get(package_name)
    if previous is not None and previous != owner_name:
        raise AssertionError(
            f"ambiguous {ecosystem} package owner: {package_name} "
            f"({previous}, {owner_name})"
        )
    packages[package_name] = owner_name


def package_manifest_owners(
    tracked_paths: tuple[str, ...],
    owners: tuple[Owner, ...],
) -> tuple[dict[str, str], dict[str, str]]:
    """Derive internal NPM and Cargo package names from Owner-owned manifests."""
    npm: dict[str, str] = {}
    cargo: dict[str, str] = {}
    for path in tracked_paths:
        owner = owner_for_path(path, owners)
        if owner is None:
            continue
        name = Path(path).name
        if name == "package.json":
            value = json.loads((ROOT / path).read_text(encoding="utf-8"))
            package_name = value.get("name")
            if isinstance(package_name, str) and package_name:
                _record_package_owner(
                    npm, package_name, owner.name, ecosystem="NPM"
                )
        elif name == "Cargo.toml":
            value = tomllib.loads((ROOT / path).read_text(encoding="utf-8"))
            package = value.get("package")
            package_name = package.get("name") if isinstance(package, dict) else None
            if isinstance(package_name, str) and package_name:
                _record_package_owner(
                    cargo, package_name, owner.name, ecosystem="Cargo"
                )
    return npm, cargo


def _manifest_line(source_text: str, token: str) -> tuple[int, str]:
    lines = source_text.splitlines()
    for line_number, line in enumerate(lines, start=1):
        if token in line:
            return line_number, line.strip()
    return 1, token


def package_dependency_findings_for_text(
    source_path: str,
    source_text: str,
    owners: tuple[Owner, ...],
    npm_packages: dict[str, str],
    cargo_packages: dict[str, str],
) -> tuple[Finding, ...]:
    """Find internal package dependencies that do not expose Owner paths.

    Package names come from current Owner-owned manifests, so workspace or
    version-only dependencies cannot bypass dependency_contracts.toml by
    omitting a repository path literal.
    """
    source = owner_for_path(source_path, owners)
    if source is None:
        return ()

    findings: list[Finding] = []
    manifest_name = Path(source_path).name
    if manifest_name == "package.json":
        value = json.loads(source_text)
        for field in (
            "dependencies",
            "devDependencies",
            "peerDependencies",
            "optionalDependencies",
        ):
            dependencies = value.get(field)
            if not isinstance(dependencies, dict):
                continue
            for package_name in dependencies:
                target = npm_packages.get(package_name)
                if target is None or target == source.name:
                    continue
                line, rendered = _manifest_line(source_text, f'"{package_name}"')
                findings.append(Finding(
                    source_path=source_path,
                    line=line,
                    from_owner=source.name,
                    to_owner=target,
                    text=rendered,
                ))
    elif manifest_name == "Cargo.toml":
        value = tomllib.loads(source_text)
        tables: list[dict[str, object]] = []
        for field in ("dependencies", "dev-dependencies", "build-dependencies"):
            table = value.get(field)
            if isinstance(table, dict):
                tables.append(table)

        workspace = value.get("workspace")
        if isinstance(workspace, dict):
            table = workspace.get("dependencies")
            if isinstance(table, dict):
                tables.append(table)

        targets = value.get("target")
        if isinstance(targets, dict):
            for target in targets.values():
                if not isinstance(target, dict):
                    continue
                for field in (
                    "dependencies", "dev-dependencies", "build-dependencies"
                ):
                    table = target.get(field)
                    if isinstance(table, dict):
                        tables.append(table)

        for dependencies in tables:
            for alias, specification in dependencies.items():
                package_name = (
                    specification.get("package", alias)
                    if isinstance(specification, dict)
                    else alias
                )
                if not isinstance(package_name, str):
                    continue
                target = cargo_packages.get(package_name)
                if target is None or target == source.name:
                    continue
                line, rendered = _manifest_line(source_text, str(alias))
                findings.append(Finding(
                    source_path=source_path,
                    line=line,
                    from_owner=source.name,
                    to_owner=target,
                    text=rendered,
                ))
    return tuple(findings)

def python_import_findings_for_text(
    source_path: str,
    source_text: str,
    owners: tuple[Owner, ...],
    packages: dict[str, str],
) -> tuple[Finding, ...]:
    """Find cross-Owner static Python imports absent from literal-path scanning.

    Explicit public dependency exceptions use the existing exact source-bound
    dependency_contracts.toml seam; this does not infer live consumer authority
    or cover dynamic imports.
    """
    source = owner_for_path(source_path, owners)
    if source is None or not source_path.endswith(".py"):
        return ()
    tree = ast.parse(source_text, filename=source_path)
    lines = source_text.splitlines()
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [node.module] if node.module else []
        else:
            continue
        for name in names:
            target = packages.get(name.split(".", 1)[0])
            if target is not None and target != source.name:
                findings.append(Finding(
                    source_path=source_path,
                    line=node.lineno,
                    from_owner=source.name,
                    to_owner=target,
                    text=lines[node.lineno - 1].strip(),
                    import_module=name,
                ))
    return tuple(findings)


def main() -> int:
    owners = verification_projects(ROOT)
    owner_names = {owner.name for owner in owners}
    seams = load_policy()

    for seam in seams:
        if seam.from_owner not in owner_names or seam.to_owner not in owner_names:
            raise AssertionError(
                f"dependency seam names unknown owner: {seam.from_owner}->{seam.to_owner}"
            )
        ref = ROOT / seam.contract_ref
        if not ref.is_file():
            raise AssertionError(f"dependency seam contract_ref missing: {seam.contract_ref}")

    all_findings: list[Finding] = []
    paths = tracked_files()
    # Classify and scan seams against the same verification roots.
    policy = tomllib.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    policy["owners"] = [{"name": o.name, "root": o.root} for o in owners]
    gaps = registration_gaps(paths, policy)
    if gaps:
        print(json.dumps({"kind": "ordivon.source-registration-gaps", "gaps": gaps}))
        return 1
    active_paths = tuple(filter(is_active_path, paths))
    python_packages = python_package_owners(active_paths, owners)
    npm_packages, cargo_packages = package_manifest_owners(active_paths, owners)
    for source_path in active_paths:
        source = owner_for_path(source_path, owners)
        if source is None:
            continue
        text = (ROOT / source_path).read_text(encoding="utf-8", errors="ignore")
        findings = tuple(dict.fromkeys((
            *findings_for_text(source_path, text, owners),
            *python_import_findings_for_text(
                source_path, text, owners, python_packages
            ),
            *package_dependency_findings_for_text(
                source_path, text, owners, npm_packages, cargo_packages
            ),
        )))
        all_findings.extend(findings)

    # Check both directions of the source/consumer relation in one pass.
    # Unregistered, ambiguous and obsolete seams remain distinct failures.
    witnessed = validate_consumed_seams(seams, tuple(all_findings), reject_unregistered=True)
    kinds: dict[str, int] = {}
    for seam, uses in witnessed.items():
        kinds[seam.kind] = kinds.get(seam.kind, 0) + len(uses)

    print(
        "owner boundary source references: valid "
        f"(active_files={len(active_paths)}, python_packages={len(python_packages)}, "
        f"npm_packages={len(npm_packages)}, cargo_packages={len(cargo_packages)}, "
        f"seams={len(seams)}, references={len(all_findings)}, "
        f"kinds={dict(sorted(kinds.items()))})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
