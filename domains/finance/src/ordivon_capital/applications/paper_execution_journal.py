"""Paper-only event journal over the existing atomic PostgreSQL Accounting API.

Frozen quote -> intent -> native Sandbox full fill -> durable virtual cash effect.
An uncommitted simulated fill has no durable economic effect and is replayable.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal as D

import psycopg

from ordivon_capital.accounting.postgres_ledger import PostgresAccountingLedger
from ordivon_capital.accounting.substrate import LedgerApplyStatus as S
from ordivon_capital.applications.paper_hourly_history import latest_complete_close
from ordivon_capital.markets.market_sensors import qualified_public_bbo

LOT = D("0.01")
FEE = D("0.01")
SCALE = 10**8
SEED = 10000 * SCALE
SYMBOL = "ETHUSDT.PAPER"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def minor(value: D) -> int:
    scaled = value * SCALE
    require(scaled.is_finite() and scaled == scaled.to_integral_value(), "non-exact minor units")
    return int(scaled)


@dataclass(frozen=True)
class FrozenQuote:
    ts: int
    bid: str
    ask: str
    bid_size: str
    ask_size: str

    @classmethod
    def parse(cls, d: dict) -> FrozenQuote:
        require(set(d) == {"ts", "bid", "ask", "bid_size", "ask_size"}, "invalid frozen quote")
        require(type(d["ts"]) is int and d["ts"] > 0, "invalid quote timestamp")
        require(all(isinstance(d[k], str) for k in ("bid", "ask", "bid_size", "ask_size")), "non-exact quote")
        bid, ask = qualified_public_bbo(d["bid"], d["ask"], source=SYMBOL)
        sizes = [D(d[k]) for k in ("bid_size", "ask_size")]
        require(all(x.is_finite() and x > 0 for x in sizes), "invalid quote size")
        require(all(x == x.quantize(D(".00000001")) for x in (bid, ask, *sizes)), "unsupported quote precision")
        return cls(d["ts"], *(format(x, ".8f") for x in (bid, ask, *sizes)))

    def document(self) -> dict:
        return dict(ts=self.ts, bid=self.bid, ask=self.ask, bid_size=self.bid_size, ask_size=self.ask_size)


@dataclass(frozen=True)
class Intent:
    identity: str
    close_ms: int
    target: int
    side: int
    quote: FrozenQuote

    def document(self) -> dict:
        return {"kind": "paper_intent", "instrument": SYMBOL, "close_ms": self.close_ms,
                "target": self.target, "side": self.side, "qty": str(LOT), "quote": self.quote.document()}

    @classmethod
    def parse(cls, identity: str, d: dict) -> Intent:
        require(type(d.get("side")) is int and d["side"] in (-1, 1), "invalid intent side")
        require(type(d.get("target")) is int and d["target"] in (0, 1, 2), "invalid intent target")
        require(type(d.get("close_ms")) is int and d["close_ms"] >= 0, "invalid intent close")
        obj = cls(identity, d["close_ms"], d["target"], d["side"], FrozenQuote.parse(d["quote"]))
        require(obj.document() == d, "invalid intent payload")
        require(obj.close_ms == latest_complete_close(obj.quote.ts // 1000000), "intent quote not bound to completed hour")
        require(D(obj.quote.ask_size if obj.side == 1 else obj.quote.bid_size) >= LOT, "insufficient frozen depth")
        minor(obj.cash_delta())
        return obj

    def expected_fill(self) -> dict:
        return {"kind": "sandbox_fill", "intent": self.identity, "side": self.side, "qty": str(LOT),
                "px": self.quote.ask if self.side == 1 else self.quote.bid, "fee": str(FEE)}

    def cash_delta(self) -> D:
        return -self.side * LOT * D(self.expected_fill()["px"]) - FEE


def verified_rows(db, stream, cursor):
    rows = db.execute(
        "SELECT sequence,event_id,predecessor,document,cash_delta "
        "FROM ordivon_capital.paper_event_receipts WHERE stream_id=%s ORDER BY sequence",
        (stream,),
    ).fetchall()
    previous = ""
    for i, (seq, identity, pred, _document, _delta) in enumerate(rows, 1):
        require(seq == i and pred == previous, "broken event chain")
        previous = identity
    require(cursor == ((rows[-1][0], rows[-1][1]) if rows else None), "cursor changed")
    return rows



def verified_balance(wallet, counter):
    require(wallet.credits_posted == counter.debits_posted and wallet.debits_posted == counter.credits_posted,
            "unbalanced paper ledger")
    require(wallet.debits_pending == wallet.credits_pending == counter.debits_pending == counter.credits_pending == 0,
            "pending virtual cash")
    return wallet.credits_posted - wallet.debits_posted


class Journal:
    def __init__(self, dsn: str, stream: str, ledger: PostgresAccountingLedger, *, owner=None):
        self.owner=owner
        self.dsn, self.stream, self.ledger = dsn, stream, ledger
        self.cursor = ledger.paper_event_cursor(stream)

    def rows(self) -> list[tuple]:
        with psycopg.connect(self.dsn) as db:
            return verified_rows(db, self.stream, self.cursor)

    def append(self, identity: str, doc: dict, delta: int = 0, *, account_effect=None) -> None:
        status, seq = self.ledger.commit_paper_event(
            stream_id=self.stream, event_id=identity, predecessor=self.cursor[1] if self.cursor else None,
            document=doc, cash_delta_minor=delta, owner=self.owner,account_effect=account_effect,
        )
        require(status == S.CREATED, "event commit did not create a new receipt")
        self.cursor = (seq, identity)

    def balance(self) -> int:
        wallet, counter = (self.ledger.account(a) for a in self.ledger.paper_account_ids(self.stream))
        return verified_balance(wallet, counter)


def lock_key(stream: str) -> int:
    return int.from_bytes(hashlib.sha256(("capital:paper-service:" + stream).encode()).digest()[:8], "big", signed=True)


def load_execution(journal: Journal) -> tuple[list[Intent], Intent | None, int, int]:
    if journal.cursor is None:
        journal.append("seed", {"kind": "seed", "cash_minor": SEED, "minor_scale": 8}, SEED)
    return fold_execution(journal.rows(), journal.balance())


def fold_execution(rows, balance: int) -> tuple[list[Intent], Intent | None, int, int]:
    require(bool(rows), "missing seed")
    require(rows[0][1:3] == ("seed", "") and json.loads(rows[0][3]) == {
        "kind": "seed", "cash_minor": SEED, "minor_scale": 8} and rows[0][4] == SEED, "invalid seed")
    settled = []
    pending = None
    cash, units = SEED, 0
    for _seq, identity, _pred, raw, delta in rows[1:]:
        d = json.loads(raw)
        if d.get("kind") == "paper_intent":
            require(pending is None and identity == f"intent:{len(settled)+1}" and delta == 0, "invalid intent order")
            pending = Intent.parse(identity, d)
            require(pending.side == (1 if pending.target > units else -1) and pending.target != units,
                    "intent contradicts target")
            require(0 <= units + pending.side <= 2 and cash + minor(pending.cash_delta()) >= 0,
                    "virtual exposure outside bound")
        elif d.get("kind") == "sandbox_fill":
            require(pending is not None and identity == "fill:" + pending.identity, "orphan fill")
            require(d == pending.expected_fill() and delta == minor(pending.cash_delta()), "fill mismatch")
            cash += int(delta)
            units += pending.side
            settled.append(pending)
            pending = None
        else:
            raise RuntimeError("unknown execution event")
    require(balance == cash, "independent cash fold differs from ledger")
    return settled, pending, cash, units
