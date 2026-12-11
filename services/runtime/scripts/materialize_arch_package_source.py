#!/usr/bin/env python3
"""Materialize Git-qualified Arch package sources, not installable releases."""
import gzip
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

if len(sys.argv) != 3 or sys.argv[1] not in {"payload", "sources", "lifecycle"}:
    raise SystemExit("usage: materialize_arch_package_source.py payload|sources|lifecycle ROOT")
mode = sys.argv[1]
root = Path(sys.argv[2])
identity = json.loads((root / "release-identity.json").read_text())
commit = identity["ownerCommit"]
tree = identity["ownerTree"]
version = identity["version"]
if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"[0-9a-f]{40}", tree):
    raise SystemExit("invalid native package source identity")
# Native production packages follow stable release tags, not Git hash order.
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
    if mode == "payload":
        manifest = json.loads((root / "candidate-manifest.json").read_text())
        if manifest.get("commit") != commit or manifest.get("sourceOwnerPrefix") != "services/runtime":
            raise SystemExit("native package source differs from canonical manifest")
        names = {"ordivon-runtime-pg", "ordivon-runtime-runner"}
        artifacts = manifest["artifacts"]
        if len(artifacts) != len(names) or {a["name"] for a in artifacts} != names:
            raise SystemExit("native package requires the exact verified PG pair")
        source = work / "source"
        source.mkdir(mode=0o755)
        files = {}
        for item in artifacts:
            name = item["name"]
            path = root / "attest-subjects" / name
            data = path.read_bytes()
            if (item["kind"] != "binary" or item["mode"] != 0o755
                    or stat.S_IMODE(path.stat().st_mode) != 0o755
                    or item["digest"] != "sha256:" + sha(data)):
                raise SystemExit("verified native package input changed: " + name)
            (source / name).write_bytes(data)
            (source / name).chmod(0o755)
            files[name] = sha(data)
        for name, path in (("mcp_probe.py", "scripts/mcp_probe.py"), ("LICENSE", "LICENSE")):
            data = git("show", commit + ":services/runtime/" + path)
            (source / name).write_bytes(data)
            (source / name).chmod(0o644)
            files[name] = sha(data)
        record = {"releaseIdentity": identity, "sha256": files,
                  "candidateManifestSha256": sha((root / "candidate-manifest.json").read_bytes())}
        (source / "input-identity.json").write_text(json.dumps(record, sort_keys=True) + "\n")
        (source / "input-identity.json").chmod(0o644)
        payload = archive(work, ["source"])
        (bundle / "source.tar.gz").write_bytes(payload)
        recipe = native_recipe("pg-payload", payload)
        recipe = re.sub(r"(?m)^# Native PG payload from .*", "# Native PG payload from tagged source " + commit, recipe)
        (bundle / "PKGBUILD").write_text(recipe)
        entries = ["PKGBUILD", "source.tar.gz"]
        output = "arch-pg-payload-source.tar.gz"
    else:
        # Every existing installed package partition has a same-cut
        # native source input. Preserve the separate package owners.
        if mode == "sources":
            source_packages = {
                "operator": ("pg-operator", {
                    "scripts/ordivon-runtime-deploy": 0o755,
                    "scripts/ordivon-runtime-pg-operator": 0o755,
                    "scripts/ordivon-runtime-pg-release-dispatch": 0o755,
                    "scripts/ordivon_runtime_pg_operator.py": 0o644,
                    "scripts/mcp_probe.py": 0o644,
                    "packaging/systemd/ordivon-runtime-pg-release-dispatch.service": 0o644,
                    "packaging/systemd/ordivon-runtime-pg-release-dispatch.timer": 0o644,
                    "LICENSE": 0o644,
                }),
            }
        else:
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
            for relative, file_mode in entries.items():
                target = package_source / "source" / "services/runtime" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(git("show", commit + ":services/runtime/" + relative))
                target.chmod(file_mode)
            package_payload = archive(package_source, ["source"])
            package_bundle = bundle / partition
            package_bundle.mkdir(mode=0o755)
            (package_bundle / "source.tar.gz").write_bytes(package_payload)
            (package_bundle / "PKGBUILD").write_text(native_recipe(package, package_payload))
        # This source-only bundle deliberately makes no binary qualification claim.
        (bundle / "release-identity.json").write_text(json.dumps(identity, sort_keys=True) + "\n")
        entries = ["release-identity.json", *source_packages]
        output = "arch-operator-source.tar.gz" if mode == "sources" else "arch-lifecycle-source.tar.gz"
    for path in bundle.rglob("*"):
        if path.is_file():
            path.chmod(0o644)
    (root / output).write_bytes(archive(bundle, entries))
