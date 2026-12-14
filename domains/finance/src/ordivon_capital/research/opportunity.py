"""Cash-conserving attribution to connected, half-open exposure intervals."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal as D
from decimal import localcontext
from typing import Literal

from ordivon_capital.markets.usdm_public import valid_symbol
from ordivon_capital.research.perp_experiment import CAPITAL, digest
from ordivon_capital.trading.usdm_protocol import require

Side = Literal["LONG", "SHORT"]
Window = Literal["validation", "historicalOOS", "forwardPaper", "executionPaper"]
CASH = ("grossUSDT", "feesUSDT", "slippageUSDT", "fundingUSDT", "turnoverUSDT", "netUSDT")
ZERO = D(0)


def amount(value: D) -> str:
    return format(value, "f") if value else "0"


def total(rows: list[dict]) -> dict[str, str]:
    return {k: amount(sum((D(r[k]) for r in rows), ZERO)) for k in CASH}


@dataclass(frozen=True, slots=True)
class Trip:
    source: str
    symbol: str
    start_ns: int
    end_ns: int
    quantity: D
    entry_notional: D
    exit_notional: D
    fees: D
    slippage: D
    funding: D
    reason: str

    def record(self) -> dict:
        require(
            valid_symbol(self.symbol) and 0 < self.start_ns < self.end_ns and self.quantity != 0,
            "BAD_EXPOSURE",
        )
        require(
            min(self.fees, self.slippage) >= 0 and min(self.entry_notional, self.exit_notional) > 0,
            "BAD_CASHFLOW",
        )
        gross = (self.exit_notional - self.entry_notional) * (1 if self.quantity > 0 else -1)
        net = gross + self.funding - self.fees - self.slippage
        return dict(
            source=self.source,
            symbol=self.symbol,
            side="LONG" if self.quantity > 0 else "SHORT",
            startNs=self.start_ns,
            endExclusiveNs=self.end_ns,
            signedQuantity=amount(self.quantity),
            entryPrice=amount(self.entry_notional / abs(self.quantity)),
            exitPrice=amount(self.exit_notional / abs(self.quantity)),
            exitReason=self.reason,
            grossUSDT=amount(gross),
            feesUSDT=amount(self.fees),
            slippageUSDT=amount(self.slippage),
            fundingUSDT=amount(self.funding),
            turnoverUSDT=amount(self.entry_notional + self.exit_notional),
            netUSDT=amount(net),
        )


def components(trips: list[Trip]) -> list[dict]:
    """Interval connected components. Adjacency alone does not establish independence."""
    groups = []
    seen = set()
    for trip in sorted(trips, key=lambda t: (t.start_ns, t.symbol, t.source)):
        require(trip.source not in seen, "DUPLICATE_ATTRIBUTION")
        seen.add(trip.source)
        if not groups or trip.start_ns >= groups[-1]["endExclusiveNs"]:
            groups.append(dict(startNs=trip.start_ns, endExclusiveNs=trip.end_ns, trades=[]))
        g = groups[-1]
        g["trades"].append(trip.record())
        g["endExclusiveNs"] = max(g["endExclusiveNs"], trip.end_ns)
    for g in groups:
        g.update(total(g["trades"]))
        g.update(symbols=sorted({r["symbol"] for r in g["trades"]}), groupId=digest(g))
    return groups


def ratio(n: D | int, d: D | int) -> str | None:
    return amount((D(n) / D(d)).quantize(D("1e-12"))) if d else None


def deletion_stress(groups: list[dict]) -> list[dict]:
    """Exact extrema after deleting each possible consecutive block in receipt order."""
    n = len(groups)
    prefix = [ZERO]
    for group in groups:
        prefix.append(prefix[-1] + D(group["netUSDT"]))
    rows = []
    for k in (1, 2, 4, 8, 16, 32, 64):
        if k * 2 > n:
            break
        kept = [prefix[-1] - (prefix[i + k] - prefix[i]) for i in range(n - k + 1)]
        low, high = min(kept), max(kept)
        rows.append(
            dict(
                omitGroups=k,
                windows=len(kept),
                lowestMeanUSDT=ratio(low, n - k),
                highestMeanUSDT=ratio(high, n - k),
                spansZero=low <= 0 <= high,
                mostInfluentialStartNs=groups[kept.index(low)]["startNs"],
            )
        )
    return rows


def distribution(groups: list[dict]) -> dict:
    """One observation per component. ES uses the existing historical loss estimator."""

    xs = sorted(D(g["netUSDT"]) for g in groups)
    n = len(xs)
    gains = [x for x in xs if x > 0]
    losses = [-x for x in xs if x < 0]
    net = sum(xs, ZERO)
    best_two = sum(xs[-2:], ZERO)
    es = None
    if n >= 20:
        from ordivon_capital.risk.tail_risk import historical_expected_shortfall

        risk = historical_expected_shortfall([float(x / CAPITAL) for x in xs], confidence=0.95)
        es = amount(D(risk["expectedShortfallLossFraction"]) * CAPITAL)
    return dict(
        groupCount=n,
        consecutiveDeletionStress=deletion_stress(groups),
        tradeCount=sum(len(g["trades"]) for g in groups),
        independentGroupsAssumed=False,
        wins=len(gains),
        losses=len(losses),
        winRate=ratio(len(gains), n),
        meanUSDT=ratio(net, n),
        payoffRatio=ratio(sum(gains) * len(losses), sum(losses) * len(gains)),
        quantilesUSDT={
            f"p{p:02}": amount(xs[(p * n - 1) // 100]) if n else None for p in [5, 25, 50, 75, 95]
        },
        quantileMethod="INVERTED_EMPIRICAL_CDF",
        tailStatus="EMPTY" if not n else "INSUFFICIENT_GROUPS" if n < 20 else "DESCRIPTIVE_ONLY",
        minimumGroupsForTail=20,
        expectedShortfall95USDT=es,
        bestUSDT=amount(xs[-1]) if n else None,
        worstUSDT=amount(xs[0]) if n else None,
        shareOfNetBestTwo=ratio(best_two, net) if net > 0 and n >= 2 else None,
        excludingBestTwoUSDT=amount(net - best_two) if n >= 2 else None,
        **total(groups),
    )


def page(
    groups: list[dict], symbol: str | None, side: Side | None, limit: int, offset: int
) -> dict:
    require(symbol is None or valid_symbol(symbol), "UNKNOWN_SYMBOL")
    require(side is None or side in ("LONG", "SHORT"), "UNKNOWN_SIDE")
    require(
        type(limit) is int and 0 <= limit <= 100 and type(offset) is int and offset >= 0,
        "INVALID_PAGE",
    )
    subset = [
        group
        for group in groups
        if any(
            (not symbol or trade["symbol"] == symbol) and (not side or trade["side"] == side)
            for trade in group["trades"]
        )
    ]
    end = offset + limit
    with localcontext(prec=70):
        return dict(
            distribution=distribution(subset),
            groups=subset[offset:end],
            nextOffset=end if limit and end < len(subset) else None,
            financialWrites=False,
            selection="WHOLE_GROUP_CONTAINING_MATCHING_LEG",
        )
