"""Typed, non-trading Finance operations for agent clients."""

import hashlib
import json
import math
import os
import subprocess
import time
from decimal import Decimal as D
from pathlib import Path
from typing import Annotated, Literal

from finance_equity_perp_mcp import (
    PerpetualPaperReadback,
    UsdmRecovery,
)
from finance_equity_perp_mcp import (
    finance_equity_perp_paper_recovery as paper,
)
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from ordivon_capital.applications.paper_hourly_history import latest_complete_close
from ordivon_capital.research.experiment_protocol import (
    assess_holdout_evidence,
    freeze_experiment_plan,
)
from ordivon_capital.trading.usdm_protocol import SYMBOLS, Intent

ROOT = Path(__file__).resolve().parents[1]
PAPER = Path("/opt/ordivon/capital-equity-perp-paper/current")
Symbol = Literal["QQQUSDT", "SPYUSDT", "UVXYUSDT"]
Leg = Literal["LONG", "SHORT"]
Amount = Annotated[str, Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,8})?$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def worker(op, **params):
    python = PAPER / ".venv/bin/python" if op == "replay" else ROOT / ".venv/bin/python"
    env = dict(
        PYTHONPATH=f"{ROOT}/src:{ROOT}/tools/nautilus_rc9",
        PYTHONDONTWRITEBYTECODE="1",
        OPENBLAS_NUM_THREADS="1",
        PATH="/usr/bin:/bin",
    )
    if op == "receipt" and "ORDIVON_CAPITAL_USDM_PG_DSN" in os.environ:
        env["ORDIVON_CAPITAL_USDM_PG_DSN"] = os.environ["ORDIVON_CAPITAL_USDM_PG_DSN"]
    try:
        proc = subprocess.run(
            [str(python), str(ROOT / "tools/finance_diagnostics.py")],
            env=env,
            input=json.dumps([op, params]),
            capture_output=True,
            text=True,
            check=True,
            timeout=35,
        )
        return json.loads(proc.stdout)
    except ValueError, subprocess.SubprocessError, OSError:
        raise ValueError(op.upper() + "_EVIDENCE_UNAVAILABLE") from None


class Diagnostic(BaseModel):
    financialWrites: Literal[False] = False


class PaperState(BaseModel):
    configHash: str
    activeRevision: str | None
    lastBar: int | None
    journal: PerpetualPaperReadback
    blockers: list[str]
    realizedPlusFundingLessFeesMinor: int | None
    nextAction: str


class Runtime(Diagnostic):
    sourceCommit: str | None
    deployedCommit: str | None
    observerCommit: str | None
    observer: UsdmRecovery
    paper: dict[str, PaperState]
    blockers: list[str]
    strategyPromotion: Literal["PAPER_ONLY"] = "PAPER_ONLY"


def revision():
    try:
        if (ROOT / "REVISION").exists():
            return (ROOT / "REVISION").read_text().strip()
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=2, stderr=subprocess.DEVNULL
        ).strip()
    except OSError, subprocess.SubprocessError:
        return None


def active_revision(unit):
    try:
        pid = int(
            subprocess.check_output(
                ["systemctl", "show", unit, "-p", "MainPID", "--value"], timeout=2
            )
        )
        if pid > 0:
            return Path(f"/proc/{pid}/cwd").resolve(strict=True).parents[1].name
    except OSError, ValueError, IndexError, subprocess.SubprocessError:
        pass
    return None


