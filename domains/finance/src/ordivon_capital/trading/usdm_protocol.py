"""Binance USD-M hedge-mode IOC orders and immutable economic facts."""

import re
from dataclasses import dataclass
from decimal import Decimal as D
from typing import Literal, TypedDict

SYMBOLS = frozenset({"QQQUSDT", "SPYUSDT", "UVXYUSDT"})
OPEN = {"NEW", "PARTIALLY_FILLED", "PENDING_CANCEL"}
TERMINAL = {"FILLED", "CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"}



IncomeKind = Literal["FUNDING_FEE", "TRANSFER"]
IncomeFailure = Literal[
    "INCOME_WINDOW_SATURATED", "INCOME_REQUEST_LIMIT", "INCOME_ID_CONFLICT",
    "INCOME_INVALID_RESPONSE", "INCOME_OUT_OF_RETENTION",
]


class IncomeHistoryIssue(TypedDict):
    reason: IncomeFailure
    kind: IncomeKind
    startMs: int
    endMs: int


class IncomeHistoryError(ValueError):
    """Coverage could not be established. Do not commit returned fragments."""

    def __init__(self, reason: IncomeFailure, kind: IncomeKind, start: int, end: int):
        self.issue = IncomeHistoryIssue(reason=reason, kind=kind, startMs=start, endMs=end)
        super().__init__(f"{reason}: conflicting income identity" if reason == "INCOME_ID_CONFLICT" else reason)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def decimal(value):
    require(isinstance(value, str), "expected exact decimal")
    n = D(value)
    require(n.is_finite(), "invalid number")
    return n


def minor(value):
    amount = decimal(value) * 100000000
    require(amount == amount.to_integral_value(), "non-exact USDT")
    return int(amount)


def canonical(raw):
    n = decimal(raw)
    return format(n.normalize(), "f") if n else "0"


@dataclass(frozen=True)
class Intent:
    symbol: str
    cid: str
    side: str
    leg: str
    quantity: str
    price: str

    def __post_init__(self):
        require(
            self.symbol in SYMBOLS and re.fullmatch("[A-Za-z0-9_:-]{1,36}", self.cid),
            "invalid order identity",
        )
        require(self.side in {"BUY", "SELL"} and self.leg in {"LONG", "SHORT"}, "invalid side")
        for field in (self.quantity, self.price):
            require(
                re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", field) and decimal(field) > 0,
                "invalid order terms",
            )

    @property
    def opening(self):
        return (self.leg == "LONG") == (self.side == "BUY")

    def wire(self):
        return dict(
            symbol=self.symbol,
            side=self.side,
            position_side=self.leg,
            type="LIMIT",
            time_in_force="IOC",
            price=self.price,
            quantity=self.quantity,
            new_client_order_id=self.cid,
            recv_window=5000,
        )


@dataclass(frozen=True)
class Fill:
    symbol: str
    oid: str
    tid: str
    ts: int
    side: str
    leg: str
    quantity: str
    price: str
    commission: str
    realized: str

    def __post_init__(self):
        require(
            self.oid.isdigit()
            and int(self.oid) > 0
            and self.tid.isdigit()
            and type(self.ts) is int
            and self.ts > 0,
            "invalid trade identity",
        )
        for key in ("quantity", "price", "commission", "realized"):
            object.__setattr__(self, key, canonical(getattr(self, key)))
        require(decimal(self.quantity) > 0 and decimal(self.price) > 0, "invalid trade")
        minor(self.commission)
        minor(self.realized)

    @classmethod
    def rest(cls, r):
        require(r["commission_asset"] == "USDT", "unreconciled commission asset")
        return cls(
            r["symbol"],
            str(r["order_id"]),
            str(r["id"]),
            r["time"],
            r["side"],
            r["position_side"],
            r["qty"],
            r["price"],
            r["commission"],
            r["realized_pnl"],
        )

    @classmethod
    def stream(cls, r):
        require(r["N"] == "USDT", "unreconciled commission asset")
        return cls(
            r["s"],
            str(r["i"]),
            str(r["t"]),
            r["T"],
            r["S"],
            r["ps"],
            r["l"],
            r["L"],
            r["n"],
            r["rp"],
        )

    def validate(self, order, oid):
        require(
            (self.symbol, self.side, self.leg, self.oid)
            == (order.symbol, order.side, order.leg, oid),
            "trade identity conflict",
        )
        require(
            (
                decimal(self.price) <= decimal(order.price)
                if order.side == "BUY"
                else decimal(self.price) >= decimal(order.price)
            ),
            "fill outside limit",
        )


