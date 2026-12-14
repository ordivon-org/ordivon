import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location("artifact_registry_doctor", ROOT / "scripts/artifact_registry_doctor.py")
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MODULE)


class ArtifactRegistryDoctorTests(unittest.TestCase):
    def test_source_deployment_boundary_is_loopback_pinned_and_persistent(self) -> None:
        checks = MODULE.static_configuration_checks()
        self.assertTrue(checks)
        self.assertEqual({item["status"] for item in checks}, {"PASS"}, checks)
        self.assertEqual({item["name"] for item in checks}, {"source-zot-config-boundary", "source-quadlet-boundary"})


    def test_candidate_tracks_the_single_quadlet_pin_not_a_previous_release(self) -> None:
        import json
        from subprocess import CompletedProcess

        source = MODULE.SOURCE_QUADLET.read_text()
        original = next(line[6:] for line in source.splitlines() if line.startswith("Image="))
        repo = original.split("@")[0]
        candidate = repo + "@sha256:" + "a" * 64
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "candidate.container"
            path.write_text(source.replace(original, candidate))
            for observed, expected in ((candidate, "PASS"), (original, "FAIL")):
                def observe(args, **kw):
                    if args[:2] == ["podman", "inspect"]:
                        mounts = [
                            {"Source": str(MODULE.MATERIALIZED_CONFIG), "Destination": "/etc/zot/config.json", "RW": False},
                            {"Source": str(MODULE.STORAGE), "Destination": "/var/lib/zot", "RW": True},
                        ]
                        stdout = "|".join(map(json.dumps, (observed, "host", True, mounts)))
                    elif args[:3] == ["podman", "image", "inspect"]:
                        self.assertEqual(args[3], candidate)
                        stdout = observed.split("@")[1]
                    else:
                        stdout = ""
                    return CompletedProcess(args, 0, stdout, "")

                with patch.object(MODULE, "SOURCE_QUADLET", path), patch.object(MODULE, "MATERIALIZED_QUADLET", path), \
                     patch.object(MODULE, "run", observe), patch.object(MODULE, "http_json", return_value={}):
                    rows = MODULE.static_configuration_checks() + MODULE.runtime_checks(None, None)
                result = {r["name"]: r["status"] for r in rows}
                self.assertEqual(result["source-quadlet-boundary"], "PASS")
                self.assertEqual(result["podman-carrier-boundary"], expected)
                self.assertEqual(result["pinned-image-present"], expected)

    def test_invalid_source_cannot_become_image_authority(self) -> None:
        source = MODULE.SOURCE_QUADLET.read_text()
        original = next(line[6:] for line in source.splitlines() if line.startswith("Image="))
        for bad in (
            source.replace(original, original.split("@")[0] + ":latest"),
            source.replace("ghcr.io/project-zot/", "example.invalid/project-zot/"),
            source.replace("Image=", "# Image="),
            source.replace("Pull=never", "# Pull=never"),
            source.replace(original, original + "0"),
            source.replace(f"Image={original}\n", "").replace("[Container]", f"[DEFAULT]\nImage={original}\n[Container]"),
        ):
            with self.subTest(source=bad), TemporaryDirectory() as tmp:
                path = Path(tmp) / "candidate.container"
                path.write_text(bad)
                with patch.object(MODULE, "SOURCE_QUADLET", path):
                    result = {r["name"]: r["status"] for r in MODULE.static_configuration_checks()}
                self.assertEqual(result["source-quadlet-boundary"], "FAIL")


if __name__ == "__main__":
    unittest.main()
