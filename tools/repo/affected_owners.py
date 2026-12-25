#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import os
import re
import subprocess
import tomllib
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

MANIFEST_PATH = Path(__file__).with_name("owners.toml")
SOURCE_REPO_ROOT = MANIFEST_PATH.resolve().parents[2]


@dataclass(frozen=True)
class VerificationProject:
    """A native verification target. Its name carries no execution rights."""

    name: str
    root: str
    task: str
    queue_task: str
    task_source: str = field(default="mise.toml", kw_only=True)
    queue_source: str = field(default="mise.toml", kw_only=True)
    sources: tuple[str, ...] = field(default=(), kw_only=True)
    # Only the queried Git tree can witness a retired route's root wrapper.
    delegated_by: str | None = field(default=None, kw_only=True, compare=False)


# Historical selector imports and callers still construct Owner(...).
Owner = VerificationProject


def root_delegates(declared: dict) -> dict[str, str]:
    """Unambiguous single-target root wrappers, without any other behavior."""
    delegates = {}
    for name, row in declared.items():
        match row:
            case {"depends": [str(target)]} if (
                target.startswith("//") and row.keys() <= {"depends", "description"}
                and isinstance(row.get("description", ""), str)
            ):
                delegates[name] = target
    counts = Counter(delegates.values())
    # A shortcut to verify does not witness a separate queue or CI role.
    # Drop the misleading label, keeping the direct verifier selectable.
    return {
        name: target for name, target in delegates.items()
        if counts[target] == 1
        and not (target.endswith(":verify") and name.endswith((":queue", ":ci")))
    }


def load_owners(path: Path = MANIFEST_PATH) -> tuple[VerificationProject, ...]:
    return parse_owners(path.read_text(encoding="utf-8"))


def _manifest_version(data: dict) -> int:
    version = data.get("schema_version")
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("owner manifest schema_version must be integer 1, 2 or 3")
    if version >= 2 and data.get("owners", []) != []:
        raise ValueError(f"owner manifest schema_version {version} cannot register owners")
    return version


def _source_regions(manifest: dict) -> list[dict]:
    rows = manifest.get("source_regions", [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("source_regions requires a list of tables")
    for index, row in enumerate(rows):
        name = row.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"source_regions row {index} requires a name")
        for field, items in (("paths", row.get("paths")), ("exclude", row.get("exclude", []))):
            if not isinstance(items, list) or not all(isinstance(x, str) and x.strip() for x in items):
                raise ValueError(f"source_regions row {index} requires a string list for {field}")
    return rows


def parse_owners(text: str) -> tuple[VerificationProject, ...]:
    """One typed manifest contract, independent of the source transport."""
    data = tomllib.loads(text)
    _manifest_version(data)
    if data.get("truth_role") != "repository-mechanics-only-not-domain-authority":
        raise ValueError("owner manifest truth_role must remain repository-mechanics-only")
    rows = data.get("owners", [])
    if not isinstance(rows, list):
        raise ValueError("owner manifest must contain an owners list")

    owners: list[VerificationProject] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"owner row {index} must be a table")
        name = row.get("name")
        root = row.get("root")
        task = row.get("verify_task")
        queue_task = row.get("queue_verify_task", task)
        if not all(isinstance(value, str) and value.strip() for value in (name, root, task, queue_task)):
            raise ValueError(
                f"owner row {index} requires non-empty name/root/verify_task and optional queue_verify_task"
            )
        if root.startswith("/") or not root.endswith("/"):
            raise ValueError(f"owner {name}: root must be repository-relative and end with '/': {root}")
        normalized = _normalize(root).rstrip("/") + "/"
        if normalized != root:
            raise ValueError(f"owner {name}: root is not canonical: {root}")
        owners.append(VerificationProject(name=name, root=root, task=task, queue_task=queue_task))

    return _unique_projects(tuple(owners))


def _unique_projects(owners: tuple[VerificationProject, ...]) -> tuple[VerificationProject, ...]:
    names = [owner.name for owner in owners]
    roots = [owner.root for owner in owners]
    tasks = [owner.task for owner in owners]
    queue_tasks = [owner.queue_task for owner in owners]
    for label, values in (
        ("root", roots),
        ("name", names),
        ("verify_task", tasks),
        ("queue_verify_task", queue_tasks),
    ):
        if len(values) != len(set(values)):
            raise ValueError(f"owner manifest contains duplicate {label}")

    for i, left in enumerate(owners):
        for right in owners[i + 1 :]:
            if left.root.startswith(right.root) or right.root.startswith(left.root):
                raise ValueError(
                    f"owner roots must not overlap: {left.name}={left.root} {right.name}={right.root}"
                )
    return owners



CROSS_CUTTING_PATHS = frozenset(
    {
        "mise.toml",
        ".github/workflows/ci.yml",
        ".github/actions/setup-root-verification/action.yml",
        "tools/repo/verify_authority_history.sh",
        "tools/repo/owners.toml",
        "tools/repo/affected_owners.py",
        "tools/repo/test_affected_owners.py",
        "tools/repo/ci_pr_execution_range.py",
        "tools/repo/convergence_plan.py",
        "tools/repo/ci_owner_shards.py",
        "tools/repo/ci_owner_toolroots.py",
        "tools/repo/ci_mise_source_witness.py",
        "tools/repo/pg_issuer_consumer.py",
        "tools/repo/selector_source_contract.py",
        "docs/architecture/structure-r2-transition-r1.json",
        "tools/repo/test_convergence_plan.py",
        "tools/repo/check_github_governance.py",
        "tools/repo/dependency_contracts.toml",
        "tools/repo/check_owner_boundaries.py",
        "tools/repo/test_owner_boundaries.py",
    }
)


