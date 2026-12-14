#!/usr/bin/env python3
"""Materialize Git-qualified Arch package sources, not installable releases."""
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

if len(sys.argv) != 2:
    raise SystemExit("usage: materialize_arch_lifecycle_source.py ROOT")
root = Path(sys.argv[1])
identity = json.loads((root / "release-identity.json").read_text())
commit = identity["ownerCommit"]
tree = identity["ownerTree"]
version = identity["version"]
if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"[0-9a-f]{40}", tree):
    raise SystemExit("invalid native package source identity")
# Native packages follow the existing stable release tag policy.
# Exact Git identity remains in input-identity.json and attestations.
if not re.fullmatch(r"(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)", version):
    raise SystemExit("native production packages require a stable release version")
git_env = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE="/dev/null")
def git(*args):
    return subprocess.check_output(["git", "--no-replace-objects", *args], env=git_env)
if git("rev-parse", commit + ":services/runtime").decode().strip() != tree:
    raise SystemExit("native package owner tree differs")
epoch = git("show", "-s", "--format=%ct", commit).decode().strip()

def sha(data):
    return hashlib.sha256(data).hexdigest()

def archive(directory, entries):
    raw = subprocess.check_output([
        "tar", "--sort=name", "--mtime=@" + epoch, "--owner=0", "--group=0",
        "--numeric-owner", "-C", str(directory), "-cf", "-", *entries,
    ])
    return gzip.compress(raw, mtime=0)

def native_recipe(package, source_bytes):
    # The recipe is part of the immutable owner tree, not a mutable
    # checkout file that happens to have the right path.
    recipe = git("show", commit + ":services/runtime/packaging/arch/" + package + "/PKGBUILD").decode()
    fields = {
        "pkgver": version,
        "pkgrel": "1",
        "source": "('source.tar.gz')",
        "sha256sums": "('" + sha(source_bytes) + "')",
    }
    for field, value in fields.items():
        recipe, count = re.subn(r"(?m)^" + field + r"=.*$", field + "=" + value, recipe)
        if count != 1:
            raise SystemExit("missing or duplicate native recipe field: " + field)
    return recipe

with tempfile.TemporaryDirectory(prefix="arch-source-", dir=root) as temporary:
    work = Path(temporary)
    bundle = work / "package"
    bundle.mkdir(mode=0o755)
    source_packages = {
        "reclaimer": ("pg-reclaimer", {
            "scripts/ordivon-runtime-pg-reclaim": 0o750,
            "LICENSE": 0o644,
        }),
        "lifecycle": ("lifecycle-units", {
            "packaging/systemd/ordivon-runtime-lifecycle.service": 0o644,
            "packaging/systemd/ordivon-runtime-lifecycle.timer": 0o644,
            "packaging/systemd/ordivon-workspace-retention.json": 0o644,
        }),
    }
    for partition, (package, entries) in source_packages.items():
        package_source = work / (partition + "-source")
        for relative, mode in entries.items():
            target = package_source / "source" / "services/runtime" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git("show", commit + ":services/runtime/" + relative))
            target.chmod(mode)
        package_payload = archive(package_source, ["source"])
        package_bundle = bundle / partition
        package_bundle.mkdir(mode=0o755)
        (package_bundle / "source.tar.gz").write_bytes(package_payload)
        (package_bundle / "PKGBUILD").write_text(native_recipe(package, package_payload))
    # This source-only bundle deliberately makes no binary qualification claim.
    (bundle / "release-identity.json").write_text(json.dumps(identity, sort_keys=True) + "\n")
    entries = ["release-identity.json", *source_packages]
    output = "arch-lifecycle-source.tar.gz"
    for path in bundle.rglob("*"):
        if path.is_file():
            path.chmod(0o644)
    (root / output).write_bytes(archive(bundle, entries))
