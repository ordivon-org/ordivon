"""Discrete depth, hedge-leg conservation and information boundaries. No connector fixtures."""

import json
from decimal import Decimal as D
from itertools import product

import pytest

from ordivon_capital.research.execution_realism import BookFrame, replay_ioc

T0 = 1797173680000
MS = 1_000_000
SYM = "QQQUSDT"
RULES = {
    "symbol": SYM,
    "status": "TRADING",
    "contractType": "TRADIFI_PERPETUAL",
    "underlyingType": "EQUITY",
    "marginAsset": "USDT",
    "quoteAsset": "USDT",
    "timeInForce": ["GTC", "IOC"],
    "orderTypes": ["LIMIT"],
    "filters": [
        {"filterType": "LOT_SIZE", "minQty": "0.01", "stepSize": "0.01", "maxQty": "100"},
        {"filterType": "MARKET_LOT_SIZE", "minQty": "1", "stepSize": "1", "maxQty": "10"},
        {"filterType": "PRICE_FILTER", "minPrice": "0.01", "tickSize": "0.01", "maxPrice": "20000"},
        {"filterType": "MIN_NOTIONAL", "notional": "5"},
    ],
}


def frame(offset, ask, **kw):
    row = dict(
        symbol=SYM,
        event_ms=T0 + offset - 5,
        received_ns=(T0 + offset) * MS,
        epoch="A",
        update_id=100 + offset,
        bids=[[str(D(ask) - D(x)), q] for x, q in (("0.02", "0.05"), ("0.04", "0.10"))],
        asks=[[ask, "0.05"], [str(D(ask) + D("0.02")), "0.10"]],
    )
    return row | kw


def tape():
    return [
        frame(0, "100"),
        frame(100, "100.10"),
        frame(200, "100.60"),
        frame(300, "101.02"),
        frame(400, "101.22"),
    ]


def sim(rows=None, **kwargs):
    terms = dict(
        symbol=SYM,
        leg="LONG",
        quantity="0.12",
        decision_ns=T0 * MS,
        entry_limit="100.12",
        exit_ns=(T0 + 300) * MS,
        exit_limit="101.18",
        planned_risk_usdt="0.05",
        rules=RULES,
        taker_fee="0.0004",
        latency_ms=70,
    )
    return replay_ioc(tape() if rows is None else rows, **(terms | kwargs))


def test_net_and_r_are_reconciled_to_depth_execution_separately_from_timing():
    report = sim()
    assert report["state"] == "CLOSED" and report["reasons"] == []
    assert not report["fundingIncluded"] and not report["financialWrites"]
    assert json.loads(json.dumps(report)) == report
    assert report["entry"]["notionalUSDT"] == "12.0134"
    assert report["exit"]["notionalUSDT"] == "12.1426"
    assert report["grossUSDT"] == "0.1292"
    assert report["impactUSDT"] == "0.0028"
    assert report["timingUSDT"] == "-0.012"
    assert report["spreadUSDT"] == "0.0024"
    assert report["feesUSDT"] == "0.0096624"
    assert report["netUSDT"] == "0.1195376"
    assert report["netR"] == "2.390752"
    assert report["entry"]["receivedNs"] == (T0 + 100) * MS
    assert report["exit"]["decisionReceivedNs"] == (T0 + 300) * MS


def test_short_gap_loss_not_capped_at_one_r():
    report = sim(leg="SHORT", entry_limit="100.06", exit_limit="101.24")
    assert report["state"] == "CLOSED"
    assert report["entry"]["side"] == "SELL" and report["exit"]["side"] == "BUY"
    assert D(report["netR"]) < -2


def test_selected_book_is_the_first_local_arrival_and_does_not_peek_past_exit():
    def frames():
        for item in tape():
            yield BookFrame(**item)
        raise AssertionError("read beyond exit")

    assert sim(frames()) == sim()
    assert sim(latency_ms=100) == {**sim(), "latencyMs": 100}
    assert sim(latency_ms=101)["state"] == "NO_ENTRY"
    assert sim(latency_ms=0)["entry"]["receivedNs"] == T0 * MS
    assert sim(decision_ns=T0 * MS + 1, latency_ms=0)["entry"]["receivedNs"] == (T0 + 100) * MS


def test_ioc_cancels_residual_before_close_and_does_not_apply_opening_minimum_to_reduction():
    r = sim(entry_limit="100.10", depth_fraction="0.5")
    assert r["entry"]["status"] == "PARTIAL"
    assert r["entry"]["filled"] == "0.02" and r["entry"]["unfilled"] == "0.1"
    assert r["exit"]["requested"] == "0.02"
    assert D(r["exit"]["notionalUSDT"]) < 5
    assert r["state"] == "CLOSED" and r["remaining"] == "0"


