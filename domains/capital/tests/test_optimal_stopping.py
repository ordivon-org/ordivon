import pytest

from ordivon_capital.research import optimal_stopping as s

GRID = [5000, 10000, 20000]
KEY = "BALANCED/LONG"


def path(n, marks=(2, 5, 10), values=(1, 4, 9), key=KEY):
    at = n * 60000
    return dict(
        key=key,
        startMs=at,
        endMs=at + 20000,
        atMs=at + 23000,
        symbol="SOLUSDT",
        riskUSDT="0.1",
        points=[
            dict(
                holdMs=h,
                markBps=str(m),
                netBps=str(v),
                stressedBps=str(v - 1),
                grossUSDT=str(v + 1),
                netUSDT=str(v),
                feesUSDT="1",
                fundingUSDT="0",
                stressUSDT=str(v - 1),
                state="CLOSED",
            )
            for m, v, h in zip(marks, values, GRID, strict=True)
        ],
    )


def trained():
    return s.fit([path(i) for i in range(1, 14)], KEY, GRID, 1000000, s.DEFAULT)


def test_decision_cannot_use_same_leg_fill_or_future_tape():
    policy = trained()
    assert policy["trained"]
    a = path(19)
    assert s.settle(policy, a)["holdMs"] == 20000
    a["points"][0]["netBps"] = "500"
    assert s.settle(policy, a)["holdMs"] == 20000
    a["points"][0]["markBps"] = "-50"
    a["points"][1] = None
    assert s.settle(policy, a)["holdMs"] == 5000
    a["points"][0] = None
    assert s.settle(policy, a)["state"] == "CENSORED"


def test_training_prefix_embargo_group_and_conditional_continuation():
    past = [path(i) for i in range(1, 14)]
    assert trained() == s.fit(
        past + [path(18), path(15, key="FLOW_SHOCK/SHORT")], KEY, GRID, 1000000, s.DEFAULT
    )
    with pytest.raises(ValueError):
        s.fit(past + past[:1], KEY, GRID, 1000000, s.DEFAULT)
    assert s.settle(trained(), path(20, (-5, 100, 100)))["holdMs"] == 5000
    with pytest.raises(ValueError):
        s.settle(trained(), path(6))


def test_bellman_backup_respects_downstream_exit():
    past = [path(i, (2, 3, 7), (3, 12, -100)) for i in range(1, 14)]
    model = s.fit(past, KEY, GRID, 1000000, s.DEFAULT)
    result = s.settle(model, path(20))
    assert result["holdMs"] == 10000
    assert [x["action"] for x in result["trace"]] == ["HOLD", "EXIT"]


def test_cold_start_and_unidentified_payoff_cannot_promote():
    fit = s.fit([], KEY, GRID, 1000, s.DEFAULT)
    assert not fit["trained"]
    assert not s.admit(True, True, True, True, False, True, True, True)
    assert s.settle(fit, path(20))["holdMs"] == 5000
    with pytest.raises(ValueError):
        s.validate(s.DEFAULT | dict(minTrain=True))


def test_stopped_paths_cannot_train_unreachable_suffix():
    def decision(suffix):
        rows = [path(n, (-31, 2, 2), (-31, suffix, suffix)) for n in range(1, 11)]
        rows.extend(path(n, (-29, 2, 2), (-29, -35, -50)) for n in (11, 12))
        fit = s.fit(rows, KEY, GRID, 1000000, s.DEFAULT)
        return s.settle(fit, path(20, (-29, 2, 2)))["holdMs"]

    assert decision(100) == decision(-100) == 5000
