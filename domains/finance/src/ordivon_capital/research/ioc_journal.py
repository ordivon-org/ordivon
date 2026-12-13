"""Replay the latest verified revision once per simulated IOC. No account effects."""

from decimal import Decimal as D
from decimal import localcontext
from typing import Literal, TypedDict

from ordivon_capital.research.opportunity import Side
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.trading.usdm_protocol import canonical, decimal, require


class OpenPosition(TypedDict):
    opportunity: str
    receipt: str
    symbol: str
    side: Side
    signedQuantity: str
    signedBasisUSDT: str
    feesUSDT: str
    realizedNetUSDT: str
    standing: Literal["OPEN", "INCOMPLETE"]


class ExecutionLedger(TypedDict):
    scope: Literal["EXPERIMENT_ALL_HEADS"]
    method: Literal["FIFO"]
    fundingIncluded: Literal[False]
    orderCount: int
    fillCount: int
    feesUSDT: str
    signedBasisUSDT: str
    syntheticCashFlowUSDT: str
    realizedNetUSDT: str
    unresolvedCount: int
    openPositions: list[OpenPosition]
    journalDigest: str


def _cash(value: D) -> str:
    return canonical(str(value))


def _post(evidence):
    """Debit entry basis, release lots FIFO, expense commissions as incurred."""
    side = 1 if evidence["leg"] == "LONG" else -1
    entry = evidence["entry"]
    exit_leg = evidence["exit"]
    fees = decimal(evidence["feesUSDT"])
    reduced = decimal(exit_leg["filled"]) if exit_leg else D(0)
    proceeds = decimal(exit_leg["notionalUSDT"]) if exit_leg else D(0)
    cost = decimal(entry["notionalUSDT"]) if entry else D(0)
    matched = carried = inventory = D(0)
    for fill in entry["fills"] if entry else ():
        qty = decimal(fill["quantity"])
        unit = decimal(fill["price"])
        released = min(reduced, qty)
        reduced -= released
        matched += released * unit
        carried += (qty - released) * unit
        inventory += qty - released
    cash = side * (proceeds - cost) - fees
    realized = side * (proceeds - matched) - fees
    require(
        reduced == 0
        and inventory == decimal(evidence["remaining"])
        and cash + side * carried == realized,
        "IOC_UNBALANCED",
    )
    if evidence["state"] == "CLOSED":
        require(inventory == 0 and realized == decimal(evidence["netUSDT"]), "IOC_CLOSE_IMBALANCE")
    return side * inventory, side * carried, fees, cash, realized


def execution_ledger(heads: list[dict]) -> ExecutionLedger:
    """Inputs are chain-verified PG heads, not all historical amendments."""
    seen = set()
    positions = []
    fill_count = order_count = unresolved = 0
    cash = basis = fees = realized = D(0)
    journal = []
    with localcontext(prec=72):
        for row in sorted(heads, key=lambda r: r["opportunity"]):
            oid = row["opportunity"]
            require(oid not in seen, "DUPLICATE_IOC_HEAD")
            seen.add(oid)
            state = row["state"]
            unresolved += state in ("REGISTERED", "INCOMPLETE", "OPEN")
            legs = []
            journal.append([oid, row["receipt"], legs])
            if state == "REGISTERED":
                continue
            evidence = row["evidence"]
            qty, book, cost, flow, net = _post(evidence)
            for role in ("entry", "exit"):
                leg = evidence[role]
                if leg is None:
                    continue
                order_count += 1
                fill_count += len(leg["fills"])
                # One strictly ordered level per price per order in this simulator.
                legs.append([role, leg["status"], leg["fills"]])
            fees += cost
            cash += flow
            basis += book
            realized += net
            if qty:
                require(state in ("OPEN", "INCOMPLETE"), "IOC_ORPHAN_INVENTORY")
                positions.append(
                    OpenPosition(
                        opportunity=oid,
                        receipt=row["receipt"],
                        symbol=evidence["symbol"],
                        side=evidence["leg"],
                        signedQuantity=_cash(qty),
                        signedBasisUSDT=_cash(book),
                        feesUSDT=_cash(cost),
                        realizedNetUSDT=_cash(net),
                        standing=state,
                    )
                )
        require(cash + basis == realized, "IOC_LEDGER_IMBALANCE")
        return ExecutionLedger(
            scope="EXPERIMENT_ALL_HEADS",
            method="FIFO",
            fundingIncluded=False,
            orderCount=order_count,
            fillCount=fill_count,
            feesUSDT=_cash(fees),
            signedBasisUSDT=_cash(basis),
            syntheticCashFlowUSDT=_cash(cash),
            realizedNetUSDT=_cash(realized),
            unresolvedCount=unresolved,
            openPositions=positions,
            journalDigest=digest(["ioc.fifo.v1", journal]),
        )