def inspect_paper(symbol, source, deployed):
    journal = paper(symbol)
    active = active_revision(f"ordivon-capital-equity-perp-paper@{symbol}.service")
    sub = Path("config/equity_perp_paper") / (symbol + ".json")
    cfg = (ROOT / sub).read_bytes()
    live = PAPER / "domains/capital" / sub
    blocks = []
    if not source or source != deployed or not live.is_file() or live.read_bytes() != cfg:
        blocks.append("ALIGN_PAPER_RELEASE")
    if not journal.service_active:
        blocks.append("CHECK_SERVICE")
    elif not active or active != deployed:
        blocks.append("RESTART_STALE_WORKER")
    if journal.status != "VERIFIED":
        blocks.append("VERIFY_PG_JOURNAL")
    if journal.pending:
        blocks.append("MATCH_FROZEN_PAPER_INTENT")
    bar = int(journal.policy_cursor[1].removeprefix("bar:")) if journal.policy_cursor else None
    if bar != latest_complete_close(time.time_ns() // 1000000):
        blocks.append("SYNC_COMPLETED_BARS")
    amounts = (journal.realized_minor, journal.funding_minor, journal.fees_minor)
    return PaperState(
        configHash="sha256:" + hashlib.sha256(cfg).hexdigest(),
        activeRevision=active,
        journal=journal,
        lastBar=bar,
        blockers=blocks,
        realizedPlusFundingLessFeesMinor=None
        if None in amounts
        else amounts[0] + amounts[1] - amounts[2],
        nextAction=blocks[0] if blocks else journal.resume or "CHECK_PG",
    )


class Market(Diagnostic):
    symbol: Symbol
    ts: int
    markTime: int
    mark: str
    index: str
    fundingTime: int
    lastFundingRate: str
    markIndexBasisBps: str
    bestBid: str
    bestAsk: str
    spread: str
    depth: dict[str, list[tuple[str, str]]]
    session: str
    underlyingFreshness: str
    minimumNotional: str
    sizeStep: str
    tick: str


class Preview(Diagnostic):
    market: Market
    action: str
    notionalUSDT: str
    riskNotionalUSDT: str
    quantity: str
    limitPrice: str
    side: Literal["BUY", "SELL"]
    leg: Leg
    reinvestableMinor: int | None
    feeRate: str | None = None
    feesObservedAtMs: int | None = None
    estimatedQuantity: str | None = None
    unfilledAtObservedDepth: str | None = None
    estimatedFeeUSDT: str | None = None
    vwap: str | None = None
    slippageBps: str | None = None
    openCapacityUSDT: str | None
    availableWithinBudgetUSDT: str | None
    rejectReasons: list[str]
    submissionAllowed: Literal[False] = False


def constraints(order, session, mark):
    if session.phase != "READY" or not session.ownerPresent or session.positions is None:
        return ["SESSION_RECONCILIATION_REQUIRED"]
    same = session.positions.get(order.symbol + ":" + order.leg, "0")
    opposite = "LONG" if order.leg == "SHORT" else "SHORT"
    if not order.opening:
        return ["REDUCTION_EXCEEDS_LEG"] if D(same) < D(order.quantity) else []
    reasons = []
    if D(session.positions.get(order.symbol + ":" + opposite, "0")):
        reasons.append("FLATTEN_OPPOSITE_LEG_FIRST")
    if session.availableWithinBudgetUSDT is None or D(order.quantity) * max(
        D(mark), D(order.price)
    ) > D(session.availableWithinBudgetUSDT):
        reasons.append("INSUFFICIENT_AVAILABLE_BUDGET")
    return reasons


class Decision(Diagnostic):
    symbol: Symbol
    lastBar: int | None
    targetLots: int | None
    currentLots: int | None = None
    state: Literal["BLOCKED", "AT_TARGET", "PREVIEW"]
    intent: dict[str, str] | None = None
    mark: str | None = None
    reasons: list[str] = Field(default_factory=list)
    submissionAllowed: Literal[False] = False


class Receipt(BaseModel):
    orderStatus: str
    symbol: Symbol | None = None
    cancelClaimed: bool | None = None
    confirmedFills: int | None = None
    pendingFills: int | None = None
    confirmedQuantity: str | None = None
    reportedQuantity: str | None = None
    missingQuantity: str | None = None
    ledgerDeltaMinor: int | None = None
    nextRead: str


class Explanation(Diagnostic):
    phase: str
    lastVerifiedCursor: int | None
    reasons: list[str]
    unknownOrders: int | None
    pendingFills: int | None
    confirmedFills: int | None
    capitalFlowMinor: int | None
    walletChangeMinor: int | None
    ledgerDeltaMinor: int | None
    order: Receipt | None
    nextRead: str


class Snapshot(BaseModel):
    digest: Digest
    source: str
    lastBar: int
    bars: int
    targets: dict[str, int]


class Stress(Diagnostic):
    digest: Digest
    weights: dict[str, float]
    lastBar: int
    hours: int
    grossExposure: float
    maxGrossShare: float | None
    adverseShock: float
    stressLossFraction: float
    tail: dict
    drift: dict[str, dict[str, str] | None]


class Replay(Diagnostic):
    symbol: Symbol
    leg: Leg
    atMs: int
    scope: str
    legs: list[dict]
    firstMismatch: str | None
    fillDelta: str
    feeDeltaMinor: int
    pnlDeltaMinor: int
    budgetDeltaMinor: int
    netMinor: int


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(Strict):
    sourceId: str
    snapshotDigest: str
    observedThrough: str
    availableAt: str


class Window(Strict):
    start: str
    end: str


class Windows(Strict):
    train: Window
    validation: Window
    holdout: Window


class Experiment(Strict):
    schemaVersion: Literal[1]
    kind: Literal["ordivon.capital.research.plan"]
    hypothesisId: str
    effectBoundary: Literal["RESEARCH_ONLY"]
    frozenAt: str
    codeRevision: str
    configDigest: str
    environmentDigest: str
    trialsPlanned: int
    baselineId: str
    metricDefinition: str
    partitions: Windows
    historicalSources: list[Source]


class Evidence(Strict):
    planDigest: str
    evaluatedAt: str
    observedThrough: str
    availableAt: str
    holdoutDigest: str
    trialsEvaluated: int
    multiplicityControl: str
    costModelDigest: str
    benchmarkEvidenceDigest: str
    independentReproduction: bool | None


class Assessment(Diagnostic):
    frozen: dict
    standing: Literal["UNKNOWN", "REJECTED", "REVIEW_REQUIRED"]
    reasons: list[str]
    capitalAllocationAuthorized: Literal[False]


def register(server, recovery, reachability):
    local = ToolAnnotations(read_only_hint=True, open_world_hint=False, destructive_hint=False)
    public = ToolAnnotations(read_only_hint=True, open_world_hint=True, destructive_hint=False)

    @server.tool(annotations=local)
    def finance_runtime_status() -> Runtime:
        """Start here. Compare installed and running revisions, PG cursors, Paper receipts and observer capacity. No strategy promotion."""
        source = revision()
        deployed = PAPER.resolve().name if PAPER.exists() else None
        observer = active_revision("ordivon-capital-usdm-observe.service")
        session = recovery()
        blocks = list(session.reasons)
        if not source or observer != source:
            blocks.append("CHECK_OBSERVER_RELEASE")
        if session.phase != "READY" or not session.ownerPresent:
            blocks.append("SESSION_RECONCILIATION_REQUIRED")
        if session.availableWithinBudgetUSDT is None:
            blocks.append("CAPACITY_UNKNOWN")
        elif not D(session.availableWithinBudgetUSDT):
            blocks.append("NO_AVAILABLE_BUDGET")
        return Runtime(
            sourceCommit=source,
            deployedCommit=deployed,
            observerCommit=observer,
            observer=session.model_dump(),
            paper={s: inspect_paper(s, source, deployed) for s in sorted(SYMBOLS)},
            blockers=blocks + ["NO_PROMOTED_STRATEGY"],
        )

    @server.tool(annotations=public)
    def finance_strategy_intent(symbol: Symbol) -> Decision:
        """Dry run a current verified Paper signal against settled USD-M quantities. Flat before reversal. No dispatch."""
        current = inspect_paper(
            symbol, revision(), PAPER.resolve().name if PAPER.exists() else None
        )
        view = recovery()
        blocks = list(current.blockers)
        base = dict(symbol=symbol, lastBar=current.lastBar, targetLots=current.journal.target_lots)
        if view.phase != "READY" or not view.ownerPresent or view.positions is None:
            blocks.append("SESSION_RECONCILIATION_REQUIRED")
        if blocks:
            return Decision(**base, state="BLOCKED", reasons=blocks)
        params = dict(
            symbol=symbol,
            positions=view.positions,
            bar=current.lastBar,
            target=current.journal.target,
        )
        result = worker("intent", **params)
        if result["state"] == "PREVIEW":
            result["reasons"] = [
                "NO_PROMOTED_STRATEGY",
                *constraints(Intent(**result["intent"]), view, result["mark"]),
            ]
        return Decision(**base, **result)

    @server.tool(annotations=public)
    def finance_market_context(symbol: Symbol) -> Market:
        """Public USD-M depth, basis, funding and reference XNYS calendar. Index is not a fresh underlying quote."""
        return Market(**worker("market", symbol=symbol))

    @server.tool(annotations=public)
    def finance_preview_order(
        symbol: Symbol, side: Literal["BUY", "SELL"], leg: Leg, quantity: Amount, price: Amount
    ) -> Preview:
        """Estimate hedge LIMIT IOC against 20 levels. Uses config taker fee and cached signed reads. Never sends an order."""
        order = Intent(symbol, "preview", side, leg, quantity, price)
        notional = D(quantity) * D(price)
        action = ("open_" if order.opening else "close_") + leg.lower()
        raw = worker(
            "market", symbol=symbol, terms=dict(side=side, leg=leg, quantity=quantity, price=price)
        )
        check = reachability("equity_perp", action, notional, symbol)
        session = recovery()
        mark = raw["market"]["mark"]
        reasons = raw.pop("rejectReasons") + list(check.reasons) + constraints(order, session, mark)
        if check.status == "UNSUPPORTED":
            reasons.append("UNSUPPORTED")
        return Preview(
            **raw,
            action=action,
            side=side,
            leg=leg,
            quantity=quantity,
            limitPrice=price,
            riskNotionalUSDT=format(D(quantity) * max(D(price), D(mark)), "f"),
            reinvestableMinor=session.reinvestableMinor,
            notionalUSDT=format(notional, "f"),
            openCapacityUSDT=session.openCapacityUSDT,
            availableWithinBudgetUSDT=session.availableWithinBudgetUSDT,
            rejectReasons=list(dict.fromkeys(reasons)),
        )

    @server.tool(annotations=local)
    def finance_explain_reconciliation(
        client_order_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_:-]{1,36}$")] | None = None,
    ) -> Explanation:
        """Inspect PG. Ledger delta excludes transfers. Wallet change includes them. Amounts in 1e-8 USDT."""
        view = recovery()
        order = Receipt(**worker("receipt", cid=client_order_id)) if client_order_id else None
        parts = [view.realizedMinor, view.fundingMinor, view.feesMinor]
        action = view.resume
        if view.ownerPresent:
            if view.unknownOrders:
                action = "LOOKUP_BY_CLIENT_ID"
            elif view.pendingFills:
                action = "VERIFY_TRADE_HISTORY"
            elif view.phase == "OPEN":
                action = "CHECK_ORDER"
            elif view.phase != "READY":
                action = "VERIFY_SNAPSHOT_AND_HISTORY"
        net = None if None in parts else parts[0] + parts[1] - parts[2]
        return Explanation(
            phase=view.phase,
            lastVerifiedCursor=view.cursorMs,
            reasons=view.reasons,
            unknownOrders=view.unknownOrders,
            pendingFills=view.pendingFills,
            confirmedFills=view.confirmedFills,
            capitalFlowMinor=view.capitalFlowMinor,
            walletChangeMinor=net + view.capitalFlowMinor
            if net is not None and view.capitalFlowMinor is not None
            else None,
            ledgerDeltaMinor=net,
            order=order,
            nextRead=order.nextRead if order and order.nextRead != "CHECK_SESSION" else action,
        )

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=True
        )
    )
    def finance_dataset_snapshot() -> Snapshot:
        """Store 169 consecutive closed hourly prices for all three instruments under their local SHA-256. Targets are cold starts."""
        return Snapshot(**worker("snapshot"))

    @server.tool(annotations=local)
    def finance_portfolio_stress(
        digest: Digest,
        qqq: float,
        spy: float,
        uvxy: float,
        adverse_shock: Annotated[float, Field(ge=0, le=1)] = 0.1,
    ) -> Stress:
        """Signed fractions of NAV. Historical hourly tail, pairwise drift and simultaneous adverse move. Price only, no costs."""
        weights = dict(QQQUSDT=qqq, SPYUSDT=spy, UVXYUSDT=uvxy)
        if not all(math.isfinite(v) for v in weights.values()):
            raise ValueError("invalid weight")
        return Stress(**worker("stress", digest=digest, weights=weights, shock=adverse_shock))

    @server.tool(annotations=public)
    def finance_compare_replay(symbol: Symbol, leg: Leg) -> Replay:
        """Compare Nautilus native fill checks and Paper vs USD-M projection at one frozen BBO. Synthetic open/reduce, no funding or signal validation."""
        return Replay(**worker("replay", symbol=symbol, leg=leg))

    @server.tool(annotations=local)
    def finance_review_experiment(plan: Experiment, result: Evidence | None = None) -> Assessment:
        """Hash the predeclared plan or verify matching holdout evidence. Caller-declared, no strategy promotion."""
        frozen = freeze_experiment_plan(plan.model_dump())
        verdict = assess_holdout_evidence(frozen, result.model_dump() if result else None)
        return Assessment(frozen=frozen, **verdict)
