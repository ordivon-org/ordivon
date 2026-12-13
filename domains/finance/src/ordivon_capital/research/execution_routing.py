from collections import Counter
from decimal import Decimal as D
from decimal import localcontext
from enum import IntEnum
from typing import Literal, TypedDict

from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.trading.usdm_protocol import require

Style = Literal["TAKER", "MAKER"]
PROBES: list[Style] = ["TAKER", "MAKER", "MAKER"]


class Route(IntEnum):
    ABSTAIN = 0
    TAKER = 1
    MAKER = 2


def route(fresh, eligible, pg, capture, sparse, probe, queue, take, make) -> Route:
    require(
        all(
            type(x) is bool
            for x in (fresh, eligible, pg, capture, sparse, probe, queue, take, make)
        ),
        "INVALID_ROUTE",
    )
    if not (fresh and eligible and pg and capture):
        return Route.ABSTAIN
    if sparse:
        if not probe or take or make:
            return Route.ABSTAIN
        return Route.MAKER if queue else Route.TAKER
    if take == make:
        return Route.ABSTAIN
    return Route.MAKER if make else Route.TAKER


class QueueReceipt(TypedDict):
    state: Literal["PENDING", "UNAVAILABLE", "NO_FILL", "PARTIAL", "FILLED"]
    ordinal: int
    holdMs: int
    mode: Literal["PROBE", "SELECT"]
    symbol: str
    side: Literal["LONG", "SHORT"]
    requested: str
    filled: str | None
    grossUSDT: str | None
    feesUSDT: str | None
    netUSDT: str | None
    decisionReceipt: str
    settlementReceipt: str | None
    reasons: list[str]


class QueueLedger(TypedDict):
    source: Literal["PRECOMMITTED_PAPER_QUEUE"]
    outcomes: dict[str, int]
    pending: int
    unresolved: int
    fillCount: int
    grossUSDT: str
    feesUSDT: str
    netUSDT: str
    digest: str
    fundingIncluded: Literal[False]
    financialWrites: Literal[False]


def receipt(ordinal, decision, panel, bundle) -> QueueReceipt:
    spec = next(t["plan"] for t in panel["trials"] if t["holdMs"] == panel["holdMs"])
    r = QueueReceipt(
        ordinal=ordinal,
        decisionReceipt=decision,
        holdMs=panel["holdMs"],
        symbol=spec["symbol"],
        side=spec["side"],
        requested=spec["quantity"],
        mode=panel["mode"],
        state="PENDING",
        settlementReceipt=None,
        filled=None,
        netUSDT=None,
        grossUSDT=None,
        feesUSDT=None,
        reasons=[],
    )
    if bundle is None:
        return r
    require(bundle["decisionReceipt"] == decision and bundle["ordinal"] == ordinal, "QUEUE_BINDING")
    o = next(o for o in bundle["outcomes"] if o["holdMs"] == panel["holdMs"])
    p = o["passive"]
    r.update(
        settlementReceipt=digest(bundle), state="UNAVAILABLE", reasons=(p or o)["reasons"] or []
    )
    if not p or p["state"] == "UNAVAILABLE":
        if not r["reasons"]:
            r["reasons"] = ["NO_PAIRED_EXIT"]
        return r

    with localcontext(prec=80):
        requested = D(r["requested"])
        filled = D(p["filled"])
        entry_fee = D(p["makerFeeUSDT"])
        exit_fee = D(p["exitFeeUSDT"])
        fees = entry_fee + exit_fee
        gross = D(p["grossUSDT"])
        net = D(p["netUSDT"])
        require(
            o["state"] == "CLOSED"
            and p["requested"] == r["requested"]
            and 0 <= filled <= requested
            and p["state"]
            == ("FILLED" if filled == requested else "PARTIAL" if filled else "NO_FILL")
            and min(entry_fee, exit_fee) >= 0
            and net == gross - fees
            and entry_fee == D(p["makerPrice"]) * filled * D(p["policy"]["makerFee"])
            and D(p["deltaUSDT"]) == net - D(p["takerNetUSDT"])
            and (filled or gross == fees == 0),
            "QUEUE_CONSERVATION",
        )
        r.update(
            state=p["state"],
            filled=p["filled"],
            netUSDT=p["netUSDT"],
            grossUSDT=p["grossUSDT"],
            feesUSDT=format(fees, "f"),
        )
    return r


def ledger(panels, labels):
    rows = {
        n: receipt(n, key, p, labels.get(n))
        for n, (key, p) in panels.items()
        if p.get("route") == "MAKER"
    }
    counts = Counter(x["state"] for x in rows.values())
    with localcontext(prec=80):

        def total(k):
            return format(sum((D(x[k]) for x in rows.values() if x[k] is not None), D(0)), "f")

        return QueueLedger(
            source="PRECOMMITTED_PAPER_QUEUE",
            outcomes=dict(counts),
            pending=counts["PENDING"],
            unresolved=counts["UNAVAILABLE"],
            fillCount=2 * (counts["PARTIAL"] + counts["FILLED"]),
            grossUSDT=total("grossUSDT"),
            netUSDT=total("netUSDT"),
            feesUSDT=total("feesUSDT"),
            digest=digest(list(rows.values())),
            fundingIncluded=False,
            financialWrites=False,
        ), rows
