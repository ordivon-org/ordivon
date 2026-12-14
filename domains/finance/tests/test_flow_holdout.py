import pytest

from ordivon_capital.research import flow_holdout as h


def point(n):
    return dict(
        netUSDT=str(n),
        feesUSDT="1",
        fundingUSDT="-0.5",
        grossUSDT=str(n + 1.5),
        stressUSDT=str(n - 1),
    )


def sample(i, n, **extra):
    return (
        dict(
            ordinal=i,
            decisionMs=i * 100,
            throughMs=i * 100 - 10,
            startMs=i * 100 + 1,
            endMs=i * 100 + 20,
            availableMs=i * 100 + 32,
            action="OBSERVE",
            matched=True,
            choices={"FIXED": point(n) if n is not None else None},
        )
        | extra
    )


def test_no_cash_imputation_even_for_an_open_losing_position():
    rows = [sample(2, 5), sample(3, None), sample(4, -1)]
    report = h.assess(rows, 200, 500, 550, 3)
    assert report["state"] == "INCOMPLETE"
    assert report["methods"]["FIXED"]["completeNetUSDT"] is None
    assert report["methods"]["FIXED"]["observedNetUSDT"] == "4"
    assert report["methods"]["FIXED"]["maxDrawdownUSDT"] is None
    assert report["methods"]["FIXED"]["foldNetUSDT"] == ["5", None, "-1"]
    assert report["entered"] == 0 and not report["financialWrites"]


def test_known_at_cutoff_only_and_support_is_not_synthetic():
    rows = [sample(1, 99), sample(2, 4), sample(3, -7), sample(4, 3), sample(5, 99)]
    report = h.assess(rows, 200, 500, 550, 3)
    assert report["state"] == "COMPLETE" and report["observations"] == 3
    m = report["methods"]["FIXED"]
    assert m["completeNetUSDT"] == "0"
    assert m["maxDrawdownUSDT"] == "7"
    assert m["foldNetUSDT"] == ["4", "-7", "3"]
    assert m["stressUSDT"] == "-3"
    assert h.assess(rows, 200, 500, 499, 3)["state"] == "WAIT"
    rows[3]["availableMs"] = 551
    assert h.assess(rows, 200, 500, 550, 3)["state"] == "WAIT"
    rows[3].update(availableMs=550, matched=False)
    assert h.assess(rows, 200, 500, 550, 3)["state"] == "UNSUPPORTED"
    assert h.assess(rows, 600, 700, 710, 3)["state"] == "EMPTY"


@pytest.mark.parametrize(
    "bad",
    [
        dict(throughMs=201),
        dict(startMs=200),
        dict(availableMs=219),
        dict(ordinal=1),
        dict(choices={"FIXED": point(1) | dict(netUSDT="2")}),
        dict(choices={"FIXED": point(1) | dict(stressUSDT="2")}),
    ],
)
def test_impossible_timeline_or_unbalanced_cash_rejected(bad):
    with pytest.raises(ValueError):
        h.assess([sample(1, 2), sample(2, 1, **bad)], 100, 300, 500, 2)


def test_running_fold_never_counts_as_a_profit():
    partial = h.assess([sample(2, 9)], 200, 500, 235, 1)
    assert partial["state"] == "WAIT"
    assert partial["methods"]["FIXED"]["foldNetUSDT"] == [None]
    assert partial["methods"]["FIXED"]["positiveFolds"] == 0
    interim = h.assess([sample(2, 9), sample(3, -2)], 200, 500, 350, 3)
    assert interim["methods"]["FIXED"]["foldNetUSDT"] == ["9", None, None]


def test_empty_fold_blocks_aggregate_risk_and_profit():
    report = h.assess([sample(2, 9), sample(4, -1)], 200, 500, 550, 3)
    assert report["state"] == "INCOMPLETE"
    m = report["methods"]["FIXED"]
    assert m["observedNetUSDT"] == "8" and m["foldNetUSDT"] == ["9", None, "-1"]
    assert m["completeNetUSDT"] is None and m["maxDrawdownUSDT"] is None


def test_unmatched_entry_is_an_intent_without_supported_exposure():
    report = h.assess([sample(2, 9, matched=False, action="ENTER")], 200, 500, 550, 1)
    assert report["state"] == "UNSUPPORTED"
    assert report["entered"] == 0
    assert report["proposedEntries"] == 1
    assert report["methods"]["FIXED"]["priced"] == 0
