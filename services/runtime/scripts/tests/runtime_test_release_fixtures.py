from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
from pathlib import Path
from runtime_test_git_fixtures import write_executable


def add_release_operator_sources(path: Path, *, push: bool) -> str:
    scripts = path / "scripts"
    scripts.mkdir(exist_ok=True)
    names = (
        "ordivon-runtime-deploy",
        "ordivon-runtime-lifecycle",
        "ordivon-runtime-reclaim",
        "ordivon-runtime-pg-reclaim",
        "ordivon-runtime-cache",
        "ordivon-runtime-status",
        "ordivon-runtime-capacity-acceptance",
        "ordivon-runtime-pressure-control",
    )
    for name in names:
        write_executable(scripts / name, f"#!/bin/sh\nprintf '{name}-candidate\\n'\n")
    (scripts / "mcp_probe.py").write_text("PROBE_REVISION = 'candidate'\n", encoding="utf-8")
    (scripts / "mcp_probe.py").chmod(0o644)
    policy = path / "packaging" / "systemd" / "ordivon-runtime.env.example"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "ORDIVON_DEFAULT_RUNTIME_MS=3600000\n"
        "ORDIVON_MAX_RUNTIME_MS=86400000\n"
        "ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(path), "add", "scripts", "packaging"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "release operator sources"], check=True)
    if push:
        subprocess.run(["git", "-C", str(path), "push", "-qu", "origin", "main"], check=True)
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


def cargo_fixture_target_setup(root: Path) -> str:
    # Cargo test doubles must never turn a missing target into /release.
    # Bind writes to the caller's disposable test root, not the host CWD.
    fixture_root = shlex.quote(str(root.resolve()))
    return (
        f"fixture_root={fixture_root}\n"
        "target=''\n"
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = --target-dir ]; then\n'
        '    [ "$#" -ge 2 ] && [ -n "$2" ] || exit 64\n'
        '    [ -z "$target" ] || exit 64\n'
        '    target=$2; shift 2\n'
        "  else shift; fi\n"
        "done\n"
        'case "$target" in /*) ;; *) exit 64;; esac\n'
        'target=$(realpath -m -- "$target") || exit 64\n'
        'case "$target" in "$fixture_root"/*) ;; *) exit 64;; esac\n'
        'release=$(realpath -m -- "$target/release") || exit 64\n'
        'case "$release" in "$target"/release) ;; *) exit 64;; esac\n'
        'mkdir -p -- "$release" || exit 64\n'
    )


def fake_cargo_for_default_release(root: Path) -> Path:
    write_executable(
        root / "rustc",
        "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
    )
    cargo = root / "cargo"
    binary_commands = "".join(
        f"printf '{name}-candidate\\n' > \"$target/release/{name}\"\nchmod 755 \"$target/release/{name}\"\n"
        for name in (
            "ordivon-runtime",
            "ordivon-runtime-runner",
            "ordivon-runtime-doctor",
            "ordivon-runtime-inspect",
            "ordivon-runtime-repair",
        )
    )
    write_executable(
        cargo,
        "#!/bin/sh\n"
        'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
        + cargo_fixture_target_setup(root)
        + binary_commands,
    )
    return cargo


def write_candidate_manifest(
    path: Path,
    candidate: Path,
    commit: str,
    names: tuple[str, ...],
    source_repo: Path,
) -> None:
    binaries = []
    for name in names:
        binary = candidate / name
        binaries.append(
            {
                "name": name,
                "kind": "binary",
                "mode": 0o755,
                "path": str(binary),
                "bytes": binary.stat().st_size,
                "digest": "sha256:" + hashlib.sha256(binary.read_bytes()).hexdigest(),
            }
        )
    path.write_text(
        json.dumps(
            {
                "schemaVersion": 2,
                "commit": commit,
                "sourceRepo": str(source_repo.resolve()),
                "sourceMaterialization": "detached_git_checkout",
                "candidateDir": str(candidate.resolve()),
                "builtAtMs": 1,
                "cargo": "/test/cargo",
                "toolchain": {
                    "cargo": {
                        "path": "/test/cargo",
                        "resolvedPath": "/test/cargo",
                        "digest": "sha256:" + "c" * 64,
                        "version": "cargo 1.95.0",
                        "details": [],
                    },
                    "rustc": {
                        "path": "/test/rustc",
                        "resolvedPath": "/test/rustc",
                        "digest": "sha256:" + "d" * 64,
                        "version": "rustc 1.95.0",
                        "details": ["host: x86_64-unknown-linux-gnu"],
                    },
                    "host": "x86_64-unknown-linux-gnu",
                },
                "artifacts": binaries,
                "binaries": binaries,
            }
        ),
        encoding="utf-8",
    )


def fake_systemctl(root: Path) -> Path:
    state = root / "service-state"
    state.write_text("active\n", encoding="utf-8")
    systemctl = root / "systemctl"
    write_executable(
        systemctl,
        "#!/bin/sh\n"
        f"state='{state}'\n"
        'case "$1" in\n'
        '  is-active) cat "$state" ;;\n'
        "  stop) printf 'inactive\\n' > \"$state\" ;;\n"
        "  start) printf 'active\\n' > \"$state\" ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
    )
    return systemctl
