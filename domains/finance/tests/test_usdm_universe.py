from dataclasses import replace
from decimal import Decimal as D
from itertools import permutations, product

import pytest

from ordivon_capital.markets.usdm_public import parse_product, valid_symbol
from ordivon_capital.markets.usdm_universe import Policy, economics, screen, select

NOW = 1_800_000_000_000
BASE = Policy(
    notionalUSDT="100",
    minDailyQuoteUSDT="1000000",
    minDailyTrades=5000,
    maxSpreadBps="8",
    minTopPerSideUSDT="100",
    maxQuoteAgeMs=60000,
    maxTickerAgeMs=180000,
    refreshSec=300,
    maxAgeSec=900,
    slots=3,
    continuity=[],
    paperTakerFee="0.0005",
)


def instrument(s="XUSDT", **kwargs):
    return (
        dict(
            symbol=s,
            baseAsset=s[:-4],
            status="TRADING",
            contractType="PERPETUAL",
            marginAsset="USDT",
            quoteAsset="USDT",
            underlyingType="COIN",
            timeInForce=["IOC"],
            orderTypes=["LIMIT"],
            onboardDate=NOW,
            deliveryDate=NOW + 10**10,
            filters=[
                dict(filterType="LOT_SIZE", minQty="0.001", stepSize="0.001", maxQty="1000000000"),
                dict(
                    filterType="PRICE_FILTER", minPrice="0.01", tickSize="0.01", maxPrice="1000000"
                ),
                dict(filterType="MIN_NOTIONAL", notional="5"),
            ],
        )
        | kwargs
    )


def ticker(s="XUSDT", **kwargs):
    return dict(symbol=s, quoteVolume="1000000", count=5000, closeTime=NOW) | kwargs


def book(s="XUSDT", **kwargs):
    return (
        dict(symbol=s, bidPrice="100", askPrice="100.01", bidQty="1", askQty="1", time=NOW) | kwargs
    )


def test_symbol_grammar_is_a_single_exchange_stream_component():
    for s in ("1000SATSUSDT", "币安人生USDT", "XUSDT"):
        assert valid_symbol(s)
        assert parse_product(instrument(s)).symbol == s
    for s in (
        "",
        None,
        0,
        "USDT",
        "XUSDC",
        "btcUSDT",
        "XUSDT\n",
        "X/USDT",
        "../XUSDT",
        "X@USDT",
        "X%2FUSDT",
        "X?USDT",
        "X#USDT",
        "X\x00USDT",
        "X\u202eUSDT",
        "X" * 33 + "USDT",
    ):
        assert not valid_symbol(s)


@pytest.mark.parametrize(
    "override",
    [
        dict(slots=0),
        dict(restSlots=11),
        dict(slots=True),
        dict(slots=1, continuity=["XUSDT"]),
        dict(continuity=["XUSDT", "XUSDT"]),
        dict(continuity=["../XUSDT"]),
        dict(maxAgeSec=299),
        dict(refreshSec=59),
        dict(maxTickerAgeMs=0),
        dict(minDailyTrades=True),
        dict(notionalUSDT="0"),
        dict(minTopPerSideUSDT="-1"),
        dict(maxSpreadBps="NaN"),
        dict(paperTakerFee="-0.0001"),
        dict(paperTakerFee="1"),
    ],
)
def test_invalid_budget_filter_and_capacity_parameters(override):
    with pytest.raises(ValueError):
        replace(BASE, **override)


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        (dict(status="SETTLING"), "NOT_TRADING"),
        (dict(contractType="CURRENT_QUARTER"), "NOT_PERPETUAL"),
        (dict(marginAsset="USDC"), "NOT_USDT_LINEAR"),
        (dict(quoteAsset="USDC"), "NOT_USDT_LINEAR"),
        (dict(baseAsset="OTHER"), "INVALID_SYMBOL"),
        (dict(timeInForce=["GTC"]), "LIMIT_IOC_UNAVAILABLE"),
        (dict(orderTypes=["MARKET"]), "LIMIT_IOC_UNAVAILABLE"),
        (dict(timeInForce="IOC"), "LIMIT_IOC_UNAVAILABLE"),
        (dict(onboardDate=NOW + 1), "OUTSIDE_LISTING"),
        (dict(deliveryDate=NOW), "OUTSIDE_LISTING"),
    ],
)
def test_bad_listing_does_not_block_other_markets_or_consume_a_slot(mutation, reason):
    venue = [instrument("YUSDT", **mutation), instrument()]
    view, contracts = screen(venue, [ticker()], [book()], NOW, BASE)
    assert set(contracts) == {"XUSDT"}
    assert view["counts"]["exclusions"] == {reason: 1}
    assert select(view, {"YUSDT": NOW + 1}, NOW) == {"XUSDT": "RANKED"}


