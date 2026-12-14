import hashlib
import json
import re
import sqlite3
import time
import zlib
from contextlib import closing
from decimal import Context, DecimalException, localcontext
from decimal import Decimal as D
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_public import valid_symbol

MS = 1_000_000
DEPTH = "depth20@100ms"
AGG = "aggTrade"


class Split(TypedDict):
    earlyFrames: int
    lateFrames: int
    depthRetentionBps: str | None
    earlyVarianceBps2: str
    lateVarianceBps2: str
    earlyMoveBps: str
    lateMoveBps: str
    lateNetBps: str
    lateShiftBps: str


class Window(TypedDict):
    symbol: str
    startMs: int
    endMs: int
    bid: str
    ask: str
    mid: str
    flow: str
    imbalance: str
    spreadBps: str
    changeBps: str
    buyUSDT: str
    sellUSDT: str
    frames: int
    prints: int
    depthEpoch: str
    tradeEpoch: str
    firstDepthId: int
    lastDepthId: int
    firstTradeId: int
    lastTradeId: int
    tradeKind: Literal["aggTrade"]
    digest: str
    quietIntervals: NotRequired[int]
    split: NotRequired[Split]
    observedMs: NotRequired[int]


def closed(start: int, stop: int, now: int, public: int, market: int) -> bool:
    return 0 < start < stop <= min(now, public, market)


def causal(receipt: int, event: int, trade: int, max_age: int) -> bool:
    return (
        event > 0
        and trade > 0
        and 0 <= receipt - event <= max_age
        and 0 <= receipt - trade <= max_age
    )


def ordered(
    prev: int,
    stamp: int,
    gap: int,
    same: bool,
    depth: bool,
    prior_id: int,
    current_id: int,
    link: int,
) -> bool:
    return (
        same
        and 0 < stamp - prev <= gap
        and ((prior_id < current_id and prior_id == link) if depth else current_id == prior_id + 1)
    )


def _amount(value) -> D:
    require(
        isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,16})?", value),
        "INVALID_FLOW_DECIMAL",
    )
    value = D(value)
    require(value > 0, "INVALID_FLOW_DECIMAL")
    return value


def _book(levels, sign):
    require(isinstance(levels, list) and 0 < len(levels) <= 20, "INVALID_FLOW_DEPTH")
    total = D(0)
    prior = best = None
    for pair in levels:
        require(isinstance(pair, list) and len(pair) == 2, "INVALID_FLOW_DEPTH")
        px = _amount(pair[0])
        if prior is None:
            best = px
        else:
            require((px - prior) * sign > 0, "INVALID_FLOW_DEPTH")
        prior = px
        total += _amount(pair[1])
    return best, total


def _encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def bridge(same, ordered_time, consecutive, contiguous, delivered, trade):
    return same and ordered_time and consecutive and contiguous and delivered and trade


def _quiet(a, b, gap, kind):
    if a is None or b is None or kind != AGG:
        return False
    left, right = a["data"], b["data"]
    first = left.get("f"), left.get("l"), right.get("f"), right.get("l")
    if not all(type(x) is int for x in first):
        return False
    lo, hi, n, m = first
    return bridge(
        bool(a["epoch"]) and a["epoch"] == b["epoch"],
        a["received_ns"] < b["received_ns"] and left["T"] <= right["T"],
        a["update_id"] + 1 == b["update_id"],
        0 <= lo <= hi and hi + 1 == n <= m,
        all(
            type(x["data"]["T"]) is int
            and causal(x["received_ns"], x["event_ms"] * MS, x["data"]["T"] * MS, gap)
            for x in (a, b)
        ),
        kind == AGG,
    )


def _edge(root, symbol, kind, start, end, left):
    if kind != AGG or end <= start:
        return None
    with closing(tape.scan(root, symbol, kind, start, end)) as scan:
        if not left:
            return next(scan, None)
        result = None
        for result in scan:
            pass
        return result


