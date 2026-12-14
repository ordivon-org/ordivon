from decimal import Inexact, localcontext

import pytest

from ordivon_capital.research import conditional_edge as edge
from ordivon_capital.research import joint_execution as joint

C = dict(symbol="ABCUSDT", side="LONG", pressureBps="2600", spreadBps="1")
W = dict(symbol="ABCUSDT", startMs=100000, endMs=110000, digest="b" * 64)
P = edge.DEFAULT | dict(minSamples=6, dropBest=1)
B = edge.assess(C, W, [], 110000, P)["bucket"]


def rows():
    result = []
    for i, t in enumerate([10, -2, 10, -2, 10, -2]):
        s = C | dict(startMs=100 * i, endMs=100 * i + 100, netBps=str(t), stressedBps=str(t))
        m = dict(
            state="FILLED",
            requested="2",
            filled="2",
            netUSDT=str(t + 1),
            makerFeeUSDT="0",
            exitFeeUSDT="0",
            adverseSelectionUSDT="0",
        )
        result.append(
            joint.Pair(
                atMs=s["endMs"],
                bucket=B,
                state="CLOSED",
                sample=s,
                passive=m,
                basisUSDT="10000",
                takerFillBps="10000",
            )
        )
    return result


def run(history, **kw):
    return joint.assess(C, W, history, 110000, P, joint.DEFAULT | kw)


def test_robust_upgrade_and_exact_tie():
    h = rows()
    r = run(h)
    assert r["route"] == "MAKER" and r["submissionAllowed"] is False
    assert r["makerFillBps"] == "10000" and r["pairedAdvantageBps"] == "1"
    assert run(h, minAdvantageBps=1)["route"] == "TAKER"
    assert run(h[::-1]) == r
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.traps[Inexact] = True
        assert run(h) == r
    for row in h:
        row["passive"]["exitFeeUSDT"] = "1"
    assert run(h)["route"] == "TAKER"


def test_unfilled_partial_unavailable_and_censored_are_distinct():
    h = rows()
    h[0]["passive"].update(state="NO_FILL", filled="0", netUSDT="0")
    assert run(h)["maker"]["count"] == 6
    assert run(h)["makerFillBps"] == "8333.333333333333"
    assert run(h)["maker"]["stressPenaltyBps"] == "0.166666666666"
    assert run(h)["route"] == "TAKER"
    h = rows()
    for row in h:
        row["passive"].update(state="PARTIAL", filled="0.5")
    assert run(h)["makerFillBps"] == "2500" and run(h)["route"] == "TAKER"
    assert run(h, minFillBps=2500)["route"] == "MAKER"
    h[0]["passive"] = dict(state="UNAVAILABLE")
    assert run(h, minFillBps=2500)["makerMissing"] == 1
    h[0].update(state="OPEN", sample=None)
    assert run(h)["unresolved"] == 1 and run(h)["state"] == "ABSTAIN"


def test_adverse_tail_and_missing_queue_fallback():
    h = rows()
    h[1]["passive"]["adverseSelectionUSDT"] = "2"
    assert run(h, maxAdverseBps=1)["adverseTailBps"] == "2"
    assert run(h, maxAdverseBps=1)["route"] == "TAKER"
    for row in h:
        row.update(passive=None, basisUSDT=None, takerFillBps=None)
    assert run(h)["route"] == "TAKER" and run(h)["makerMissing"] == 6
    assert run([])["state"] == "INSUFFICIENT"


def test_closed_embargo_and_non_overlapping_bucket():
    h = rows()
    assert run(h + [h[0] | dict(atMs=110001)]) == run(h)
    late = h[0] | dict(sample=h[0]["sample"] | dict(endMs=99001), atMs=99001)
    assert run(h + [late]) == run(h)
    other = h[0] | dict(bucket=B | dict(spreadIndex=9), state="OPEN", sample=None)
    assert run(h + [other]) == run(h)
    with pytest.raises(ValueError):
        run(h + h)
    with pytest.raises(ValueError):
        run([h[0] | dict(basisUSDT="0")])


@pytest.mark.parametrize(
    "patch",
    [
        dict(live=True),
        dict(minFillBps=0),
        dict(minFillBps=True),
        dict(missPenaltyBps=-1),
        dict(maxAdverseBps=1000001),
    ],
)
def test_invalid_policy(patch):
    with pytest.raises(ValueError):
        run([], **patch)


def test_no_entry_and_partial_ioc_are_costed_per_intent():
    h = rows()
    h[0].update(state="NO_ENTRY", takerFillBps="0", passive=None)
    h[0]["sample"].update(netBps="0", stressedBps="0")
    h[1].update(takerFillBps="5000")
    r = run(h)
    assert r["takerFillBps"] == "7500" and r["taker"]["count"] == 6
    assert r["taker"]["stressPenaltyBps"] == "0.25"
    assert r["makerMissing"] == 1 and r["route"] == "TAKER"
    assert run(h, minFillBps=7501)["route"] == "ABSTAIN"
    with pytest.raises(ValueError, match="INVALID_TAKER_FILL"):
        run([h[0] | dict(takerFillBps="1")])


def test_rare_strong_win_cannot_manufacture_paired_superiority():
    h = rows()
    for row in h:
        row["passive"]["netUSDT"] = row["sample"]["netBps"]
        row["sample"]["stressedBps"] = "-10"
    h[-1]["passive"]["netUSDT"] = "100"
    r = run(h)
    assert r["maker"]["state"] == "QUALIFIED"
    assert r["pairedAdvantageBps"] == "0"
    assert r["route"] == "ABSTAIN" and "NO_PAIRED_ADVANTAGE" in r["makerReasons"]


def test_maker_can_win_when_ioc_loses_and_stress_scales_with_intent():
    h = rows()
    for row in h:
        row["sample"].update(netBps="-5", stressedBps="-8")
        row.update(basisUSDT="20000")
        row["passive"]["adverseSelectionUSDT"] = "-4"
        row["passive"]["makerFeeUSDT"] = "0.5"
        row["passive"]["exitFeeUSDT"] = "0.5"
    r = run(h)
    assert r["maker"]["stressPenaltyBps"] == "0.5"
    assert r["maker"]["netMeanBps"] == "2.5" and r["adverseTailBps"] == "0"
    assert r["route"] == "MAKER" and r["taker"]["state"] == "ABSTAIN"


def test_filled_state_and_quantity_must_match():
    h = rows()
    h[0]["passive"]["filled"] = "1.999999999"
    with pytest.raises(ValueError, match="INVALID_PASSIVE_PAIR"):
        run(h)