def test_product_filters_are_unambiguous_and_opening_permitted():
    row = instrument()
    filters = row["filters"]
    for bad in [
        filters[:-1],
        filters + [filters[1]],
        filters + [dict(filterType="POSITION_RISK_CONTROL", positionControlSide="LONG")],
        [filters[0] | dict(stepSize="0.002"), *filters[1:]],
        [filters[0], filters[1] | dict(tickSize="0.02"), filters[2]],
        [*filters[:2], filters[2] | dict(notional="-1")],
    ]:
        with pytest.raises(ValueError):
            parse_product(row | dict(filters=bad))


def test_ticket_is_minimal_for_both_directions_and_budgeted_at_ask():
    p = parse_product(instrument())
    for lot, minimum, price in product(
        ("0.001", "0.1", "1"), ("0", "5", "20", "50"), ("3", "100", "65000")
    ):
        step, limit, bid = map(D, (lot, minimum, price))
        ask = bid + D("0.01")
        p2 = replace(p, step=step, min_qty=step * 2, min_notional=limit)
        row = economics(
            p2,
            ticker(),
            book(bidPrice=price, askPrice=str(ask), bidQty="1000", askQty="1000"),
            NOW,
            BASE,
        )
        qty, cost = D(row["minQuantity"]), D(row["ticketUSDT"])
        assert qty % step == 0 and qty >= p2.min_qty and qty * bid >= limit
        assert qty - step < p2.min_qty or (qty - step) * bid < limit
        assert cost == qty * ask
        assert ("OVER_PAPER_NOTIONAL" in row["reasons"]) == (cost > D(BASE.notionalUSDT))


def test_tick_and_size_are_retained_for_low_price_contracts():
    row = instrument("1000SATSUSDT")
    row["filters"][1].update(minPrice="0.00000001", tickSize="0.00000001")
    row["filters"][0].update(minQty="1", stepSize="1")
    quote = book(
        "1000SATSUSDT",
        bidPrice="0.00002000",
        askPrice="0.00002001",
        bidQty="5000000",
        askQty="5000000",
    )
    report = economics(parse_product(row), ticker("1000SATSUSDT"), quote, NOW, BASE)
    assert not report["reasons"]
    assert report["tick"] == "0.00000001" and report["minQuantity"] == "250000"
    assert D(report["ticketUSDT"]) == D("5.0025")


def test_listing_minimum_depth_spread_and_clock_boundaries():
    p = replace(parse_product(instrument()), min_notional=D("99.96"))
    b = book(time=NOW - BASE.maxQuoteAgeMs, bidPrice="99.96", askPrice="100.04")
    t = ticker(closeTime=NOW - BASE.maxTickerAgeMs)
    c = replace(BASE, notionalUSDT="100.04", minTopPerSideUSDT="99.96")
    accepted = economics(p, t, b, NOW, c)
    assert not accepted["reasons"]
    assert D(accepted["spreadBps"]) == 8 and D(accepted["minQuantity"]) == 1
    assert economics(p, t, b, NOW, replace(c, notionalUSDT="100.039"))["reasons"] == [
        "OVER_PAPER_NOTIONAL"
    ]
    assert economics(replace(p, max_qty=D("0.999")), t, b, NOW, c)["reasons"] == [
        "OVER_PAPER_NOTIONAL"
    ]
    assert economics(p, t, b | dict(askQty="0.9999"), NOW, c)["reasons"] == ["THIN_BOOK"]
    assert economics(p, t, b, NOW + 1, c)["reasons"] == ["STALE_BBO", "STALE_TICKER"]
    assert economics(p, ticker(), book(), NOW - 1, c)["reasons"] == ["STALE_BBO", "STALE_TICKER"]


