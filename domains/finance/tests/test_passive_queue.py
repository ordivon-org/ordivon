from contextlib import closing
from decimal import localcontext

import pytest
from flow_market import DEPTH, MS, SYMBOL, TRADE, _event, prepare

from ordivon_capital.applications.finance_p0 import replay
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import passive_queue as queue
from ordivon_capital.research.opportunity_execution import plan

NOW = 1790000000000


def sample(root, quantity="31", side="LONG", change=None, expected="CLOSED"):
    prepare(root, NOW)
    buy = side == "LONG"
    spec = plan(
        "a" * 64,
        SYMBOL,
        side,
        "1",
        NOW + 1000,
        NOW + 3000,
        "101" if buy else "99",
        "99" if buy else "101",
        "1",
        100,
        "1",
        500,
    )
    with closing(tape.writer(root)) as db:
        for source, kind in (("public", DEPTH), ("market", TRADE)):
            rows = []
            for i in range(1, 34):
                row = _event(NOW + i * 100, 161 + i, kind)
                data = row[2]["data"]
                if kind == TRADE:
                    data.update(m=not buy)
                    if i == 14:
                        data.update(m=buy, p="100" if buy else "100.01", q=quantity)
                if change:
                    change(kind, i, row, data)
                rows.append(row)
            tape.commit(db, source, f"{source}-{NOW}", rows)
    evidence = replay(spec, root)
    assert evidence["state"] == expected, evidence["reasons"]
    return spec, evidence


@pytest.mark.parametrize(
    "quantity,state,fill,net",
    [
        ("30", "NO_FILL", "0", "0"),
        ("30.25", "PARTIAL", "0.25", "-0.0125"),
        ("31", "FILLED", "1", "-0.05"),
        ("70", "FILLED", "1", "-0.05"),
    ],
)
def test_excess_prints_only_and_exact_same_exit(tmp_path, quantity, state, fill, net):
    inputs = sample(tmp_path, quantity)
    result = queue.compare(tmp_path, *inputs)
    assert result["state"] == state, result
    assert (result["queueAhead"], result["aggressiveQuantity"]) == ("30", quantity)
    assert (result["filled"], result["netUSDT"]) == (fill, net)
    assert result["takerNetUSDT"] == "-0.110005"
    assert result["makerFeeUSDT"] == result["adverseSelectionUSDT"] == "0"
    assert result["mode"] == "PASSIVE_QUEUE_COUNTERFACTUAL"
    for key in ("submissionAllowed", "financialWrites", "fundingIncluded"):
        assert result[key] is False
    with localcontext(prec=3):
        assert result == queue.compare(tmp_path, *inputs)


def test_ask_queue_fee_and_extra_hidden_liquidity(tmp_path):
    inputs = sample(tmp_path, "11", "SHORT")
    baseline = queue.compare(tmp_path, *inputs)
    assert baseline["state"] == "FILLED"
    assert baseline["makerPrice"] == "100.01"
    assert baseline["netUSDT"] == "-0.050005"
    cost = queue.compare(tmp_path, *inputs, policy={"makerFee": "0.0001", "queueBps": 10000})
    assert cost["makerFeeUSDT"] == "0.010001"
    assert cost["deltaUSDT"] == "0.049999"
    assert cost["digest"] != baseline["digest"]
    padded = queue.compare(tmp_path, *inputs, policy={"makerFee": "0", "queueBps": 11000})
    assert padded["state"] == "NO_FILL"
    assert padded["queueAhead"] == "11"
    assert padded["digest"] != baseline["digest"]


@pytest.mark.parametrize(
    "case", ["wrongSide", "worse", "stale", "cancel", "atExit", "arrivalIncrease"]
)
def test_no_credit_for_cancel_or_touch_or_late_receipt(tmp_path, case):
    def change(kind, i, row, data):
        if kind == DEPTH:
            if case == "cancel" and i >= 11:
                data["b"][0][1] = "1"
            if case == "arrivalIncrease" and i == 11:
                data["b"][0][1] = "50"
        if kind == TRADE and i == 14:
            if case == "wrongSide":
                data["m"] = False
            if case == "worse":
                data["p"] = "100.01"
            if case == "cancel":
                data["q"] = "25"
            if case == "atExit":
                data["m"] = False
        if kind == TRADE and case == "atExit" and i == 30:
            data.update(p="100", q="100", m=True)
        if kind == TRADE and case == "stale" and 11 <= i <= 14:
            data["T"] = NOW + 1100 if i > 11 else NOW + 1080

    assert queue.compare(tmp_path, *sample(tmp_path, change=change))["state"] == "NO_FILL"


