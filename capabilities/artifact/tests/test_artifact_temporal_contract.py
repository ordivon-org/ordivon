from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import tempfile
import tomllib
import unittest
from pathlib import Path

import pytest

from artifact_operations import operation_key, validate_public_trust_material_envelope
from artifact_operations.providers import DirectPythonOperationProvider

ROOT=Path(__file__).resolve().parents[1]; SUPPORT=ROOT/'scripts/artifact_temporal_support.py'
def load_support():
    spec=importlib.util.spec_from_file_location('artifact_temporal_support_test',SUPPORT);m=importlib.util.module_from_spec(spec);assert spec.loader is not None;spec.loader.exec_module(m);return m
class TemporalArtifactDeliveryContractTests(unittest.TestCase):
    def test_workflow_effect_boundary(self):
        path=ROOT/'scripts/artifact_temporal_workflow.py';text=path.read_text();tree=ast.parse(text);self.assertIn('@workflow.defn(name=ARTIFACT_WORKFLOW)',text);self.assertIn('@workflow.signal(name=TRUST_MATERIAL_SIGNAL)',text);self.assertIn('await workflow.wait_condition',text);self.assertIn('retry_policy=RECEIPT_FENCED_RETRY',text)
        for node in ast.walk(tree):
            if isinstance(node,ast.ClassDef) and node.name=='ArtifactWorkflow':
                seg=ast.get_source_segment(text,node) or ''
                for forbidden in ('subprocess.','Path(','open(','read_text(','write_text('):self.assertNotIn(forbidden,seg)
    def test_temporal_sdk_resolution_is_shared_by_both_environments(self):
        from importlib.metadata import version

        carrier = json.loads((ROOT / "artifact-delivery/artifact-python-runtime-v1.lock.json").read_text())
        expected = carrier["pythonPackages"]["temporalio"]
        for relative in ("uv.lock", "artifact-delivery/python-uv/uv.lock"):
            with self.subTest(environment=relative):
                lock = tomllib.loads((ROOT / relative).read_text())
                resolved = {row["name"]: row["version"] for row in lock["package"]}
                self.assertEqual(resolved["temporalio"], expected)
        self.assertEqual(version("temporalio"), expected)
    def test_receipt_replay_preserves_committed_state_and_detects_drift(self):
        m = load_support()
        with tempfile.TemporaryDirectory() as d:
            ex = m.ReceiptFencedArtifactExecutor(Path(d) / "state")
            req = ROOT / "artifact-delivery/examples/presentation-native-smoke-request-r1.json"
            value = {"operationId": "test/build/replay-drift", "request": {
                "path": str(req), "sha256": hashlib.sha256(req.read_bytes()).hexdigest()}}
            first = ex.build(value)
            directory = Path(first["operationDirectory"])
            def snapshot():
                return {p.relative_to(directory): p.read_bytes()
                        for p in directory.rglob("*") if p.is_file()}
            committed = snapshot()
            self.assertFalse(first["replayed"])
            second = ex.build(value)
            self.assertTrue(second["replayed"])
            self.assertEqual(first["roles"], second["roles"])
            self.assertEqual(committed, snapshot())
            artifact = Path(first["roles"]["artifact"]["path"])
            artifact.write_bytes(artifact.read_bytes() + b"drift")
            with self.assertRaisesRegex(RuntimeError, "committed operation output drift"):
                ex.build(value)

    def test_receipt_fence_rejects_operation_id_collision(self):
        m=load_support()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);ex=m.ReceiptFencedArtifactExecutor(root/'state');req=ROOT/'artifact-delivery/examples/presentation-native-smoke-request-r1.json';v={'operationId':'test/build/collision','request':{'path':str(req),'sha256':hashlib.sha256(req.read_bytes()).hexdigest()}};ex.build(v);copy=root/'different.json';copy.write_text(req.read_text().replace('presentation-native-smoke-r1','presentation-native-smoke-r2'));bad={'operationId':'test/build/collision','request':{'path':str(copy),'sha256':hashlib.sha256(copy.read_bytes()).hexdigest()}}
            with self.assertRaisesRegex(RuntimeError,'different immutable inputs'):ex.build(bad)
    def test_launcher_rejects_secret_before_temporal_signal(self):
        with self.assertRaisesRegex(ValueError,'unsupported fields'):
            validate_public_trust_material_envelope({'trustPolicy':{},'bundles':{},'signerIds':{},'privateKey':'forbidden'})
        good={'trustPolicy':{'path':'/tmp/policy.json','sha256':'a'*64},'bundles':{'structural':{'path':'/tmp/structural.sigstore.json','sha256':'b'*64}},'signerIds':{'structural':'release-signer'}}
        self.assertIs(validate_public_trust_material_envelope(good),good)

    def test_abandoned_operation_without_receipt_is_rebuilt(self):
        m=load_support()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);state=root/'state';ex=m.ReceiptFencedArtifactExecutor(state);req=ROOT/'artifact-delivery/examples/presentation-native-smoke-request-r1.json';oid='test/build/abandoned';key=operation_key('build',oid);abandoned=state/'operations'/'build'/key;abandoned.mkdir(parents=True);(abandoned/'partial.bin').write_bytes(b'partial');value={'operationId':oid,'request':{'path':str(req),'sha256':hashlib.sha256(req.read_bytes()).hexdigest()}};result=ex.build(value);self.assertFalse(result['replayed']);self.assertFalse((abandoned/'partial.bin').exists());self.assertTrue((abandoned/'activity-receipt.json').is_file())

    @pytest.mark.integration
    def test_package_activity_uses_oci_layout_and_receipt_fences_every_blob(self):
        m=load_support()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); ex=m.ReceiptFencedArtifactExecutor(root/'state'); provider=DirectPythonOperationProvider()
            profile=json.loads((ROOT/'artifact-delivery/examples/pdu-sdu-presentation-r1.json').read_text()); profile.pop('$schema',None); profile['id']='temporal-oci-package-test-r1'; profile.pop('companions',None)
            for gate in list(profile['gates']): profile['gates'][gate]=False
            for gate in ('profileSchema','structural','semantic'): profile['gates'][gate]=True
            profile_path=root/'profile.json'; profile_path.write_text(json.dumps(profile))
            pptx=root/'artifact.pptx'; built=provider.build_presentation_source(ROOT/'artifact-delivery/examples/presentation-native-smoke-source-r1.json',ROOT/'artifact-delivery/examples/pdu-sdu-presentation-r1.json',pptx); self.assertEqual(built['status'],'PASS')
            verify_dir=root/'verify'; verified=provider.execute_verify_stage(profile_path,pptx,verify_dir); self.assertTrue(verified['profileVerificationComplete'])
            report=root/'verify-stage.json'; report.write_text(json.dumps(verified,indent=2,sort_keys=True)+"\n")
            fact=lambda q:{'path':str(q),'sha256':hashlib.sha256(q.read_bytes()).hexdigest(),'name':q.name,'size':q.stat().st_size}
            value={'operationId':'test/package/oci','profile':fact(profile_path),'artifact':fact(pptx),'verifyReport':fact(report),'allowLocalUnsignedDevelopment':True}
            first=ex.package(value); second=ex.package(value)
            self.assertFalse(first['replayed']); self.assertTrue(second['replayed'])
            self.assertEqual(first['metadata']['trustStanding'],'LOCAL_UNSIGNED_DEVELOPMENT'); self.assertFalse(first['metadata']['releaseReady']); self.assertEqual(first['metadata']['referrerCount'],4)
            blob_roles=sorted(k for k in first['roles'] if k.startswith('ociBlob:')); self.assertTrue(blob_roles)
            self.assertIn('ociLayoutIndex',first['roles']); self.assertIn('ociLayoutMarker',first['roles'])
            package_root=Path(first['packageDirectory']).parent; self.assertFalse((package_root/'package-index.json').exists()); self.assertFalse((package_root/'release-manifest.json').exists())
            victim=Path(first['roles'][blob_roles[0]]['path']); victim.write_bytes(victim.read_bytes()+b'drift')
            with self.assertRaisesRegex(RuntimeError,'committed operation output drift'): ex.package(value)

    def test_deploy_sdk_gate_consumes_carrier_lock_not_historical_pin(self):
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location(
            'artifact_temporal_deploy_pin_consumer', ROOT / 'scripts/artifact_temporal_deploy.py'
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with patch.object(module, 'protected_revision', return_value=True), patch.object(module, 'active', return_value=True), patch.object(module, 'git', return_value=(ROOT / 'artifact-delivery/artifact-python-runtime-v1.lock.json').read_bytes()):
            with patch.object(module, 'temporal_sdk_version', return_value='0.0.0'):
                previous = module.plan('a' * 40)
                self.assertFalse(previous['temporalSdkPinned'])
                self.assertFalse(previous['applyEligible'])
            expected = json.loads((ROOT / 'artifact-delivery/artifact-python-runtime-v1.lock.json').read_text())['pythonPackages']['temporalio']
            with patch.object(module, 'temporal_sdk_version', return_value=expected):
                current = module.plan('a' * 40)
                self.assertTrue(current['temporalSdkPinned'])
                self.assertTrue(current['applyEligible'])

    def test_deploy_rejects_running_workflow_before_unit_mutation(self):
        from unittest.mock import patch
        module_spec=importlib.util.spec_from_file_location(
            'artifact_temporal_deploy_visibility',ROOT/'scripts/artifact_temporal_deploy.py')
        module=importlib.util.module_from_spec(module_spec);module_spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as scratch:
            root=Path(scratch);(root/'source-unit').write_text('known')
            with (
                patch.object(module,'plan',return_value={'applyEligible':True}),
                patch.object(module,'materialize',return_value=root),
                patch.object(module,'ensure_no_running_artifact_workflows',
                             side_effect=RuntimeError('active Artifact workflow')),
                patch.object(module,'STATE',root/'state'),
                patch.object(module,'SOURCE_UNIT',root/'source-unit'),
                patch.object(module,'SYSTEM_UNIT',root/'installed-unit'),
                patch.object(module.subprocess,'run') as systemctl,
            ):
                with self.assertRaisesRegex(RuntimeError,'active Artifact workflow'):
                    module.apply('a' * 40)
                systemctl.assert_not_called()
                self.assertFalse((root/'installed-unit').exists())
                self.assertFalse((root/'state').exists())

    def test_deploy_visibility_uses_real_workflow_symbol_and_fails_closed(self):
        from unittest.mock import patch
        module_spec=importlib.util.spec_from_file_location(
            'artifact_temporal_deploy_visibility_test',ROOT/'scripts/artifact_temporal_deploy.py')
        module=importlib.util.module_from_spec(module_spec);module_spec.loader.exec_module(module)
        with patch.object(module.subprocess,'run') as run:
            run.return_value=type('Result',(),{'returncode':0,'stdout':'0\n','stderr':''})()
            module.ensure_no_running_artifact_workflows()
            called=run.call_args.args[0]
            self.assertIn('from artifact_temporal_workflow import ARTIFACT_WORKFLOW',called[2])
            self.assertIn('sys.path.insert(0,sys.argv[4])',called[2])
            self.assertEqual(called[6],str(module.ROOT))
            self.assertIn('ExecutionStatus=',called[2])
            run.return_value.stdout='1\n'
            with self.assertRaisesRegex(RuntimeError,'running'):
                module.ensure_no_running_artifact_workflows()
            run.return_value.stdout='garbled'
            with self.assertRaises(RuntimeError):
                module.ensure_no_running_artifact_workflows()
            run.return_value.returncode=1
            with self.assertRaises(RuntimeError):
                module.ensure_no_running_artifact_workflows()

    def test_deployment_is_main_source_fenced_and_hardened(self):
        deploy=(ROOT/'scripts/artifact_temporal_deploy.py').read_text();unit=(ROOT/'systemd/ordivon-artifact-temporal-worker.service').read_text();self.assertIn("MAIN=Path('/root/projects/ordivon/capabilities/artifact')",deploy);self.assertIn("protected_revision(revision)",deploy);self.assertIn("WorkingDirectory=/root/projects/ordivon/capabilities/artifact",unit);self.assertIn("/root/projects/ordivon/capabilities/artifact/scripts/artifact_temporal_worker.py",unit);self.assertNotIn("/root/projects/ordivon-artifact-v2",unit);self.assertIn("if not current['applyEligible']",deploy);self.assertNotIn('artifact_python_probe',deploy);self.assertNotIn('--artifact-python',unit);self.assertIn("SERVER_UNIT='temporal.service'",deploy);self.assertIn('/root/.local/share/ordivon-workstation/artifact-python-v1/current/bin/python',deploy);self.assertIn('/root/.local/share/ordivon-workstation/artifact-python-v1/current/bin/python',unit);self.assertNotIn('temporal-agent-automation/.venv/bin/python',unit);self.assertIn('sys.path.insert(0, str(ROOT))',(ROOT/'scripts/artifact_temporal_launch.py').read_text());self.assertIn('ProtectSystem=strict',unit);self.assertIn('NoNewPrivileges=true',unit);self.assertIn('ReadWritePaths=/root/.local/state/ordivon-workstation/artifact-temporal',unit)

    def test_trust_material_rejects_secret_fields(self):
        m=load_support()
        with tempfile.TemporaryDirectory() as d:
            ex=m.ReceiptFencedArtifactExecutor(Path(d)/'state')
            with self.assertRaisesRegex(RuntimeError,'unsupported fields'):ex._validate_trust_material({'trustPolicy':{},'bundles':{},'signerIds':{},'privateKey':'forbidden'})
if __name__=='__main__':unittest.main()


def test_artifact_worker_service_fail_closed_for_carrier_integrity():
    """A reproducible carrier integrity refusal cannot create a restart storm."""
    unit = (ROOT / "systemd/ordivon-artifact-temporal-worker.service").read_text()
    assert "Restart=on-failure" in unit  # recover transient transport failures
    assert "RestartPreventExitStatus=126" in unit  # carrier bytes drift
    assert "StartLimitIntervalSec=5min" in unit
    assert "StartLimitBurst=6" in unit
    assert "RestartSec=2s" in unit

def test_launcher_duplicate_policy(tmp_path, monkeypatch, capsys):
    import asyncio
    import sys
    from unittest.mock import AsyncMock, Mock

    from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import artifact_temporal_launch as launcher
    from artifact_temporal_workflow import ARTIFACT_WORKFLOW, TRUST_MATERIAL_SIGNAL

    request = tmp_path / "request.json"
    request.write_text("{}")
    material = tmp_path / "material.json"
    envelope = {"trustPolicy": {"path": "fixture-policy", "sha256": "a" * 64}, "bundles": {}, "signerIds": {}}
    material.write_text(json.dumps(envelope))
    handle = Mock(id="fixture", first_execution_run_id="run", signal=AsyncMock())
    client = Mock(start_workflow=AsyncMock(return_value=handle), get_workflow_handle=Mock(return_value=handle))
    monkeypatch.setattr(launcher.Client, "connect", AsyncMock(return_value=client))

    monkeypatch.setattr(sys, "argv", ["launcher", "start", "--request", str(request), "--workflow-id", "fixture"])
    assert asyncio.run(launcher.main_async()) == 0
    client.start_workflow.assert_awaited_once_with(
        ARTIFACT_WORKFLOW,
        {"request": {"path": str(request), "sha256": hashlib.sha256(request.read_bytes()).hexdigest()},
         "allowLocalUnsignedDevelopment": False},
        id="fixture", task_queue="ordivon-artifact",
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
    )
    assert json.loads(capsys.readouterr().out)["status"] == "STARTED"

    monkeypatch.setattr(sys, "argv", ["launcher", "signal-trust", "--workflow-id", "fixture", "--trust-material", str(material)])
    assert asyncio.run(launcher.main_async()) == 0
    client.get_workflow_handle.assert_called_once_with("fixture")
    handle.signal.assert_awaited_once_with(TRUST_MATERIAL_SIGNAL, envelope)
    assert json.loads(capsys.readouterr().out)["status"] == "SIGNALLED"