def _normalize(path: str) -> str:
    if path.startswith("/") or ".." in path.split("/") or chr(92) in path:
        raise ValueError(f"noncanonical repository path: {path}")
    return PurePosixPath(path).as_posix()


_MOVES = "docs/architecture/structure-r2-transition-r1.json"
_Relocations = tuple[tuple[str, VerificationProject], ...]


def _deployed_relocation_origins(
    owners: tuple[VerificationProject, ...], root: Path | None = None,
) -> _Relocations:
    root = MANIFEST_PATH.resolve().parents[2] if root is None else root.resolve()

    def moved(old: str, new: str) -> bool:
        origin, target = root / old, root / new
        return (
            not origin.exists() and not origin.is_symlink()
            and target.resolve() == target
            and (target.is_dir() if new.endswith("/") else target.is_file())
        )

    path = root / _MOVES
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"indirect relocation declaration: {_MOVES}")
    return _relocations(owners, json.loads(path.read_bytes()), moved) if path.is_file() else ()


def _relocations(
    owners: tuple[VerificationProject, ...], mapping: dict, moved: Callable[[str, str], bool],
) -> _Relocations:
    """Route only a deployed move with an absent origin and matching project."""
    if __package__:
        from .selector_source_contract import deployed_source_moves, object_rows
    else:
        from selector_source_contract import deployed_source_moves, object_rows

    by_root = {owner.root: owner for owner in owners}
    by_project = {o.name: o for o in owners if o.name == "//" + o.root.rstrip("/")}
    aliases: list[tuple[str, VerificationProject]] = []
    for row in object_rows(mapping, "mappings"):
        for old, new in deployed_source_moves(row):
            former = row.get("owner")
            if not old.endswith("/") and not new.endswith("/"):
                # A single-file move is an exact locator, never a subtree.
                # Only an explicit physical project ID can witness this case.
                project = by_project.get(former) if isinstance(former, str) else None
                if (project and new.startswith(project.root) and _normalize(new) == new
                        and _normalize(old) == old and moved(old, new)):
                    aliases.append((old, project))
                continue
            owner = by_root.get(new)
            if owner is None and old.endswith("/") and new.endswith("/"):
                project = by_project.get(former) if isinstance(former, str) else None
                tasks = row.get("verifyTasks")
                if (project and new.startswith(project.root) and isinstance(tasks, list)
                        and project.task in tasks and _normalize(new) + "/" == new
                        and _normalize(old) + "/" == old and moved(old, new)):
                    aliases.append((old, project))
                continue
            if owner is None or not old.endswith("/"):
                continue
            if owner.name != former:
                tasks = row.get("verifyTasks")
                if (not isinstance(former, str) or not former
                        or owner.name != "//" + new.rstrip("/")
                        or owner.task != owner.name + ":verify"
                        or owner.delegated_by != former + ":verify"
                        or not isinstance(tasks, list) or owner.delegated_by not in tasks):
                    continue
            if moved(old, new):
                aliases.append((old, owner))
    return tuple(aliases)


# Only these source trees require every changed path to have a verifier.
# Which projects provide one comes from the committed Mise configuration.
EXECUTABLE_OWNER_ROOTS = (
    "apps/",
    "services/",
    "platform/",
    "capabilities/",
    "domains/",
    "packages/",
    "extensions/",
)


# The dedicated preflight also owns this tree on historical cuts without
# a corresponding source region. It must not enter the project shards.
FORMAL_ROOT = "tools/formal/"
FORMAL_SCOPE = FORMAL_ROOT + "source-files.json"


CI_ALIAS = "ci:verify"


def _ci_role(tasks: dict, path: str) -> str | None:
    """Read one local Mise alias from the committed declaration, never a task body."""
    if CI_ALIAS in tasks:
        raise ValueError(f"{path}: task shadows reserved alias {CI_ALIAS}")
    role = None
    for name, row in tasks.items():
        if not isinstance(row, dict) or "alias" not in row:
            continue
        aliases = row["alias"]
        if isinstance(aliases, str):
            aliases = [aliases]
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            raise ValueError(f"{path}: invalid Mise alias on {name}")
        if CI_ALIAS not in aliases:
            continue
        if name not in {"ci", "queue"}:
            raise ValueError(f"{path}: {CI_ALIAS} must name ci or queue")
        if role is not None or aliases.count(CI_ALIAS) != 1:
            raise ValueError(f"{path}: ambiguous {CI_ALIAS}")
        role = name
    return role


def _task_sources(root: str, task: object) -> tuple[str, ...]:
    """Map static Mise sources to Git locators without expanding the checkout."""
    if not isinstance(task, dict) or "sources" not in task:
        return ()
    sources = task["sources"]
    if not isinstance(sources, list):
        raise ValueError(f"{root}: expected a list of verification sources")
    # Mise otherwise supplies automatic outputs and can silently skip an
    # unchanged verifier. Every selected verification must actually run.
    if sources and task.get("outputs") != []:
        raise ValueError(f"{root}: verification sources require outputs = []")
    return tuple(task_source_path(root, pattern) for pattern in sources)


