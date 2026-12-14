"""Independent host-operator release dispatcher: no new Registry or scheduler."""
from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
loader=importlib.machinery.SourceFileLoader(
    "ordivon_runtime_pg_release_dispatch",str(SCRIPTS/"ordivon-runtime-pg-release-dispatch")
)
spec=importlib.util.spec_from_loader(loader.name,loader)
dispatcher=importlib.util.module_from_spec(spec)
loader.exec_module(dispatcher)


class PgReleaseDispatchPackagedUnitTests(unittest.TestCase):
    """The distributed Unit must invoke the separately installed trusted Root bundle."""

    def test_unit_execstart_uses_actual_root_operator_bundle(self) -> None:
        unit = SCRIPTS.parent / "packaging/systemd/ordivon-runtime-pg-release-dispatch.service"
        properties = dict(
            line.split("=", 1) for line in unit.read_text(encoding="utf-8").splitlines()
            if line.startswith(("ExecStart=", "EnvironmentFile=", "NoNewPrivileges="))
        )
        self.assertEqual(
            properties["ExecStart"],
            "/opt/ordivon/runtime-pg-operator/.venv/bin/python -B "
            "/usr/local/libexec/ordivon/pg-release-operator/ordivon-runtime-pg-release-dispatch "
            "--config /etc/ordivon/ordivon-runtime-pg-release-operator.json",
        )
        self.assertEqual(
            properties["EnvironmentFile"],
            "/etc/ordivon/ordivon-runtime-pg-release-operator.env",
        )
        self.assertEqual(properties["NoNewPrivileges"], "yes")


class PgReleaseDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp=tempfile.TemporaryDirectory(prefix="ordivon-pg-dispatch-")
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.config={
            "sourceRepo":str(self.root/"source"),
            "installDir":str(self.root/"installed"),
            "envFile":str(self.root/"operator.env"),
            "receiptRoot":str(self.root/"receipt"),
            "service":"ordivon-runtime.service",
            "lockFile":str(self.root/"dispatch.lock"),
            "pgSchema":"fresh",
            "sourceSha256":"a"*64,
            "binaries":["ordivon-runtime-pg","ordivon-runtime-runner"],
            "requiredTools":["runtime.describe","release.get"],
        }
        self.path=self.root/"qualified.json"
        self.path.write_text(json.dumps(self.config),encoding="utf-8")
        self.path.chmod(0o600)

    def owner_config(self, uid: int = 0) -> dict[str, object]:
        # CI normally runs unprivileged; production MUST still reject it.
        # Change only this fixture's observed UID, preserving the real mode,
        # regular-file and symlink checks inside load_owner_config().
        native_stat = Path.stat

        def fixture_stat(path: Path, *args: object, **kwargs: object):
            metadata = native_stat(path, *args, **kwargs)
            if path != self.path:
                return metadata
            fields = list(metadata)
            fields[4] = uid  # POSIX stat_result.st_uid
            return os.stat_result(fields)

        with patch.object(Path, "stat", fixture_stat):
            return dispatcher.load_owner_config(self.path)

    def test_only_root_owned_nonwritable_config_is_accepted(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "root-owned"):
            self.owner_config(uid=65534)
        qualified=self.owner_config()
        self.assertEqual(qualified["service"],"ordivon-runtime.service")
        self.assertIsInstance(qualified["sourceRepo"],Path)
        self.path.chmod(0o666)
        with self.assertRaisesRegex(RuntimeError,"root-owned"):
            self.owner_config()
        self.path.unlink()
        self.path.symlink_to(self.root/"other")
        with self.assertRaisesRegex(RuntimeError,"absolute regular"):
            self.owner_config()

    def test_no_agent_chosen_service_or_unsafe_binary(self) -> None:
        for name,value in (("service","arbitrary.service"),("binaries",["/usr/bin/sh"])):
            self.config[name]=value
            self.path.unlink(missing_ok=True)
            self.path.write_text(json.dumps(self.config),encoding="utf-8")
            self.path.chmod(0o600)
            with self.assertRaises(RuntimeError):
                self.owner_config()
            self.config[name]=("ordivon-runtime.service" if name=="service"
                               else ["ordivon-runtime-pg","ordivon-runtime-runner"])

    def test_incomplete_or_duplicate_native_release_set_is_rejected(self) -> None:
        # A complete Runtime release includes BOTH native executable images.
        # The originally permitted PG-only subset must not bypass Runner
        # attestation, even with an otherwise root-qualified config file.
        invalid = (
            ["ordivon-runtime-pg"],
            ["ordivon-runtime-runner"],
            ["ordivon-runtime-pg", "ordivon-runtime-pg"],
            ["ordivon-runtime-pg", "ordivon-runtime-runner", "ordivon-runtime-runner"],
            ["ordivon-runtime-pg", "ordivon-runtime-runner", "/usr/bin/sh"],
            [],
            "ordivon-runtime-pg",
        )
        for binaries in invalid:
            with self.subTest(binaries=binaries):
                self.config["binaries"] = binaries
                self.path.write_text(json.dumps(self.config), encoding="utf-8")
                self.path.chmod(0o600)
                with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                    self.owner_config()
        # Ordering of exactly the two required names is not security relevant.
        self.config["binaries"] = ["ordivon-runtime-runner", "ordivon-runtime-pg"]
        self.path.write_text(json.dumps(self.config), encoding="utf-8")
        self.path.chmod(0o600)
        self.assertEqual(
            self.owner_config()["binaries"],
            ["ordivon-runtime-runner", "ordivon-runtime-pg"],
        )

    def test_release_budget_is_finite_positive_json_number_before_any_pg_effect(self) -> None:
        # Both native configuration loading and the importable dispatcher entry
        # must reject budgets that cannot give a meaningful bounded drain/probe.
        invalid = (None, True, False, "90", "nan", 0, -1, float("nan"),
                   float("inf"), -float("inf"), 10**400, [], {})
        for key in ("drainSeconds", "waitSeconds"):
            for value in invalid:
                with self.subTest(key=key, value=value):
                    self.config[key] = value
                    self.path.write_text(json.dumps(self.config), encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, key):
                        self.owner_config()
                    del self.config[key]
                    self.path.write_text(json.dumps(self.config), encoding="utf-8")
                    config = self.owner_config()
                    config[key] = value
                    with patch.object(dispatcher.operator, "pg_connection") as connect:
                        with self.assertRaisesRegex(RuntimeError, key):
                            dispatcher.sweep(config)
                        connect.assert_not_called()

    def test_release_budget_preserves_default_and_exact_site_values(self) -> None:
        row = {"principal": "pg-consumer", "client_request_id": "r1",
               "effect_id": "b" * 64, "commit_revision": "c" * 40,
               "candidate_manifest_digest": "sha256:" + "d" * 64,
               "expected_tool_count": 23}
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
            default = dispatcher.release_effect_to_args(self.owner_config(), row)
            self.assertEqual((default.drain_seconds, default.wait_seconds), (30., 60.))
            for drain, wait in ((90, 60), (0.25, 2.5), (600, 180)):
                self.config.update(drainSeconds=drain, waitSeconds=wait)
                self.path.write_text(json.dumps(self.config), encoding="utf-8")
                args = dispatcher.release_effect_to_args(self.owner_config(), row)
                self.assertEqual((args.drain_seconds, args.wait_seconds), (drain, wait))

    def test_programmatic_sweep_cannot_bypass_full_native_binary_set(self) -> None:
        # The native timer calls main(), but sweep() is also an importable
        # entry point. It must fail before even opening the PG connection.
        qualified = self.owner_config()
        qualified["binaries"] = ["ordivon-runtime-pg"]
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}), \
             patch.object(dispatcher.operator, "pg_connection") as connect:
            with self.assertRaisesRegex(RuntimeError, "complete native PG and Runner"):
                dispatcher.sweep(qualified)
            connect.assert_not_called()

    def test_prepare_projects_same_owner_selection_and_candidate_path_as_dispatch(self) -> None:
        import argparse
        import itertools
        row = {"principal": "pg-consumer", "client_request_id": "r1",
               "effect_id": "b" * 64, "commit_revision": "c" * 40,
               "candidate_manifest_digest": "sha256:" + "d" * 64,
               "expected_tool_count": 21}
        keys = ("includePgReclaimer", "includePgBuildcacheEvictor", "includePgCachePressure")
        attrs = ("include_pg_reclaimer", "include_pg_buildcache_evictor", "include_pg_cache_pressure")
        deploy = dispatcher.operator.DEPLOY
        for values in itertools.product((False, True), repeat=3):
            with self.subTest(values=values):
                self.config.update(zip(keys, values))
                self.path.write_text(json.dumps(self.config), encoding="utf-8")
                config = self.owner_config()
                args = argparse.Namespace(commit=row["commit_revision"], source_repo=None,
                    candidate_dir=None, candidate_manifest=None, binaries=None,
                    **dict.fromkeys(attrs, False))
                deploy["prepare_from_operator_config"](args, config)
                with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
                    effect = dispatcher.release_effect_to_args(config, row)
                self.assertEqual(args.source_repo, effect.source_repo)
                self.assertEqual(args.candidate_dir, effect.candidate_dir)
                self.assertEqual(args.candidate_manifest, effect.candidate_manifest)
                self.assertEqual(deploy["release_artifact_specs"](args),
                                 deploy["release_artifact_specs"](effect))
                self.assertEqual(tuple(getattr(args, k) for k in attrs), values)
        args = argparse.Namespace(commit=row["commit_revision"], source_repo=None,
            candidate_dir=self.root / "other", candidate_manifest=None, binaries=None,
            **dict.fromkeys(attrs, False))
        with self.assertRaisesRegex(RuntimeError, "manual"):
            deploy["prepare_from_operator_config"](args, config)

    def test_package_preparation_has_distinct_fixed_output_and_canonical_consumer(self) -> None:
        import argparse
        deploy = dispatcher.operator.DEPLOY
        config = self.owner_config()
        row = {"principal": "pg-consumer", "client_request_id": "package-1",
               "effect_id": "b" * 64, "commit_revision": "c" * 40,
               "candidate_manifest_digest": "sha256:" + "d" * 64,
               "expected_tool_count": 21}
        directory = deploy["pg_release_candidate_path"](config["sourceRepo"], row["commit_revision"])
        staged = directory / "prepared-manifest.json"
        def proposal(**overrides):
            return argparse.Namespace(**{**dict(commit=row["commit_revision"],
                source_repo=None, candidate_dir=None, candidate_manifest=None,
                binaries=None), **overrides})
        args = proposal(candidate_manifest=staged)
        deploy["prepare_from_operator_config"](args, config)
        self.assertEqual(args.candidate_manifest, staged)
        binding = proposal(prepared_manifest=staged, prepared_manifest_digest="sha256:" + "d"*64,
                           native_package=[("ordivon-runtime-pg-payload", "/old", "/new")])
        deploy["prepare_from_operator_config"](binding, config)
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
            effect = dispatcher.release_effect_to_args(config, row)
        self.assertEqual(binding.candidate_manifest, effect.candidate_manifest)
        self.assertEqual(binding.candidate_dir, args.candidate_dir)
        self.assertEqual(deploy["release_artifact_specs"](binding),
                         deploy["release_artifact_specs"](args))
        self.assertNotEqual(staged, effect.candidate_manifest)
        for invalid in (self.root / "foreign.json", directory / "manifest.json",
                        effect.candidate_manifest):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(RuntimeError, "manual manifest"):
                deploy["prepare_from_operator_config"](proposal(candidate_manifest=invalid), config)
        with self.assertRaisesRegex(RuntimeError, "manual manifest"):
            deploy["prepare_from_operator_config"](
                proposal(candidate_manifest=staged, prepared_manifest=staged), config)

    def test_optional_pg_reclaimer_contract_from_owner_config(self) -> None:
        # No implicit sidecar promotion: only the existing root-owned config
        # may opt in, and the PG operator must see this same value.
        self.assertNotIn("includePgReclaimer", self.config)
        self.assertFalse(self.owner_config().get("includePgReclaimer", False))
        for invalid in ("true", 1, None, {}, ["yes"]):
            with self.subTest(invalid=invalid):
                self.config["includePgReclaimer"] = invalid
                self.path.write_text(json.dumps(self.config), encoding="utf-8")
                self.path.chmod(0o600)
                with self.assertRaisesRegex(RuntimeError, "includePgReclaimer"):
                    self.owner_config()
        self.config["includePgReclaimer"] = True
        self.path.write_text(json.dumps(self.config), encoding="utf-8")
        self.path.chmod(0o600)
        config = self.owner_config()
        row = {
            "principal": "pg-consumer", "client_request_id": "r1",
            "effect_id": "b" * 64, "commit_revision": "c" * 40,
            "candidate_manifest_digest": "sha256:" + "d" * 64,
            "expected_tool_count": 21,
        }
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
            args = dispatcher.release_effect_to_args(config, row)
        self.assertTrue(args.include_pg_reclaimer)
        self.assertEqual(args.binaries, self.config["binaries"])
        self.config["includePgReclaimer"] = False
        self.path.write_text(json.dumps(self.config), encoding="utf-8")
        self.path.chmod(0o600)
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
            args = dispatcher.release_effect_to_args(self.owner_config(), row)
        self.assertFalse(args.include_pg_reclaimer)

    def test_optional_pg_buildcache_evictor_is_explicit_owner_config(self) -> None:
        row = {
            "principal": "pg-consumer", "client_request_id": "r1",
            "effect_id": "b" * 64, "commit_revision": "c" * 40,
            "candidate_manifest_digest": "sha256:" + "d" * 64,
            "expected_tool_count": 21,
        }
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
            args = dispatcher.release_effect_to_args(self.owner_config(), row)
            self.assertFalse(args.include_pg_buildcache_evictor)
            for invalid in ("true", 1, None):
                self.config["includePgBuildcacheEvictor"] = invalid
                self.path.write_text(json.dumps(self.config), encoding="utf-8")
                self.path.chmod(0o600)
                with self.assertRaisesRegex(RuntimeError, "includePgBuildcacheEvictor"):
                    self.owner_config()
            self.config["includePgBuildcacheEvictor"] = True
            self.path.write_text(json.dumps(self.config), encoding="utf-8")
            self.path.chmod(0o600)
            args = dispatcher.release_effect_to_args(self.owner_config(), row)
            self.assertTrue(args.include_pg_buildcache_evictor)
            self.assertFalse(args.include_pg_reclaimer)
            config = self.owner_config()
            config["includePgBuildcacheEvictor"] = "true"
            with patch.object(dispatcher.operator, "pg_connection") as connect:
                with self.assertRaisesRegex(RuntimeError, "includePgBuildcacheEvictor"):
                    dispatcher.sweep(config)
                connect.assert_not_called()

    def test_cache_pressure_profile_is_exact_owner_opt_in(self) -> None:
        row = {"principal": "pg-consumer", "client_request_id": "r1",
               "effect_id": "b" * 64, "commit_revision": "c" * 40,
               "candidate_manifest_digest": "sha256:" + "d" * 64,
               "expected_tool_count": 21}
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
            self.assertFalse(dispatcher.release_effect_to_args(self.owner_config(), row).include_pg_cache_pressure)
            for invalid in ("true", 1, None):
                self.config["includePgCachePressure"] = invalid
                self.path.write_text(json.dumps(self.config))
                with self.assertRaisesRegex(RuntimeError, "includePgCachePressure"):
                    self.owner_config()
            self.config["includePgCachePressure"] = True
            self.path.write_text(json.dumps(self.config))
            config = self.owner_config()
            self.assertTrue(dispatcher.release_effect_to_args(config, row).include_pg_cache_pressure)
            config["includePgCachePressure"] = "true"
            with patch.object(dispatcher.operator, "pg_connection") as connect:
                with self.assertRaisesRegex(RuntimeError, "includePgCachePressure"):
                    dispatcher.sweep(config)
                connect.assert_not_called()

    def test_imported_sweep_rejects_forged_reclaimer_flag_before_pg(self) -> None:
        config = self.owner_config()
        config["includePgReclaimer"] = "true"
        with (
            patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}),
            patch.object(dispatcher.operator, "pg_connection") as connect,
        ):
            with self.assertRaisesRegex(RuntimeError, "includePgReclaimer"):
                dispatcher.sweep(config)
            connect.assert_not_called()

    def test_committed_row_uses_only_operator_configured_paths(self) -> None:
        config=self.owner_config()
        row={
            "principal":"pg-consumer","client_request_id":"exact-consumer",
            "effect_id":"b"*64,"commit_revision":"c"*40,
            "candidate_manifest_digest":"sha256:"+"d"*64,"expected_tool_count":21,
        }
        with patch.dict(os.environ,{"ORDIVON_PG_RELEASE_OPERATOR_DSN":"operator-only"}):
            args=dispatcher.release_effect_to_args(config,row)
        self.assertEqual(args.service,"ordivon-runtime.service")
        self.assertEqual(args.candidate_dir,config["sourceRepo"]/"target"/
                         "ordivon-release-candidates"/("c"*40)/"release")
        self.assertEqual(args.pg_dsn,"operator-only")
        self.assertEqual(args.effect_id,"b"*64)
        row["commit_revision"]="../not-a-commit"
        with self.assertRaisesRegex(RuntimeError,"invalid release commit"):
            dispatcher.release_effect_to_args(config,row)

    def test_dispatch_rejects_invalid_duration_before_constructing_operator_args(self) -> None:
        config = self.owner_config()
        row = {
            "principal": "pg-consumer", "client_request_id": "duration-contract",
            "effect_id": "b" * 64, "commit_revision": "c" * 40,
            "candidate_manifest_digest": "sha256:" + "d" * 64,
            "expected_tool_count": 21,
        }
        for name in ("drainSeconds", "waitSeconds"):
            for value in (True, "60", None, 0, -1, float("nan"), float("inf")):
                with self.subTest(name=name, value=value), patch.dict(
                    os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}
                ), patch.object(dispatcher.operator, "pg_connection") as connect:
                    with self.assertRaisesRegex(RuntimeError, name + " must be a finite positive JSON number"):
                        dispatcher.release_effect_to_args({**config, name: value}, row)
                    connect.assert_not_called()
        with patch.dict(os.environ, {"ORDIVON_PG_RELEASE_OPERATOR_DSN": "operator-only"}):
            args = dispatcher.release_effect_to_args(
                {**config, "drainSeconds": 1860, "waitSeconds": 60.0}, row
            )
        self.assertEqual(args.drain_seconds, 1860)
        self.assertEqual(args.wait_seconds, 60.0)

    def test_sweep_empty_does_not_touch_systemd(self) -> None:
        config=self.owner_config()
        conn=MagicMock()
        conn.execute.return_value.fetchall.return_value=[]
        context=MagicMock()
        context.__enter__.return_value=conn
        with patch.dict(os.environ,{"ORDIVON_PG_RELEASE_OPERATOR_DSN":"operator-only"}),\
             patch.object(dispatcher.operator,"pg_connection",return_value=context),\
             patch.object(dispatcher.operator,"qualified_operator") as qualify,\
             patch.object(dispatcher.operator,"apply_release") as apply:
            with contextlib.redirect_stdout(io.StringIO()) as stream:
                self.assertEqual(dispatcher.sweep(config),0)
        record=json.loads(stream.getvalue())
        self.assertIs(type(record["pending"]),int)
        self.assertEqual(record, {"pending": 0, "effect": "none"})
        qualify.assert_called_once()
        apply.assert_not_called()

    def test_one_pending_effect_invokes_exact_qualified_operator(self) -> None:
        config=self.owner_config()
        row={
            "principal":"pg-consumer","client_request_id":"exact-001",
            "effect_id":"b"*64,"commit_revision":"c"*40,
            "candidate_manifest_digest":"sha256:"+"d"*64,"expected_tool_count":21,
        }
        conn=MagicMock()
        conn.execute.return_value.fetchall.return_value=[row]
        context=MagicMock()
        context.__enter__.return_value=conn
        with (
            patch.dict(os.environ,{"ORDIVON_PG_RELEASE_OPERATOR_DSN":"operator-only"}),
            patch.object(dispatcher.operator,"pg_connection",return_value=context),
            patch.object(dispatcher.operator,"qualified_operator") as qualify,
            patch.object(dispatcher.operator,"apply_release",
                return_value={"status":"deployed","pgTerminal":"succeeded"}) as apply,
        ):
            with contextlib.redirect_stdout(io.StringIO()) as stream:
                self.assertEqual(dispatcher.sweep(config),0)
        record=json.loads(stream.getvalue())
        self.assertIs(type(record["pending"]),int)
        self.assertEqual(record, {"pending": 1, "effectId": row["effect_id"],
                                  "status": "deployed", "pgTerminal": "succeeded"})
        qualify.assert_called_once()
        apply.assert_called_once()
        exact=apply.call_args.args[0]
        self.assertEqual(exact.effect_id,row["effect_id"])
        self.assertEqual(exact.client_request_id,"exact-001")
        self.assertEqual(exact.service,"ordivon-runtime.service")

    def test_sweep_ambiguous_multiple_effects_fails_without_dispatch(self) -> None:
        config=self.owner_config()
        conn=MagicMock()
        conn.execute.return_value.fetchall.return_value=[{"id":1},{"id":2}]
        context=MagicMock()
        context.__enter__.return_value=conn
        with patch.dict(os.environ,{"ORDIVON_PG_RELEASE_OPERATOR_DSN":"operator-only"}),\
             patch.object(dispatcher.operator,"pg_connection",return_value=context),\
             patch.object(dispatcher.operator,"qualified_operator"),\
             patch.object(dispatcher.operator,"apply_release") as apply:
            with contextlib.redirect_stdout(io.StringIO()) as stream:
                with self.assertRaises(dispatcher.AmbiguousPendingReleases) as observed:
                    dispatcher.sweep(config)
        self.assertEqual(observed.exception.pending_lower_bound, 2)
        conn.execute.return_value.fetchall.assert_called_once_with()
        self.assertEqual(stream.getvalue(), "")
        apply.assert_not_called()


if __name__=="__main__":
    unittest.main()