def test_exclusions_are_independent_and_eligibility_is_not_subscription():
    names = ("XUSDT", "YUSDT", "ZUSDT", "WUSDT")
    raw = [instrument(s) for s in names]
    tickers = [ticker(), ticker("YUSDT", quoteVolume="999999.99", count=4999), ticker("ZUSDT")]
    books = [book(), book("YUSDT", bidQty=".5", askPrice="101"), book("ZUSDT", askPrice="100.015")]
    view, contracts = screen(raw, tickers, books, NOW, BASE)
    assert set(contracts) == set(names)
    by_symbol = {r["symbol"]: r for r in view["products"]}
    assert set(by_symbol["YUSDT"]["reasons"]) == {
        "LOW_QUOTE_VOLUME",
        "LOW_TRADE_COUNT",
        "THIN_BOOK",
        "WIDE_SPREAD",
    }
    assert by_symbol["ZUSDT"]["reasons"] == ["INVALID_QUOTE_GRID"]
    assert by_symbol["WUSDT"]["reasons"] == ["MISSING_LIQUIDITY"]
    assert view["counts"]["eligible"] == 1
    assert select(view, {}, NOW) == {"XUSDT": "RANKED"}


def test_heterogeneous_inputs_are_joined_by_symbol_and_ranking_is_deterministic():
    rows = [
        instrument("币安人生USDT"),
        instrument("XAUUSDT", contractType="TRADIFI_PERPETUAL", underlyingType="COMMODITY"),
        instrument("BTCUSDT"),
    ]
    symbols = [row["symbol"] for row in rows]
    tickers = [ticker(s, quoteVolume="3000000" if s == symbols[0] else "1000000") for s in symbols]
    books = [book(s) for s in reversed(symbols)]
    c = replace(BASE, slots=2)
    for order in permutations(rows):
        view, contracts = screen(list(order), tickers, books, NOW, c)
        assert view["counts"]["eligibleByType"] == {"COIN": 2, "COMMODITY": 1}
        assert view["expiresMs"] == NOW + c.maxAgeSec * 1000
        assert all(
            r["feeSource"] == "PAPER_ASSUMPTION" and r["takerFee"] == c.paperTakerFee
            for r in contracts.values()
        )
        assert list(select(view, {}, NOW)) == ["币安人生USDT", "BTCUSDT"]


def test_continuity_lease_expiry_and_capacity_conservation():
    symbols = ["AUSDT", "BUSDT", "CUSDT", "DUSDT", "EUSDT"]
    c = replace(BASE, continuity=["DUSDT"])
    v, _ = screen(
        [instrument(s) for s in symbols],
        [ticker(s) for s in symbols],
        [book(s) for s in symbols],
        NOW,
        c,
    )
    grants = {"DUSDT": NOW + 1, "CUSDT": NOW + 1, "UNKNOWNUSDT": NOW + 1}
    assert select(v, grants, NOW) == {"DUSDT": "CONTINUITY", "CUSDT": "FOCUS", "AUSDT": "RANKED"}
    assert select(v, grants, NOW + 1) == {
        "DUSDT": "CONTINUITY",
        "AUSDT": "RANKED",
        "BUSDT": "RANKED",
    }
    with pytest.raises(ValueError, match="FOCUS_CAPACITY"):
        select(v, {s: NOW + 1 for s in symbols}, NOW)


def test_ambiguous_or_incoherent_sources_cannot_replace_a_good_snapshot():
    for i in range(3):
        args = [[instrument()], [ticker()], [book()]]
        args[i] *= 2
        with pytest.raises(ValueError, match="DUPLICATE_SYMBOL"):
            screen(*args, NOW, BASE)
        args[i].clear()
        with pytest.raises(ValueError, match="EMPTY_SOURCE"):
            screen(*args, NOW, BASE)
    with pytest.raises(ValueError, match="NO_USABLE_PRODUCTS"):
        screen([instrument()], [ticker()], [book("YUSDT")], NOW, BASE)
