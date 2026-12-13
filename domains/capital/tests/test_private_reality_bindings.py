import json
import subprocess
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]

def test_binance_has_one_external_account_binding():
    x=json.loads((ROOT/'config/private_reality_policy.json').read_text())
    assert x['credentialBindings']['OKX']['role']=='observer'
    assert set(x['credentialBindings']['BINANCE']['products'])=={"SPOT","USDⓈ-M_FUTURES"}
    assert 'BINANCE_USDM' not in x['credentialBindings']
    assert x['credentialBindings']['OKX']['copyIntoRepository'] is False
    assert x['credentialBindings']['BINANCE']['copyIntoRepository'] is False
    assert x['privateAccountDataAllowed'] is False
    assert x['externalFinancialWritesAllowed'] is False

@pytest.mark.provider_qualification
def test_binding_checker_only_checks_paths_and_modes():
    p=subprocess.run([str(ROOT/'scripts/check-private-reality-credential-bindings')],cwd=ROOT,text=True,capture_output=True,check=True)
    assert 'secretBytesRead": false' in p.stdout
    assert 'binanceAccountBindingPresent": true' in p.stdout
