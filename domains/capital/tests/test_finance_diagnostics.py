import json
from decimal import Decimal as D
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

from ordivon_capital.governance import session_clock
from ordivon_capital.trading.usdm_protocol import Intent, check_rules

spec = spec_from_file_location(
    "finance_diagnostics", Path(__file__).resolve().parents[1] / "tools/finance_diagnostics.py"
)
diag = module_from_spec(spec)
spec.loader.exec_module(diag)

Q = "QQQUSDT"


def instrument():
    return dict(
        symbol=Q,
        baseAsset="QQQ",
        contractType="TRADIFI_PERPETUAL",
        status="TRADING",
        underlyingType="EQUITY",
        quoteAsset="USDT",
        marginAsset="USDT",
        timeInForce=["IOC"],
        orderTypes=["LIMIT"],
        filters=[
            dict(filterType=k, minQty="0.01", maxQty="5", stepSize="0.01")
            for k in ("LOT_SIZE", "MARKET_LOT_SIZE")
        ]
        + [
            dict(filterType="PRICE_FILTER", minPrice="0.01", maxPrice="900", tickSize="0.01"),
            dict(filterType="MIN_NOTIONAL", notional="5"),
        ],
    )


@pytest.mark.parametrize(
    "side,leg,limit,levels",
    [("BUY", "LONG", "101", ["100", "101", "102"]), ("SELL", "SHORT", "99", ["100", "99", "98"])],
)
def test_ioc_cannot_cross_limit_or_invent_depth(side, leg, limit, levels):
    order = Intent(Q, "fixture", side, leg, "0.06", limit)
    sample = diag.walk(order, [[p, "0.02"] for p in levels], "0.001")
    assert sample["estimatedQuantity"] == "0.04" and sample["unfilledAtObservedDepth"] == "0.02"
    assert D(sample["estimatedFeeUSDT"]) == sum(D(p) for p in levels[:2]) * D("0.00002")
    assert D(sample["slippageBps"]) == 50


def test_opening_floor_and_reductions_share_live_rules():
    record = diag.normalized(instrument())
    with pytest.raises(ValueError, match="below venue"):
        check_rules(Intent(Q, "open", "BUY", "LONG", "0.01", "100"), record)
    check_rules(Intent(Q, "close", "SELL", "LONG", "0.01", "100"), record)
    with pytest.raises(ValueError, match="invalid quantity"):
        check_rules(Intent(Q, "close", "SELL", "LONG", "0.015", "100"), record)


def test_strategy_never_opens_through_opposite_position(monkeypatch):
    now = 1800000010000
    bar = diag.latest_complete_close(now)
    monkeypatch.setattr(diag.time, "time_ns", lambda: now * 1000000)
    monkeypatch.setattr(
        diag,
        "market",
        lambda s: (
            instrument(),
            {"markPrice": "600"},
            None,
            diag.Book(now, "600", "600.01", "1", "1"),
        ),
    )
    pos = {Q + ":SHORT": "0.01"}
    v = diag.strategy_intent(Q, pos, bar, 2)
    assert (
        v["intent"]["side"] == "BUY"
        and v["intent"]["leg"] == "SHORT"
        and v["intent"]["quantity"] == "0.01"
    )
    assert diag.strategy_intent(Q, {}, bar, 0)["state"] == "AT_TARGET"
    assert diag.strategy_intent(Q, {}, bar - 3600000, 2)["state"] == "BLOCKED"
    assert diag.strategy_intent(Q, {**pos, Q + ":LONG": "0.01"}, bar, 0)["state"] == "BLOCKED"


def test_clock_reserves_next_read_and_reconciliation(monkeypatch):
    clock = session_clock.SessionClock()
    samples = [session_clock.Sample(k, 10000, 10100, 10050) for k in ("spot", "usdm")]
    monkeypatch.setattr(
        session_clock, "measure", lambda: session_clock.qualify(samples, 10100, True)
    )
    monkeypatch.setattr(session_clock, "now", lambda: 10100)
    assert clock.refresh()
    clock.mono -= 31_000_000_000
    monkeypatch.setattr(session_clock, "now", lambda: 41100)
    assert clock.valid() and not clock.valid(reserve_ms=30000)


def test_content_bound_snapshot_and_signed_hedge(monkeypatch, tmp_path):
    monkeypatch.setattr(diag, "STORE", tmp_path)
    rows = [[i, str(1000 + (i % 84) ** 2 % 79)] for i in range(169)]
    monkeypatch.setattr(
        diag,
        "capture",
        lambda _: dict(
            source="test",
            lastBar=168,
            instruments={s: dict(closes=rows, target=0) for s in diag.SYMBOLS},
        ),
    )
    key = diag.snapshot()["digest"]
    assert diag.snapshot()["digest"] == key
    v = diag.stress(key, dict(QQQUSDT=0.5, SPYUSDT=-0.5, UVXYUSDT=0), 0.1)
    assert v["hours"] == 168 and float(v["tail"]["expectedShortfallLossFraction"]) == 0
    assert v["stressLossFraction"] == 0.1 and v["maxGrossShare"] == 0.5
    (tmp_path / key).write_text(json.dumps({}))
    for bad in (key, "../unsafe"):
        with pytest.raises(ValueError):
            diag.read_snapshot(bad)
