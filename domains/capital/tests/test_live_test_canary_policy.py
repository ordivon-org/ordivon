import json
from decimal import Decimal
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def test_nonmatching_canary_is_separate_from_real_order():
    x=json.loads((ROOT/'config/live_test_account_policy.json').read_text())
    assert x['canaryModes']['nonMatchingValidation']['authorized'] is True
    assert x['canaryModes']['nonMatchingValidation']['financialEffectExpected'] is False
    assert x['canaryModes']['realMatchingEngineOrder']['authorized'] is False
    assert x['canaryModes']['realMatchingEngineOrder']['requiresOwnerCapitalEnvelopeChange'] is True

def test_no_invented_automated_cap_remains_in_the_policy():
    x=json.loads((ROOT/'config/live_test_account_policy.json').read_text())
    assert 'maxTestNotionalQuote' not in x
    # Venue minima stay as recorded evidence, not as an admission threshold.
    for symbol in ('BTCUSDT','ETHUSDT'):
        assert Decimal(x['knownPublicConstraints']['BINANCE'][symbol]['minNotional']) > 0
    assert x['canaryModes']['realMatchingEngineOrder']['authorized'] is False
    assert x['orderSubmissionAllowed'] is False
