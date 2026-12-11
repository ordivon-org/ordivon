"""Regression contract: PG binary and Runner are built without SQLite features."""
from __future__ import annotations

import argparse
import hashlib
import runpy
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_two_native_binaries_do_not_share_all_features_invocation(self) -> None:
        cargo = Path("/opt/cargo/bin/cargo")
        dest = Path("/var/cache/ordivon/commit/release")
        cmds = _deploy["candidate_build_commands"](
            cargo, dest, ["ordivon-runtime-pg", "ordivon-runtime-runner"],
            explicit_binary_selection=True,
        )
        self.assertEqual(len(cmds), 2)
        for cmd in cmds:
            self.assertEqual(cmd[:3], [str(cargo), "build", "--release"])
            self.assertIn("--locked", cmd)
            self.assertIn("--no-default-features", cmd)
            self.assertNotIn("--all-features", cmd)
            self.assertEqual(cmd[-2:], ["--target-dir", str(dest.parent)])
        self.assertEqual(cmds[0][cmds[0].index("-p") + 1], "ordivon-runtime-mcp")
        self.assertEqual(cmds[0][cmds[0].index("--features") + 1], "postgres-runtime")
        self.assertEqual(cmds[1][cmds[1].index("-p") + 1], "ordivon-runtime-core")
        self.assertEqual(cmds[1][cmds[1].index("--features") + 1], "postgres-registry-admission")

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
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                            "-c", "user.email=test@example.invalid", "commit",
                            "--allow-empty", "-qm", "initial"], check=True)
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
                self.assertEqual(bound["nativePackages"][0]["candidate"]["digest"],
                                 _deploy["sha256"](candidate))
                with self.assertRaisesRegex(RuntimeError, "new immutable output"):
                    _deploy["bind_native_package_manifest"](binding)
                self.assertEqual(binding.candidate_manifest.read_bytes(), final_bytes)
                self.assertEqual(_deploy["candidate_artifacts"](args), artifacts)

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
