from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from artifact_core import contracts
from artifact_core.bindings import CapabilityBindingRegistry
from artifact_core.contracts import FileCommitment, sha256_file
from artifact_core.profiles import ProfileRegistry

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "artifact-delivery"


class ArtifactCoreRegistryTests(unittest.TestCase):
    def test_obsolete_operation_planner_is_not_an_independent_public_consumer(self) -> None:
        import artifact_core
        self.assertFalse(hasattr(artifact_core, "OperationPlanner"))
        self.assertFalse((ROOT / "artifact_core/operations.py").exists())
        self.assertTrue((ROOT / "scripts/artifact_verify.py").is_file())

    def test_bootstrap_tool_resolution_does_not_import_profile_dependencies(self) -> None:
        result = subprocess.run(
            [sys.executable, "-S", "-B", "-c",
             "import sys; from artifact_core import ProfileRegistry; "
             "from artifact_core.external_toolchain import selected_owner_tool; "
             "assert callable(selected_owner_tool); assert 'jsonschema' not in sys.modules"],
            cwd=ROOT, capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_file_commitment_binds_exact_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            subject = Path(d) / "subject.bin"
            subject.write_bytes(b"artifact-core-r1")
            commitment = FileCommitment.from_path(subject)
            self.assertEqual(commitment.path, subject.resolve())
            self.assertEqual(commitment.size, len(b"artifact-core-r1"))
            self.assertEqual(commitment.sha256, sha256_file(subject))
            commitment.verify()
            subject.write_bytes(b"artifact-core-r2")
            with self.assertRaisesRegex(RuntimeError, "SHA-256 drift"):
                commitment.verify()

    def test_size_and_digest_are_one_stream_observation_under_path_drift(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            subject = Path(d) / "subject.bin"
            original = b"first-stream"
            replacement = b"new-and-much-longer-path-content"
            actual_read = contracts._sha256_and_size

            def race(path: Path) -> tuple[str, int]:
                fact = actual_read(path)
                path.write_bytes(replacement)
                return fact

            for build in (
                lambda p: contracts.file_fact(p),
                lambda p: FileCommitment.from_path(p).as_dict(),
            ):
                subject.write_bytes(original)
                with mock.patch.object(contracts, "_sha256_and_size", side_effect=race):
                    fact = build(subject)
                self.assertEqual(fact["size"], len(original))
                actual_sha = fact.get("sha256", fact.get("digest", {}).get("sha256"))
                self.assertEqual(actual_sha, hashlib.sha256(original).hexdigest())
                self.assertEqual(subject.read_bytes(), replacement)

    def test_file_fact_verifiers_keep_direct_cli_without_pythonpath(self) -> None:
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        with tempfile.TemporaryDirectory() as directory:
            for family in ("audio", "dataset", "eda", "geospatial", "moving_image", "spice"):
                with self.subTest(family=family):
                    script = ROOT / "scripts" / f"artifact_{family}.py"
                    result = subprocess.run(
                        [sys.executable, "-B", str(script), "--help"],
                        cwd=directory,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("usage:", result.stdout.lower())

    def test_profile_registry_normalizes_v1_and_native_v2_to_one_shape(self) -> None:
        registry = ProfileRegistry(ART)
        production = registry.resolve("pdu-sdu-presentation-r1")
        shadow = registry.resolve("still-image-png-srgb-r1")
        self.assertEqual(production.profile_id, "pdu-sdu-presentation-r1")
        self.assertEqual(production.canonical["classification"]["family"], "presentation")
        self.assertEqual(production.source_kind, "production-v1-adapted")
        self.assertEqual(production.source_path.name, "pdu-sdu-presentation-r1.json")
        self.assertEqual(shadow.profile_id, "still-image-png-srgb-r1")
        self.assertEqual(shadow.canonical["classification"]["family"], "still-image")
        self.assertEqual(shadow.source_kind, "native-v2-shadow")
        self.assertEqual(shadow.source_path.name, "still-image-png-srgb-r1-v2.json")

    def test_capability_binding_registry_replaces_python_route_table(self) -> None:
        registry = CapabilityBindingRegistry(ART)
        binding = registry.resolve("audio-flac-pcm16-r1", "verify")
        self.assertEqual(binding.profile_id, "audio-flac-pcm16-r1")
        self.assertEqual(binding.operation, "verify")
        self.assertEqual(binding.capability_id, "artifact.audio.flac.verify")
        self.assertEqual(binding.entrypoint.module, "scripts/artifact_audio.py")
        self.assertEqual(binding.entrypoint.callable, "verify_flac")
        self.assertTrue(binding.object_contract_required)
        self.assertEqual(binding.standing, "LOCAL_LIVE_PROVEN")

    def test_binding_registry_is_data_driven_not_derived_from_artifact_verify_source(self) -> None:
        registry = CapabilityBindingRegistry(ART)
        ids = {item.profile_id for item in registry.list(operation="verify")}
        self.assertIn("audio-flac-pcm16-r1", ids)
        self.assertIn("design-3d-step-solid-r1", ids)
        self.assertEqual(registry.registry_path.name, "capability-bindings-v1.json")


if __name__ == "__main__":
    unittest.main()
