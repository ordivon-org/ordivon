import json
import subprocess
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]

def test_observer_bindings_are_external_and_executor_is_excluded():
    x=json.loads((ROOT/'config/private_reality_policy.json').read_text())
    assert x['credentialBindings']['OKX']['role']=='observer'
    assert x['credentialBindings']['BINANCE']['role']=='observer'
    assert x['credentialBindings']['BINANCE_USDM']['role']=='observer'
    assert x['credentialBindings']['BINANCE_USDM']['permissionStanding']=='PROVIDER_READ_VERIFIED_20261017_RECHECK_EACH_CAPTURE'
    assert x['credentialBindings']['OKX']['copyIntoRepository'] is False
    assert x['credentialBindings']['BINANCE']['copyIntoRepository'] is False
    assert x['credentialBindings']['BINANCE']['executorBindingExplicitlyExcluded'].endswith('/binance/executor')
    assert x['privateAccountDataAllowed'] is True
    assert x['externalFinancialWritesAllowed'] is False

@pytest.mark.provider_qualification
def test_binding_checker_only_checks_paths_and_modes():
    p=subprocess.run([str(ROOT/'scripts/check-private-reality-credential-bindings')],cwd=ROOT,text=True,capture_output=True,check=True)
    assert 'secretBytesRead": false' in p.stdout
    assert 'binanceExecutorExcluded": true' in p.stdout


def test_usdm_runtime_credential_authority_is_currently_named_not_digest_input():
    policy=json.loads((ROOT/'config/private_reality_policy.json').read_text())
    venue=policy['venues']['BINANCE_USDM']
    provider=json.loads((ROOT/'config/binance_usdm_equity_perp_provider.json').read_text())
    truth=provider['privateReadOnlyTruth']
    assert venue['credentialCarrier'] == 'finance-binance-observer Runtime CredentialAuthority'
    assert truth['credentialCarrierPreferred'] == 'finance-binance-observer Runtime CredentialAuthority'
    assert 'expectedDigestStanding' not in venue
    assert 'expectedDigestStanding' not in truth
    assert truth['standing'] == 'CREDENTIAL_AUTHORITY_CONFIGURED_PROVIDER_GET_UNVERIFIED'
    assert 'current_all_algo_open_orders' in venue['requiredQueries']
    assert 'get_income_history' in truth['requiredMethods']
    source=(ROOT/'src/ordivon_capital/trading/binance_usdm_private_capture.py').read_text()
    assert '"credentialBinding": "CALLER_BOUND_OBSERVER_FILES"' in source
