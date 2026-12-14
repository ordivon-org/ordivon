"""Qualify the finite native Mise configuration readset against one Git cut.

The source proof is a pre-task observation, not a claim about all child
execution inputs or transient mutations. External global configs remain an
environment assumption. Immutable Git blobs may be reused within one call;
working-tree bytes and native configuration discovery are never cached.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

PROJECT_MANIFESTS = ("mise.toml", ".mise.toml")
PROJECT_ROLES = ("verify", "queue", "ci")


def load_git_blobs(git, ids: list[bytes], blobs: dict[bytes, bytes]) -> None:
    pending = list(dict.fromkeys(x for x in ids if x not in blobs))
    if not pending:
        return
    data = git("cat-file", "--batch", input=b"\n".join(pending) + b"\n")
    offset = 0
    for expected in pending:
        end = data.find(b"\n", offset)
        if end < 0:
            raise ValueError("incomplete Git batch header")
        fields = data[offset:end].split()
        if (
            len(fields) != 3 or fields[:2] != [expected, b"blob"]
            or not fields[2].isdigit()
        ):
            raise ValueError("unexpected Git batch object")
        size = int(fields[2])
        offset = end + 1
        if data[offset + size:offset + size + 1] != b"\n":
            raise ValueError("incomplete Git batch body")
        blobs[expected] = data[offset:offset + size]
        offset += size + 1
    if offset != len(data):
        raise ValueError("unexpected trailing Git batch data")


def project_script(path: Path) -> bool:
    return path.parent.name == "mise-tasks" and path.stem in PROJECT_ROLES


def check_project_source(path: Path, directory: Path, role: str) -> None:
    if not path.is_file() or path.resolve() != path:
        raise ValueError(f"nonregular native project source: {path}")
    if project_script(path):
        if path.parent.parent == directory and path.stem == role and path.stat().st_mode & 0o111:
            return
    elif path.parent == directory and path.name in PROJECT_MANIFESTS:
        return
    raise ValueError(f"native project source mismatch: {directory}:{role}={path}")


def qualify(repo: Path, *, formal: bool = False) -> Callable[[], None]:
    """Check native inputs and return a final drift check for later native reads."""
    repo = repo.resolve()

    def git(*args: str, input: bytes | None = None) -> bytes:
        return subprocess.check_output(
            ["git", "--no-replace-objects", *args], cwd=repo,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            input=input, stderr=subprocess.PIPE, timeout=30,
        )

    head = git("rev-parse", "--verify", "HEAD").strip().decode("ascii")
    if os.environ.get("GITHUB_SHA", head) != head:
        raise ValueError("checkout differs from provider GITHUB_SHA")
    entries = {}
    for row in git("ls-tree", "-r", "-z", "--full-tree", head).split(b"\0"):
        if row:
            meta, name = row.split(b"\t", 1)
            entries[os.fsdecode(name)] = meta.split()

    def oid(relative: str) -> bytes:
        fields = entries.get(relative, ())
        if (
            len(fields) != 3
            or fields[0] not in (b"100644", b"100755")
            or fields[1] != b"blob"
            or re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", fields[2]) is None
        ):
            raise ValueError("untracked or nonregular native Mise config: " + relative)
        return fields[2]

    # Native Git batch protocol avoids spawning one Git process per manifest
    # on every native discovery result. Only immutable object bytes are reused.
    blobs: dict[bytes, bytes] = {}

    def load(ids: list[bytes]) -> None:
        load_git_blobs(git, ids, blobs)

    def check(relative: str) -> None:
        identity = oid(relative)
        path = repo / relative
        if not path.is_file() or path.is_symlink() or path.resolve() != path:
            raise ValueError("nonregular actual native Mise config: " + relative)
        if project_script(path) and bool(path.stat().st_mode & 0o111) != (
            entries[relative][0] == b"100755"
        ):
            raise ValueError("native Mise task mode differs from Git HEAD: " + relative)
        load([identity])
        if path.read_bytes() != blobs[identity]:
            raise ValueError("native Mise config differs from Git HEAD: " + relative)

    manifests = {name for name in entries if name.rpartition("/")[2] in PROJECT_MANIFESTS}
    scripts = {name for name in entries if "mise-tasks/" in name and project_script(Path(name))}
    if formal:
        manifests = {"mise.toml", "tools/formal/mise.toml"}
        scripts = set()
    if not manifests:
        raise ValueError("no native Mise task manifests in Git HEAD")
    directories = sorted(
        {(repo / name).parent for name in manifests}
        | {(repo / name).parent.parent for name in scripts}
    )
    watched = manifests | scripts
    if formal:
        watched.add("tools/formal/verify.py")
    load([oid(name) for name in sorted(watched)])

    def recheck() -> None:
        for name in sorted(watched):
            check(name)
        # A shadow may lose on this Mise version and still win on another.
        for directory in directories:
            for manifest in PROJECT_MANIFESTS:
                path = directory / manifest
                if (path.is_symlink() or path.exists()) and path.relative_to(repo).as_posix() not in entries:
                    raise ValueError("untracked native Mise config: " + str(path))
            folder = directory / "mise-tasks"
            if folder.is_symlink():
                raise ValueError("indirect native Mise task directory: " + str(folder))
            if folder.is_dir():
                for path in folder.iterdir():
                    if (project_script(path) and path.relative_to(repo).as_posix() not in entries
                            and (path.is_symlink() or path.stat().st_mode & 0o111)):
                        raise ValueError("untracked native Mise task: " + str(path))
        if git("rev-parse", "--verify", "HEAD").strip().decode("ascii") != head:
            raise ValueError("Git HEAD changed during qualification")

    recheck()
    for directory in ([repo / "tools/formal"] if formal else directories):
        native = subprocess.run(
            ["mise", "--cd", str(directory), "config", "ls", "--json"],
            cwd=repo, capture_output=True, text=True, check=False, timeout=20 if formal else 15,
        )
        if native.returncode:
            raise ValueError("native Mise config resolver failed for " + str(directory))
        loaded = json.loads(native.stdout)
        if not isinstance(loaded, list):
            raise ValueError("invalid native Mise config result")
        in_repo = set()
        for item in loaded:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise ValueError("invalid native Mise config entry")
            path = Path(item["path"])
            if not path.is_absolute():
                raise ValueError("native Mise reported nonabsolute config")
            try:
                relative = path.relative_to(repo)
            except ValueError:
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(repo):
                raise ValueError("unqualified native Mise config link")
            check(relative.as_posix())
            watched.add(relative.as_posix())
            in_repo.add(relative.as_posix())
        if formal and not manifests <= in_repo:
            raise ValueError("required Formal Mise configs not actually loaded")
    recheck()
    return recheck


def main() -> int:
    if sys.argv[1:] not in ([], ["--formal"]):
        print("usage: ci_mise_source_witness.py [--formal]", file=sys.stderr)
        return 43
    formal = sys.argv[1:] == ["--formal"]
    try:
        qualify(Path.cwd(), formal=formal)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        scope = ("effective Formal Mise config differs from Git HEAD" if formal
                 else "nested Mise task source differs from exact Git HEAD")
        print("ERROR: " + scope + ": "
              + str(exc), file=sys.stderr)
        return 43
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
