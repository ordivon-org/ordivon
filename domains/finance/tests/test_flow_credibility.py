from decimal import Decimal as D
from itertools import product

import pytest

from ordivon_capital.research.flow_credibility import DEFAULT, assess, verdict


def sample(i, net="2.5", stress="2", start=None, end=None):
    a = 1000 + i * 10000 if start is None else start
    return dict(
        startMs=a,
        endMs=end if end is not None else a + 100,
        netUSDT=net,
        stressedNetUSDT=stress,
        riskUSDT="1",
    )


def series():
    return [sample(i) if i % 4 != 3 else sample(i, "-0.4", "-0.5") for i in range(24)]


def test_empty_sparse_and_unknown_payoff_never_claim_asymmetry():
    for rows in ([], series()[:23], [sample(i) for i in range(60)]):
        report = assess(rows, 1)
        assert report["state"] == "INSUFFICIENT" and report["reasons"]
        assert report["submissionAllowed"] is False
    assert assess([], 1)["payoffRatio"] is None


def test_paper_only_and_multiplicity():
    report = assess(series(), 1)
    assert report == assess(series()[::-1], 1)
    assert report["state"] == "PAPER_ONLY" and not report["reasons"]
    assert report["submissionAllowed"] is False and len(report["folds"]) == 3
    assert D(report["maxDrawdownR"]) == D("0.5")
    assert D(report["payoffRatio"]) == D("6.25")
    assert D(report["excludingBestUSDT"]) == D("37.6")
    assert D(report["multiplicity"]["eLower"]) == 46656
    hard = assess(series(), 100)
    assert hard["state"] == "REJECTED" and hard["reasons"] == ["MULTIPLICITY_THRESHOLD"]
    assert hard["digest"] != report["digest"]


def test_connected_half_open_risk_and_embargo():
    rows = [
        sample(0, start=a, end=b)
        for a, b in [
            (1000, 3000),
            (5000, 8000),
            (2000, 6000),
            (8000, 9000),
            (100500, 101500),
            (101500, 102000),
            (102000, 103000),
            (200500, 201500),
            (400000, 401000),
        ]
    ]
    report = assess(rows, 1)
    assert report["groupCount"] == 7 and report["sampleCount"] == 9
    assert report["state"] == "INSUFFICIENT"
    fold = report["folds"][0]
    assert fold["trainCount"] == 2 and fold["purgedTrain"] == 1
    assert fold["testCount"] == 1 and fold["purgedTest"] == 1 and fold["embargoed"] == 1
    assert fold["testStartMs"] == 102000 and fold["testEndMs"] == 201000
    assert D(fold["testStressedUSDT"]) == 2


def test_dominant_winner_and_cost_failure():
    rows = [sample(i, "-1", "-1") for i in range(24)]
    rows[1] = sample(1, "50", "21")
    r = assess(rows, 1)
    assert r["state"] == "REJECTED"
    assert {
        "BEST_GROUP_DOMINANCE",
        "DRAWDOWN_LIMIT",
        "STRESS_NOT_POSITIVE",
        "UNSTABLE_FOLDS",
    } <= set(r["reasons"])
    assert D(r["netUSDT"]) > 0 and D(r["stressedNetUSDT"]) < 0
    assert D(r["maxDrawdownR"]) == 22


def test_exhaustive_decision():
    for bits in product((True, False), repeat=10):
        state, reasons = verdict(*bits)
        assert (state == "PAPER_ONLY") == all(bits)
        assert (state == "INSUFFICIENT") == (not all(bits[:3]))
        assert len(reasons) == bits.count(False)


@pytest.mark.parametrize(
    "patch",
    [
        dict(endMs=1000),
        dict(startMs=True),
        dict(riskUSDT="0"),
        dict(netUSDT="NaN"),
        dict(netUSDT="1"),
        dict(netUSDT=3.0),
        dict(extra=1),
        dict(stressedNetUSDT="-Infinity"),
    ],
)
def test_sample_contract(patch):
    with pytest.raises(ValueError):
        assess([sample(0) | patch], 1)


@pytest.mark.parametrize(
    "patch",
    [
        dict(minGroups=1),
        dict(alphaPpm=0),
        dict(minPayoff="0"),
        dict(maxDrawdownR="1e999"),
        dict(dropBest=True),
        dict(folds=1),
        dict(embargoMs=-1),
        dict(extra=True),
    ],
)
def test_policy_contract(patch):
    with pytest.raises(ValueError):
        assess([], 1, DEFAULT | patch)


def test_trial_count_and_no_fake_precision():
    for bad in [True, 0, -1, 1.5]:
        with pytest.raises(ValueError):
            assess([], bad)
    rows = series()
    rows[1] = sample(1, "10000", "10000")
    r = assess(rows, 1)
    assert D(r["multiplicity"]["eLower"]) == D("69984")
    assert r["multiplicity"]["assumptionsVerified"] is False


def test_report_is_json_native_and_repeated_views_do_not_gain_evidence():
    import json
    from decimal import localcontext

    rows = series()
    raw = assess(rows, 1)
    assert raw == json.loads(json.dumps(raw))
    with localcontext(prec=4):
        assert assess(rows, 1) == raw
    doubled = assess(rows + rows, 1)
    assert doubled["groupCount"] == raw["groupCount"]
    assert doubled["multiplicity"] == raw["multiplicity"]
    assert doubled["digest"] != raw["digest"]


def test_extreme_positive_equity_cannot_hide_small_drawdown_limit_breach():
    rows = series()
    rows[0] = sample(0, "999999999999999999", "999999999999999999") | dict(riskUSDT="1e-48")
    rows[1] = sample(1, "-1e-48", "-1e-48") | dict(riskUSDT="999999999999999999")
    rows[2] = sample(2, "-1", "-1")
    rows[3] = sample(3)
    report = assess(rows, 1, DEFAULT | dict(maxDrawdownR="1"))
    assert D(report["maxDrawdownR"]) > 1 and "DRAWDOWN_LIMIT" in report["reasons"]
