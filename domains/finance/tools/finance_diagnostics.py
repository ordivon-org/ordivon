"""Bounded worker for public inputs, replay and read-only PG evidence."""

import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from decimal import Decimal as D
from pathlib import Path

from ordivon_capital.applications.equity_perp_paper_product import Plan, RunConfig
from ordivon_capital.applications.paper_hourly_history import catch_up, latest_complete_close
from ordivon_capital.markets.equity_perp_paper_feed import BinancePerpPublic
from ordivon_capital.markets.equity_perp_product import Book, Rules
from ordivon_capital.markets.market_sensors import qualified_public_bbo
from ordivon_capital.research.paper_hourly_policy import WINDOW, HourlyPaperState
from ordivon_capital.trading.usdm_protocol import (
    SYMBOLS,
    Fill,
    Intent,
    check_rules,
    decimal,
    require,
)

ROOT = Path(__file__).resolve().parents[1]
STORE = Path("/var/lib/ordivon-finance-agent/snapshots")
BINDING = Path("/etc/ordivon-capital-paper/public-binding.json")


def configuration(symbol):
    require(symbol in SYMBOLS, "unsupported symbol")
    cfg = RunConfig.load(ROOT / "config/equity_perp_paper" / (symbol + ".json"))
    require(cfg.symbol == symbol and cfg.signed, "foreign configuration")
    return cfg


def normalized(row):
    def snake(obj):
        return {re.sub(r"(?<!^)(?=[A-Z])", "_", k).lower(): v for k, v in obj.items()}

    return {**snake(row), "filters": [snake(f) for f in row["filters"]]}


def market(symbol):
    feed = BinancePerpPublic(symbol, BINDING)
    with ThreadPoolExecutor(3) as pool:
        row, mark, depth = pool.map(lambda fn: fn(), [feed.instrument, feed.premium, feed.depth])
    now = time.time_ns() // 1000000
    require(row["symbol"] == symbol and depth.get("s", symbol) == symbol, "foreign market")
    require(all(-1000 <= now - ts <= 15000 for ts in (depth["T"], mark["time"])), "stale quote")
    require(
        decimal(mark["markPrice"]) > 0
        and decimal(mark["indexPrice"]) > 0
        and mark["nextFundingTime"] > now,
        "invalid premium",
    )
    for side, direction in [("bids", -1), ("asks", 1)]:
        levels = depth[side]
        require(0 < len(levels) <= 20, "invalid depth")
        prev = None
        for price, size in levels:
            p = decimal(price)
            require(
                p > 0 and decimal(size) > 0 and (prev is None or (p - prev) * direction > 0),
                "invalid levels",
            )
            prev = p
    bid, bq = depth["bids"][0]
    ask, aq = depth["asks"][0]
    qualified_public_bbo(bid, ask, source=symbol)
    return row, mark, depth, Book(depth["T"], bid, ask, bq, aq)


def walk(order, levels, rate):
    left = decimal(order.quantity)
    value = D(0)
    direction = 1 if order.side == "BUY" else -1
    for price, size in levels:
        if (D(price) - D(order.price)) * direction > 0:
            break
        amount = min(left, D(size))
        left -= amount
        value += amount * D(price)
        if not left:
            break
    filled = D(order.quantity) - left
    avg = value / filled if filled else None
    return dict(
        estimatedQuantity=str(filled),
        unfilledAtObservedDepth=str(left),
        estimatedFeeUSDT=str(value * D(rate)),
        vwap=str(avg) if avg else None,
        slippageBps=str(((avg / D(levels[0][0]) - 1) * direction * 10000).quantize(D(".0001")))
        if avg
        else None,
    )