def _events(root, symbol, kind, start, end, gap, digest, as_of=None, quiet=None):
    def prove(a, b):
        require(_quiet(a, b, gap, kind), source + "_RECEIPT_GAP")
        for x in (a, b):
            data = x["data"]
            digest.update(
                _encoded(
                    [
                        "QUIET",
                        x["epoch"],
                        x["received_ns"],
                        x["update_id"],
                        data["T"],
                        data["f"],
                        data["l"],
                    ]
                )
            )
        if quiet is not None:
            quiet.append(b["received_ns"])

    depth = kind == DEPTH
    source = "DEPTH" if depth else "AGG"
    prior = None
    with closing(tape.scan(root, symbol, kind, start, end)) as scan:
        for row in scan:
            data = row["data"]
            stamp = row["received_ns"]
            epoch = row["epoch"]
            key = row["update_id"]
            require(isinstance(epoch, str) and epoch.strip(), source + "_INVALID_EPOCH")
            require(
                type(data["T"]) is int and causal(stamp, row["event_ms"] * MS, data["T"] * MS, gap),
                source + "_DELIVERY",
            )
            if prior is None:
                if stamp - start > gap:
                    prove(
                        _edge(root, symbol, kind, max(1, start - (end - start)), start, True), row
                    )
            else:
                previous = prior["received_ns"]
                same = epoch == prior["epoch"]
                link = data["pu"] if depth else 0
                if not ordered(previous, stamp, gap, same, depth, prior["update_id"], key, link):
                    require(same, source + "_EPOCH_BREAK")
                    if stamp <= previous or stamp - previous > gap:
                        prove(prior, row)
                    else:
                        raise ValueError(source + "_ID_GAP")
            # Never hash whole blocks here: their tails can extend beyond the cut.
            digest.update(_encoded([epoch, stamp, data]))
            yield row
            prior = row
    require(prior is not None, source + "_EMPTY")
    if end - prior["received_ns"] > gap:
        prove(prior, _edge(root, symbol, kind, end, as_of or end, False))