def task_source_path(root: str, pattern: object) -> str:
    # Only leading parent segments are relative navigation. Never glob
    # the filesystem: a deleted input still has a consumer.
    if not isinstance(pattern, str) or not re.fullmatch(r"[A-Za-z0-9_./*-]+", pattern):
        raise ValueError(f"{root}: unsupported verification sources")
    base = root.rstrip("/").split("/")
    parts = pattern.removeprefix("./").split("/")
    while parts and parts[0] == ".." and base:
        base.pop()
        parts.pop(0)
    if not parts or any(
        p in {"", ".", ".."} or ("**" in p and p != "**") for p in parts
    ):
        raise ValueError(f"{root}: invalid verification sources: {pattern}")
    return "/".join([*base, *parts])


@lru_cache(maxsize=512)
def _source_matcher(pattern: str) -> Callable[[str], bool]:
    if "*" not in pattern:
        return pattern.__eq__
    if hasattr(glob, "translate"):
        match = re.compile(glob.translate(pattern, recursive=True, include_hidden=True, seps="/")).fullmatch
        return lambda path: match(path) is not None
    # The pre-install runner can use Python 3.11/3.12. Match the same static
    # segment grammar with fnmatchcase there; a single star never crosses '/'.
    parts = pattern.split("/")

    def matches(path: str) -> bool:
        names = path.split("/")

        @lru_cache(None)
        def visit(i: int, j: int) -> bool:
            if i == len(parts):
                return j == len(names)
            if parts[i] == "**":
                if i + 1 == len(parts):
                    return j < len(names)
                return any(visit(i + 1, k) for k in range(j, len(names)))
            return j < len(names) and fnmatch.fnmatchcase(names[j], parts[i]) and visit(i + 1, j + 1)

        return visit(0, 0)

    return matches


def _project_verifier(
    root: str, tasks: dict[str, str], wrappers: dict[str, str], role: str | None,
) -> VerificationProject | None:
    # Root shortcuts are evidence for retired locations, never routing inputs.
    if role == "queue" and "verify" not in tasks:
        raise ValueError(f"{root}: {CI_ALIAS} queue requires a local verify task")
    primary = "ci" if role == "ci" else "verify"
    if primary not in tasks:
        return None
    queue = role or primary
    name = "//" + root[:-1]
    task = f"{name}:{primary}"
    return VerificationProject(name, root, task, f"{name}:{queue}", task_source=tasks[primary],
                 queue_source=tasks[queue], delegated_by=wrappers.get(task))


def _legacy_project_verifier(
    root: str, tasks: dict[str, str], wrappers: dict[str, str], declared: dict,
) -> VerificationProject | None:
    """Reproduce the paired root-wrapper interpretation of version 1 Git trees."""
    name = "//" + root[:-1]
    verify, queue, ci = name + ":verify", name + ":queue", name + ":ci"

    def prefix(target: str) -> str:
        label, _, suffix = wrappers.get(target, "").rpartition(":")
        return label if suffix == target.rpartition(":")[2] else ""

    # Local utility names do not change selection. Only explicit root routes
    # can select a distinct CI or queue entry, never a mismatched pair.
    group = prefix(verify)
    use_queue = queue in wrappers or (bool(group) and group + ":queue" in declared)
    use_ci = ci in wrappers or (bool(group) and group + ":ci" in declared)
    if use_ci:
        ci_group = prefix(ci)
        if (use_queue or "ci" not in tasks or not ci_group
                or ("verify" in tasks and ci_group != group)
                or ("verify" not in tasks and ci_group + ":verify" in wrappers.values())):
            return None
        return VerificationProject(name, root, ci, ci, task_source=tasks["ci"],
                     queue_source=tasks["ci"], delegated_by=wrappers[ci])
    if "verify" not in tasks:
        return None
    if use_queue and ("queue" not in tasks or not group or prefix(queue) != group):
        return None
    return VerificationProject(name, root, verify, queue if use_queue else verify, task_source=tasks["verify"],
                 queue_source=tasks["queue" if use_queue else "verify"], delegated_by=wrappers.get(verify))


@dataclass(frozen=True)
class _GitProjects:
    projects: tuple[VerificationProject, ...] = ()
    tracked: frozenset[str] = frozenset()
    regions: tuple[dict, ...] | None = None
    moves: bytes | None = None
    directories: frozenset[str] = frozenset()
    regular: frozenset[str] = frozenset()

    def relocations(self) -> _Relocations:
        if self.moves is None:
            return ()

        def moved(old: str, new: str) -> bool:
            origin = old.removesuffix("/")
            return (
                origin not in self.tracked and origin not in self.directories
                and (new[:-1] in self.directories if new.endswith("/") else new in self.regular)
            )

        return _relocations(self.projects, json.loads(self.moves), moved)

    def check_coverage(self, changed: tuple[str, ...]) -> None:
        # Standalone Mise trees have no repository partition. Legacy v1 trees
        # need their own historical inventory, not today's verification roots.
        if self.regions is None or not changed:
            return
        if __package__:
            from .selector_source_contract import registration_gaps
        else:
            from selector_source_contract import registration_gaps

        # Deleted paths still participate in routing. Only present entries
        # can be gaps in the selected commit's source partition.
        if __package__:
            from .ci_mise_source_witness import PROJECT_MANIFESTS, project_script
        else:
            from ci_mise_source_witness import PROJECT_MANIFESTS, project_script

        delta = set(map(_normalize, changed))
        # A verifier edit can reclassify unchanged siblings. Check its subject
        # subtree even when the task itself has just disappeared from Git.
        roots = set()
        for path in map(PurePosixPath, delta):
            if path.name in PROJECT_MANIFESTS and path.parent != PurePosixPath("."):
                roots.add(path.parent.as_posix() + "/")
            elif project_script(path):
                roots.add(path.parent.parent.as_posix() + "/")
        touched = self.tracked.intersection(delta)
        if roots:
            prefixes = tuple(roots)
            touched = touched.union(p for p in self.tracked if p.startswith(prefixes))
        paths = tuple(sorted(touched))
        gaps = registration_gaps(paths, {
            "owners": [{"name": p.name, "root": p.root} for p in self.projects],
            "source_regions": self.regions,
        })
        if gaps:
            raise ValueError(json.dumps({"kind": "ordivon.source-registration-gaps", "gaps": gaps}))


