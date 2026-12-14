from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('artifact_python_environment_test',ROOT/'scripts/artifact_python_environment.py');M=importlib.util.module_from_spec(SPEC);assert SPEC and SPEC.loader;SPEC.loader.exec_module(M)
WRAP_SPEC=importlib.util.spec_from_file_location('artifact_python_wrapper_test',ROOT/'scripts/artifact_python_wrapper.py');W=importlib.util.module_from_spec(WRAP_SPEC);assert WRAP_SPEC and WRAP_SPEC.loader;WRAP_SPEC.loader.exec_module(W)

class ArtifactDeliveryEnvironmentTests(unittest.TestCase):
    def test_uv_projection_emits_only_selected_package_versions_and_lock_hash(self):
        import subprocess
        import sys

        cli = subprocess.run(
            [sys.executable, "-B", "-m", "scripts.artifact_python_environment", "--emit-uv-projection"],
            cwd=ROOT, text=True, capture_output=True,
        )
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertEqual(json.loads(cli.stdout), M.load_lock())
        lock = M.load_lock()
        lock["pythonPackages"]["temporalio"] = "0.0.0"
        lock["uvProject"]["uvLockSha256"] = "sha256:" + "0" * 64
        old = json.dumps(lock, sort_keys=True)
        projected = M.project_uv_lock(lock, ROOT / lock["uvProject"]["path"])
        self.assertEqual(json.dumps(lock, sort_keys=True), old)
        self.assertEqual(projected, M.load_lock())

    def test_uv_projection_refuses_unreviewed_selection_or_pyproject_drift(self):
        lock = M.load_lock()
        project = ROOT / lock["uvProject"]["path"]
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            raw = (project / "uv.lock").read_text()
            (scratch / "pyproject.toml").write_bytes((project / "pyproject.toml").read_bytes())
            for package in ("new-dist", "JSONSCHEMA", "jsonschema_specs"):
                with self.subTest(package=package):
                    (scratch / "uv.lock").write_text(raw + '\n[[package]]\nname = "' + package
                        + '"\nversion = "1"\nsource = { registry = "https://pypi.org/simple" }\n')
                    with self.assertRaisesRegex(ValueError, "selection|ambiguous"):
                        M.project_uv_lock(lock, scratch)
            (scratch / "uv.lock").write_text(raw)
            (scratch / "pyproject.toml").write_text("[project]\nname='other'\n")
            with self.assertRaisesRegex(ValueError, "pyproject"):
                M.project_uv_lock(lock, scratch)

    def test_mise_tool_resolution_uses_selected_path_not_system_bin(self):
        # A GitHub runner may install mise outside /usr/bin. Do not bind to
        # the local machine's binary layout when selecting locked owner tools.
        with patch.object(M.shutil, 'which', return_value='/opt/toolchain/bin/mise') as which:
            with patch.object(M.subprocess, 'run') as execute:
                execute.return_value.returncode = 0
                execute.return_value.stdout = '/bin/sh\n'
                result = M.selected_owner_tool('uv', 'ARTIFACT_TEST_NONEXISTENT_OVERRIDE')
        which.assert_called_once_with('mise')
        self.assertEqual(result, Path('/bin/sh'))
        command = execute.call_args.args[0]
        self.assertEqual(command[0], '/opt/toolchain/bin/mise')
        self.assertEqual(command[1:], ['-C', str(ROOT), 'which', 'uv'])

    def test_rolling_interpreter_cannot_rebind_an_exact_generation(self):
        lock = M.load_lock()
        with patch.object(M, "run") as probe:
            probe.return_value.returncode = 0
            probe.return_value.stdout = json.dumps({
                "version": "3.15.99", "executable": str(M.selected_owner_tool("python", "ARTIFACT_PYTHON")),
            })
            with self.assertRaisesRegex(RuntimeError, "authority drifted"):
                M.python_status(lock)

    def test_mise_absence_fails_closed_without_spawning(self):
        with patch.object(M.shutil, 'which', return_value=None):
            with patch.object(M.subprocess, 'run') as execute:
                with self.assertRaisesRegex(RuntimeError, 'mise executable unavailable'):
                    M.selected_owner_tool('uv', 'ARTIFACT_TEST_NONEXISTENT_OVERRIDE')
                execute.assert_not_called()

    def test_apply_rejects_unprepared_source_before_mutation(self):
        with self.assertRaisesRegex(RuntimeError, "prepared protected immutable source"):
            M.apply()

    def test_lock_is_uv_owned_complete_python_package_closure(self):
        lock=json.loads((ROOT/'artifact-delivery/artifact-python-runtime-v1.lock.json').read_text())
        self.assertIn('lxml',lock['pythonPackages']);self.assertIn('temporalio',lock['pythonPackages'])
        self.assertIn('Pillow',lock['pythonPackages']);self.assertNotIn('vendoredEquipment',lock);self.assertNotIn('hostSystemPackages',lock);self.assertNotIn('hostFencedPackages',lock)
        self.assertEqual(lock['uvProject']['path'],'artifact-delivery/python-uv');self.assertTrue(lock['uvProject']['uvLockSha256'].startswith('sha256:'))
    def test_uv_lock_binds_every_accepted_distribution(self):
        lock = M.load_lock()
        root = ROOT / "artifact-delivery/python-uv"
        raw = (root / "uv.lock").read_bytes()
        delivery_rows = tomllib.loads(raw.decode())["package"]
        # This delivery lock has one virtual project root and one registry
        # record per normalized distribution name. Use uv for resolution.
        registry_rows = [row for row in delivery_rows if "registry" in row["source"]]
        self.assertEqual(len(delivery_rows) - len(registry_rows), 1)
        observed = {row["name"]: row["version"] for row in registry_rows}
        self.assertEqual(len(observed), len(registry_rows))
        expected = {name.lower().replace("_", "-"): version
                    for name, version in lock["pythonPackages"].items()}
        self.assertEqual(len(expected), len(lock["pythonPackages"]))
        self.assertEqual(expected, observed)
        self.assertEqual(lock["uvProject"]["uvLockSha256"], "sha256:" + hashlib.sha256(raw).hexdigest())
        self.assertEqual(lock["uvProject"]["pyprojectSha256"], "sha256:" + hashlib.sha256((root / "pyproject.toml").read_bytes()).hexdigest())
        runtime = tomllib.loads((root / "pyproject.toml").read_text())["project"]
        development = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        self.assertEqual(runtime["dependencies"], development["dependencies"])
        dev_rows = [row for row in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
                    if "registry" in row["source"]]
        dev_packages = {row["name"]: row for row in dev_rows}
        self.assertEqual(len(dev_packages), len(dev_rows))
        self.assertTrue(registry_rows)
        self.assertEqual({row["name"]: row for row in registry_rows},
                         {name: dev_packages[name] for name in observed})

    def test_environment_has_no_isolated_equipment_or_host_libxslt_authority(self):
        source=(ROOT/'scripts/artifact_python_environment.py').read_text();wrapper=(ROOT/'scripts/artifact_python_wrapper.py').read_text()
        self.assertNotIn('isolated-equipment',source);self.assertNotIn('pacman',source);self.assertNotIn('libxslt.so',source);self.assertIn("'--frozen','--offline'",source);self.assertIn('venvTreeDigest',wrapper)
    def test_artifact_worker_and_tools_share_one_artifact_python_carrier(self):
        stable=str(Path(M.load_lock()['stableRoot'])/'current/bin/python')
        consumers=[
            'scripts/artifact_agent_surface.py',
            'scripts/artifact_temporal_deploy.py',
            'systemd/ordivon-artifact-temporal-worker.service',
        ]
        for name in consumers:
            text=(ROOT/name).read_text()
            self.assertNotIn('.cache/artifact-delivery-venv',text,name)
            self.assertIn(stable,text,name)
        from scripts import artifact_delivery_toolchain_doctor as doctor
        with patch.dict(doctor.os.environ, {}, clear=True):
            self.assertEqual(doctor.runtime_paths()[0],stable)
        lock=M.load_lock()
        self.assertIn('temporalio',lock['pythonPackages'])
        self.assertIn('nexus-rpc',lock['pythonPackages'])
        self.assertIn('protobuf',lock['pythonPackages'])
        self.assertIn('types-protobuf',lock['pythonPackages'])
    def test_published_stable_python_is_wrapper_not_internal_venv_interpreter(self):
        lock=M.load_lock();self.assertNotIn('stablePython',lock)
        with tempfile.TemporaryDirectory() as tmp:
            stable=M.status(Path(tmp))['stablePython']
            self.assertEqual(Path(stable),Path(tmp)/'current/bin/python')
        wrapper=(ROOT/'scripts/artifact_python_wrapper.py').read_text();self.assertIn("'PYTHONDONTWRITEBYTECODE':'1'",wrapper)
    def test_materializer_and_wrapper_share_environment_tree_canonicalization(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'pkg').mkdir();(root/'pkg/data').write_bytes(b'bytes');(root/'python').symlink_to('/bin/sh')
            self.assertEqual(M.tree_digest(root),W.tree_digest(root));first=W.tree_digest(root);(root/'pkg/data').write_bytes(b'drift');self.assertNotEqual(first,W.tree_digest(root))
    def test_generation_spec_binds_uv_and_interpreter_identity(self):
        lock=M.load_lock();project={'project':'/x','pyprojectSha256':'sha256:p','uvLockSha256':'sha256:u'};python={'version':lock['pythonRuntime'],'requestedPath':'/toolchain/python','resolvedPath':'/toolchain/python3.15','sha256':'sha256:i'}
        spec=M.generation_spec(lock,project,python);self.assertEqual(spec['uvLockSha256'],'sha256:u');self.assertEqual(spec['pythonExecutableSha256'],'sha256:i');self.assertEqual(spec['pythonPackages'],lock['pythonPackages'])
    def test_read_only_tree_changes_mode_before_digest(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);f=root/'x';f.write_text('x');f.chmod(0o644);M.make_read_only(root);self.assertEqual(root.stat().st_mode & 0o777,0o555);self.assertEqual(f.stat().st_mode & 0o777,0o444)


    def test_generation_interpreter_is_pinned_and_survives_source_drift(self):
        # Local-main historical candidate b066c82: the published generation
        # must not depend on mutable external mise executable bytes.
        with tempfile.TemporaryDirectory(prefix="artifact-python-generation-") as temp:
            root = Path(temp)
            source = root / "external-mise-python"
            source.write_bytes(b"python-v1")
            source.chmod(0o755)
            venv = root / ".venv"
            (venv / "bin").mkdir(parents=True)
            (venv / "bin/python").symlink_to(source)
            (venv / "bin/python3").symlink_to("python")
            identity = {
                "resolvedPath": str(source.resolve()),
                "sha256": "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest(),
            }
            selected = M.pin_interpreter_in_venv(venv, identity)
            self.assertEqual(selected, venv / "bin/python")
            self.assertFalse(selected.is_symlink())
            self.assertEqual(selected.read_bytes(), b"python-v1")
            digest = M.tree_digest(venv)
            source.write_bytes(b"python-v2")
            self.assertEqual(selected.read_bytes(), b"python-v1")
            self.assertEqual(M.tree_digest(venv), digest)
            self.assertEqual((venv / "bin/python3").resolve(), selected.resolve())

    def test_generation_interpreter_rejects_wrong_source_hash(self):
        with tempfile.TemporaryDirectory(prefix="artifact-python-source-drift-") as temp:
            root = Path(temp)
            source = root / "source"
            source.write_bytes(b"tampered")
            venv = root / ".venv"
            (venv / "bin").mkdir(parents=True)
            target = venv / "bin/python"
            target.symlink_to(source)
            with self.assertRaisesRegex(RuntimeError, "interpreter.*drift"):
                M.pin_interpreter_in_venv(
                    venv, {"resolvedPath": str(source), "sha256": "sha256:" + "0" * 64}
                )
            self.assertTrue(target.is_symlink())

    def test_actual_artifact_wrapper_refuses_external_python_for_local_generation(self):
        # Black-box wrapper test: a marker alone cannot turn an external
        # interpreter symlink into generation-owned immutable executable bytes.
        import shutil
        import subprocess
        with tempfile.TemporaryDirectory(prefix="artifact-wrapper-placement-") as temp:
            generation = Path(temp) / "generation"
            (generation / "bin").mkdir(parents=True)
            (generation / ".venv/bin").mkdir(parents=True)
            wrapper = generation / "bin/python"
            shutil.copy2(ROOT / "scripts/artifact_python_wrapper.py", wrapper)
            wrapper.chmod(0o755)
            (generation / ".venv/bin/python").symlink_to("/bin/sh")
            binding = {
                "schemaVersion": 1,
                "kind": "artifact-python-generation-binding",
                "wrapperSha256": "sha256:" + M.sha(wrapper),
                "venvTreeDigest": W.tree_digest(generation / ".venv"),
                "pythonExecutableSha256": "sha256:" + M.sha(Path("/bin/sh").resolve()),
                "interpreterPlacement": "generation-local-executable-copy-v1",
            }
            (generation / "binding.json").write_text(json.dumps(binding))
            result = subprocess.run(
                [str(wrapper), "-c", "print(123)"],
                capture_output=True, text=True, timeout=10, check=False,
            )
            self.assertEqual(result.returncode, 126, result.stderr)
            self.assertIn("placement drift", result.stderr)


if __name__=='__main__':unittest.main()
