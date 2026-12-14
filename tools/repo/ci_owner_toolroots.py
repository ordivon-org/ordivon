#!/usr/bin/env python3
"""Project selected CI Owner tasks onto native Mise install roots.

This is an installation projection, not a task selector or dependency solver.
Shell commands are opaque: preserve the established conservative Formal
reference and the explicit Gateway/Security test-only seam.
"""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tomllib
from typing import Callable

from affected_owners import Owner, verification_projects
from ci_mise_source_witness import PROJECT_MANIFESTS, load_git_blobs

ManifestReader = Callable[[str], dict | None]


def _task_list(tasks: object) -> list[str]:
    if not isinstance(tasks, list) or not all(isinstance(t, str) for t in tasks):
        raise ValueError("invalid selected Owner task list")
    if len(tasks) != len(set(tasks)):
        raise ValueError("duplicate selected Owner task")
    return tasks


def validate_tasks(tasks: object, by_task: dict[str, Owner]) -> None:
    if set(_task_list(tasks)) - by_task.keys():
        raise ValueError("unregistered selected Owner task")


def project(tasks: object, by_task: dict[str, Owner], read: ManifestReader) -> list[str]:
    validate_tasks(tasks, by_task)

    roots: dict[str, None] = {}

    def include(root: str, *, required: bool = False) -> list[dict]:
        path = PurePosixPath(root)
        if path.is_absolute() or ".." in path.parts or path.as_posix() != root or any(
            c in root for c in ("\n", "\r", "\\")
        ):
            raise ValueError("noncanonical tool root")
        manifests = [manifest for name in PROJECT_MANIFESTS
                     if (manifest := read(root + "/" + name)) is not None]
        if manifests:
            roots[root] = None
        elif required:
            raise ValueError("required native tool manifest absent: " + root)
        return manifests

    for task in tasks:
        owner = by_task[task]
        # A file task can run without local TOML. If present, native tool
        # manifests still have to match Git before any installation.
        required = owner.queue_source in {owner.root + name for name in PROJECT_MANIFESTS}
        for manifest in include(owner.root.rstrip("/"), required=required):
            native_tasks = manifest.get("tasks", {})
            if not isinstance(native_tasks, dict):
                raise ValueError("invalid native task table")
            # Mise accepts both a command string and an array of command strings.
            # Treat a literal reference conservatively; do not interpret shell.
            for row in native_tasks.values():
                if not isinstance(row, dict):
                    continue
                run = row.get("run")
                commands = [run] if isinstance(run, str) else run if isinstance(run, list) else []
                if any(isinstance(command, str) and "tools/formal" in command for command in commands):
                    include("tools/formal", required=True)
                    break

    if any(by_task[task].root == "services/gateway/" for task in tasks):
        tools = [manifest.get("tools", {}) for manifest in include("platform/security", required=True)]
        pins = [table["opa"] for table in tools if isinstance(table, dict) and "opa" in table]
        if (any(not isinstance(table, dict) for table in tools)
                or len(pins) != 1 or not isinstance(pins[0], str) or not pins[0].strip()):
            raise ValueError("Gateway OPA test needs Security-pinned OPA")
    return list(roots)


def read_at_checkout(repo: Path, head: str, tracked: dict[str, bytes], relative: str,
                     *, source_reader: Callable[[str], bytes] | None = None) -> dict | None:
    path = repo / relative
    if relative not in tracked:
        if path.exists() or path.is_symlink():
            raise ValueError("untracked native tool manifest: " + relative)
        return None
    if tracked[relative] not in (b"100644", b"100755"):
        raise ValueError("nonregular Git native tool manifest: " + relative)
    if not path.is_file() or path.is_symlink() or path.resolve() != path:
        raise ValueError("nonregular native tool manifest: " + relative)
    source = (
        source_reader(relative) if source_reader is not None else subprocess.check_output(
            ["git", "--no-replace-objects", "show", f"{head}:{relative}"],
            cwd=repo, stderr=subprocess.PIPE, timeout=15,
        )
    )
    if path.read_bytes() != source:
        raise ValueError("native tool manifest differs from Git HEAD: " + relative)
    return tomllib.loads(source.decode("utf-8"))


