"""Public Binance USD-M market data for equity perpetual Paper."""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from ordivon_capital.markets.equity_perp_product import (
    Book,
    Funding,
    Rules,
    number,
    require,
)
from ordivon_capital.markets.paper_network_binding import load_public_binding

AUTHORITY = ("binanceUsdmRest", "fapi.binance.com", "finance-binance-usdm")
REQUESTS = frozenset(
    {
        "/fapi/v1/klines",
        "/fapi/v1/exchangeInfo",
        "/fapi/v1/depth",
        "/fapi/v1/premiumIndex",
        "/fapi/v1/ticker/bookTicker",
        "/fapi/v1/fundingRate",
    }
)


@dataclass(frozen=True)
class Mark:
    time: int
    price: str
    next_funding: int

    def __post_init__(self):
        require(
            type(self.time) is int
            and type(self.next_funding) is int
            and 0 < self.time < self.next_funding
            and number(self.price) > 0,
            "invalid Binance mark or funding schedule",
        )


class PublicReadTimeout(ValueError):
    def __init__(self):
        super().__init__("PUBLIC_READ_TIMEOUT")


class StaleQuote(ValueError):
    """A fresh venue quote is required before evaluating any new intent."""


class BinancePerpPublic:
    def __init__(self, symbol: str, binding: Path):
        self.symbol, self.binding = symbol, binding

    def _get(self, path, **query):
        try:
            return self._read(path, **query)
        except subprocess.TimeoutExpired:
            raise PublicReadTimeout() from None
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 28:
                raise
            raise PublicReadTimeout() from None

    def _read(self, path, **query):
        require(path in REQUESTS, "non-Paper REST endpoint")
        record = load_public_binding(self.binding, (AUTHORITY,))["authorities"][AUTHORITY[0]]
        url = "https://fapi.binance.com" + path + ("?" + urlencode(query) if query else "")
        p = subprocess.run(
            [
                "/usr/bin/curl",
                "-q",
                "-fsS",
                "--compressed",
                "--noproxy",
                "",
                "--proxy",
                record["proxy"],
                "--connect-timeout",
                "4",
                "--max-time",
                "12",
                "--max-filesize",
                "16000000",
                url,
            ],
            env={},
            capture_output=True,
            text=True,
            timeout=14,
            check=True,
        )
        return json.loads(p.stdout)

    def instrument(self):
        rows = self._get("/fapi/v1/exchangeInfo")["symbols"]
        return next(r for r in rows if r["symbol"] == self.symbol)

    def depth(self):
        return self._get("/fapi/v1/depth", symbol=self.symbol, limit=20)

    def rules(self) -> Rules:
        return Rules.from_symbol(self.instrument())

    def premium(self):
        row = self._get("/fapi/v1/premiumIndex", symbol=self.symbol)
        require(
            row["symbol"] == self.symbol
            and abs(time.time_ns() // 1_000_000 - row["time"]) <= 15_000,
            "stale or foreign Binance mark",
        )
        return row

    def mark(self) -> Mark:
        row = self.premium()
        return Mark(row["time"], row["markPrice"], row["nextFundingTime"])

    def book(self) -> Book:
        row = self._get("/fapi/v1/ticker/bookTicker", symbol=self.symbol)
        require(row["symbol"] == self.symbol, "foreign Binance book")
        if not 0 <= time.time_ns() // 1_000_000 - row["time"] <= 15_000:
            raise StaleQuote("stale Binance book")
        return Book(row["time"], row["bidPrice"], row["askPrice"], row["bidQty"], row["askQty"])

    def bars(self, start, end, limit) -> list:
        return self._get(
            "/fapi/v1/klines",
            symbol=self.symbol,
            interval="1h",
            startTime=start,
            endTime=end,
            limit=limit,
        )

    def funding(self, start: int, end: int) -> list[Funding]:
        results = []
        while start <= end:
            rows = self._get(
                "/fapi/v1/fundingRate", symbol=self.symbol, startTime=start, endTime=end, limit=200
            )
            require(isinstance(rows, list) and len(rows) <= 200, "invalid funding history page")
            for row in rows:
                require(
                    row["symbol"] == self.symbol and start <= row["fundingTime"] <= end,
                    "foreign, duplicated or unordered funding",
                )
                results.append(Funding(row["fundingTime"], row["fundingRate"], row["markPrice"]))
                start = row["fundingTime"] + 1
            if len(rows) < 200:
                return results
        return results