def _income_id(value: str) -> bool:
    # IDs remain exact JSON strings in the ledger; use a canonical spelling
    # so +/-0 and leading zero substitutions cannot create separate identities.
    return (
        isinstance(value, str)
        and re.fullmatch(r"(?:0|-?[1-9][0-9]{0,18})", value) is not None
        and -(2**63) <= int(value) < 2**63
    )


@dataclass(frozen=True)
class Funding:
    symbol: str
    tid: str
    ts: int
    amount: str

    def __post_init__(self):
        require(
            self.symbol in SYMBOLS and _income_id(self.tid) and type(self.ts) is int and self.ts > 0,
            "invalid funding identity",
        )
        object.__setattr__(self, "amount", canonical(self.amount))
        minor(self.amount)


@dataclass(frozen=True)
class CapitalFlow:
    """One signed USDT TRANSFER in the wallet history, outside strategy returns."""

    tid: str
    ts: int
    amount: str

    def __post_init__(self):
        require(
            _income_id(self.tid) and type(self.ts) is int and self.ts > 0,
            "invalid capital identity",
        )
        object.__setattr__(self, "amount", canonical(self.amount))
        require(minor(self.amount) != 0, "empty capital flow")


@dataclass(frozen=True)
class Snapshot:
    ts: int
    cash: str
    positions: dict
    open_orders: set
    entries: dict | None = None


@dataclass(frozen=True)
class Report:
    oid: str
    status: str
    executed: str
    trades: list[Fill]

    def validate(self, order):
        require(
            self.oid.isdigit() and int(self.oid) > 0 and self.status in OPEN | TERMINAL,
            "unknown order status",
        )
        done, total = decimal(self.executed), decimal(order.quantity)
        require(
            0 <= done <= total and (self.status == "FILLED") == (done == total),
            "impossible cumulative execution",
        )
        require(self.status not in {"NEW", "REJECTED"} or not done, "unexpected execution")
        require(self.status != "PARTIALLY_FILLED" or done > 0, "empty partial fill")
        rows = {}
        for trade in self.trades:
            trade.validate(order, self.oid)
            require(rows.setdefault(trade.tid, trade) == trade, "conflicting trade id")
        require(
            sum(decimal(t.quantity) for t in rows.values()) == done, "incomplete trade coverage"
        )
        return list(rows.values())


def check_rules(order, record):
    require(
        record["symbol"] == order.symbol
        and record["status"] == "TRADING"
        and record["contract_type"] == "TRADIFI_PERPETUAL"
        and record["underlying_type"] == "EQUITY"
        and record["margin_asset"] == record["quote_asset"] == "USDT",
        "inactive instrument",
    )
    require(
        "IOC" in record["time_in_force"] and "LIMIT" in record["order_types"],
        "unsupported execution type",
    )
    filters = {
        r["filter_type"]: r
        for row in record["filters"]
        for r in [row.get("actual_instance") or row]
    }
    lot = filters["LOT_SIZE"]
    tick = filters["PRICE_FILTER"]
    size, price = decimal(order.quantity), decimal(order.price)
    require(
        decimal(lot["min_qty"]) <= size <= decimal(lot["max_qty"])
        and not size % decimal(lot["step_size"]),
        "invalid quantity",
    )
    require(
        decimal(tick["min_price"]) <= price <= decimal(tick["max_price"])
        and not price % decimal(tick["tick_size"]),
        "invalid price",
    )
    if order.opening:
        require(size * price >= decimal(filters["MIN_NOTIONAL"]["notional"]), "below venue minimum")