@pytest.mark.parametrize(
    "price,state,remaining", [("101.2", "PARTIAL", "0.07"), ("101.21", "UNFILLED", "0.12")]
)
def test_exit_failure_carries_inventory_and_does_not_publish_pnl(price, state, remaining):
    r = sim(exit_limit=price)
    assert r["state"] == "OPEN" and r["exit"]["status"] == state
    assert r["remaining"] == remaining
    assert r["grossUSDT"] is r["netUSDT"] is r["netR"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"quantity": "0.049"},
        {"quantity": "0.04"},
        {"entry_limit": "100.111"},
        {"exit_limit": "101.123"},
        {"exit_ns": T0 * MS},
        {"planned_risk_usdt": "0"},
        {"planned_risk_usdt": "-1"},
        {"depth_fraction": "NaN"},
        {"depth_fraction": "1.01"},
        {"taker_fee": "Infinity"},
        {"max_gap_ms": 0},
        {"latency_ms": True},
        {"leg": "BOTH"},
        {"rules": {**RULES, "timeInForce": ["GTC"]}},
        {"rules": {**RULES, "symbol": "SPYUSDT"}},
    ],
)
def test_invalid_orders_do_not_become_synthetic_fills(change):
    r = sim(**change)
    assert r["state"] == "REJECTED" and r["reasons"]
    assert r["entry"] is r["exit"] is r["netUSDT"] is r["netR"] is None


@pytest.mark.parametrize(
    "damage",
    [
        {"received_ns": (T0 + 100) * MS},
        {"epoch": "B"},
        {"update_id": 200},
        {"event_ms": T0 - 3000},
        {"event_ms": T0 + 201},
        {"trade_ms": T0 + 201},
        {"symbol": "UVXYUSDT"},
        {"bids": [["200", "1"]]},
        {"bids": [["100", "1"], ["100.01", "1"]]},
        {"asks": [["101", "0.001"]]},
        {"asks": [["101.001", "1"]]},
        {"bids": []},
        {"bids": ["12"]},
    ],
)
def test_discontinuity_even_between_fills_invalidates_settlement(damage):
    rows = tape()
    rows[2].update(damage)
    r = sim(rows)
    assert r["state"] == "INCOMPLETE" and r["reasons"]
    assert r["remaining"] == "0.12" and r["entry"]["filled"] == "0.12"
    assert r["exit"] is r["netR"] is None


def test_no_evidence_is_distinct_from_a_zero_fill():
    assert sim(tape()[1:])["reasons"] == ["ENTRY_MISSING_DECISION_BOOK"]
    assert sim([])["state"] == "INCOMPLETE"
    assert sim(tape()[:-1])["reasons"] == ["EXIT_MISSING_ARRIVAL_BOOK"]
    assert sim(max_gap_ms=99)["reasons"] == ["ENTRY_RECEIPT_GAP"]
    assert sim(depth_fraction="0")["state"] == "NO_ENTRY"
    assert sim(exit_ns=(T0 + 90) * MS)["state"] == "INCOMPLETE"
    assert sim(quantity="0.3", entry_limit="100.13")["reasons"] == ["ENTRY_UNCOVERED_DEPTH"]
    assert sim([frame(-100, "100", epoch="Z", update_id=3), *tape()]) == sim()