def diagnose(symbol, terms=None):
    from datetime import UTC, datetime

    import exchange_calendars as xc

    cal = xc.get_calendar("XNYS")
    row, m, d, b = market(symbol)
    session = cal.is_open_on_minute(
        datetime.fromtimestamp(b.ts / 1000, UTC).replace(second=0, microsecond=0)
    )
    record = normalized(row)
    filters = {r["filter_type"]: r for r in record["filters"]}
    result = dict(
        symbol=symbol,
        ts=b.ts,
        markTime=m["time"],
        mark=m["markPrice"],
        index=m["indexPrice"],
        fundingTime=m["nextFundingTime"],
        lastFundingRate=m["lastFundingRate"],
        markIndexBasisBps=str(
            ((D(m["markPrice"]) / D(m["indexPrice"]) - 1) * 10000).quantize(D(".0001"))
        ),
        bestBid=b.bid,
        bestAsk=b.ask,
        spread=str(D(b.ask) - D(b.bid)),
        depth={k: d[k] for k in ("bids", "asks")},
        session="XNYS_REGULAR" if session else "OUTSIDE_XNYS_REGULAR",
        underlyingFreshness="UNOBSERVED",
        minimumNotional=filters["MIN_NOTIONAL"]["notional"],
        sizeStep=filters["LOT_SIZE"]["step_size"],
        tick=filters["PRICE_FILTER"]["tick_size"],
    )
    if not terms:
        return result
    order = Intent(symbol, "preview", **terms)
    cfg = configuration(symbol)
    try:
        check_rules(order, record)
    except ValueError as e:
        return dict(market=result, rejectReasons=[str(e)])
    return dict(
        market=result,
        rejectReasons=[],
        feeRate=cfg.taker_fee,
        feesObservedAtMs=cfg.fees_observed_at_ms,
        **walk(order, d["asks" if order.side == "BUY" else "bids"], cfg.taker_fee),
    )


def receipt(cid):
    from ordivon_capital.applications.usdm_session import order_receipt

    return order_receipt(os.environ["ORDIVON_CAPITAL_USDM_PG_DSN"], "LIVE:binance-primary", cid)


def capture(now):
    def history(symbol):
        bars = []
        state = catch_up(
            HourlyPaperState(signed=True),
            now,
            BinancePerpPublic(symbol, BINDING).bars,
            lambda end, close, *_: bars.append([end, str(close)]),
        )
        require(len(bars) == WINDOW, "missing history")
        return symbol, dict(closes=bars, target=state.target)

    with ThreadPoolExecutor(3) as pool:
        return dict(
            source="BINANCE_UM_1H",
            lastBar=latest_complete_close(now),
            instruments=dict(pool.map(history, sorted(SYMBOLS))),
        )


def snapshot():
    import tempfile

    data = capture(time.time_ns() // 1000000)
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    key = hashlib.sha256(raw).hexdigest()
    STORE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=STORE) as temp:
        temp.write(raw)
        temp.flush()
        os.fsync(temp.fileno())
        try:
            os.link(temp.name, STORE / key)
        except FileExistsError:
            require((STORE / key).read_bytes() == raw, "snapshot conflict")
    return dict(
        digest=key,
        source=data["source"],
        lastBar=data["lastBar"],
        bars=WINDOW,
        targets={s: v["target"] for s, v in data["instruments"].items()},
    )


def read_snapshot(digest):
    require(re.fullmatch("[a-f0-9]{64}", digest), "invalid digest")
    raw = (STORE / digest).read_bytes()
    require(hashlib.sha256(raw).hexdigest() == digest, "snapshot conflict")
    return json.loads(raw)


def stress(digest, weights, shock):
    from ordivon_capital.research.model_monitoring import measure_dependence_drift
    from ordivon_capital.risk.tail_risk import historical_expected_shortfall

    data = read_snapshot(digest)
    returns = {}
    require(set(weights) == set(data["instruments"]) == SYMBOLS, "foreign instruments")
    for s, v in data["instruments"].items():
        bars = v["closes"]
        returns[s] = {b[0]: float(D(b[1]) / D(a[1]) - 1) for a, b in zip(bars, bars[1:])}
    times = list(returns["QQQUSDT"])
    require(
        len(times) == WINDOW - 1 and all(list(v) == times for v in returns.values()),
        "unaligned history",
    )
    ret = [sum(weights[k] * r[t] for k, r in returns.items()) for t in times]
    gross = sum(map(abs, weights.values()))
    drift = {}
    for base, proxy in [("QQQUSDT", "SPYUSDT"), ("UVXYUSDT", "SPYUSDT"), ("UVXYUSDT", "QQQUSDT")]:
        half = len(times) // 2

        def segment(s, ts):
            return {t: returns[s][t] for t in ts}

        a, b = times[:half], times[half:]
        if any(len(set(segment(s, t).values())) < 2 for s in (base, proxy) for t in (a, b)):
            drift[base + "/" + proxy] = None
            continue
        drift[base + "/" + proxy] = measure_dependence_drift(
            base_instrument_id=base,
            proxy_instrument_id=proxy,
            reference_base_returns=segment(base, a),
            reference_proxy_returns=segment(proxy, a),
            current_base_returns=segment(base, b),
            current_proxy_returns=segment(proxy, b),
        )["parameterDrift"]
    return dict(
        digest=digest,
        weights=weights,
        lastBar=times[-1],
        hours=len(times),
        grossExposure=gross,
        maxGrossShare=max(map(abs, weights.values())) / gross if gross else None,
        adverseShock=shock,
        stressLossFraction=gross * shock,
        tail=historical_expected_shortfall(ret),
        drift=drift,
    )


