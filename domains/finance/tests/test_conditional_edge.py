import json
from decimal import Inexact, localcontext

import pytest

from ordivon_capital.research.conditional_edge import DEFAULT, assess, validate

C = dict(symbol="ABCUSDT", side="LONG", pressureBps="2600", spreadBps="1")
W = dict(symbol="ABCUSDT", startMs=100000, endMs=110000, digest="b" * 64)
P = DEFAULT | dict(minSamples=6, dropBest=1)


def rows(values):
    return [
        C | dict(startMs=100 * i + 1, endMs=100 * i + 101, netBps=str(x), stressedBps=str(x))
        for i, x in enumerate(values)
    ]


GOOD = rows([20, -1, 20, -1, 20, -1])


def run(s=GOOD, policy=P, c=C, w=W, cut=110000):
    return assess(c, w, s, cut, policy)


def test_unseen_future_does_not_change_any_claim():
    boundary = GOOD[-1] | dict(startMs=98000, endMs=99000)
    approved = run(GOOD[:-1] + [boundary])
    assert approved["count"] == 6 and approved["state"] == "QUALIFIED"
    late = boundary | dict(endMs=99001, netBps="1000")
    assert run(GOOD + [late]) == run(GOOD)
    assert run(GOOD + [late | dict(endMs=120000)]) == run(GOOD)
    with pytest.raises(ValueError):
        run(cut=109999)


def test_no_sample_no_signal():
    assert run([])["state"] == "INSUFFICIENT"
    assert run(GOOD[:-1])["state"] == "INSUFFICIENT"
    assert run(rows([4] * 10))["state"] == "INSUFFICIENT"
    assert run(rows([-2] * 10))["state"] == "ABSTAIN"


def test_conditional_bins_exclude_other_regimes():
    source = GOOD[-1] | dict(startMs=800, endMs=900)
    for x in (
        dict(side="SHORT", pressureBps="-2600"),
        dict(spreadBps="4"),
        dict(pressureBps="5000"),
    ):
        assert run(GOOD + [source | x]) == run(GOOD)
    assert run(GOOD + [source | dict(symbol="XYZUSDT")]) == run(GOOD)
    assert run(GOOD + [source])["count"] == 7
    assert run(GOOD, c=C | dict(pressureBps="2500"))["count"] == 6
    assert run(GOOD, c=C | dict(pressureBps="2499.999999999999999"))["count"] == 0
    assert run(GOOD[::-1]) == run()
    with pytest.raises(ValueError):
        run(GOOD + [GOOD[0]])
    with pytest.raises(ValueError):
        run(GOOD + [source | dict(startMs=600)])


def test_tail_concentration_and_recent_loss_veto():
    outlier = run(rows([-1, -1, -1, -1, -1, 300]))
    assert outlier["state"] == "ABSTAIN" and "BEST_DEPENDENCE" in outlier["reasons"]
    rolling = run(rows([20, 20, 20, -1, -1, -1]))
    assert rolling["state"] == "ABSTAIN" and "RECENT_LOSS" in rolling["reasons"]
    left = run(rows([100, 100, -31, 100, 100, 100]))
    assert left["state"] == "ABSTAIN" and "TAIL_LOSS" in left["reasons"]


def test_rare_wins_can_qualify_and_costs_cannot_be_ignored():
    sparse = rows([30, -2, -2, 30, -2, -2])
    assert run(sparse)["state"] == "QUALIFIED"
    assert run([r | dict(stressedBps="-4") for r in sparse])["state"] == "ABSTAIN"
    with pytest.raises(ValueError):
        run([GOOD[0] | dict(stressedBps="21")])
    assert run()["excludingBestBps"] == "7.4"
    assert run()["recentBps"] == run()["scoreBps"] == "6"
    assert run()["payoffRatio"] == "20"
    assert run()["submissionAllowed"] is False
    assert run()["digest"] != run(policy=P | dict(minSamples=5))["digest"]
    assert run()["digest"] != run(w=W | dict(digest="d" * 64))["digest"]
    with localcontext() as ctx:
        ctx.prec = 4
        ctx.traps[Inexact] = True
        assert run() == json.loads(json.dumps(run()))


def test_fractional_tail_mixes_at_boundary():
    sample = rows([-44, 100, 100, 100, 100, 100])
    out = run(sample, P | dict(tailMassBps=2000))
    assert out["state"] == "QUALIFIED"
    assert out["tailMeanBps"] == "-20"


@pytest.mark.parametrize(
    "change",
    [
        dict(minSamples=True),
        dict(minSamples=2),
        dict(dropBest=6),
        dict(embargoMs=-1),
        dict(spreadBinBps=0),
        dict(pressureBinBps=0),
        dict(maxTailLossBps=-1),
        dict(tailMassBps=0),
        dict(minPayoffBps=0),
        dict(minEdgeBps=-1),
        dict(live=True),
    ],
)
def test_invalid_policy(change):
    with pytest.raises(ValueError):
        validate(P | change)


@pytest.mark.parametrize(
    "change",
    [
        dict(symbol="abc?"),
        dict(pressureBps="-4"),
        dict(spreadBps="NaN"),
        dict(stressedBps="Infinity"),
        dict(netBps=0.1),
        dict(startMs=True),
        dict(side="SELL"),
        dict(extra=1),
    ],
)
def test_invalid_evidence(change):
    with pytest.raises(ValueError):
        run([GOOD[0] | change])


@pytest.mark.parametrize(
    "change",
    [dict(symbol="XXXUSDT"), dict(pressureBps="NaN"), dict(side=None), dict(reasons=["THIN_BOOK"])],
)
def test_invalid_candidate(change):
    with pytest.raises(ValueError):
        run(c=C | change)


def test_foreign_symbol_never_supplies_local_edge():
    other = [item | dict(symbol="XYZUSDT") for item in GOOD]
    assert run(other) == run([])
    assert run(other)["state"] == "INSUFFICIENT"
    assert run(other + GOOD) == run(GOOD)