def _native_verifiers(repo: Path, revision: str, roots: tuple[str, ...]) -> _GitProjects:
    """Discover direct verification targets without evaluating project code."""
    if revision == "HEAD" and not (repo / ".git").exists():
        return _GitProjects()  # Standalone manifest, no Git project discovery.
    commit = subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(repo), "rev-parse", "--verify",
         "--end-of-options", revision + "^{commit}"], env=_source_git_env(), stderr=subprocess.PIPE,
    ).strip().decode("ascii")
    return _committed_verifiers(repo.resolve(), commit, roots)


@lru_cache(maxsize=8)
def _committed_verifiers(repo: Path, commit: str, roots: tuple[str, ...]) -> _GitProjects:
    # Cache immutable declarations only. Native Mise checks the actual task,
    # source, directory and script at the queue consumer.
    def git(*args: str, input: bytes | None = None) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            env=_source_git_env(), input=input, stderr=subprocess.PIPE,
        )

    files = {}
    scripts = set()
    directories = set()
    tracked = set()
    regular = set()
    policy = "tools/repo/owners.toml"
    for row in git("ls-tree", "-rzt", "--full-tree", commit).split(b"\0"):
        if not row:
            continue
        meta, raw = row.split(b"\t", 1)
        mode, kind, oid = meta.split()
        path = os.fsdecode(raw)
        if kind == b"tree":
            directories.add(path)
            continue
        tracked.add(path)
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            continue
        regular.add(path)
        if "/mise-tasks/" in path and mode == b"100755":
            scripts.add(path)
        if path.endswith("mise.toml") or path in (policy, _MOVES):
            files[path] = oid
    if policy in tracked and policy not in files:
        raise ValueError(f"{policy} must be a regular Git file")
    if __package__:
        from .ci_mise_source_witness import PROJECT_MANIFESTS, load_git_blobs
    else:
        from ci_mise_source_witness import PROJECT_MANIFESTS, load_git_blobs

    blobs: dict[bytes, bytes] = {}
    load_git_blobs(git, [files[key] for key in ("mise.toml", policy, _MOVES) if key in files], blobs)
    manifest = tomllib.loads(blobs[files[policy]].decode()) if policy in files else None
    version = _manifest_version(manifest) if manifest is not None else None
    legacy = version == 1
    regions = manifest.get("source_regions", []) if manifest else []
    partition = None
    if manifest is not None and not legacy:
        regions = _source_regions(manifest)
        partition = tuple(regions)
    config = tomllib.loads(blobs[files["mise.toml"]].decode()) if "mise.toml" in files else {}
    monorepo = config.get("monorepo")
    if (config.get("monorepo_root") is not True or not isinstance(monorepo, dict)
            or not isinstance(monorepo.get("config_roots"), list)):
        return _GitProjects(tracked=frozenset(tracked), regions=partition)

    def read_sources(eligible: set[str]) -> tuple[dict[str, bytes], set[str]]:
        paths = [d + "/" + filename for d in sorted(eligible) for filename in PROJECT_MANIFESTS
                 if d + "/" + filename in files]
        load_git_blobs(git, [files[path] for path in paths], blobs)
        return {path: blobs[files[path]] for path in paths}, scripts

    result = _declared_projects(config, version, regions, roots, directories, read_sources)
    return _GitProjects(
        projects=_unique_projects(tuple(result)), tracked=frozenset(tracked), regions=partition,
        moves=blobs[files[_MOVES]] if _MOVES in files else None,
        directories=frozenset(directories), regular=frozenset(regular),
    )


