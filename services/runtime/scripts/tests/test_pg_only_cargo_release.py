"""Regression contract: PG binary and Runner are built without SQLite features."""
from __future__ import annotations

import argparse
import hashlib
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from runtime_test_git_fixtures import initialize_git_repository, write_executable
from runtime_test_release_fixtures import cargo_fixture_target_setup, fake_cargo_for_default_release

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
try:
    _deploy = runpy.run_path(str(SCRIPTS / "ordivon-runtime-deploy"), run_name="pg_release_test")
finally:
    sys.path.remove(str(SCRIPTS))


class PgOnlyReleaseBuildContract(unittest.TestCase):
    def test_runtime_crate_defaults_select_native_pg(self) -> None:
        import tomllib

        crates = SCRIPTS.parent / "crates"
        expected = {
            "ordivon-runtime-mcp": ["postgres-runtime"],
            "ordivon-runtime-core": ["postgres-registry-admission"],
        }
        for name, features in expected.items():
            with self.subTest(crate=name):
                data = tomllib.loads((crates / name / "Cargo.toml").read_text())
                self.assertEqual(data["features"]["default"], features)

    def test_explicit_native_targets_select_only_their_own_cargo_invocations(self) -> None:
        cargo = Path("/opt/cargo/bin/cargo")
        dest = Path("/var/cache/ordivon/commit/release")
        pg, runner = "ordivon-runtime-pg", "ordivon-runtime-runner"
        expected = {
            pg: [str(cargo), "build", "--release", "--locked", "-p",
                 "ordivon-runtime-mcp", "--bin", pg, "--no-default-features",
                 "--features", "postgres-runtime", "--target-dir", str(dest.parent)],
            runner: [str(cargo), "build", "--release", "--locked", "-p",
                     "ordivon-runtime-core", "--bin", runner, "--no-default-features",
                     "--features", "postgres-registry-admission", "--target-dir", str(dest.parent)],
        }
        for names in ([pg], [runner], [pg, runner], [runner, pg]):
            with self.subTest(names=names):
                cmds = _deploy["candidate_build_commands"](
                    cargo, dest, names, explicit_binary_selection=True,
                )
                self.assertEqual(cmds, [expected[name] for name in (pg, runner) if name in names])

    def test_prepare_publishes_only_the_requested_native_artifact(self) -> None:
        for binary, package, feature in (
            ("ordivon-runtime-pg", "ordivon-runtime-mcp", "postgres-runtime"),
            ("ordivon-runtime-runner", "ordivon-runtime-core", "postgres-registry-admission"),
        ):
            with self.subTest(binary=binary), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                repo = root / "repo"
                initialize_git_repository(repo, remote=False)
                commit = subprocess.check_output(
                    ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True,
                ).strip()
                cargo = fake_cargo_for_default_release(root)
                # Substitute only compilation; retain real Git, prepare and manifest publication.
                expected = f"build --release --locked -p {package} --bin {binary} --no-default-features --features {feature} --target-dir "
                write_executable(
                    cargo,
                    "#!/bin/sh\nset -eu\n"
                    'if [ "${1:-}" = --version ]; then printf "cargo 1.95.0 (test)\\nrelease: 1.95.0\\n"; exit 0; fi\n'
                    '[ "$#" -eq 12 ] || exit 65\n'
                    f'case "$*" in "{expected}"*) ;; *) exit 65;; esac\n'
                    + cargo_fixture_target_setup(root)
                    + f'printf "{binary}-candidate" > "$target/release/{binary}"\n'
                    + f'chmod 755 "$target/release/{binary}"\n',
                )
                candidate = root / "candidate/release"
                manifest = root / "manifest.json"
                result = subprocess.run(
                    [sys.executable, str(SCRIPTS / "ordivon-runtime-deploy"), "prepare",
                     "--source-repo", str(repo), "--commit", commit,
                     "--candidate-dir", str(candidate), "--candidate-manifest", str(manifest),
                     "--cargo", str(cargo), "--binary", binary],
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                record = json.loads(manifest.read_text())
                self.assertEqual([row["name"] for row in record["artifacts"]], [binary])
                self.assertEqual([row["name"] for row in record["binaries"]], [binary])
                self.assertEqual(sorted(x.name for x in candidate.iterdir()), [binary])
                artifact = candidate / binary
                self.assertEqual(record["artifacts"][0]["digest"],
                                 "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest())
                self.assertNotIn("runtimePolicy", record)

    def test_legacy_profiles_keep_the_previous_build_contract(self) -> None:
        cargo = Path("/opt/cargo/bin/cargo")
        dest = Path("/var/cache/ordivon/commit/release")
        expected = [[str(cargo), "build", "--release", "--locked", "--workspace",
                     "--all-features", "--target-dir", str(dest.parent)]]
        for binaries, selected in (
            (["ordivon-runtime", "ordivon-runtime-runner"], True),
            (["ordivon-runtime-pg", "ordivon-runtime-runner"], False),
        ):
            with self.subTest(binaries=binaries, selected=selected):
                cmds = _deploy["candidate_build_commands"](
                    cargo, dest, binaries, explicit_binary_selection=selected,
                )
                self.assertEqual(cmds, expected)

    def test_native_dual_binary_pg_reclaimer_is_qualified_release_artifact(self) -> None:
        """Reclaimer must be in the SAME immutable release, not a stale sidecar."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / "scripts").mkdir(parents=True)
            reclaimer_bytes = b"#!/usr/bin/env python3\nprint('reclaimer current')\n"
            (source / "scripts" / "ordivon-runtime-pg-reclaim").write_bytes(reclaimer_bytes)
            target = root / "target" / "release"
            target.mkdir(parents=True)
            args = argparse.Namespace(
                binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                include_pg_reclaimer=True, candidate_dir=target,
            )
            specs = _deploy["release_artifact_specs"](args)
            self.assertEqual([str(item["name"]) for item in specs], [
                "ordivon-runtime-pg", "ordivon-runtime-runner",
                "ordivon-runtime-pg-reclaim",
            ])
            self.assertEqual(specs[-1]["kind"], "operator")
            for name in args.binaries:
                (target / name).write_bytes(name.encode())
                (target / name).chmod(0o755)
            _deploy["stage_operator_artifacts"](args, source)
            self.assertEqual((target / "ordivon-runtime-pg-reclaim").read_bytes(), reclaimer_bytes)
            candidate = _deploy["candidate_artifacts"](args)
            reclaimer = next(item for item in candidate if item["name"] == "ordivon-runtime-pg-reclaim")
            self.assertEqual(reclaimer["digest"], "sha256:" + hashlib.sha256(reclaimer_bytes).hexdigest())
            source_reclaimer = source / "scripts" / "ordivon-runtime-pg-reclaim"
            source_reclaimer.unlink()
            with self.assertRaisesRegex(RuntimeError, "missing or unsafe"):
                _deploy["stage_operator_artifacts"](args, source)
            source_reclaimer.symlink_to(target / "ordivon-runtime-pg-reclaim")
            with self.assertRaisesRegex(RuntimeError, "missing or unsafe"):
                _deploy["stage_operator_artifacts"](args, source)

    def test_pg_buildcache_evictor_is_an_independently_opted_in_release_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            (source / "scripts").mkdir(parents=True)
            name = "ordivon-runtime-pg-buildcache-evict"
            content = b"#!/usr/bin/env python3\nprint('qualified cache evictor')\n"
            (source / "scripts" / name).write_bytes(content)
            target = root / "release"
            target.mkdir()
            args = argparse.Namespace(
                binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                include_pg_reclaimer=False, include_pg_buildcache_evictor=True,
                candidate_dir=target,
            )
            specs = _deploy["release_artifact_specs"](args)
            self.assertEqual([item["name"] for item in specs], [*args.binaries, name])
            self.assertEqual(specs[-1]["kind"], "operator")
            for binary in args.binaries:
                (target / binary).write_bytes(binary.encode())
                (target / binary).chmod(0o755)
            _deploy["stage_operator_artifacts"](args, source)
            self.assertEqual((target / name).read_bytes(), content)
            artifact = next(item for item in _deploy["candidate_artifacts"](args)
                            if item["name"] == name)
            self.assertEqual(artifact["digest"], "sha256:" + hashlib.sha256(content).hexdigest())
            args.include_pg_buildcache_evictor = False
            self.assertEqual([item["name"] for item in _deploy["release_artifact_specs"](args)],
                             args.binaries)
            args.include_pg_buildcache_evictor = True
            args.binaries = ["ordivon-runtime-pg"]
            with self.assertRaisesRegex(RuntimeError, "full native PG binary pair"):
                _deploy["release_artifact_specs"](args)

    def test_cache_pressure_profile_stages_actual_existing_consumer_closure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            args = argparse.Namespace(
                binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                include_pg_cache_pressure=True,
                include_pg_buildcache_evictor=True,
                candidate_dir=target,
            )
            specs = _deploy["release_artifact_specs"](args)
            expected = [*args.binaries, "ordivon-runtime-pg-buildcache-evict",
                        "ordivon-runtime-pg-cache-pressure", "ordivon-runtime-pressure-control", "mcp_probe.py",
                        "ordivon-runtime-deploy", "ordivon_runtime_pg_operator.py"]
            self.assertEqual([item["name"] for item in specs], expected)
            for binary in args.binaries:
                (target / binary).write_bytes(binary.encode())
                (target / binary).chmod(0o755)
            _deploy["stage_operator_artifacts"](args, SCRIPTS.parent)
            artifacts = _deploy["candidate_artifacts"](args)
            for item in specs[2:]:
                name = item["name"]
                source = SCRIPTS / name
                self.assertEqual((target / name).read_bytes(), source.read_bytes())
                self.assertEqual((target / name).stat().st_mode & 0o777, item["mode"])
                self.assertEqual(next(a["digest"] for a in artifacts if a["name"] == name),
                                 "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest())
            args.include_pg_buildcache_evictor = False
            self.assertEqual([item["name"] for item in _deploy["release_artifact_specs"](args)], expected)
            args.include_pg_cache_pressure = False
            self.assertEqual([item["name"] for item in _deploy["release_artifact_specs"](args)], args.binaries)
            args.include_pg_cache_pressure = True
            for invalid in (None, ["ordivon-runtime-pg"]):
                args.binaries = invalid
                with self.assertRaisesRegex(RuntimeError, "full native PG binary pair"):
                    _deploy["release_artifact_specs"](args)

    def test_manifest_rejects_nonunique_or_inconsistent_artifact_records(self) -> None:
        import copy
        import json
        import subprocess

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=Test",
                 "-c", "user.email=test@example.invalid", "commit",
                 "--allow-empty", "-qm", "initial"], check=True,
            )
            commit = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
            ).strip()
            target = root / "target" / "release"
            target.mkdir(parents=True)
            args = argparse.Namespace(
                binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
                include_pg_reclaimer=True, candidate_dir=target,
                candidate_manifest=root / "manifest.json",
                source_repo=repo, commit=commit, git=Path("/usr/bin/git"),
            )
            for spec in _deploy["release_artifact_specs"](args):
                path = target / str(spec["name"])
                path.write_bytes(b"x" if spec["name"] == args.binaries[0]
                                 else str(spec["name"]).encode())
                path.chmod(0o755)
            candidate = _deploy["candidate_artifacts"](args)
            tool = {"version": "test", "resolvedPath": "/test",
                    "digest": "sha256:" + "a" * 64}
            manifest = {
                "schemaVersion": _deploy["SCHEMA_VERSION"],
                "commit": commit, "sourceRepo": str(repo),
                "sourceMaterialization": "detached_git_checkout",
                "candidateDir": str(target),
                "toolchain": {"cargo": tool, "rustc": tool, "host": "test"},
                "artifacts": candidate,
                "binaries": [item for item in candidate if item["kind"] == "binary"],
            }

            def blockers(value):
                args.candidate_manifest.write_text(json.dumps(value))
                return _deploy["validate_candidate_manifest"](args, candidate)[1]

            self.assertEqual(blockers(manifest), [])
            # A validation receipt must hash the exact bytes it parsed.
            from unittest.mock import patch

            original = json.dumps(manifest).encode()
            replacement = json.dumps({**manifest, "commit": "0" * 40}).encode()
            args.candidate_manifest.write_bytes(original)
            args.candidate_manifest_digest = (
                "sha256:" + hashlib.sha256(replacement).hexdigest()
            )
            validate = _deploy["validate_candidate_manifest"]
            layout = validate.__globals__["release_source_layout"]

            def replace_after_parse(*layout_args):
                result = layout(*layout_args)
                args.candidate_manifest.write_bytes(replacement)
                return result

            with patch.dict(validate.__globals__, {"release_source_layout": replace_after_parse}):
                summary, errors = validate(args, candidate)
            self.assertEqual(summary["digest"], "sha256:" + hashlib.sha256(original).hexdigest())
            self.assertIn("candidate manifest digest does not match structured release request", errors)
            del args.candidate_manifest_digest

            # Wire-level duplicate object members and nonfinite numbers
            # cannot be recovered after a permissive JSON-to-dict projection.
            wire = original.decode()
            for raw in (
                wire.replace('"commit":', '"commit":"wrong", "commit":', 1),
                wire.replace('"digest":', '"digest":"wrong", "digest":', 1),
                wire[:-1] + ', "extra": NaN}',
                wire[:-1] + ', "extra": 1e400}',
            ):
                with self.subTest(raw=raw[:120]):
                    args.candidate_manifest.write_text(raw)
                    with self.assertRaisesRegex(RuntimeError, "invalid candidate manifest representation"):
                        validate(args, candidate)
            for case in ("schema_float", "artifact_bytes_bool", "binary_mode_float"):
                with self.subTest(case=case):
                    value = json.loads(wire)
                    if case == "schema_float":
                        value["schemaVersion"] = float(value["schemaVersion"])
                    elif case == "artifact_bytes_bool":
                        value["artifacts"][0]["bytes"] = True
                    else:
                        value["binaries"][0]["mode"] = float(value["binaries"][0]["mode"])
                    self.assertTrue(blockers(value), case)

            for case in ("duplicate_artifact", "shadowed_artifact", "nonrecord_artifact",
                         "duplicate_binary", "shadowed_binary", "nonrecord_binary",
                         "inconsistent_binary"):
                with self.subTest(case=case):
                    value = json.loads(json.dumps(manifest))
                    if case == "duplicate_artifact":
                        value["artifacts"].append(copy.deepcopy(value["artifacts"][0]))
                    elif case == "shadowed_artifact":
                        bad = {**value["artifacts"][0], "digest": "sha256:" + "0" * 64}
                        value["artifacts"].insert(0, bad)
                    elif case == "nonrecord_artifact":
                        value["artifacts"].append(None)
                    elif case == "duplicate_binary":
                        value["binaries"].append(copy.deepcopy(value["binaries"][0]))
                    elif case == "shadowed_binary":
                        bad = {**value["binaries"][0], "digest": "sha256:" + "0" * 64}
                        value["binaries"].insert(0, bad)
                    elif case == "nonrecord_binary":
                        value["binaries"].append(None)
                    else:
                        value["binaries"][0]["digest"] = "sha256:" + "0" * 64
                    self.assertTrue(blockers(value), case)

    def test_prepare_reuses_exact_existing_subject_without_build_or_overwrite(self) -> None:
        import json
        import subprocess
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "scripts").mkdir()
            probe = repo / "scripts/mcp_probe.py"
            probe.write_bytes(b"committed probe")
            subprocess.run(["git", "-C", str(repo), "add", "scripts/mcp_probe.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                            "-c", "user.email=test@example.invalid", "commit",
                            "-qm", "initial"], check=True)
            commit = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            config = {"sourceRepo": str(repo),
                      "binaries": ["ordivon-runtime-pg", "ordivon-runtime-runner"]}
            target = _deploy["pg_release_candidate_path"](repo, commit)
            target.mkdir(parents=True)
            args = argparse.Namespace(
                binaries=None, candidate_dir=None, source_repo=None,
                candidate_manifest=target / "prepared-manifest.json",
                commit=commit, cargo=Path("/test/cargo"),
            )
            _deploy["prepare_from_operator_config"](args, config)
            for spec in _deploy["release_artifact_specs"](args):
                artifact = target / str(spec["name"])
                artifact.write_bytes(str(spec["name"]).encode())
                artifact.chmod(int(spec["mode"]))
            artifacts = _deploy["candidate_artifacts"](args)
            tool = {"version": "test", "resolvedPath": "/test",
                    "digest": "sha256:" + "a" * 64}
            manifest = {
                "schemaVersion": _deploy["SCHEMA_VERSION"], "commit": commit,
                "sourceRepo": str(repo), "sourceOwnerPrefix": "",
                "sourceMaterialization": "detached_git_checkout",
                "candidateDir": str(target), "cargo": str(args.cargo),
                "toolchain": {"cargo": tool, "rustc": tool, "host": "test"},
                "artifacts": artifacts, "binaries": artifacts,
            }
            original = json.dumps(manifest).encode()
            args.candidate_manifest.write_bytes(original)
            prepare = _deploy["prepare_candidate"]
            with patch.dict(prepare.__globals__, {
                "build_toolchain_identity": lambda *_: self.fail("unexpected rebuild"),
                "publish_private_artifact": lambda *_a, **_kw: self.fail("unexpected overwrite"),
            }):
                result = prepare(args)
                self.assertTrue(result["reused"])
                self.assertEqual(args.candidate_manifest.read_bytes(), original)
                self.assertEqual(_deploy["candidate_artifacts"](args), artifacts)
                binary = target / args.binaries[0]
                binary.write_bytes(b"changed")
                with self.assertRaisesRegex(RuntimeError, "existing candidate differs"):
                    prepare(args)
                self.assertEqual(binary.read_bytes(), b"changed")
                self.assertEqual(args.candidate_manifest.read_bytes(), original)
                binary.write_bytes(args.binaries[0].encode())
                other = argparse.Namespace(**{**vars(args), "candidate_manifest": target / "other.json"})
                with self.assertRaisesRegex(RuntimeError, "artifacts already exist"):
                    prepare(other)
                self.assertFalse(other.candidate_manifest.exists())
                args.candidate_manifest.unlink()
                args.candidate_manifest.symlink_to(target / "missing.json")
                with self.assertRaisesRegex(RuntimeError, "not a regular file"):
                    prepare(args)
                self.assertTrue(args.candidate_manifest.is_symlink())
                args.candidate_manifest.unlink()
                args.candidate_manifest.write_bytes(original)
                previous, candidate = root / "old.pkg.tar.zst", root / "new.pkg.tar.zst"
                # Commitments only: archive qualification remains the
                # independent native operator's responsibility.
                previous.write_bytes(b"previous archive commitment")
                candidate.write_bytes(b"candidate archive commitment")
                binding = argparse.Namespace(
                    commit=commit, source_repo=None, candidate_dir=None,
                    candidate_manifest=None, binaries=None,
                    prepared_manifest=args.candidate_manifest,
                    prepared_manifest_digest=_deploy["sha256"](args.candidate_manifest),
                    native_package=[("ordivon-runtime-pg-payload", str(previous), str(candidate))],
                )
                _deploy["prepare_from_operator_config"](binding, config)
                bound = _deploy["bind_native_package_manifest"](binding)
                self.assertEqual(binding.candidate_manifest,
                                 target / "ordivon-deployment-manifest.json")
                self.assertEqual(args.candidate_manifest.read_bytes(), original)
                final_bytes = binding.candidate_manifest.read_bytes()
                final = json.loads(final_bytes)
                self.assertEqual({k: v for k, v in final.items() if k != "nativePackages"}, manifest)
                self.assertEqual(bound["nativePackages"][0]["support"]["sourceSha256"],
                                 _deploy["sha256"](probe))
                self.assertEqual(bound["nativePackages"][0]["candidate"]["digest"],
                                 _deploy["sha256"](candidate))
                with self.assertRaisesRegex(RuntimeError, "new immutable output"):
                    _deploy["bind_native_package_manifest"](binding)
                self.assertEqual(binding.candidate_manifest.read_bytes(), final_bytes)
                self.assertEqual(_deploy["candidate_artifacts"](args), artifacts)

    def test_protected_release_rebinds_only_verified_bytes_to_operator_paths(self) -> None:
        import json
        import subprocess
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            src = root / "services/runtime"
            (src / "scripts").mkdir(parents=True)
            (src / "scripts/mcp_probe.py").write_text("# fixture\n")
            (src / "Cargo.toml").write_text('[workspace.package]\nversion="1.2.3"\n')

            def git(*args):
                return subprocess.check_output(["git", "-C", str(root), "-c", "user.name=Test",
                    "-c", "user.email=fixture@example.invalid", "-c", "maintenance.autoDetach=false",
                    *args], text=True).strip()

            git("init", "-q")
            git("add", "services")
            git("commit", "-qm", "owner")
            owner = git("rev-parse", "HEAD")
            git("commit", "--allow-empty", "-qm", "repository")
            release = git("rev-parse", "HEAD")
            ref = "refs/tags/runtime-v1.2.3"
            main = "refs/remotes/origin/main"
            git("update-ref", ref, release)
            git("update-ref", main, release)
            names = ["ordivon-runtime-pg", "ordivon-runtime-runner"]
            old, new = root / "previous.pkg", root / "next.pkg"
            old.write_bytes(b"previous")
            new.write_bytes(b"next")
            target = _deploy["pg_release_candidate_path"](src, owner)
            target.mkdir(parents=True)
            for name in names:
                (target / name).write_bytes(name.encode())
                (target / name).chmod(0o755)
            original = target / "candidate-manifest.json"
            args = argparse.Namespace(operator_config=root / "operator.json",
                source_repo=None, candidate_dir=None, candidate_manifest=None, binaries=None,
                prepared_manifest=original, commit=owner, attested_release_ref=ref,
                native_package=[("ordivon-runtime-pg-payload", str(old), str(new))])
            _deploy["prepare_from_operator_config"](args, {"sourceRepo": str(src), "binaries": names})
            records = _deploy["candidate_artifacts"](args)
            for item in records:
                item["path"] = "/hosted/build/" + item["name"]
            tool = {"version": "fixture", "resolvedPath": "/hosted/tool", "digest": "sha256:" + "b"*64}
            signed = {"schemaVersion": _deploy["SCHEMA_VERSION"], "commit": owner,
                "sourceRepo": "/hosted/services/runtime", "sourceOwnerPrefix": "services/runtime",
                "sourceMaterialization": "detached_git_checkout", "candidateDir": "/hosted/build",
                "cargo": "/hosted/cargo", "builtAtMs": 10,
                "toolchain": {"cargo": tool, "rustc": tool, "host": "x86_64-unknown-linux-gnu"},
                "artifacts": records, "binaries": records}
            raw = json.dumps(signed).encode()
            original.write_bytes(raw)
            args.prepared_manifest_digest = _deploy["sha256"](original)
            bind = _deploy["bind_native_package_manifest"]
            launch = subprocess.run
            checked = []
            repo = "ordivon-org/ordivon"
            issuer = "https://token.actions.githubusercontent.com"
            workflow = f"https://github.com/{repo}/.github/workflows/runtime-release.yml@{ref}"

            def verify(argv, **kwargs):
                if str(argv[0]) != "/usr/bin/gh":
                    return launch(argv, **kwargs)
                self.assertEqual(argv[1:3], ["attestation", "verify"])
                for option, value in {"--repo": repo, "--hostname": "github.com",
                        "--cert-identity": workflow, "--cert-oidc-issuer": issuer,
                        "--source-digest": release, "--signer-digest": release, "--source-ref": ref,
                        "--predicate-type": "https://slsa.dev/provenance/v1"}.items():
                    self.assertEqual(argv.count(option), 1)
                    self.assertEqual(argv[argv.index(option)+1], value)
                self.assertIn("--deny-self-hosted-runners", argv)
                subject = Path(argv[3])
                self.assertEqual(subject.read_bytes(), raw if subject.name == original.name else subject.name.encode())
                checked.append(subject.name)
                if reject == "swap-parent" and subject.name == names[-1]:
                    target.rename(root / "outside")
                    target.symlink_to(root / "outside")
                return subprocess.CompletedProcess(argv, int(subject.name == reject), "", "")

            with patch.object(subprocess, "run", verify):
                reject = None
                bound = bind(args)
                self.assertCountEqual(checked, [original.name, *names])
                self.assertEqual(bound["releaseProvenance"]["repositoryCommit"], release)
                self.assertEqual(bound["releaseProvenance"]["manifestDigest"], args.prepared_manifest_digest)
                self.assertEqual(bound["sourceRepo"], str(src))
                self.assertEqual(bound["candidateDir"], str(target))
                for field in ("artifacts", "binaries"):
                    self.assertEqual(bound[field], _deploy["candidate_artifacts"](args))
                self.assertEqual(original.read_bytes(), raw)
                local = argparse.Namespace(**vars(args), git=Path("/usr/bin/git"),
                    candidate_manifest_digest=_deploy["sha256"](args.candidate_manifest))

                def validate():
                    return _deploy["validate_candidate_manifest"](local, _deploy["candidate_artifacts"](local))[1]

                self.assertFalse(validate())
                for subject in (original, *(target / name for name in names)):
                    before = subject.read_bytes()
                    subject.write_bytes(before + b"!")
                    with self.subTest(after_bind=subject.name):
                        self.assertTrue(validate())
                    subject.write_bytes(before)
                git("update-ref", main, owner)
                self.assertTrue(validate())
                git("update-ref", main, release)
                args.candidate_manifest.unlink()

                write = bind.__globals__["write_json_atomic"]
                for subject in (original, *(target / name for name in names)):
                    before = subject.read_bytes()

                    def drift(path, record):
                        write(path, record)
                        if "nativePackages" in record:
                            subject.write_bytes(before + b"!")

                    with (self.subTest(before_publish=subject.name),
                          patch.dict(bind.__globals__, {"write_json_atomic": drift}),
                          self.assertRaises(RuntimeError)):
                        bind(args)
                    self.assertFalse(args.candidate_manifest.exists())
                    subject.write_bytes(before)
                for reject in [original.name, *names]:
                    with self.subTest(subject=reject), self.assertRaises(RuntimeError):
                        bind(args)
                    self.assertFalse(args.candidate_manifest.exists())
                reject = None
                git("update-ref", main, owner)
                with self.assertRaises(RuntimeError):
                    bind(args)
                git("update-ref", main, release)
                for path in (original, target / names[0], target):
                    moved = root / path.name
                    path.rename(moved)
                    path.symlink_to(moved)
                    with self.subTest(link=path.name), self.assertRaises(RuntimeError):
                        bind(args)
                    path.unlink()
                    moved.rename(path)
                reject = "swap-parent"
                with self.assertRaises(RuntimeError):
                    bind(args)
                target.unlink()
                (root / "outside").rename(target)
                reject = None
                args.attested_release_ref = None
                with self.assertRaisesRegex(RuntimeError, "source repository"):
                    bind(args)
                self.assertFalse(args.candidate_manifest.exists())
                self.assertEqual(original.read_bytes(), raw)
                forged = {**signed, "sourceRepo": str(src), "candidateDir": str(target),
                          "releaseProvenance": bound["releaseProvenance"]}
                original.write_text(json.dumps(forged))
                args.prepared_manifest_digest = _deploy["sha256"](original)
                with self.assertRaisesRegex(RuntimeError, "provenance"):
                    bind(args)
                self.assertFalse(args.candidate_manifest.exists())

    def test_binary_subset_retains_old_mode_and_wrong_opt_in_pair_is_rejected(self) -> None:
        subset = argparse.Namespace(
            binaries=["ordivon-runtime-pg", "ordivon-runtime-runner"],
            include_pg_reclaimer=False,
        )
        self.assertEqual(
            [item["name"] for item in _deploy["release_artifact_specs"](subset)],
            list(subset.binaries),
        )
        invalid = argparse.Namespace(
            binaries=["ordivon-runtime-pg"],
            include_pg_reclaimer=True,
        )
        with self.assertRaisesRegex(RuntimeError, "full native PG binary pair"):
            _deploy["release_artifact_specs"](invalid)


if __name__ == "__main__":
    unittest.main()