def main() -> int:
    try:
        repo = Path.cwd().resolve()
        head = subprocess.check_output(
            ["git", "--no-replace-objects", "rev-parse", "--verify", "HEAD"],
            cwd=repo, text=True, timeout=15,
        ).strip()
        if os.environ.get("GITHUB_SHA", head) != head:
            raise ValueError("checkout differs from provider GITHUB_SHA")
        tasks = _task_list(json.loads(os.environ["OWNER_TASKS_JSON"]))
        projects = verification_projects(repo, head)
        by_task = {project.queue_task: project for project in projects}
        validate_tasks(tasks, by_task)

        # project() reads only selected manifests and these two explicit
        # dependency roots. Native literal pathspecs avoid enumerating the
        # unrelated repository tree; live checkout verification stays intact.
        roots = {by_task[task].root.rstrip("/") for task in tasks}
        if tasks:
            roots.add("tools/formal")
        if "services/gateway" in roots:
            roots.add("platform/security")
        manifest_paths = {root + "/" + name for root in roots for name in PROJECT_MANIFESTS}
        tree = subprocess.check_output(
            ["git", "--no-replace-objects", "--literal-pathspecs", "ls-tree",
             "-r", "-z", "--full-tree", head, "--", *sorted(manifest_paths)],
            cwd=repo, timeout=15,
        ) if manifest_paths else b""
        tracked = {}
        identities = {}
        for entry in tree.split(b"\0"):
            if entry:
                meta, name = entry.split(b"\t", 1)
                mode, kind, oid = meta.split()
                relative = os.fsdecode(name)
                tracked[relative] = mode
                if kind == b"blob" and mode in (b"100644", b"100755"):
                    identities[relative] = oid

        def git(*args, input=None):
            return subprocess.check_output(
                ["git", "--no-replace-objects", *args], cwd=repo,
                input=input, stderr=subprocess.PIPE, timeout=15,
            )

        # Batch the complete bounded pathspec, including Formal and Gateway's
        # Security dependency even when neither is an independent queue task.
        ids = list(dict.fromkeys(identities.values()))
        blobs: dict[bytes, bytes] = {}
        batch_budget = 4 * 1024 * 1024
        # Avoid increasing peak raw payload for unusually large manifests:
        # use the old single-file path when the prospective batch is large.
        if ids:
            sizes = git("cat-file", "--batch-check", input=b"\n".join(ids) + b"\n").splitlines()
            if len(sizes) != len(ids):
                raise ValueError("incomplete selected Owner Git object sizes")
            total = 0
            for oid, header in zip(ids, sizes, strict=True):
                fields = header.split()
                if len(fields) != 3 or fields[:2] != [oid, b"blob"] or not fields[2].isdigit():
                    raise ValueError("unexpected selected Owner Git object size")
                total += int(fields[2])
            if total <= batch_budget:
                load_git_blobs(git, ids, blobs)

        cached_bytes = sum(map(len, blobs.values()))

        def source(relative: str) -> bytes:
            nonlocal cached_bytes
            oid = identities.get(relative)
            if oid in blobs:
                return blobs[oid]
            value = git("show", f"{head}:{relative}")
            # Reuse immutable bytes only; every working-tree file is still
            # read and compared afresh by read_at_checkout.
            if oid is not None and cached_bytes + len(value) <= batch_budget:
                blobs[oid] = value
                cached_bytes += len(value)
            return value

        roots = project(tasks, by_task, lambda relative: read_at_checkout(
            repo, head, tracked, relative, source_reader=source,
        ))
        Path(sys.argv[1]).write_text("".join(root + "\n" for root in roots), encoding="utf-8")
        return 0
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        print("ERROR: selected Owner toolroot projection: " + str(exc), file=sys.stderr)
        return 43


if __name__ == "__main__":
    raise SystemExit(main())