def _aggregate(root, symbol, start_ms, end_ms, gap_ms, as_of=None):
    digest = hashlib.sha256(
        _encoded(["flow.window.v1", symbol, start_ms, end_ms, gap_ms, DEPTH, AGG])
    )
    bounds = start_ms * MS, end_ms * MS, gap_ms * MS, digest
    halfway = (start_ms + end_ms) * MS // 2
    sizes = [D(0), D(0)]
    counts = [0, 0]
    squares = [D(0), D(0)]
    signed = [D(0), D(0)]
    for frames, row in enumerate(_events(root, symbol, DEPTH, *bounds), 1):
        data = row["data"]
        require(type(data["pu"]) is int and type(data["U"]) is int, "BAD_DEPTH_IDS")
        bid, bid_size = _book(data["b"], -1)
        ask, ask_size = _book(data["a"], 1)
        require(bid < ask, "INVALID_FLOW_DEPTH")
        mid = (bid + ask) / 2
        if frames == 1:
            previous = pivot = initial = mid
            first_depth = row["update_id"]
        half = int(row["received_ns"] >= halfway)
        counts[half] += 1
        sizes[half] += min(bid_size, ask_size)
        squares[half] += (mid - previous) ** 2
        previous = mid
        if not half:
            pivot = mid
    require(frames >= 2, "INSUFFICIENT_DEPTH")
    depth = row
    buy = sell = D(0)
    last = None
    quiet = []
    for prints, row in enumerate(_events(root, symbol, AGG, *bounds, as_of=as_of, quiet=quiet), 1):
        if prints == 1:
            first_trade = row["update_id"]
        data = row["data"]
        if "f" in data or "l" in data:
            lo, hi = data.get("f"), data.get("l")
            require(
                type(lo) is type(hi) is int and 0 <= lo <= hi and (last is None or lo == last + 1),
                "AGG_TRADE_RANGE",
            )
            last = hi
        else:
            last = None
        value = _amount(data["p"]) * _amount(data["q"])
        require(type(data.get("m")) is bool, "AGG_INVALID_SIDE")
        signed[int(row["received_ns"] >= halfway)] += -value if data["m"] else value
        if data["m"]:
            sell += value
        else:
            buy += value

    def fmt(x):
        return format(x.normalize(), "f") if x else "0"

    return Window(
        symbol=symbol,
        startMs=start_ms,
        endMs=end_ms,
        bid=fmt(bid),
        ask=fmt(ask),
        mid=fmt(mid),
        flow=fmt((buy - sell) / (buy + sell)),
        imbalance=fmt((bid_size - ask_size) / (bid_size + ask_size)),
        spreadBps=fmt((ask - bid) * 10000 / mid),
        changeBps=fmt((mid - initial) * 10000 / initial),
        buyUSDT=fmt(buy),
        sellUSDT=fmt(sell),
        frames=frames,
        prints=prints,
        depthEpoch=depth["epoch"],
        tradeEpoch=row["epoch"],
        firstDepthId=first_depth,
        lastDepthId=depth["update_id"],
        firstTradeId=first_trade,
        lastTradeId=row["update_id"],
        tradeKind=AGG,
        quietIntervals=len(quiet),
        observedMs=max(end_ms, max(quiet, default=0) // MS + 1),
        split=Split(
            earlyFrames=counts[0],
            lateFrames=counts[1],
            depthRetentionBps=(
                fmt(10000 * sizes[1] * counts[0] / (sizes[0] * counts[1])) if all(counts) else None
            ),
            earlyVarianceBps2=fmt(10000**2 * squares[0] / initial**2),
            lateVarianceBps2=fmt(10000**2 * squares[1] / initial**2),
            earlyMoveBps=fmt(10000 * (pivot - initial) / initial),
            lateMoveBps=fmt(10000 * (mid - pivot) / initial),
            lateNetBps=fmt(10000 * signed[1] / (buy + sell)),
            lateShiftBps=fmt(10000 * (signed[1] - signed[0]) / (buy + sell)),
        ),
        digest=digest.hexdigest(),
    )


def read(
    root: Path,
    symbol: str,
    end_ms: int,
    seconds: int,
    max_gap_ms: int,
    *,
    as_of_ms: int | None = None,
) -> Window:
    require(
        valid_symbol(symbol)
        and all(type(v) is int and v > 0 for v in (end_ms, seconds, max_gap_ms))
        and seconds * 1000 < end_ms
        and end_ms * MS < 2**63,
        "INVALID_FLOW_WINDOW",
    )
    start_ms = end_ms - seconds * 1000
    end = end_ms * MS
    now = time.time_ns()
    as_of = as_of_ms * MS if as_of_ms is not None else end
    require(now >= as_of >= end, "FLOW_NOT_CLOSED")
    try:
        with closing(tape.reader(root)) as db:
            book, market = db.execute("""SELECT
                coalesce((SELECT max(last_ns) FROM blocks WHERE source='public'),0),
                coalesce((SELECT max(last_ns) FROM blocks WHERE source='market'),0)""").fetchone()
        if not closed(start_ms * MS, end, now, book, market):
            raise ValueError("DEPTH_NOT_FLUSHED" if book < end else "AGG_NOT_FLUSHED")
        with localcontext(Context(prec=80)):
            return _aggregate(root, symbol, start_ms, end_ms, max_gap_ms, as_of)
    except (sqlite3.Error, OSError) as exc:
        raise ValueError("FLOW_STORAGE_ERROR") from exc
    except ValueError as exc:
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", str(exc)):
            raise
        raise ValueError("INVALID_FLOW_PACKET") from exc
    except (KeyError, AttributeError, TypeError, IndexError, DecimalException, zlib.error) as exc:
        raise ValueError("INVALID_FLOW_PACKET") from exc
