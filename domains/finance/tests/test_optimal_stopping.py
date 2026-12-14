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


def test_chronological_backup_rejects_same_batch_exercise_bias():
    rows = []
    for i in range(16):
        win = i % 8 < (5 if i < 8 else 4)
        p = path(i + 1, marks=(1, 2 if i < 8 else 10, 3), values=(1, 1, 4 if win else -1))
        p["points"][0]["stressedBps"] = "0.1"
        rows.append(p)
    m = s.fit(rows, KEY, GRID, 1100000, s.DEFAULT)
    # Cold history exits at 10s. For rows 13..16 the observed 10s cell
    # supported holding, followed by four negative outcomes (-3 utility).
    early = m["cells"]["5000/0"]
    assert early == dict(count=16, immediate="0.1", continuation="-0.75", hold=False)
    assert m["estimator"] == "PREQUENTIAL_V1"
    assert s.settle(m, path(20))["holdMs"] == GRID[0]


@pytest.mark.parametrize("late", [-1, 0, 1])
def test_backup_must_use_only_previously_published_labels(late):
    rows = [path(i, marks=(1, 2, 3), values=(1, 1, 4)) for i in range(1, 4)]
    target = path(4, marks=(11, 2, 3), values=(1, 1, -1))
    rows[0]["atMs"] = target["startMs"] + late
    policy = s.DEFAULT | dict(minTrain=3)
    m = s.fit([target, *reversed(rows)], KEY, GRID, 300000, policy)
    expected = "-3" if late < 0 else "0"
    assert m["cells"]["5000/1"]["continuation"] == expected
    assert m["cells"]["10000/0"]["count"] == 4


def test_backup_preserves_exit_before_unavailable_suffix():
    rows = [path(i, values=(1, 5, -9)) for i in range(1, 14)]
    current = path(14, marks=(11, 2, 3), values=(1, 3, -100))
    current["points"][-1] = None
    m = s.fit([*rows, current], KEY, GRID, 1000000, s.DEFAULT)
    assert m["censored"] == 1
    assert m["cells"]["5000/1"]["continuation"] == "2"
    assert m["cells"]["10000/0"]["count"] == 13


def test_old_frozen_cell_model_keeps_its_historical_receipts():
    from ordivon_capital.research.perp_experiment import digest

    m = trained()
    m.pop("estimator", None)
    m["digest"] = digest(m | dict(digest=""))
    r = s.settle(m, path(20))
    assert r["fitDigest"] == m["digest"] and r["holdMs"] == GRID[-1]


@pytest.mark.parametrize("lag", [-1, 0, 1])
def test_backup_freezes_at_original_embargo_cut_not_later_entry(lag):
    rows = [path(i, marks=(1, 2, 3), values=(1, 1, 4)) for i in range(1, 4)]
    cut = 220000
    rows[1]["atMs"] = cut + lag
    target = path(4, marks=(11, 2, 3), values=(1, 1, -1)) | dict(throughMs=cut)
    cfg = s.DEFAULT | dict(minTrain=3)
    m = s.fit([*rows, target], KEY, GRID, 300000, cfg)
    expected = "-3" if lag <= 0 else "0"
    assert m["cells"]["5000/1"]["continuation"] == expected
    with pytest.raises(ValueError, match="INVALID_STOP_HISTORY"):
        s.fit([target | dict(throughMs=target["startMs"])], KEY, GRID, 300000, cfg)


def test_prequential_cells_match_independent_historical_decisions():
    from fractions import Fraction as Q

    cfg = s.DEFAULT | dict(minTrain=3, minCell=2, marginBps=1)
    rows = [
        path(i, marks=(1, 2, 3), values=(1, 1 + i % 3, 9 if i % 4 else -1))
        | dict(throughMs=i * 60000 - (125000 if i % 3 == 0 else 10000))
        for i in range(1, 21)
    ]
    for i, p in enumerate(rows):
        p["atMs"] += (i % 5) * 20000
    total = Q(0)
    for p in rows:
        # Exercise at t2 versus t3 using the gain on the previously reported sample.
        seen = [r for r in rows if r["atMs"] <= p["throughMs"]]
        gain = sum(s._utility(r["points"][2], cfg) - s._utility(r["points"][1], cfg) for r in seen)
        hold = len(seen) >= 3 and gain > len(seen) * cfg["marginBps"]
        total += s._utility(p["points"][2 if hold else 1], cfg)
    model = s.fit(rows, KEY, GRID, 1500000, cfg)
    assert Q(model["cells"]["5000/0"]["continuation"]) == total / len(rows)


def test_new_receipts_reject_wrong_cut_or_conflicting_entry():
    m = trained()
    p = path(23)
    expected = s.settle(m, p)
    assert s.settle(m, p | dict(throughMs=m["throughMs"], entryState="ENTERED")) == expected
    with pytest.raises(ValueError, match="INVALID_STOP_BINDING"):
        s.settle(m, p | dict(throughMs=m["throughMs"] - 1))
    with pytest.raises(ValueError, match="STOP_ENTRY_MISMATCH"):
        s.settle(m, p | dict(entryState="NO_ENTRY"))
