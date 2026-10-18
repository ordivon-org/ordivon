import json
import subprocess
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]

def test_owner_permissions_admit_scoped_private_reads_without_disbursements():
    x=json.loads((ROOT/'config/private_reality_policy.json').read_text())
    assert x['standing']=='OWNER_MANDATE_ACTIVE_VENUE_SCOPED'
    assert x['ownerCredentialUseMandate']=='AUTHORIZED_ACCOUNT_READ_AND_NON_DISBURSEMENT_TRADING'
    assert x['credentialPermissionStanding']=='FRESH_PROVIDER_VERIFICATION_PER_CAPTURE'
    assert x['privateAccountDataAdmission']=='VENUE_SCOPED_ADMITTED'
    assert x['privateAccountDataAllowed'] is True
    assert x['orderCapableCredentialsAllowed'] is True
    assert x['transferCredentialsAllowed'] is False
    assert not x['withdrawalCredentialsAllowed']
    assert not x['externalFinancialWritesAllowed']
    assert not x['secretDiscoveryAllowed']
    assert x['venues']['OKX']['requiredPermission']=='Read'
    assert x['venues']['OKX']['client']=='@okx_ai/okx-trade-cli'
    assert x['venues']['OKX']['runtime']=='Node.js official CLI 1.4.8'
    assert x['venues']['OKX']['permissionStanding']=='READ_ONLY_VERIFIED'
    assert x['venues']['OKX']['currentDataAdmission']=='READ_ONLY_ADMITTED'
    assert {'account positions --instType SWAP','swap orders','swap fills'} <= set(x['venues']['OKX']['requiredQueries'])
    assert x['venues']['OKX']['candidateReference']['standing']=='HISTORICAL_CANDIDATE_EVIDENCE_ONLY'
    assert set(x['venues']['OKX']['forbiddenPermissions'])=={'Withdraw','Transfer'}
    assert x['venues']['BINANCE']['requiredSecurityType']=='USER_DATA'
    assert not x['venues']['BINANCE']['tradePermissionRequired']
    assert x['venues']['BINANCE_USDM']['requiredSecurityType']=='USER_DATA'
    assert not x['venues']['BINANCE_USDM']['tradePermissionRequired']
    assert x['venues']['BINANCE_USDM']['permissionStanding']=='PROVIDER_READ_VERIFIED_20261017_RECHECK_EACH_CAPTURE'
    assert x['venues']['BINANCE_USDM']['currentDataAdmission']=='GET_ONLY_ADMITTED'
    assert x['venues']['BINANCE_USDM']['productEligibilityStanding']=='USDM_USER_DATA_READ_VERIFIED'
    assert x['venues']['BINANCE_USDM']['tradFiAgreementAutomationAllowed'] is False

@pytest.mark.provider_qualification
def test_preflight_uses_blank_credentials_and_no_secret_discovery():
    s=(ROOT/'scripts/check-private-reality-readonly-preflight').read_text()
    assert "api_key='',api_secret=''" in s
    forbidden=('os.environ','getenv(','env |','printenv','grep -R')
    assert all(x not in s for x in forbidden)
    p=subprocess.run([str(ROOT/'scripts/check-private-reality-readonly-preflight')],cwd=ROOT,text=True,capture_output=True,check=True)
    assert 'credentialsLoaded": false' in p.stdout
    assert 'networkCalled": false' in p.stdout