def _declared_projects(
    config: dict, version: int | None, regions: list[dict], roots: tuple[str, ...],
    directories: set[str], read_sources: Callable[[set[str]], tuple[dict[str, bytes], set[str]]],
) -> list[Owner]:
    if __package__:
        from .ci_mise_source_witness import PROJECT_ROLES
    else:
        from ci_mise_source_witness import PROJECT_ROLES

    legacy = version == 1
    configured = config["monorepo"]["config_roots"]
    excluded = {FORMAL_ROOT, *roots, *(path for region in regions for path in region["paths"])}

    def eligible_directory(directory: str) -> bool:
        # Exact roots and one trailing wildcard. A final .config belongs to its parent.
        parent, _, leaf = directory.rpartition("/")
        if directory not in configured and (parent + "/*" if parent else "*") not in configured:
            return False
        if leaf == ".config" or "..." in directory or not re.fullmatch(r"[a-zA-Z0-9_./-]+", directory):
            return False
        prefix = directory + "/"
        return not any(
            path == directory or path.startswith(prefix) or (path.endswith("/") and prefix.startswith(path))
            for path in excluded
        )

    eligible = {directory for directory in directories if eligible_directory(directory)}
    manifests, scripts = read_sources(eligible)

    # Native Mise versions disagree on precedence between same-name TOML
    # and file tasks. Resolve one source per role, never by load order.
    projects: dict[str, dict[str, str]] = {}
    ci_roles: dict[str, str] = {}
    declarations: dict[tuple[str, str], object] = {}

    def bind(root: str, role: str, path: str) -> None:
        tasks = projects.setdefault(root, {})
        if role in tasks:
            raise ValueError(f"ambiguous task {root}:{role} in {tasks[role]} and {path}")
        tasks[role] = path

    for path in manifests:
        root = path.rpartition("/")[0] + "/"
        tasks = tomllib.loads(manifests[path].decode()).get("tasks", {})
        if isinstance(tasks, dict):
            if not legacy and (marker := _ci_role(tasks, path)):
                if root in ci_roles:
                    raise ValueError(f"{root}: ambiguous {CI_ALIAS} across manifests")
                ci_roles[root] = marker
            for role in PROJECT_ROLES:
                if isinstance(tasks.get(role), (str, list, dict)):
                    bind(root, role, path)
                    declarations[root, role] = tasks[role]
    for path in sorted(scripts):
        directory, _, filename = path.rpartition("/mise-tasks/")
        role, dot, suffix = filename.partition(".")
        # File stems are candidates. The native resolver must still return
        # this exact role, file and directory on the queue platform.
        if (directory in eligible and role in PROJECT_ROLES
                and (not dot or re.fullmatch(r"[a-zA-Z0-9_-]+", suffix))):
            bind(directory + "/", role, path)
    declared = config.get("tasks", {})
    if not isinstance(declared, dict):
        declared = {}
    wrappers = {target: name for name, target in root_delegates(declared).items()}
    result = []
    for task, row in declared.items():
        match row:
            case {"dir": str(directory), "run": _} if directory in eligible:
                label, _, role = task.rpartition(":")
                if role != "verify" or not re.fullmatch(r"[a-zA-Z0-9_.-]+", label):
                    continue
                # The preflight job consumes this task outside project shards.
                if task == "formal:verify":
                    raise ValueError("reserved repository task: formal:verify")
                root = directory + "/"
                if root in projects:
                    raise ValueError("conflicting project and explicit root verify task")
                # A task can be renamed or reused. The Git project owns its
                # directory regardless of which manifest supplies the runner.
                result.append(VerificationProject("//" + directory, root, task, task, sources=_task_sources(root, row)))
    for root, tasks in sorted(projects.items()):
        project = (
            _legacy_project_verifier(root, tasks, wrappers, declared)
            if legacy else _project_verifier(root, tasks, wrappers, ci_roles.get(root))
        )
        if project is not None:
            roles = dict.fromkeys(t.rsplit(":", 1)[1] for t in (project.task, project.queue_task))
            sources = tuple(
                source for role in roles for source in _task_sources(root, declarations.get((root, role)))
            )
            result.append(replace(project, sources=sources))

    if version in (1, 2):
        # Historical trees predate declarative inputs. Never fall back on
        # current trees, even when every sources declaration is removed.
        result = [replace(p, sources=(*p.sources, *_HISTORICAL_INPUTS.get(p.root, ()))) for p in result]

    return result


def workspace_projects(repo: Path) -> tuple[Owner, ...]:
    """Read visible local task declarations only. No Git, Mise execution or revision claim."""
    if __package__:
        from .ci_mise_source_witness import PROJECT_MANIFESTS, project_script
    else:
        from ci_mise_source_witness import PROJECT_MANIFESTS, project_script

    repo = repo.resolve()

    def regular(path: Path) -> bool:
        if path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_file()):
            raise ValueError(f"nonregular workspace declaration: {path.relative_to(repo)}")
        return path.is_file()

    def directory(path: Path) -> bool:
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"indirect workspace directory: {path.relative_to(repo)}")
        return path.is_dir()

    root = repo / "mise.toml"
    if not regular(root):
        raise ValueError("workspace requires mise.toml")
    config = tomllib.loads(root.read_text(encoding="utf-8"))
    monorepo = config.get("monorepo")
    if (config.get("monorepo_root") is not True or not isinstance(monorepo, dict)
            or not isinstance(monorepo.get("config_roots"), list)):
        raise ValueError("workspace requires explicit monorepo config_roots")
    policy = repo / "tools/repo/owners.toml"
    manifest = tomllib.loads(policy.read_text(encoding="utf-8")) if regular(policy) else None
    version = _manifest_version(manifest) if manifest is not None else None
    regions = _source_regions(manifest) if manifest is not None else []
    directories: set[str] = set()
    for pattern in monorepo["config_roots"]:
        if (not isinstance(pattern, str) or not re.fullmatch(r"(?:[a-zA-Z0-9_.-]+/)*(?:[a-zA-Z0-9_.-]+|[*])", pattern)
                or any(part in (".", "..", ".git") for part in pattern.split("/"))):
            raise ValueError("unsupported workspace config root")
        candidate = repo / pattern
        if candidate.name == "*":
            if not directory(candidate.parent):
                continue
            for child in candidate.parent.iterdir():
                if child.name != ".git" and directory(child):
                    directories.add(child.relative_to(repo).as_posix())
        elif directory(candidate):
            directories.add(pattern)

    def read_sources(eligible: set[str]) -> tuple[dict[str, bytes], set[str]]:
        manifests: dict[str, bytes] = {}
        scripts: set[str] = set()
        for d in sorted(eligible):
            for filename in PROJECT_MANIFESTS:
                path = repo / d / filename
                if regular(path):
                    manifests[d + "/" + filename] = path.read_bytes()
            tasks = repo / d / "mise-tasks"
            if directory(tasks):
                for path in tasks.iterdir():
                    if project_script(path) and regular(path) and path.stat().st_mode & 0o111:
                        scripts.add(path.relative_to(repo).as_posix())
        return manifests, scripts

    return _unique_projects(tuple(_declared_projects(config, version, regions, (), directories, read_sources)))