def test_exhaustive_discrete_lots_both_sides_cash_conservation():
    # Integer reference books, quantities in hundredths and prices in cents.
    for short, quarter, size in product((False, True), range(5), range(6, 21)):
        r = sim(
            leg="SHORT" if short else "LONG",
            entry_limit="100.06" if short else "100.12",
            exit_limit="101.24" if short else "101.18",
            quantity=str(D(size) / 100),
            depth_fraction=str(D(quarter) / 4),
        )
        q1 = min(size, 5 * quarter // 4)
        q2 = min(size - q1, 10 * quarter // 4)
        assert D(r["entry"]["filled"]) * 100 == q1 + q2
        if q1 + q2 == 0:
            assert r["state"] == "NO_ENTRY"
            continue
        assert r["state"] == "CLOSED"
        assert r["entry"]["filled"] == r["exit"]["filled"]
        paid = (10122, 10124) if short else (10010, 10012)
        sold = (10008, 10006) if short else (10120, 10118)
        debit = sum(q * p for q, p in zip((q1, q2), paid, strict=True))
        credit = sum(q * p for q, p in zip((q1, q2), sold, strict=True))
        assert D(r["netUSDT"]) * 100_000_000 == credit * 9996 - debit * 10004
        assert D(r["feesUSDT"]) * 100_000_000 == 4 * (credit + debit)


def test_book_update_links_allow_sparse_ids_but_cannot_skip_a_message():
    rows = tape()
    prev = 50
    for r in rows:
        r["previous_update_id"] = prev
        prev = r["update_id"]
    assert sim(rows) == sim()
    rows[3]["previous_update_id"] -= 1
    assert sim(rows)["reasons"] == ["EXIT_UPDATE_CHAIN_GAP"]
    del rows[3]["previous_update_id"]
    assert sim(rows)["reasons"] == ["EXIT_UPDATE_CHAIN_GAP"]
    rows[1]["previous_update_id"] = 120
    assert sim(rows)["reasons"] == ["ENTRY_UPDATE_CHAIN_GAP"]


@pytest.mark.parametrize("lag", [300, 301])
def test_planned_entry_delay_must_precede_the_exit_decision(lag):
    assert sim(latency_ms=lag)["reasons"] == ["INPUT_INVALID_TIMING"]


def test_active_gap_and_trigger_at_identical_time_cannot_be_backfilled():
    assert sim(latency_ms=70, exit_ns=(T0 + 100) * MS)["reasons"] == [
        "ENTRY_EXIT_DECIDED_BEFORE_ENTRY"
    ]
    # The *next* exit observation is used, without replacing the decision reference.
    r = sim(latency_ms=50, exit_ns=(T0 + 210) * MS, exit_limit="100.99")
    assert r["exit"]["receivedNs"] == (T0 + 300) * MS
    assert r["exit"]["decisionReceivedNs"] == (T0 + 200) * MS
    assert r["exit"]["decisionTouch"] == "100.58"
    assert r["exit"]["arrivalTouch"] == "101"


@pytest.mark.parametrize(
    "symbol,contract,kind",
    [
        ("ETHUSDT", "PERPETUAL", "COIN"),
        ("1000PEPEUSDT", "PERPETUAL", "COIN"),
        ("龙虾USDT", "PERPETUAL", "COIN"),
        ("XAUUSDT", "TRADIFI_PERPETUAL", "COMMODITY"),
    ],
)
@pytest.mark.parametrize("leg", ["LONG", "SHORT"])
def test_paper_order_uses_the_archived_instrument_without_extending_broker_admission(
    symbol, contract, kind, leg
):
    from ordivon_capital.research.execution_realism import PaperOrder

    book = [dict(row, symbol=symbol) for row in tape()]
    rules = dict(
        RULES, symbol=symbol, contractType=contract, underlyingType=kind, baseAsset=symbol[:-4]
    )
    limits = {} if leg == "LONG" else dict(entry_limit="100.06", exit_limit="101.24")
    result = sim(book, symbol=symbol, rules=rules, leg=leg, **limits)
    assert result["state"] == "CLOSED" and not result["financialWrites"]
    assert result["netUSDT"] == sim(leg=leg, **limits)["netUSDT"]
    order = PaperOrder(symbol, leg, "0.12", "100", opening=True)
    assert order.side == result["entry"]["side"] and not hasattr(order, "wire")


@pytest.mark.parametrize(
    "changes",
    [
        {"contractType": "CURRENT_QUARTER"},
        {"status": "SETTLING"},
        {"baseAsset": "OTHER"},
        {"marginAsset": "USDC"},
        {"quoteAsset": "USDC"},
        {"timeInForce": ["FOK"]},
        {"orderTypes": ["MARKET"]},
        {"filters": [*RULES["filters"], RULES["filters"][0]]},
        {
            "filters": [
                *RULES["filters"],
                dict(filterType="POSITION_RISK_CONTROL", positionControlSide="BOTH"),
            ]
        },
        {"filters": [f for f in RULES["filters"] if f["filterType"] != "MIN_NOTIONAL"]},
    ],
)
def test_ineligible_or_ambiguous_products_cannot_publish_cash(changes):
    r = sim(rules=RULES | changes)
    assert r["state"] == "REJECTED" and r["entry"] is r["exit"] is r["netUSDT"] is None


@pytest.mark.parametrize("min_notional,state", [("0.1", "CLOSED"), ("0.10000001", "REJECTED")])
def test_scientific_tick_and_venue_specific_minimum(min_notional, state):
    s = "1000SATSUSDT"
    r = dict(
        RULES,
        symbol=s,
        contractType="PERPETUAL",
        underlyingType="COIN",
        filters=[
            {"filterType": "LOT_SIZE", "minQty": "1", "maxQty": "999999", "stepSize": "1"},
            {
                "filterType": "PRICE_FILTER",
                "minPrice": "1E-8",
                "maxPrice": "20",
                "tickSize": "1E-8",
            },
            {"filterType": "MIN_NOTIONAL", "notional": min_notional},
        ],
    )
    rows = [
        dict(b, symbol=s, bids=[["0.00000999", "10000"]], asks=[["0.00001000", "10000"]])
        for b in tape()
    ]
    result = sim(
        rows, symbol=s, rules=r, quantity="10000", entry_limit="0.00001000", exit_limit="0.00000999"
    )
    assert result["state"] == state
    if state == "CLOSED":
        assert result["exit"]["filled"] == "10000"
        assert D(result["netUSDT"]) == D("-0.00010000") - D("0.1999") * D("0.0004")
    else:
        assert result["reasons"] == ["INPUT_BELOW_VENUE_MINIMUM"]


def test_sdk_snake_case_and_wrapped_filters_have_identical_execution():
    import re

    def snake(row):
        return {re.sub(r"(?<!^)(?=[A-Z])", "_", k).lower(): v for k, v in row.items()}

    sdk = snake(RULES)
    sdk["filters"] = [{"actual_instance": snake(f)} for f in RULES["filters"]]
    assert sim(rules=sdk) == sim()
    assert sim(rules={**sdk, "contractType": "CURRENT_QUARTER"})["state"] == "REJECTED"
