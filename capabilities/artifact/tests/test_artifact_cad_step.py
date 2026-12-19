import importlib.util
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('cad',ROOT/'scripts/artifact_cad_step.py'); cad=importlib.util.module_from_spec(spec); spec.loader.exec_module(cad)
class ArtifactCadStepTests(unittest.TestCase):
 def test_positive_fixture(self):
  # Exercise the actual Artifact request boundary, not just the nested CAD report.
  with tempfile.TemporaryDirectory() as td:
   root=Path(td); subject=ROOT/'tests/fixtures/cad/block-through-hole.step'
   contract=ROOT/'tests/fixtures/cad/block-through-hole-contract.json'
   profile=ROOT/'artifact-delivery/shadow-v2/examples/design-3d-step-solid-r1-v2.json'
   def ref(path): return {'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
   request=root/'request.json'; result=root/'result.json'
   request.write_text(json.dumps({
    'schemaVersion':1,'kind':'artifact-verification-request','requestId':'cad-native-step-positive',
    'profile':{'id':'design-3d-step-solid-r1',**ref(profile)},
    'subject':ref(subject),'objectContract':ref(contract),'evidenceDirectory':str(root/'evidence'),
   }))
   proc=subprocess.run([sys.executable,'-B',str(ROOT/'scripts/artifact_verify.py'),
    str(request),'--output',str(result)],capture_output=True,text=True,timeout=90)
   self.assertTrue(result.is_file(),proc.stderr)
   r=json.loads(result.read_text())
   self.assertEqual('PASS',r['status'],r.get('failures')); self.assertEqual(0,proc.returncode)
   self.assertEqual('OBSERVED_POSTRUN_CONSISTENT',r['toolIdentityAssessment']['status'])
   native=r['verification']
   for key in ('occtReadback','freecadReadback'):
    self.assertEqual('PASS',native[key]['status'])
    self.assertEqual((1,7,15),(native[key]['solids'],native[key]['faces'],native[key]['edges']))
   for key, nested in (('freecad','command'),('occtInspector','binary')):
    record=native['tools'][key]; file_fact=record[nested]
    self.assertEqual(ref(Path(record['path'])),{'path':record['path'],'sha256':record['sha256']})
    self.assertEqual(Path(file_fact['path']).resolve(),Path(record['path']))
    self.assertEqual(file_fact['sha256'],record['sha256'])
 def test_truncated_step_fails_closed(self):
  with tempfile.TemporaryDirectory() as td:
   bad=Path(td)/'bad.step'; bad.write_bytes((ROOT/'tests/fixtures/cad/block-through-hole.step').read_bytes()[:1200]); r=cad.verify_step_solid(bad,ROOT/'tests/fixtures/cad/block-through-hole-contract.json',Path(td)/'e'); self.assertEqual('FAIL',r['status'])
 def test_malformed_nested_contract_fails_closed(self):
  with tempfile.TemporaryDirectory() as td:
   c=json.loads((ROOT/'tests/fixtures/cad/block-through-hole-contract.json').read_text()); del c['topology']['edges']; cp=Path(td)/'c.json'; cp.write_text(json.dumps(c)); r=cad.verify_step_solid(ROOT/'tests/fixtures/cad/block-through-hole.step',cp,Path(td)/'e'); self.assertEqual('FAIL',r['status']); self.assertTrue(any('topology.edges' in x for x in r['failures']))
 def test_contract_divergence_fails_after_read(self):
  with tempfile.TemporaryDirectory() as td:
   c=json.loads((ROOT/'tests/fixtures/cad/block-through-hole-contract.json').read_text()); c['bboxMm']['xmax']=41.0; cp=Path(td)/'c.json'; cp.write_text(json.dumps(c)); r=cad.verify_step_solid(ROOT/'tests/fixtures/cad/block-through-hole.step',cp,Path(td)/'e'); self.assertEqual('FAIL',r['status']); self.assertTrue(any('bbox xmax' in x for x in r['failures']))
if __name__=='__main__': unittest.main()
