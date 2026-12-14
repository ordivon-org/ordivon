from decimal import Decimal as D
from decimal import localcontext

import pytest

from ordivon_capital.research.flow_program import DEFAULT, evaluate, validate
from ordivon_capital.research.opportunity_execution import plan

PRODUCT = dict(
    symbol="ABCUSDT",
    eligible=True,
    productValid=True,
    reasons=[],
    takerFee="0.0005",
    tick="0.01",
    step="0.01",
    minNotionalUSDT="5",
    minQuantity="0.06",
)
WINDOW = dict(
    symbol="ABCUSDT",
    endMs=2000,
    frames=10,
    prints=5,
    bid="99.99",
    ask="100.01",
    spreadBps="2",
    changeBps="0",
    flow="0.8",
    imbalance="0.4",
    buyUSDT="900",
    sellUSDT="100",
    digest="a" * 64,
)


def run(product=None, window=None, **policy):
    row = PRODUCT | (product or {})
    return evaluate(row, WINDOW | (window or {}), DEFAULT | policy, row["takerFee"])


@pytest.mark.parametrize(
    "key,value",
    [
        ("flowWeightBps", True),
        ("flowWeightBps", 10001),
        ("unknown", 500),
        ("minPressureBps", 0),
        ("downsideBps", 0),
        ("minPayoffBps", 10000),
        ("maxSpreadBps", "1"),
        ("maxTicketUSDT", 0),
        ("iocBufferBps", 10000),
        ("minFlowUSDT", 0),
        ("upsideBps", -1),
        ("slippageBps", -1),
    ],
)
def test_invalid_policy(key, value):
    with pytest.raises(ValueError):
        validate(DEFAULT | {key: value})


@pytest.mark.parametrize(
    "patch",
    [
        dict(symbol="WRONGUSDT"),
        dict(bid="99.9999"),
        dict(bid="100.01"),
        dict(imbalance="1.1"),
        dict(buyUSDT="NaN"),
        dict(flow=0.8),
        dict(flow="0"),
        dict(sellUSDT="-1"),
        dict(prints=True),
        dict(frames=0),
    ],
)
def test_invalid_evidence(patch):
    with pytest.raises(ValueError):
        run(window=patch)


def test_no_extrapolation_across_fee_regimes():
    with pytest.raises(ValueError):
        evaluate(PRODUCT, WINDOW, DEFAULT, "0")


def test_reject_unavailable_or_illiquid():
    for rejected in [
        run(dict(eligible=False)),
        run(dict(productValid=False)),
        run(dict(reasons=["STALE_BBO"])),
        run(maxTicketUSDT=5),
        run(minFlowUSDT=1001),
        run(maxSpreadBps=1),
        run(minPressureBps=6601),
        run(window=dict(bid="99.90", ask="100.10", spreadBps="0")),
        run(upsideBps=30),
        run(slippageBps=100),
        run(window=dict(imbalance="-0.8"), flowWeightBps=5000),
    ]:
        assert rejected["side"] is None and rejected["reasons"] and rejected["score"] == "0"


def test_mirror_and_reprice():
    long = run()
    short = run(window=dict(imbalance="-0.4", flow="-0.8", buyUSDT="100", sellUSDT="900"))
    assert long["side"] == "LONG" and short["side"] == "SHORT"
    assert long["entryLimit"] == short["exitLimit"] == "100.27"
    assert long["exitLimit"] == short["entryLimit"] == "99.74"
    assert long["pressureBps"] == "6600" and short["pressureBps"] == "-6600"
    assert long["frictionBps"] == "14"
    assert D(long["riskUSDT"]) == D(".0156")
    assert long["scenarioPayoff"] == short["scenarioPayoff"]
    assert D(long["score"]) == D(short["score"]) > D(run(slippageBps=2)["score"]) > 0
    assert D(run(flowWeightBps=10000)["score"]) > D(long["score"])
    assert not long["reasons"] and not short["reasons"]
    for r in (long, short):
        plan(
            "b" * 64,
            r["symbol"],
            r["side"],
            r["quantity"],
            4000,
            8000,
            r["entryLimit"],
            r["exitLimit"],
            r["riskUSDT"],
            100,
            "0.5",
            2000,
        )
    with localcontext(prec=4):
        assert run() == long


def test_size_and_step_at_sell_limit():
    r = run(
        product=dict(minNotionalUSDT="6"),
        window=dict(imbalance="-0.4", flow="-0.8", buyUSDT="100", sellUSDT="900"),
    )
    assert r["quantity"] == "0.07"
    assert D(r["quantity"]) * D(r["entryLimit"]) >= 6
    assert not D(r["quantity"]) % D(PRODUCT["step"])


def test_edge_roundtrip_fees():
    assert run(product=dict(takerFee="0.00088"))["scenarioPayoff"] == "1.5"
    assert run(product=dict(takerFee="0.0008800000000001"))["side"] is None
    assert run(minPressureBps=6600)["side"] == "LONG"
    assert run(minPressureBps=6601)["side"] is None
    assert run(window=dict(imbalance="-0.8"), flowWeightBps=2000)["side"] == "SHORT"


def test_display_bounds_and_ambient_rounding_do_not_decide():
    from decimal import ROUND_UP, Inexact

    a = run()
    for k in ("score", "pressureBps", "frictionBps", "spreadBps", "scenarioPayoff"):
        assert D(a[k]).as_tuple().exponent >= -12
    with localcontext(prec=4, rounding=ROUND_UP) as ctx:
        ctx.traps[Inexact] = True
        assert run() == a
    r = run(product=dict(takerFee="0.000880000000000001"))
    assert r["scenarioPayoff"] == "1.5"
    assert "LOW_SCENARIO_PAYOFF" in r["reasons"]


@pytest.mark.parametrize("raw", ["", "abc", "1e9999999999999999999999", "inf", "NAN"])
def test_bad_decimal_is_a_typed_rejection(raw):
    with pytest.raises(ValueError, match="INVALID_FLOW_NUMBER"):
        run(window={"bid": raw})
