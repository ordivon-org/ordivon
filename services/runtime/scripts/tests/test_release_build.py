from __future__ import annotations
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from runtime_test_git_fixtures import REPO, initialize_git_repository, write_executable
from runtime_test_release_fixtures import (
    add_release_operator_sources,
    cargo_fixture_target_setup,
    fake_cargo_for_default_release,
)


class ReleaseBuildTests(unittest.TestCase):
    def test_cargo_fixture_accepts_only_disposable_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cargo = fake_cargo_for_default_release(root)
            target = root / "nested" / "target"
            result = subprocess.run(
                [str(cargo), "build", "--target-dir", str(target)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (target / "release" / "ordivon-runtime").read_text(),
                "ordivon-runtime-candidate\n",
            )

    @unittest.skipUnless(shutil.which("bwrap"), "requires native mount isolation")
    def test_cargo_fixture_rejects_unbound_or_escaping_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            root = scratch / "fixture"
            root.mkdir()
            outside = scratch / "outside"
            outside.mkdir()
            cargo = fake_cargo_for_default_release(root)
            (root / "escape").symlink_to(outside, target_is_directory=True)
            (root / "target").mkdir()
            (root / "target" / "release").symlink_to(outside, target_is_directory=True)
            prefix = [
                "bwrap", "--ro-bind", "/", "/", "--bind", str(scratch),
                str(scratch), "--dev", "/dev", "--proc", "/proc", "--",
            ]
            probe = subprocess.run(prefix + ["/usr/bin/true"], capture_output=True)
            if probe.returncode:
                self.skipTest("native mount namespace unavailable")
            cases = [
                [], ["--target-dir"], ["--target-dir", ""],
                ["--target-dir", "relative"], ["--target-dir", "/"],
                ["--target-dir", str(outside)],
                ["--target-dir", str(root / "escape")],
                ["--target-dir", str(root / "target")],
                ["--target-dir", str(root / "one"), "--target-dir", str(root / "two")],
            ]
            for args in cases:
                with self.subTest(args=args):
                    result = subprocess.run(
                        prefix + [str(cargo), "build", *args],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode, 64, result.stderr)
                    self.assertEqual(list(outside.iterdir()), [])
                    self.assertFalse((root / "one").exists())
                    self.assertFalse((root / "two").exists())

    def test_installed_baseline_drift_exposes_exact_lossless_file_differences(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        classify = module["installed_baseline_drift"]
        receipt = {
            "runtime": ("sha256:" + "a" * 64, 0o755),
            "cache": ("sha256:" + "b" * 64, 0o755),
            "missing": ("sha256:" + "c" * 64, 0o755),
        }
        current = [
            {"name": "runtime", "present": True, "usable": True, "digest": "sha256:" + "a" * 64, "mode": 0o755},
            {"name": "cache", "present": True, "usable": True, "digest": "sha256:" + "d" * 64, "mode": 0o700},
            {"name": "missing", "present": False, "usable": False, "digest": None, "mode": None},
            {"name": "extra", "present": True, "usable": True, "digest": "sha256:" + "e" * 64, "mode": 0o755},
        ]
        drift = classify(receipt, current)
        self.assertEqual([item["name"] for item in drift], ["cache", "extra", "missing"])
        self.assertEqual(drift[0]["differenceFields"], ["digest", "mode"])
        self.assertEqual(drift[0]["expectedDigest"], "sha256:" + "b" * 64)
        self.assertEqual(drift[0]["observedDigest"], "sha256:" + "d" * 64)
        self.assertEqual(drift[1]["differenceFields"], ["unexpected"])
        self.assertEqual(drift[2]["differenceFields"], ["missing_or_nonregular"])
        self.assertEqual(classify(receipt, [
            {"name": name, "present": True, "usable": True, "digest": values[0], "mode": values[1]}
            for name, values in receipt.items()
        ]), [])

    def test_prepare_streams_build_diagnostics_before_child_exit(self) -> None:
        import selectors
        import shlex
        import time

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            cargo = fake_cargo_for_default_release(root)
            gate = root / "finish-build"
            # Keep the child alive until its parent observes the actual output.
            # The finite loop also prevents an orphan if the observation fails.
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                "printf 'native-build-stdout\\n'\n"
                "printf 'native-build-stderr\\n' >&2\n"
                f"gate={shlex.quote(str(gate))}\n"
                'i=0; while [ ! -f "$gate" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i+1)); done\n'
                "exit 37\n",
            )
            manifest = root / "candidate-manifest.json"
            process = subprocess.Popen(
                [
                    sys.executable, "scripts/ordivon-runtime-deploy", "prepare",
                    "--source-repo", str(repo), "--commit", commit,
                    "--candidate-dir", str(repo / "target/release"),
                    "--candidate-manifest", str(manifest), "--cargo", str(cargo),
                ],
                cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            observed = bytearray()
            try:
                assert process.stderr is not None
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stderr, selectors.EVENT_READ)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        if not selector.select(max(0, deadline - time.monotonic())):
                            break
                        block = os.read(process.stderr.fileno(), 4096)
                        if not block:
                            break
                        observed.extend(block)
                        if all(marker in observed for marker in
                               (b"native-build-stdout", b"native-build-stderr")):
                            break
                self.assertIn(b"native-build-stdout", observed)
                self.assertIn(b"native-build-stderr", observed)
                self.assertIsNone(process.poll(), "build must still be running")
                self.assertFalse(manifest.exists())
            finally:
                gate.touch()
                stdout, stderr = process.communicate(timeout=15)
            self.assertNotEqual(process.returncode, 0)
            self.assertEqual(stdout, b"")
            self.assertIn(b"37", stderr)
            self.assertFalse(manifest.exists())

    def test_prepare_transfers_exclusive_private_artifacts_without_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            cargo = fake_cargo_for_default_release(root)
            with cargo.open("a") as stream:
                stream.write(
                    'stat -c "%d:%i" "$target/release/ordivon-runtime" > "'
                    + str(root / "staged-inode") + '"\n'
                )
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            completed = subprocess.run(
                [
                    sys.executable, "scripts/ordivon-runtime-deploy", "prepare",
                    "--source-repo", str(repo), "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest), "--cargo", str(cargo),
                ],
                cwd=REPO, check=True, text=True, capture_output=True,
            )
            artifact = candidate / "ordivon-runtime"
            st = artifact.stat()
            self.assertEqual(f"{st.st_dev}:{st.st_ino}", (root / "staged-inode").read_text().strip())
            self.assertEqual(st.st_nlink, 1)
            report = json.loads(completed.stdout)
            record = next(item for item in report["artifacts"] if item["name"] == artifact.name)
            self.assertEqual(record["digest"], "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest())
            self.assertEqual(list(candidate.parent.glob(".build-*")), [])

    def test_prepare_retires_private_cargo_aliases_before_publication(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            cargo = fake_cargo_for_default_release(root)
            with cargo.open("a") as stream:
                stream.write(
                    'mkdir -p "$target/release/deps"\n'
                    'ln "$target/release/ordivon-runtime" "$target/release/deps/runtime-hash"\n'
                    'stat -c "%d:%i" "$target/release/ordivon-runtime" > "'
                    + str(root / "staged-inode") + '"\n'
                    'ln "$target/release/ordivon-runtime-runner" "'
                    + str(root / "external-alias") + '"\n'
                )
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            completed = subprocess.run(
                [
                    sys.executable, "scripts/ordivon-runtime-deploy", "prepare",
                    "--source-repo", str(repo), "--commit", commit,
                    "--candidate-dir", str(candidate),
                    "--candidate-manifest", str(manifest), "--cargo", str(cargo),
                ],
                cwd=REPO, check=True, text=True, capture_output=True,
            )
            runtime = candidate / "ordivon-runtime"
            st = runtime.stat()
            self.assertEqual(f"{st.st_dev}:{st.st_ino}", (root / "staged-inode").read_text().strip())
            self.assertEqual(st.st_nlink, 1)
            runner = candidate / "ordivon-runtime-runner"
            alias = root / "external-alias"
            self.assertNotEqual(runner.stat().st_ino, alias.stat().st_ino)
            original = runner.read_bytes()
            alias.write_bytes(b"external mutation")
            self.assertEqual(runner.read_bytes(), original)
            records = json.loads(completed.stdout)["artifacts"]
            for record in records:
                self.assertEqual(record["digest"], "sha256:" + hashlib.sha256(
                    (candidate / record["name"]).read_bytes()).hexdigest())
            self.assertEqual(list(candidate.parent.glob(".build-*")), [])

    def test_private_artifact_publication_preserves_copy_fallbacks(self) -> None:
        import errno
        import stat

        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        publish = module["publish_private_artifact"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            destination = root / "destination"
            source.write_bytes(b"validated")
            source.chmod(0o755)
            alias = root / "external-alias"
            os.link(source, alias)
            publish(source, destination, mode=0o755)
            self.assertEqual(destination.read_bytes(), b"validated")
            self.assertNotEqual(destination.stat().st_ino, alias.stat().st_ino)
            alias.write_bytes(b"modified")
            self.assertEqual(destination.read_bytes(), b"validated")
            alias.unlink()
            source.write_bytes(b"cross-device")
            replace = os.replace

            def cross_device(src, dst):
                if src == source:
                    raise OSError(errno.EXDEV, "cross device")
                return replace(src, dst)

            with patch.object(os, "replace", side_effect=cross_device):
                publish(source, destination, mode=0o755)
            self.assertTrue(source.exists())
            self.assertEqual(destination.read_bytes(), b"cross-device")
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o755)
            source.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, "changed type or mode"):
                publish(source, destination, mode=0o755)
            self.assertEqual(destination.read_bytes(), b"cross-device")

    def test_default_prepare_binds_complete_release_artifact_set(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            initialize_git_repository(repo, remote=False)
            commit = add_release_operator_sources(repo, push=False)
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = fake_cargo_for_default_release(root)
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(completed.stdout)
            self.assertEqual(report["schemaVersion"], 2)
            self.assertEqual(
                report["runtimePolicy"],
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
            )
            artifacts = {item["name"]: item for item in report["artifacts"]}
            self.assertEqual(len(artifacts), 14)
            self.assertEqual(artifacts["ordivon-runtime-pg-reclaim"]["kind"], "operator")
            self.assertEqual(artifacts["ordivon-runtime-pg-reclaim"]["mode"], 0o755)
            self.assertEqual((candidate / "ordivon-runtime-pg-reclaim").read_bytes(), (repo / "scripts/ordivon-runtime-pg-reclaim").read_bytes())
            self.assertEqual(artifacts["mcp_probe.py"]["kind"], "support")
            self.assertEqual(artifacts["mcp_probe.py"]["mode"], 0o644)
            self.assertEqual(artifacts["ordivon-runtime-status"]["kind"], "operator")
            self.assertEqual(artifacts["ordivon-runtime-status"]["mode"], 0o755)
            self.assertEqual(artifacts["ordivon-runtime-pressure-control"]["kind"], "operator")
            self.assertEqual(artifacts["ordivon-runtime-pressure-control"]["mode"], 0o755)
            self.assertEqual(
                (candidate / "ordivon-runtime-status").read_bytes(),
                (repo / "scripts/ordivon-runtime-status").read_bytes(),
            )
            self.assertEqual(
                hashlib.sha256((candidate / "mcp_probe.py").read_bytes()).hexdigest(),
                hashlib.sha256((repo / "scripts/mcp_probe.py").read_bytes()).hexdigest(),
            )

    def test_default_prepare_supports_monorepo_owner_subdirectory_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "monorepo"
            initialize_git_repository(repo, remote=False)
            owner = repo / "services" / "runtime"
            owner.mkdir(parents=True)
            commit = add_release_operator_sources(owner, push=False)
            candidate = owner / "target" / "ordivon-release-candidates" / commit / "release"
            manifest = candidate / "ordivon-deployment-manifest.json"
            cargo = fake_cargo_for_default_release(root)

            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(owner),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                ],
                cwd=REPO,
                text=True,
                capture_output=True,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            report = json.loads(completed.stdout)
            self.assertEqual(report["commit"], commit)
            self.assertEqual(report["sourceRepo"], str(owner.resolve()))
            self.assertEqual(report["sourceMaterialization"], "detached_git_checkout")
            self.assertEqual(
                report["runtimePolicy"],
                {
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
            )
            self.assertEqual(
                (candidate / "ordivon-runtime-status").read_bytes(),
                (owner / "scripts" / "ordivon-runtime-status").read_bytes(),
            )
            stored = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(stored["sourceRepo"], str(owner.resolve()))

    def test_deploy_prepare_binds_binaries_to_exact_clean_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=False)
            candidate = root / "target/release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\n"
                "printf 'rustc 1.95.0 (test)\nbinary: rustc\nhost: x86_64-unknown-linux-gnu\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\nrelease: 1.95.0\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + "printf '%s\\n' \"$RUSTC\" > \"$fixture_root/RUSTC_USED\"\n"
                "printf '%s\\n' \"${PATH%%:*}\" > \"$fixture_root/PATH_HEAD\"\n"
                "printf 'built-from-commit\\n' > \"$target/release/runtime\"\n"
                'mkdir -p "$target/release/deps"\n'
                'printf intermediate > "$target/release/deps/libunused.rlib"\n'
                'chmod 755 "$target/release/runtime"\n',
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["commit"], commit)
            self.assertEqual(report["binaries"][0]["name"], "runtime")
            self.assertEqual(report["toolchain"]["host"], "x86_64-unknown-linux-gnu")
            self.assertEqual((root / "RUSTC_USED").read_text().strip(), str(root / "rustc"))
            self.assertEqual((root / "PATH_HEAD").read_text().strip(), str(root))
            self.assertEqual({path.name for path in candidate.iterdir()}, {"runtime"})
            self.assertEqual({path.name for path in candidate.parent.iterdir()}, {"release"})
            stored = json.loads(manifest.read_text())
            self.assertEqual(stored["commit"], commit)
            self.assertEqual(stored["toolchain"]["cargo"]["version"], "cargo 1.95.0 (test)")

    def test_deploy_prepare_preserves_rustup_proxy_invocation_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=False)
            candidate = root / "target/release"
            manifest = root / "candidate-manifest.json"
            proxy = root / "rustup"
            write_executable(
                proxy,
                "#!/bin/sh\n"
                "tool=${0##*/}\n"
                'if [ "$tool" = rustc ]; then printf "rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n"; exit 0; fi\n'
                'if [ "$tool" = cargo ] && [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                'if [ "$tool" != cargo ]; then exit 2; fi\n'
                + cargo_fixture_target_setup(root)
                + 'printf "%s\\n" "$RUSTC" > "$fixture_root/RUSTC_USED"\n'
                'printf "%s\\n" "$RUSTDOC" > "$fixture_root/RUSTDOC_USED"\n'
                'printf "built-from-proxy\\n" > "$target/release/runtime"\n'
                'chmod 755 "$target/release/runtime"\n',
            )
            cargo = root / "cargo"
            rustc = root / "rustc"
            rustdoc = root / "rustdoc"
            cargo.symlink_to(proxy)
            rustc.symlink_to(proxy)
            rustdoc.symlink_to(proxy)
            result = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(result.stdout)
            self.assertEqual(report["toolchain"]["cargo"]["path"], str(cargo))
            self.assertEqual(report["toolchain"]["rustc"]["path"], str(rustc))
            self.assertEqual(report["toolchain"]["cargo"]["resolvedPath"], str(proxy.resolve()))
            self.assertEqual(report["toolchain"]["rustc"]["resolvedPath"], str(proxy.resolve()))
            self.assertEqual((root / "RUSTC_USED").read_text().strip(), str(rustc))
            self.assertEqual((root / "RUSTDOC_USED").read_text().strip(), str(rustdoc))

    def test_prepare_ignores_hidden_mutable_checkout_drift_and_builds_exact_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            (repo / ".gitignore").write_text("target/\n", encoding="utf-8")
            (repo / "SOURCE.txt").write_text("committed\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-qm", "baseline"], check=True)
            commit = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "HEAD"],
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
            subprocess.run(
                ["git", "-C", str(repo), "update-index", "--assume-unchanged", "SOURCE.txt"],
                check=True,
            )
            (repo / "SOURCE.txt").write_text("hidden-drift\n", encoding="utf-8")
            self.assertEqual(
                subprocess.run(
                    ["git", "-C", str(repo), "status", "--porcelain"],
                    check=True,
                    text=True,
                    capture_output=True,
                ).stdout,
                "",
            )
            candidate = repo / "target" / "release"
            manifest = root / "candidate-manifest.json"
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\nprintf 'rustc 1.95.0 (test)\\nbinary: rustc\\nhost: x86_64-unknown-linux-gnu\\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + 'cat SOURCE.txt > "$target/release/runtime"\n'
                'chmod 755 "$target/release/runtime"\n',
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    "scripts/ordivon-runtime-deploy",
                    "prepare",
                    "--source-repo",
                    str(repo),
                    "--commit",
                    commit,
                    "--candidate-dir",
                    str(candidate),
                    "--candidate-manifest",
                    str(manifest),
                    "--cargo",
                    str(cargo),
                    "--binary",
                    "runtime",
                ],
                cwd=REPO,
                check=True,
                text=True,
                capture_output=True,
            )
            report = json.loads(completed.stdout)
            self.assertEqual(report["sourceMaterialization"], "detached_git_checkout")
            self.assertEqual((candidate / "runtime").read_text(), "committed\n")
            self.assertEqual(report["commit"], commit)

    def test_deploy_prepare_rejects_build_that_changes_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo = root / "repo"
            commit = initialize_git_repository(repo, remote=False)
            candidate = root / "target/release"
            manifest = root / "candidate-manifest.json"
            candidate.mkdir(parents=True)
            write_executable(candidate / "runtime", "previous-candidate\n")
            cargo = root / "cargo"
            write_executable(
                root / "rustc",
                "#!/bin/sh\n"
                "printf 'rustc 1.95.0 (test)\nbinary: rustc\nhost: x86_64-unknown-linux-gnu\n'\n",
            )
            write_executable(
                cargo,
                "#!/bin/sh\n"
                'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\nrelease: 1.95.0\n"; exit 0; fi\n'
                + cargo_fixture_target_setup(root)
                + 'touch "$fixture_root/build-invoked"\n'
                "printf 'built\n' > \"$target/release/runtime\"\n"
                'chmod 755 "$target/release/runtime"\n'
                "printf 'changed\n' > README.md\n",
            )

            def prepare(destination: Path) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [
                        sys.executable,
                        "scripts/ordivon-runtime-deploy",
                        "prepare",
                        "--source-repo",
                        str(repo),
                        "--commit",
                        commit,
                        "--candidate-dir",
                        str(destination),
                        "--candidate-manifest",
                        str(manifest),
                        "--cargo",
                        str(cargo),
                        "--binary",
                        "runtime",
                    ],
                    cwd=REPO,
                    check=False,
                    text=True,
                    capture_output=True,
                )

            # An existing unbound artifact is rejected before invoking Cargo.
            conflict = prepare(candidate)
            self.assertEqual(conflict.returncode, 1)
            self.assertIn("artifacts already exist without the requested manifest", conflict.stderr)
            self.assertFalse((root / "build-invoked").exists())
            self.assertFalse(manifest.exists())
            self.assertEqual((candidate / "runtime").read_text(), "previous-candidate\n")

            # A fresh destination reaches the independent detached-source check.
            fresh = root / "fresh/release"
            result = prepare(fresh)
            self.assertEqual(result.returncode, 1)
            self.assertIn("build changed the detached release source", result.stderr)
            self.assertTrue((root / "build-invoked").is_file())
            self.assertFalse(manifest.exists())
            self.assertEqual((candidate / "runtime").read_text(), "previous-candidate\n")
            self.assertEqual({path.name for path in candidate.parent.iterdir()}, {"release"})
            self.assertEqual(list(fresh.parent.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
