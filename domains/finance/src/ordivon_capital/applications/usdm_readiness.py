"""Sample public observations once. Use the same venue and book checks again at admission."""

from contextlib import closing
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Literal

from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.markets.equity_perp_product import require
from ordivon_capital.markets.usdm_public import parse_product
from ordivon_capital.markets.usdm_universe import Policy, economics
from ordivon_capital.research.execution_realism import PaperOrder

MS = 1_000_000
DEPTH = "depth20@100ms"
Action = Literal[
    "REFRESH",
    "HISTORICAL",
    "EXCLUDED",
    "COLLECTOR_OFFLINE",
    "REQUEST_FOCUS",
    "WAIT_FOR_DEPTH",
    "PAPER_IOC",
    "BLOCKED",
]


@dataclass(frozen=True)
class Check:
    action: Action
    reasons: tuple[str, ...] = ()
    quote: dict | None = None


@dataclass
class Market:
    root: Path
    now: int
    snapshot: dict
    selected: dict
    leases: dict
    running: bool
    streams: dict

    @classmethod
    def load(cls, root, db, now, running, at_ms=None):
        snap = selection.latest(db, now // MS, at_ms)
        require(snap, "NO_SCREEN")
        if at_ms is not None:
            return cls(root, now, snap, {}, {}, False, {})
        leases = selection.leases(db, now // MS)
        active = selection.active(db, snap, now // MS)
        streams = tape.status_at(db, root, now)["streams"] if running else {}
        return cls(root, now, snap, active, leases, running, streams)

    @cached_property
    def contracts(self):
        _, digest, records = tape.contract_snapshot(self.root, self.now)
        require(digest == self.snapshot["contractDigest"], "CONTRACT_CHANGED")
        return records

    @cached_property
    def has_space(self):
        return tape.capacity(self.root)

    def depth(self, symbol):
        return self.streams.get(symbol.lower() + "@" + DEPTH)

    def check(self, row, spec=None) -> Check:
        symbol = row["symbol"]
        if self.snapshot["state"] == "HISTORICAL":
            return Check("HISTORICAL", ("HISTORICAL",))
        if self.snapshot["state"] != "CURRENT":
            return Check("REFRESH", ("SCREEN_UNAVAILABLE",))
        if not row["eligible"]:
            return Check("EXCLUDED", ("EXCLUDED_BY_SCREEN", *row["reasons"]))
        if not self.running:
            return Check("COLLECTOR_OFFLINE", ("COLLECTOR_OFFLINE",))
        if not self.has_space:
            return Check("BLOCKED", ("DISK_RESERVE",))
        try:
            product = self._product(symbol)
            instrument = self.contracts[symbol]["instrument"]
            end = (
                spec["exit_ms"] + spec["latency_ms"] + spec["max_gap_ms"]
                if spec
                else self.now // MS
            )
            require(
                instrument.get("onboardDate", 0)
                <= self.now // MS
                <= end
                < instrument.get("deliveryDate", 2**63 - 1),
                "OUTSIDE_LISTING",
            )
            if spec:
                for key in ("entry_limit", "exit_limit"):
                    PaperOrder(
                        symbol, spec["side"], spec["quantity"], spec[key], key == "entry_limit"
                    ).check(product)
            return self._capture(row, product)
        except ValueError as exc:
            code = str(exc)
            return Check(
                "BLOCKED", (code if code.isidentifier() and code.isupper() else "INVALID_EVIDENCE",)
            )

    def _capture(self, row, product):
        symbol = row["symbol"]
        if symbol not in self.selected:
            if not selection.can_reserve(self.snapshot, self.leases, symbol, self.now // MS):
                return Check("BLOCKED", ("FOCUS_CAPACITY",))
            return Check("REQUEST_FOCUS", ("REQUEST_FOCUS_FIRST",))
        depth = self.depth(symbol)
        if not depth or depth["state"] != "CURRENT" or depth["received_ns"] > self.now:
            return Check("WAIT_FOR_DEPTH", ("WAIT_FOR_FRESH_DEPTH",))
        if not selection.can_reserve(self.snapshot, self.leases, symbol, self.now // MS):
            return Check("BLOCKED", ("FOCUS_CAPACITY",))
        return self._book(row, depth, product)

    def _product(self, symbol):
        require(symbol in self.contracts, "NO_POINT_IN_TIME_CONTRACT")
        return parse_product(self.contracts[symbol]["instrument"])

    def _book(self, row, depth, product):
        symbol = row["symbol"]

        # The ranked snapshot may be several minutes old. Recheck both sides at admission.
        last = depth["received_ns"]
        with closing(tape.scan(self.root, symbol, "depth20@100ms", last, last + 1)) as frames:
            observed = next(
                (
                    x
                    for x in frames
                    if x["update_id"] == depth["update_id"] and x["epoch"] == depth["epoch"]
                ),
                None,
            )
        require(
            observed and observed["data"]["b"] and observed["data"]["a"], "MISSING_DECISION_BOOK"
        )
        book = observed["data"]
        checks = economics(
            product,
            dict(
                quoteVolume=row["quoteVolume"], count=row["tradeCount"], closeTime=row["tickerMs"]
            ),
            dict(
                bidPrice=book["b"][0][0],
                bidQty=book["b"][0][1],
                askPrice=book["a"][0][0],
                askQty=book["a"][0][1],
                time=book["E"],
            ),
            self.now // MS,
            Policy(**self.snapshot["policy"]),
            ticker_as_of_ms=self.snapshot["observedMs"],
        )
        blockers = tuple(checks["reasons"])
        if blockers:
            return Check("BLOCKED", ("LIQUIDITY_CHANGED", *blockers), checks)
        return Check("PAPER_IOC", (), checks)