def verification_manifest(repo: Path, revision: str, manifest: dict) -> dict:
    rows = manifest.get("owners", [])
    extra = _native_verifiers(repo, revision, tuple(row["root"] for row in rows)).projects
    return {**manifest, "owners": [*rows, *(
        {"name": o.name, "root": o.root, "verify_task": o.task,
         **({"queue_verify_task": o.queue_task} if o.queue_task != o.task else {})}
        for o in extra
    )]}


def verification_projects(
    repo: Path = SOURCE_REPO_ROOT, revision: str = "HEAD", *, owners: tuple[VerificationProject, ...] = (),
) -> tuple[VerificationProject, ...]:
    """Use Mise for execution. Historical inventories can supply their own rows."""
    extra = _native_verifiers(repo, revision, tuple(o.root for o in owners)).projects
    return _unique_projects((*owners, *extra)) if extra else owners


def select_changes(
    paths: tuple[str, ...], *, repo: Path = SOURCE_REPO_ROOT, revision: str | None = None,
    owners: tuple[VerificationProject, ...] | None = None,
) -> tuple[tuple[VerificationProject, ...], tuple[VerificationProject, ...]]:
    """Resolve direct consumers without confusing caller paths with a Git delta."""
    source = _native_verifiers(repo, revision or "HEAD", ())
    if revision is not None:
        if owners is not None and owners != source.projects:
            raise ValueError("inconsistent Git project selection")
        projects, relocated = source.projects, source.relocations()
    else:
        projects = source.projects if owners is None else owners
        relocated = _deployed_relocation_origins(projects, repo)
    _require_execution_paths(paths, projects, relocated)
    source.check_coverage(paths)
    # A source archive has no independent Git lookup. Its caller supplies
    # the projects already read from the subject commit.
    declarations = projects if revision is None and not (repo / ".git").exists() else source.projects
    return projects, _owners_for_paths(paths, projects, relocated, declarations=declarations)


def _relocated_path(path: str, source: str) -> bool:
    if __package__:
        from .selector_source_contract import matches_source_path
    else:
        from selector_source_contract import matches_source_path
    return matches_source_path(path, source)


def require_registered_execution_paths(
    paths: Iterable[str], *, owners: tuple[VerificationProject, ...] | None = None
) -> None:
    if owners is None:
        owners = verification_projects()
    _require_execution_paths(paths, owners, _deployed_relocation_origins(owners))


def _require_execution_paths(
    paths: Iterable[str], owners: tuple[VerificationProject, ...], relocated: _Relocations,
) -> None:
    unregistered = sorted({
        path for raw in paths
        if (path := _normalize(raw)).startswith(EXECUTABLE_OWNER_ROOTS)
        and not any(path.startswith(owner.root) for owner in owners)
        and not any(_relocated_path(path, source) for source, _ in relocated)
    })
    if unregistered:
        raise ValueError(f"unregistered owner path: {', '.join(unregistered)}")


# Historical schema 1/2 only. New consumers declare sources on their own Mise tasks.
# External files opened by episode-store/tests/test_data_product_contract.py.
# Exact paths preserve deletion handling and exclude neighboring studies.
_EPISODE_PRODUCT_INPUTS = frozenset({
    "capabilities/artifact/artifact-delivery/shadow-contracts/dataset-contract-v1.schema.json",
    *("catalogs/data-products/experimental-episode-corpus-r1/" + name for name in (
        "acceptance.json", "artifact-dataset-contract.json", "governance-policy.odrl.jsonld",
        "odcs.json", "odps.json",
    )),
    "studies/data-lifecycle/evidence/data-products-r1/acceptance.json",
    "studies/data-lifecycle/evidence/data-products-r2/acceptance.json",
    "studies/data-lifecycle/evidence/data-products-r2/federated-catalog.dcat.jsonld",
    "studies/data-lifecycle/evidence/github-pilot-r1/standards/OpenLineage-2.0.2.json",
    "studies/data-lifecycle/evidence/github-pilot-r1/standards/odcs-json-schema-v3.2.0.json",
    "studies/experimental-episodes/evidence/acceptance/experimental-episode-rw5-bindings.json",
    "studies/experimental-episodes/evidence/corpus-r1/manifest.json",
    *("studies/experimental-episodes/evidence/data-products/experimental-episode-analysis-r1/" + name
      for name in ("artifact-index-verification.json", "openlineage.json", "receipt.json")),
})


# packages/data:verify collects pytest and unittest outside its project root.
# Match discovery even on deletion. Helpers, receipts and Harness fixtures are
# actual pilot reads, not a project-wide Data <-> Harness product dependency.
_DATA_PILOT = "studies/experimental-episodes/experiments/evidence-consumer-pilot-r1/"
_DATA_PILOT_INPUTS = frozenset({
    *(_DATA_PILOT + name for name in (
        "pilot.py", "deliver_research.py", "task_outcome_pilot.py", "task-outcomes-20261109.json",
    )),
    "catalogs/data-products/experimental-episode-corpus-r1/odps.json",
    "studies/experimental-episodes/evidence/analysis/experimental-system-analysis-r1.json",
    "studies/experimental-episodes/evidence/corpus-r1/manifest.json",
    "studies/experimental-episodes/evidence/data-products/experimental-episode-analysis-r1/receipt.json",
    *("services/harness/evals/harness-repository-repair-001/" + name for name in (
        "task.json", "verifier/test_outcome.py", "oracle/allocation.py",
        "known-invalid/visible-suite-overfit.py",
    )),
    *("services/harness/fixtures/harness-replacement-repository-repair-v1/" + name for name in (
        "SPEC.md", "allocation.py", "test_allocation.py", "artifacts/.gitkeep",
    )),
})


