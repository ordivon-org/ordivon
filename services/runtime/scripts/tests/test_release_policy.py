from __future__ import annotations

import runpy
import sys
import tempfile
from pathlib import Path
import unittest
from runtime_test_git_fixtures import REPO


class ReleasePolicyTests(unittest.TestCase):
    def test_runtime_environment_update_transitions_release_authority_in_one_cas(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "runtime.env"
            old_source = root / "standalone-runtime"
            new_source = root / "ordivon" / "services" / "runtime"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n"
                "UNRELATED=value\n"
                f"ORDIVON_RELEASE_SOURCE_REPO={old_source}\n"
                "ORDIVON_RELEASE_REQUIRED_REF=origin/legacy\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            env_file.chmod(0o600)
            previous_policy = module["runtime_policy_state"](env_file)
            previous_authority = module["release_authority_state"](env_file)
            updated = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy={
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                },
                release_authority={
                    "schemaVersion": 1,
                    "sourceRepo": str(new_source),
                    "requiredRef": "origin/main",
                },
                expected_current_runtime_policy=previous_policy,
                expected_current_release_authority=previous_authority,
            )
            self.assertEqual(updated["runtimePolicy"]["maxRuntimeMs"], 86_400_000)
            self.assertEqual(updated["releaseAuthority"]["sourceRepo"], str(new_source))
            self.assertEqual(updated["releaseAuthority"]["requiredRef"], "origin/main")
            text = env_file.read_text(encoding="utf-8")
            self.assertIn(f"ORDIVON_RELEASE_SOURCE_REPO={new_source}\n", text)
            self.assertIn("ORDIVON_RELEASE_REQUIRED_REF=origin/main\n", text)
            self.assertIn("ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n", text)
            self.assertIn("UNRELATED=value\n", text)
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)

            with self.assertRaisesRegex(RuntimeError, "release authority changed before commit"):
                module["atomic_update_runtime_environment"](
                    env_file,
                    release_authority={
                        "schemaVersion": 1,
                        "sourceRepo": str(new_source),
                        "requiredRef": "origin/main",
                    },
                    expected_current_release_authority=previous_authority,
                )

            restored = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy=previous_policy,
                release_authority=previous_authority,
            )
            self.assertEqual(
                restored["releaseAuthority"]["sourceRepo"],
                str(old_source),
            )
            self.assertEqual(restored["releaseAuthority"]["requiredRef"], "origin/legacy")
            self.assertIsNone(restored["runtimePolicy"]["defaultRuntimeMs"])
            self.assertEqual(restored["runtimePolicy"]["maxRuntimeMs"], 3_600_000)

    def test_runtime_policy_update_owns_global_concurrency_and_preserves_legacy_receipts(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "UNRELATED=preserve\n"
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            previous = module["runtime_policy_state"](env_file)
            self.assertEqual(previous["globalMaxConcurrency"], 8)

            updated = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy={
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
                expected_current_runtime_policy=previous,
            )["runtimePolicy"]
            self.assertEqual(updated["globalMaxConcurrency"], 16)
            text = env_file.read_text(encoding="utf-8")
            self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n", text)
            self.assertIn("UNRELATED=preserve\n", text)

            legacy_candidate = {
                "schemaVersion": 1,
                "defaultRuntimeMs": 3_600_000,
                "maxRuntimeMs": 86_400_000,
            }
            module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy=legacy_candidate,
                expected_current_runtime_policy=legacy_candidate,
            )
            self.assertIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=16\n",
                env_file.read_text(encoding="utf-8"),
            )

            restored = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy=previous,
                expected_current_runtime_policy=updated,
            )["runtimePolicy"]
            self.assertEqual(restored["globalMaxConcurrency"], 8)
            restored_text = env_file.read_text(encoding="utf-8")
            self.assertIn("ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n", restored_text)
            self.assertIn("UNRELATED=preserve\n", restored_text)

            absent_env = Path(temporary) / "runtime-absent.env"
            absent_env.write_text(
                "ORDIVON_MAX_RUNTIME_MS=3600000\n"
                "UNRELATED=preserve\n",
                encoding="utf-8",
            )
            legacy_previous = module["runtime_policy_state"](absent_env)
            self.assertNotIn("globalMaxConcurrency", legacy_previous)
            explicit_previous = module["runtime_policy_state"](
                absent_env,
                track_optional_absence=True,
            )
            self.assertIn("globalMaxConcurrency", explicit_previous)
            self.assertIsNone(explicit_previous["globalMaxConcurrency"])

            absent_updated = module["atomic_update_runtime_environment"](
                absent_env,
                runtime_policy={
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                    "globalMaxConcurrency": 16,
                },
                expected_current_runtime_policy=explicit_previous,
            )["runtimePolicy"]
            self.assertEqual(absent_updated["globalMaxConcurrency"], 16)
            absent_restored = module["atomic_update_runtime_environment"](
                absent_env,
                runtime_policy=explicit_previous,
                expected_current_runtime_policy=absent_updated,
            )["runtimePolicy"]
            self.assertNotIn("globalMaxConcurrency", absent_restored)
            self.assertNotIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=",
                absent_env.read_text(encoding="utf-8"),
            )
            self.assertIn("UNRELATED=preserve\n", absent_env.read_text(encoding="utf-8"))

    def test_runtime_policy_transaction_preimage_matches_optional_candidate_ownership(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "runtime.env"
            env_file.write_text(
                "ORDIVON_DEFAULT_RUNTIME_MS=3600000\n"
                "ORDIVON_MAX_RUNTIME_MS=86400000\n"
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n"
                "UNRELATED=preserve\n",
                encoding="utf-8",
            )
            legacy_candidate = {
                "schemaVersion": 1,
                "defaultRuntimeMs": 3_600_000,
                "maxRuntimeMs": 86_400_000,
            }
            previous = module["runtime_policy_transaction_preimage"](
                env_file,
                legacy_candidate,
            )
            self.assertNotIn("globalMaxConcurrency", previous)

            module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy=legacy_candidate,
                expected_current_runtime_policy=previous,
            )
            self.assertIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=8\n",
                env_file.read_text(encoding="utf-8"),
            )

            env_file.write_text(
                env_file.read_text(encoding="utf-8").replace(
                    "ORDIVON_GLOBAL_MAX_CONCURRENCY=8",
                    "ORDIVON_GLOBAL_MAX_CONCURRENCY=12",
                ),
                encoding="utf-8",
            )
            restored = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy=previous,
                expected_current_runtime_policy=legacy_candidate,
            )["runtimePolicy"]
            self.assertEqual(restored["globalMaxConcurrency"], 12)
            self.assertIn(
                "ORDIVON_GLOBAL_MAX_CONCURRENCY=12\n",
                env_file.read_text(encoding="utf-8"),
            )
            self.assertIn("UNRELATED=preserve\n", env_file.read_text(encoding="utf-8"))

            owned_candidate = {
                **legacy_candidate,
                "globalMaxConcurrency": 16,
            }
            owned_previous = module["runtime_policy_transaction_preimage"](
                env_file,
                owned_candidate,
            )
            self.assertEqual(owned_previous["globalMaxConcurrency"], 12)

    def test_runtime_policy_update_preserves_unrelated_env_and_detects_policy_drift(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "runtime.env"
            env_file.write_text(
                "ORDIVON_BIND=127.0.0.1:1\n"
                "ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n"
                "UNRELATED=value\n"
                "ORDIVON_MAX_RUNTIME_MS=3600000\n",
                encoding="utf-8",
            )
            env_file.chmod(0o600)
            previous = module["runtime_policy_state"](env_file)
            updated = module["atomic_update_runtime_environment"](
                env_file,
                runtime_policy={
                    "schemaVersion": 1,
                    "defaultRuntimeMs": 3_600_000,
                    "maxRuntimeMs": 86_400_000,
                },
                expected_current_runtime_policy=previous,
            )["runtimePolicy"]
            self.assertEqual(updated["defaultRuntimeMs"], 3_600_000)
            self.assertEqual(updated["maxRuntimeMs"], 86_400_000)
            text = env_file.read_text(encoding="utf-8")
            self.assertIn("ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n", text)
            self.assertIn("UNRELATED=value\n", text)
            self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
            with self.assertRaisesRegex(RuntimeError, "changed before commit"):
                module["atomic_update_runtime_environment"](
                    env_file,
                    runtime_policy={
                        "schemaVersion": 1,
                        "defaultRuntimeMs": 3_600_000,
                        "maxRuntimeMs": 86_400_000,
                    },
                    expected_current_runtime_policy=previous,
                )
            restored = module["atomic_update_runtime_environment"](env_file, runtime_policy=previous)["runtimePolicy"]
            self.assertIsNone(restored["defaultRuntimeMs"])
            self.assertEqual(restored["maxRuntimeMs"], 3_600_000)
            restored_text = env_file.read_text(encoding="utf-8")
            self.assertNotIn("ORDIVON_DEFAULT_RUNTIME_MS=", restored_text)
            self.assertIn("ORDIVON_BEARER_TOKEN=secret-not-owned-by-release\n", restored_text)
            self.assertIn("UNRELATED=value\n", restored_text)


if __name__ == "__main__":
    unittest.main()
