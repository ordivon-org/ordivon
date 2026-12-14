import pytest

from ordivon_capital.research import sequential_allocation as seq

A = seq.Arm(symbol="BTCUSDT", side="LONG", regime="CALM", qualified=False, scoreBps="0")
B = A | dict(symbol="ETHUSDT")


def seen(i, reward, arm=A):
    return seq.Observation(
        symbol=arm["symbol"], side=arm["side"], regime=arm["regime"], atMs=i, rewardBps=reward
    )


def test_only_one_slot_and_optimism_is_not_eligibility():
    assert seq.choose([A, B], [], 0)["index"] == 0
    win = [seen(1, "500")]
    cold = seq.choose([A, B], win, 1)
    assert cold["index"] == 0 and cold["mode"] == "EXPLOIT"
    assert (
        cold["arms"][0]["indexBps"]
        == seq.choose([A, B], [seen(1, "1e10")], 1)["arms"][0]["indexBps"]
    )
    losses = [seen(i, "-1") for i in range(3)]
    scarce = seq.choose([A, B], losses, 3)
    assert scarce["index"] == 1 and scarce["mode"] == "EXPLORE"
    assert not scarce["submissionAllowed"]
    # A better raw signal or exploratory reward cannot outrank a qualified arm.
    for arms in (
        [A | dict(scoreBps="1000"), B | dict(qualified=True)],
        [A | dict(qualified=True), B | dict(qualified=True, scoreBps="1e-16")],
    ):
        r = seq.choose(arms, [*win, seen(2, "1", B)], 2)
        assert r["index"] == 1 and r["mode"] == "QUALIFIED"
        assert not r["submissionAllowed"]


def test_prefix_maturity_missing_and_replay():
    rows = [seen(1, None), seen(2, "-1", B)]
    r = seq.choose([A, B], rows, 2)
    assert r["index"] == 1 and r["observations"] == 2
    assert r["arms"][0]["missing"] == 1
    assert r == seq.choose([A, B], [*reversed(rows), seen(3, "1e500")], 2)
    assert seq.choose([A, B], rows, 1) == seq.choose([A, B], rows[:1], 1)
    for key in (dict(side="SHORT"), dict(regime="SHOCK"), dict(symbol="DOGEUSDT")):
        a = seq.choose([A, B], [seen(1, "-100") | key], 1)
        assert a["arms"][0]["count"] == 0
        assert a["index"] == 0


def test_costly_incumbent_yields_slot_and_returns_after_good_evidence():
    arms = [A, B]
    rows = []
    for i in range(1, 32):
        result = seq.choose(arms, rows, i)
        which = result["index"]
        rows.append(seen(i, "2" if which else "-3", arms[which]))
    assert {row["symbol"] for row in rows} == {A["symbol"], B["symbol"]}
    assert sum(row["symbol"] == B["symbol"] for row in rows) > len(rows) // 2
    for i in range(32, 64):
        rows.append(seen(i, "9", A))
    assert seq.choose(arms, rows, 64)["index"] == 0


@pytest.mark.parametrize(
    "arms,rows,now",
    [
        ([], [], 1),
        ([A, A], [], 1),
        ([A], [seen(1, "0"), seen(1, "0")], 1),
        ([A], [seen(0, "NaN")], 1),
        ([A], [seen(0, False)], 1),
        ([A], [seen(False, "0")], 1),
        ([A | dict(qualified=1)], [], 1),
        ([A | dict(side="BUY")], [], 1),
        ([A], [], False),
        ([A | dict(submissionAllowed=True)], [], 1),
    ],
)
def test_ill_typed_or_duplicate(arms, rows, now):
    with pytest.raises(ValueError):
        seq.choose(arms, rows, now)


@pytest.mark.parametrize(
    "change",
    [
        dict(clipBps=True),
        dict(priorCount=0),
        dict(explorationBps=-1),
        dict(missingPenaltyBps=0),
        dict(allowPromotion=True),
    ],
)
def test_policy_contract(change):
    with pytest.raises(ValueError, match="INVALID_ALLOCATION_POLICY"):
        seq.choose([A], [], 0, seq.DEFAULT | change)


def test_configurable_exploration_and_exact_qualified_tie_break():
    history = [seen(1, "1")]
    assert seq.choose([A, B], history, 1)["index"] == 1
    exploit = seq.choose([A, B], history, 1, seq.DEFAULT | dict(explorationBps=0))
    assert exploit["index"] == 0 and exploit["mode"] == "EXPLOIT"
    assert all(a["bonusBps"] == "0" for a in exploit["arms"])
    qualified = [arm | dict(qualified=True) for arm in [A, B]]
    assert seq.choose(qualified, history, 1)["index"] == 0
    tied = [seen(1, "-1"), seen(2, "-1", B)]
    assert seq.choose([B, A], tied, 2)["index"] == 0


def test_nonqualifying_cold_incumbents_do_not_starve_others_at_default_budget():
    arms = [A | dict(symbol=f"X{i}USDT") for i in range(12)]
    for reward in ("-18", None, "0"):
        rows = [seen(i, reward, arms[0]) for i in range(12)]
        for i in range(1, len(arms)):
            r = seq.choose(arms, rows, len(rows))
            assert r["index"] == i and r["mode"] == "EXPLORE"
            rows.append(seen(len(rows), reward, arms[i]))


def test_shadow_ranking_before_display_rounding_and_three_arm_priority():
    c = A | dict(symbol="SOLUSDT")
    rows = [seen(1, "0"), seen(2, "1e-16", B), seen(3, "-1", c)]
    r = seq.choose([A, B, c], rows, 3)
    assert r["arms"][1]["indexBps"] == r["arms"][0]["indexBps"]
    assert r["index"] == 1
    selected = seq.choose([A, B, c | dict(qualified=True)], rows, 3)
    assert selected["index"] == 2 and selected["mode"] == "QUALIFIED"


@pytest.mark.parametrize("reward", [None, "1"])
def test_claimed_eligibility_cannot_override_empty_or_missing_arm(reward):
    arms = [A | dict(qualified=True), B | dict(qualified=True, scoreBps="999")]
    x = seq.choose(arms, [seen(1, "1"), seen(2, reward, B)], 1 if reward else 2)
    assert x["index"] == 0 and x["mode"] == "QUALIFIED"
    assert not x["arms"][1]["qualified"]


def test_equal_qualified_scores_use_own_cost_adjusted_history_before_order():
    arms = [a | dict(qualified=True) for a in (A, B)]
    rows = [seen(1, "1"), seen(2, "1.0000000000000001", B)]
    x = seq.choose(arms, rows, 2)
    assert x["index"] == 1