@pytest.mark.parametrize("case", ["epoch", "id", "future", "offgrid", "reversed", "causalDepth"])
def test_unknown_not_zero(tmp_path, case):
    def change(kind, i, row, data):
        if case == "epoch" and kind == TRADE and i == 15:
            row[2]["_epoch"] = "other"
        if case == "id" and kind == TRADE and i >= 15:
            data["a"] += 1
        if case == "future" and kind == TRADE and i == 15:
            data["T"] = NOW + 1501
        if case == "offgrid" and kind == TRADE and i == 15:
            data["q"] = "0.0005"
        if case == "reversed" and kind == TRADE and i == 15:
            data["T"] = NOW + 1350
        if case == "causalDepth" and kind == DEPTH and i == 15:
            data["T"] = NOW + 1501

    spec, e = sample(
        tmp_path, change=change, expected="INCOMPLETE" if case == "causalDepth" else "CLOSED"
    )
    if case == "causalDepth":
        assert e["reasons"] == ["EXIT_STALE_OR_FUTURE_EVENT"]
    result = queue.compare(tmp_path, spec, e)
    assert result["state"] == "UNAVAILABLE" and result["reasons"], result
    assert result["netUSDT"] is None and result["deltaUSDT"] is None


def test_reproof_and_adverse_selection(tmp_path):
    def change(kind, i, row, data):
        if kind == DEPTH and i >= 20:
            for level in data["a"] + data["b"]:
                level[0] = f"{float(level[0]) - 0.02:.2f}"

    spec, e = sample(tmp_path, change=change)
    result = queue.compare(tmp_path, spec, e)
    assert result["adverseSelectionUSDT"] == "0.02"
    assert result["grossUSDT"] == "-0.02"
    for wrong in [
        {"state": "OPEN"},
        {"tapeDigest": "f" * 64},
        {"netUSDT": "1"},
        {"contractDigest": "a" * 64},
    ]:
        assert queue.compare(tmp_path, spec, {**e, **wrong})["state"] == "UNAVAILABLE"


@pytest.mark.parametrize(
    "wrong",
    [
        {"queueBps": 9999},
        {"queueBps": True},
        {"makerFee": "nan"},
        {"makerFee": "-1"},
        {"makerFee": 0.01},
        {"submit": True},
    ],
)
def test_policy(wrong):
    with pytest.raises(ValueError):
        queue.validate({**queue.DEFAULT, **wrong})


def test_no_lookahead_repricing_when_best_crosses_on_arrival(tmp_path):
    def change(kind, i, row, data):
        if kind == DEPTH and i == 11:
            for level in data["a"] + data["b"]:
                level[0] = f"{float(level[0]) - 0.02:.2f}"

    result = queue.compare(tmp_path, *sample(tmp_path, change=change))
    assert (result["makerPrice"], result["state"]) == ("100", "NO_FILL")
    assert result["reasons"] == ["POST_ONLY_WOULD_CROSS"]


def test_marks_use_only_new_lots_at_each_fill(tmp_path):
    def change(kind, i, row, data):
        if kind == DEPTH and i >= 20:
            for level in data["a"] + data["b"]:
                level[0] = f"{float(level[0]) - 0.02:.2f}"
        if kind == TRADE and i in (22, 23):
            data.update(m=True, p="99.98", q="3")

    result = queue.compare(tmp_path, *sample(tmp_path, "30.25", change=change))
    assert result["filled"] == "1"
    assert result["adverseSelectionUSDT"] == "0.005"


def test_incomplete_passive_exit_cannot_claim_taker_settlement(tmp_path):
    def change(kind, i, row, data):
        if kind == DEPTH and i in (11, 31):
            levels = data["a"] if i == 11 else data["b"]
            for j, level in enumerate(levels):
                level[1] = "0.05" if i == 11 else "0.025"
                if i == 11 and j >= 10:
                    level[0] = f"102.{j}"

    spec, e = sample(tmp_path, change=change)
    assert e["entry"]["filled"] == "0.5"
    result = queue.compare(tmp_path, spec, e)
    assert result["state"] == "UNAVAILABLE"
    assert result["reasons"] == ["PASSIVE_EXIT_INCOMPLETE"]
    assert result["netUSDT"] is None


def test_non_json_numbers_and_missing_market_cut(tmp_path):
    spec, e = sample(tmp_path)
    bad = queue.compare(tmp_path, spec, {**e, "netUSDT": float("nan")})
    assert bad["state"] == "UNAVAILABLE" and len(bad["digest"]) == 64
    with closing(tape.writer(tmp_path)) as db:
        db.execute("DELETE FROM blocks WHERE source='market' AND last_ns>?", (NOW * MS,))
        db.commit()
    result = queue.compare(tmp_path, spec, e)
    assert result["state"] == "UNAVAILABLE"
    assert result["reasons"] == ["AGG_NOT_FLUSHED"]
