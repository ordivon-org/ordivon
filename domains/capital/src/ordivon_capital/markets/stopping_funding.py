import hashlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from decimal import DecimalException
from typing import Literal, TypedDict

from ordivon_capital.markets.equity_perp_paper_feed import BinancePerpPublic, PublicReadTimeout
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_public import BINDING, valid_symbol

TIMEOUT_SEC = 2
HOUR_MS = 3_600_000
PUBLICATION_GUARD_MS = 60_000
LAG_MS = 3000
Reason = Literal[
    "ISOLATED_CAPTURE",
    "INVALID_FUNDING_WINDOW",
    "FUNDING_NOT_MATURE",
    "FUNDING_TIMEOUT",
    "FUNDING_UNAVAILABLE",
    "FUNDING_UNCONFIRMED",
]


class Event(TypedDict):
    time: int
    rate: str
    markPrice: str


class Proof(TypedDict):
    state: Literal["OBSERVED", "PREFIX", "UNKNOWN"]
    symbol: str
    startMs: int
    endMs: int
    asOfMs: int
    source: Literal["BINANCE_USDM_PUBLIC_FUNDING_HISTORY"]
    venueCompleteness: Literal["UNKNOWN"]
    events: list[Event]
    reasons: list[Reason]
    digest: str


def covers(proof: Proof, closed_ms: int) -> bool:
    start, end = proof["startMs"], proof["endMs"]
    if type(closed_ms) is not int or not start <= closed_ms <= end:
        return False
    if proof["state"] == "OBSERVED":
        return not proof["reasons"]
    boundary = end // HOUR_MS * HOUR_MS
    return (
        proof["state"] == "PREFIX"
        and proof["reasons"] == ["FUNDING_UNCONFIRMED"]
        and not proof["events"]
        and closed_ms < boundary
        and end + LAG_MS <= proof["asOfMs"] < boundary + PUBLICATION_GUARD_MS
    )


class _OnePage(BinancePerpPublic):
    def _get(self, path, **query):
        rows = super()._get(path, **query)
        require(type(rows) is list and len(rows) < query["limit"], "FUNDING_PAGE_INCOMPLETE")
        return rows


def _history(symbol: str, start: int, end: int) -> list[Event]:
    rows = _OnePage(symbol, BINDING).funding(start, end)
    events = []
    for row in rows:
        require(
            re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,18})?", row.rate)
            and re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,18})?", row.mark),
            "INVALID_FUNDING_AMOUNT",
        )
        events.append(Event(time=row.ts, rate=row.rate, markPrice=row.mark))
    return events


def settle(
    symbol: str, start_ms: int, end_ms: int, asof_ms: int, *, isolated: bool = False
) -> Proof:
    result = Proof(
        state="UNKNOWN",
        symbol=symbol,
        startMs=start_ms,
        endMs=end_ms,
        asOfMs=asof_ms,
        source="BINANCE_USDM_PUBLIC_FUNDING_HISTORY",
        venueCompleteness="UNKNOWN",
        events=[],
        reasons=[],
        digest="",
    )

    def finish(reason: Reason | None = None) -> Proof:
        if reason is not None:
            result["reasons"].append(reason)
        else:
            result["state"] = "OBSERVED"
        body = {k: v for k, v in result.items() if k != "digest"}
        result["digest"] = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest()
        return result

    if not (
        valid_symbol(symbol)
        and type(start_ms) is type(end_ms) is type(asof_ms) is int
        and 0 < start_ms < end_ms < 2**63
        and 0 < asof_ms < 2**63
    ):
        return finish("INVALID_FUNDING_WINDOW")
    if isolated:
        return finish("ISOLATED_CAPTURE")
    if asof_ms < end_ms + LAG_MS:
        return finish("FUNDING_NOT_MATURE")
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        request = pool.submit(_history, symbol, start_ms, end_ms)
        events = request.result(timeout=TIMEOUT_SEC)
    except TimeoutError, PublicReadTimeout, subprocess.TimeoutExpired:
        return finish("FUNDING_TIMEOUT")
    except (
        ValueError,
        OSError,
        RuntimeError,
        LookupError,
        TypeError,
        AttributeError,
        DecimalException,
        OverflowError,
        subprocess.SubprocessError,
    ):
        return finish("FUNDING_UNAVAILABLE")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    boundary = end_ms // HOUR_MS * HOUR_MS
    if not events and start_ms <= boundary and asof_ms < boundary + PUBLICATION_GUARD_MS:
        if start_ms < boundary:
            result["state"] = "PREFIX"
        return finish("FUNDING_UNCONFIRMED")
    result["events"] = events
    return finish()
