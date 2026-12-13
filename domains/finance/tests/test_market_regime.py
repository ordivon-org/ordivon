from contextlib import closing
from decimal import Decimal as D
from decimal import localcontext

import pytest
from flow_market import DEPTH, SYMBOL, TRADE, _event
from test_flow_program import PRODUCT
from test_flow_window import END, START

from ordivon_capital.markets import flow_window as fw
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import flow_program as fp


def observation(root, cents=(0, 0, 0, 0), size=10, flow=(1, 1, 1, 1), future=0, quiet=False):
    root.mkdir(parents=True, exist_ok=True)
    with closing(tape.writer(root)) as db:
        for source, kind in (("public", DEPTH), ("market", TRADE)):
            rows = []
            for i, offset in enumerate([0, 500, 1000, 1500, 2000]):
                if quiet and kind == TRADE and i == 3:
                    continue
                item = _event(START + offset, len(rows) + 1, kind)
                data = item[-1]["data"]
                if kind == DEPTH:
                    px = D("100") + D((*cents, future)[i]) / 100
                    depth = size if i >= 2 else 10
                    data.update(
                        b=[[str(px - D("0.01")), str(depth * 2)]],
                        a=[[str(px + D("0.01")), str(depth)]],
                    )
                else:
                    qty = (*flow, 1)[i]
                    data.update(p="100", q=str(abs(qty)), m=qty < 0)
                rows.append(item)
            tape.commit(db, source, source, rows)
    return fw.read(root, SYMBOL, END, 2, 600, as_of_ms=END + 1)


def classify(w, cut=END, **settings):
    from ordivon_capital.research import market_regime as reg

    c = fp.evaluate(PRODUCT | dict(symbol=SYMBOL), w, fp.DEFAULT, "0.0005")
    return reg.classify(c, w, cut, reg.DEFAULT | settings)


def test_same_endpoints_do_not_identify_price_path(tmp_path):
    x = observation(tmp_path / "flat")
    y = observation(tmp_path / "reverse", cents=(0, 4, 2, 0))
    assert x["changeBps"] == y["changeBps"] == "0"
    assert x["split"] != y["split"]
    assert classify(x)["key"] == "BALANCED"
    assert classify(y)["key"] == "REVERSAL"


@pytest.mark.parametrize(
    "params,key",
    [
        (dict(size=6), "LIQUIDITY_CONTRACTION"),
        (dict(cents=(0, 0, 4, 0)), "VOLATILITY_EXPANSION"),
        (dict(flow=(1, 1, 3, 3)), "FLOW_SHOCK"),
        (dict(flow=(-1, -1, -3, -3)), "FLOW_SHOCK"),
        (dict(cents=(0, 2, 4, 2)), "BALANCED"),
        (dict(cents=(0, -2, -2, 0)), "REVERSAL"),
    ],
)
def test_closed_conditions(tmp_path, params, key):
    obs = observation(tmp_path, **params)
    r = classify(obs)
    assert r["source"] == "SPLIT_WINDOW" and r["key"] == key
    with localcontext(prec=4):
        assert classify(obs) == r
    assert classify(obs, minHalfFrames=3)["source"] == "INSUFFICIENT"


def test_precedence_and_prefix(tmp_path):
    args = dict(size=3, flow=(1, 1, 5, 5), cents=(0, -3, 7, 1))
    x = observation(tmp_path / "a", **args)
    y = observation(tmp_path / "b", future=5000, **args)
    assert classify(x) == classify(y)
    path = x["split"]
    assert (path["earlyFrames"], path["lateFrames"]) == (2, 2)
    assert path["depthRetentionBps"] == "3000"
    assert (path["earlyMoveBps"], path["lateMoveBps"]) == ("-3", "4")
    assert (path["earlyVarianceBps2"], path["lateVarianceBps2"]) == ("9", "136")
    assert D(path["lateNetBps"]) * 12 == 100000
    assert D(path["lateShiftBps"]) * 12 == 80000
    out = classify(x)
    assert out["flags"] == [
        "LIQUIDITY_CONTRACTION",
        "REVERSAL",
        "VOLATILITY_EXPANSION",
        "FLOW_SHOCK",
    ]
    assert out["key"] == out["flags"][0]
    assert classify(x, maxDepthRetentionBps=2999)["key"] == "REVERSAL"
    with pytest.raises(ValueError, match="REGIME_NOT_CLOSED"):
        classify(x, END - 1)


def test_bridge_visibility_after_cut(tmp_path):
    x = observation(tmp_path, quiet=True)
    assert x["quietIntervals"] and x["observedMs"] == END + 1
    with pytest.raises(ValueError, match="REGIME_NOT_CLOSED"):
        classify(x, END)
    assert classify(x, END + 1)["source"] == "SPLIT_WINDOW"
    del x["observedMs"]
    assert classify(x, END)["source"] == "INSUFFICIENT"


def test_missing_is_not_balanced(tmp_path):
    from ordivon_capital.research import market_regime as reg

    x = observation(tmp_path)
    del x["split"]
    assert classify(x)["source"] == "SUMMARY_ONLY"
    assert classify(x)["key"] == "FLOW_SHOCK"
    w = dict(symbol=SYMBOL, startMs=START, endMs=END, digest="1" * 64)
    c = dict(symbol=SYMBOL, side="LONG", reasons=[])
    assert reg.classify(c, w, END)["key"] == "UNRESOLVED"
    assert reg.classify(c, w, END)["source"] == "INSUFFICIENT"
    for patch in (dict(side=None), dict(reasons=["EXCLUDED"]), dict(symbol="ABCUSDT")):
        with pytest.raises(ValueError):
            reg.classify(c | patch, w, END)
    for patch in (
        dict(minHalfFrames=True),
        dict(minLegBps=0),
        dict(minVarianceRatioBps=9000),
        dict(unknown=True),
    ):
        with pytest.raises(ValueError):
            classify(x, **patch)


def test_corrupt_measurements(tmp_path):
    w = observation(tmp_path)
    for patch in (
        dict(earlyFrames=True),
        dict(lateFrames=5),
        dict(earlyVarianceBps2="-1"),
        dict(lateShiftBps="10001"),
        dict(lateNetBps="NaN"),
    ):
        with pytest.raises(ValueError):
            classify(w | dict(split=w["split"] | patch))