def strategy_intent(symbol, positions, bar, target):
    from ordivon_capital.applications.usdm_session import plan_intent

    cfg = configuration(symbol)
    if bar != latest_complete_close(time.time_ns() // 1000000):
        return dict(state="BLOCKED", reasons=["SYNC_COMPLETED_BARS"])
    long, short = [D(positions.get(symbol + ":" + side, "0")) for side in ("LONG", "SHORT")]
    lots = (long - short) / D(cfg.lot)
    if long and short or min(long, short) < 0 or lots != int(lots):
        return dict(state="BLOCKED", reasons=["VERIFY_HEDGE_POSITIONS"])
    if target * cfg.clip_lots == lots:
        return dict(state="AT_TARGET", currentLots=int(lots))
    row, mark, _, book = market(symbol)
    if latest_complete_close(book.ts) != bar:
        return dict(state="BLOCKED", reasons=["SYNC_COMPLETED_BARS"])
    try:
        plan = Plan.towards(
            cfg, int(lots), bar, target, book, mark["markPrice"], Rules.from_symbol(row)
        )
        cid = "sim-" + symbol + "-" + str(bar)
        intent = plan_intent(cfg, plan, cid)
        check_rules(intent, normalized(row))
    except ValueError:
        return dict(state="BLOCKED", reasons=["VERIFY_CLIP_RULES_AND_DEPTH"])
    return dict(
        state="PREVIEW", currentLots=int(lots), intent=asdict(intent), mark=mark["markPrice"]
    )


def replay(symbol, leg):
    from equity_perp_native_fill import match

    from ordivon_capital.applications.equity_perp_paper_ledger import State, settle_trade
    from ordivon_capital.applications.usdm_session import plan_intent, project

    cfg = configuration(symbol)
    record, m, _, book = market(symbol)
    rules = Rules.from_symbol(record)
    state = State(book.ts - 1, m["nextFundingTime"])
    seed = state.cash
    events = []
    direction = 1 if leg == "LONG" else -1
    plans = []
    for n, target in enumerate((direction * 2, 0), 1):
        plan = Plan.towards(
            cfg,
            state.lots,
            latest_complete_close(book.ts),
            target,
            replace(book, ts=book.ts + n),
            m["markPrice"],
            rules,
        )
        order = plan_intent(cfg, plan, "sim" + str(n))
        check_rules(order, normalized(record))
        raw = match(cfg, plan)
        pnl = (D(order.price) - state.entry) * D(raw["quantity"]) * direction if n == 2 else D(0)
        events.append(
            Fill(
                symbol,
                str(n),
                str(n),
                book.ts + n,
                order.side,
                leg,
                raw["quantity"],
                raw["price"],
                format(D(raw["fee_minor"]) / 100000000, "f"),
                str(pnl),
            )
        )
        state, _ = settle_trade(replace(state, pending=plan), cfg, raw)
        plans.append(dict(terms=asdict(order), native=raw))
    positions, model = project(events)
    qty = D(state.lots) * D(cfg.lot) - direction * positions.get((symbol, leg), (D(0),))[0]
    diffs = dict(
        fillDelta=qty,
        feeDeltaMinor=state.fees - model["fees_minor"],
        pnlDeltaMinor=state.realized - model["realized_minor"],
        budgetDeltaMinor=state.cash - seed - model["reinvestable_minor"],
    )
    first = next((k for k, v in diffs.items() if v), None)
    return dict(
        symbol=symbol,
        leg=leg,
        atMs=book.ts,
        scope="FROZEN_BBO_OPEN_REDUCE_NO_FUNDING",
        legs=plans,
        firstMismatch=first,
        **{**diffs, "fillDelta": str(qty)},
        netMinor=state.cash - seed,
    )


if __name__ == "__main__":
    operation, params = json.load(sys.stdin)
    routes = dict(
        intent=strategy_intent,
        market=diagnose,
        receipt=receipt,
        replay=replay,
        stress=stress,
        snapshot=snapshot,
    )
    print(json.dumps(routes[operation](**params), allow_nan=False))