_HISTORICAL_INPUTS = {
    "services/runtime/": (".github/workflows/runtime-release.yml",),
    "packages/composition/": ("tools/repo/source_history_legos.py", "tools/repo/source_content_facets.py",
                              "catalogs/knowledge/**"),
    "extensions/chatgpt-skills-mcp/": (".agents/skills/**",),
    "extensions/ordivon-control-plane/": ("tools/repo/agent_plugin/test_materialize.py",
                                         "tools/repo/agent_plugin/materialize.py",
                                         "tools/repo/agent_plugin/source.py"),
    "catalogs/capabilities/": ("tools/repo/source_content_facets.py", "packages/composition/uv.lock",
                               "packages/composition/pyproject.toml"),
    "studies/experimental-episodes/episode-store/": tuple(sorted(_EPISODE_PRODUCT_INPUTS)),
    "packages/data/": (
        *sorted(_DATA_PILOT_INPUTS),
        *("studies/data-lifecycle/tests/**/" + pattern for pattern in
          ("__init__.py", "conftest.py", "*_test.py", "test_*.py")),
        _DATA_PILOT + "**/test_*.py", _DATA_PILOT + "*/**/__init__.py",
    ),
}


def owners_for_paths(
    paths: Iterable[str], *, owners: tuple[VerificationProject, ...] | None = None
) -> tuple[VerificationProject, ...]:
    # An alternate label set cannot transfer a physical project's inputs.
    declarations = verification_projects()
    if owners is None:
        owners = declarations
    elif not (SOURCE_REPO_ROOT / ".git").exists():
        declarations = owners
    return _owners_for_paths(paths, owners, _deployed_relocation_origins(owners), declarations=declarations)


def _owners_for_paths(
    paths: Iterable[str], owners: tuple[VerificationProject, ...], relocated: _Relocations,
    *, declarations: tuple[VerificationProject, ...] | None = None,
) -> tuple[VerificationProject, ...]:
    normalized = tuple(_normalize(path) for path in paths if path)
    if any(path in CROSS_CUTTING_PATHS for path in normalized):
        return owners
    rules = {p.root: p.sources for p in (owners if declarations is None else declarations)}
    selected: list[VerificationProject] = []
    for owner in owners:
        if (
            any(path.startswith(owner.root) for path in normalized)
            or any(
                _relocated_path(path, source)
                for source, previous_owner in relocated
                for path in normalized
                if previous_owner.name == owner.name
            )
            or any(any(map(_source_matcher(rule), normalized)) for rule in rules.get(owner.root, ()))
        ):
            selected.append(owner)
    return tuple(selected)


def parse_formal_scope(text: str) -> tuple[str, ...]:
    rows = json.loads(text)
    if (not isinstance(rows, list) or not 1 <= len(rows) <= 1000
            or any(not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", p)
                   or any(part in {"", ".", ".."} for part in p.split("/")) for p in rows)
            or len(set(rows)) != len(rows)
            or not {FORMAL_ROOT + "verify.py", FORMAL_SCOPE} <= set(rows)):
        raise ValueError("invalid or incomplete Formal source scope")
    return tuple(rows)


def _formal_source_files() -> frozenset[str]:
    source = MANIFEST_PATH.resolve().parents[2] / FORMAL_SCOPE
    return frozenset(parse_formal_scope(source.read_text(encoding="utf-8")))


def requires_core_formal_verification(paths: Iterable[str]) -> bool:
    """Select the Formal gate from the reviewed input declaration.

    Broad tools/formal edits retain their existing gate. All other paths are
    admitted only when present in the authoritative source readset; no second
    hand-maintained per-project registry or general media/doc blanket rule.
    """
    qualified_inputs = _formal_source_files()
    return any(
        (normalized := _normalize(path)) == "mise.toml"
        or normalized.startswith(FORMAL_ROOT)
        or normalized in qualified_inputs
        for path in paths
    )

def _source_git_env() -> dict[str, str]:
    """Use this repository's Git DAG, not a caller's foreign Git namespace."""
    return {
        **{key: value for key, value in os.environ.items()
           if not key.startswith("GIT_")},
        "GIT_GRAFT_FILE": os.devnull,
    }


def _resolve_source_commit(ref: str) -> str:
    """Pin a moving Git ref to the immutable commit used for the source witness."""
    return subprocess.check_output(
        ["git", "-C", str(SOURCE_REPO_ROOT), "--no-replace-objects", "-c",
         "advice.graftFileDeprecated=false", "rev-parse", "--verify",
         "--end-of-options", f"{ref}^{{commit}}"],
        env=_source_git_env(),
        text=True,
    ).strip()


def _source_diff_base(base: str, head: str) -> str:
    """Resolve the unique merge-base used for the qualified Git delta.

    A requested base can diverge from the candidate head. The changed-path
    readset starts at the merge-base, not at the requested base commit.
    Multiple best merge-bases are ambiguous and cannot certify one readset.
    """
    merge_bases = subprocess.check_output(
        ["git", "-C", str(SOURCE_REPO_ROOT), "--no-replace-objects", "-c",
         "advice.graftFileDeprecated=false", "merge-base", "--all", base, head],
        env=_source_git_env(),
        text=True,
    ).splitlines()
    if len(merge_bases) != 1:
        raise ValueError("exact SourceCut requires one unambiguous merge-base")
    return merge_bases[0]


