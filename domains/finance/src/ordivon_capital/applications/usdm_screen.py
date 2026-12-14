"""Read-only exchange snapshots through the registered local public market transport."""

import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from ordivon_capital.markets.equity_perp_paper_feed import AUTHORITY, BinancePerpPublic
from ordivon_capital.markets.paper_network_binding import load_public_binding
from ordivon_capital.markets.usdm_public import BINDING
from ordivon_capital.markets.usdm_universe import policy, screen


def volumes():
    proxy = load_public_binding(BINDING, (AUTHORITY,))["authorities"][AUTHORITY[0]]["proxy"]
    raw = subprocess.check_output(
        [
            "/usr/bin/curl",
            "-q",
            "-fsS",
            "--compressed",
            "--noproxy",
            "",
            "--proxy",
            proxy,
            "--connect-timeout",
            "4",
            "--max-time",
            "12",
            "--max-filesize",
            "16000000",
            "https://fapi.binance.com/fapi/v1/ticker/24hr",
        ],
        env={},
        timeout=14,
    )
    return json.loads(raw)


def discover():
    public = BinancePerpPublic("", BINDING)
    with ThreadPoolExecutor(3) as pool:
        contracts = pool.submit(public._get, "/fapi/v1/exchangeInfo")
        flow = pool.submit(volumes)
        top = pool.submit(public._get, "/fapi/v1/ticker/bookTicker")
    venue, tickers, books = contracts.result()["symbols"], flow.result(), top.result()
    now = time.time_ns()
    snapshot, records = screen(venue, tickers, books, now // 1000000, policy())
    return now, snapshot, records