def changed_paths(
    base: str, head: str, *, source_repo_root: Path | None = None
) -> tuple[str, ...]:
    # The default is this manifest's repository. A compositional caller may
    # explicitly select a *different* Git source used by its own native
    # SourceCut reader; neither path silently inherits subprocess CWD.
    repo = SOURCE_REPO_ROOT if source_repo_root is None else Path(source_repo_root).resolve()
    # Preserve both sides of a cross-owner move, rather than allowing Git's
    # similarity detection to hide the source owner from verification.
    proc = subprocess.run(
        [
            # SourceCut membership must be the actual immutable Git DAG, not
            # a locally installed refs/replace overlay. A replacement commit
            # could otherwise omit a changed Formal verifier source.
            "git", "-C", str(repo), "--no-replace-objects",
            "-c", "advice.graftFileDeprecated=false", "diff",
            "--name-only", "--no-renames", "--no-ext-diff", "--no-textconv",
            # A gitlink's exact commit is a source value even when an Agent's
            # local display configuration hides all submodule differences.
            "--ignore-submodules=none", "--no-relative", "-z",
            "--diff-filter=ACDMRTUXB", f"{base}...{head}",
        ],
        # Object replacement and the separate legacy graft file can each
        # rewrite ancestry without changing the requested commit IDs. Both
        # are excluded from exact SourceCut delta/verification selection.
        # Protect the real working repository's immutable SourceCut from
        # inherited Git namespace/object-store overrides (e.g. agent tools
        # invoking this selector from another Git worktree). A different
        # repository must not determine required consumer verification.
        env=_source_git_env(),
        check=True,
        stdout=subprocess.PIPE,
    )
    return tuple(os.fsdecode(path) for path in proc.stdout.split(b"\0") if path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect direct verification routes and their inputs without running project tasks.",
        epilog="Only a Git range supplies sourceCut. selectionInputs combines both task roles "
               "for routing and does not enumerate all execution dependencies.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base", help="compare the merge base with --head")
    mode.add_argument("--all", action="store_true", help="list every project verifier")
    mode.add_argument("--changed-file", action="append", default=[],
                      help="query a caller-supplied repository path (repeatable)")
    parser.add_argument("--workspace", action="store_true",
                        help="inspect visible workspace declarations without Git, revision or coverage claims")
    parser.add_argument("--head", help="Git revision for project declarations (default HEAD, required with --base)")
    parser.add_argument(
        "--format",
        choices=("json", "names", "tasks", "queue-tasks"),
        default="json",
    )
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if args.workspace and (args.base is not None or args.head is not None):
        parser.error("--workspace cannot attest --base or --head")
    if args.base is not None and (not args.base or not args.head):
        parser.error("a Git range requires both --base and --head")
    if args.head == "" or "" in args.changed_file:
        parser.error("expected a nonempty Git revision or repository path")

    # Freeze declarations and relocation evidence together, even for a path
    # hypothesis. A standalone archive has no Git revision to attest.
    revision = None
    if not args.workspace and (SOURCE_REPO_ROOT / ".git").exists():
        try:
            revision = _resolve_source_commit(args.head or "HEAD")
        except (FileNotFoundError, subprocess.CalledProcessError) as exc:
            raise SystemExit(
                "Cannot resolve the Git revision. For local declarations only, use "
                "--workspace with --all or --changed-file, without --head or --base."
            ) from exc
    elif args.head is not None:
        parser.error("--head requires a Git checkout at the project root. Use --workspace for local declarations only.")
    source_cut: dict[str, str] | None = None
    paths = tuple(args.changed_file)
    try:
        if args.workspace:
            selection_basis = "WORKSPACE_DECLARATIONS"
            selected = workspace_projects(SOURCE_REPO_ROOT)
            if paths:
                relocated = _deployed_relocation_origins(selected, SOURCE_REPO_ROOT)
                _require_execution_paths(paths, selected, relocated)
                selected = _owners_for_paths(paths, selected, relocated)
        elif args.all:
            selection_basis = "ALL_OWNERS"
            selected = verification_projects(SOURCE_REPO_ROOT, revision or "HEAD")
        else:
            selection_basis = "CALLER_DECLARED_PATHS"
            if args.base is not None:
                assert revision is not None
                selection_basis = "GIT_COMMIT_RANGE"
                base = _resolve_source_commit(args.base)
                diff_base = _source_diff_base(base, revision)
                paths = changed_paths(diff_base, revision)
                source_cut = {"base": base, "head": revision, "diffBase": diff_base}
            _, selected = select_changes(paths, repo=SOURCE_REPO_ROOT, revision=revision)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc

    if args.format == "names":
        for owner in selected:
            print(owner.name)
    elif args.format == "tasks":
        for owner in selected:
            print(owner.task)
    elif args.format == "queue-tasks":
        for owner in selected:
            print(owner.queue_task)
    else:
        print(
            json.dumps(
                {
                    "selectionBasis": selection_basis,
                    "projectRevision": revision,
                    "sourceCut": source_cut,
                    "changedPaths": list(paths),
                    "owners": [
                        {
                            "name": owner.name,
                            "root": owner.root,
                            "task": owner.task,
                            "queueTask": owner.queue_task,
                            "taskSource": owner.task_source,
                            "queueTaskSource": owner.queue_source,
                            "selectionInputs": owner.sources,
                        }
                        for owner in selected
                    ],
                },
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"Git project selection failed (exit {exc.returncode})") from exc
