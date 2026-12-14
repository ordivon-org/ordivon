"""Non-trading Finance capability and recovery interface for MCP clients."""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, get_args

from finance_agent_catalog import finance_list_instruments
from finance_catalog_ops import finance_catalog_status
from finance_effect_policy import EffectPolicy, effect_policy, finance_clock_refresh
from finance_equity_perp_mcp import (
    UsdmRecovery,
    finance_equity_perp_paper_recovery,
    registered_equity_perpetuals,
)
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

server = MCPServer("ordivon-finance")
catalog_read = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
server.tool(annotations=catalog_read)(finance_list_instruments)
server.tool(annotations=catalog_read)(finance_catalog_status)
server.tool(annotations=catalog_read)(finance_equity_perp_paper_recovery)
server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))(
    finance_clock_refresh
)


@server.tool(annotations=catalog_read)
def finance_usdm_recovery() -> UsdmRecovery:
    """Read the last committed Binance USD-M observation and restart cursor. READY refers only to reconciliation."""
    if not os.getenv("ORDIVON_CAPITAL_USDM_PG_DSN"):
        return UsdmRecovery(phase="UNCONFIGURED", resume="CONFIGURE_PG")
    try:
        raw = subprocess.check_output(
            [
                str(ROOT / ".venv/bin/python"),
                str(ROOT / "tools/usdm_account_session.py"),
                "--status",
            ],
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            stderr=subprocess.DEVNULL,
            timeout=9,
        )
        facts = json.loads(raw)
        resume = (
            "OBSERVE_OWNER"
            if facts.get("ownerPresent")
            else {"UNAVAILABLE": "CHECK_PG", "EMPTY": "BOOTSTRAP_FLAT"}.get(
                facts["phase"], "RECONNECT_AND_RECONCILE"
            )
        )
        return UsdmRecovery(**facts, resume=resume)
    except OSError, ValueError, KeyError, subprocess.SubprocessError:
        return UsdmRecovery(phase="UNAVAILABLE", resume="CHECK_PG")


Product = Literal["spot", "bstock", "usd_m", "equity_perp", "us_equity", "options", "coin_m"]
Action = Literal[
    "account_read",
    "open_orders_read",
    "recent_trades_read",
    "recent_income_read",
    "algo_orders_read",
    "position_read",
    "open",
    "close",
    "buy",
    "sell",
    "open_long",
    "open_short",
    "close_long",
    "close_short",
    "cancel_order",
    "cancel_algo",
    "order_test",
]
Symbol = Annotated[str, Field(pattern=r"^[A-Z0-9]{2,40}$")]
FAMILIES = {
    "spot": "spot",
    "bstock": "spot",
    "us_equity": "spot",
    "usd_m": "usdm",
    "equity_perp": "usdm",
}


Reason = Literal[
    "SYMBOL_REQUIRED",
    "SYMBOL_PRODUCT_MISMATCH",
    "NO_FREE_MARGIN",
    "ACCOUNT_TRADE_DISABLED",
    "TRADE_GRANT_UNVERIFIED",
    "INSTRUMENT_NOT_TRADING",
    "POSITION_SIDE_REQUIRED",
    "NO_REGISTERED_PRODUCT_ROUTE",
    "STALE_OBSERVATION",
    "NO_USABLE_OBSERVATION",
    "OWNER_PRECHECK_DISABLED",
    "UNPROBED_QUOTE_BUDGET",
    "VENUE_REJECTED_PROBE",
    "PROBE_FAILED",
    "NO_ACTION_SPECIFIC_PROBE",
    "GENERAL_ORDER_NOT_ADMITTED",
    "SESSION_RECONCILIATION_REQUIRED",
    "PROVIDER_WRITER_UNBOUND",
    "EFFECT_VERIFIER_UNAVAILABLE",
    "WRITE_AUTHORITY_UNVERIFIED",
    "CLOCK_RECHECK_REQUIRED",
    "NO_OBSERVED_OPEN_ORDER",
    "TRADE_GRANT_DISABLED",
    "ABOVE_STANDING_OWNER_CAP",
    "INSUFFICIENT_AVAILABLE_BUDGET",
    "FLATTEN_OPPOSITE_LEG_FIRST",
    "HEDGE_MODE_REQUIRED",
    "BELOW_VENUE_MINIMUM",
    "NO_POSITION_OR_FREE_BASE_TO_CLOSE",
]


def worker_env(*allowed):
    return {
        **{name: os.environ[name] for name in allowed if name in os.environ},
        "PYTHONPATH": str(ROOT / "src"),
    }


class PaperRun(BaseModel):
    symbol: str
    stream: str
    signal: str
    unit: Decimal
    clipLots: int
    mode: Literal["TECHNICAL_PAPER", "RECOVERY_ONLY"]


class Catalog(EffectPolicy):
    products: list[Product]
    actions: list[Action]
    paperEquityPerpetuals: list[PaperRun]
    goalEntry: Literal["finance_goal"] = "finance_goal"
    continuityEntry: Literal["finance_print_continuity"] = "finance_print_continuity"
    residualEntry: Literal["finance_flow_exit"] = "finance_flow_exit"
    flowEntry: Literal["finance_flow"] = "finance_flow"
    holdoutEntry: Literal["finance_flow_holdout"] = "finance_flow_holdout"
    signalEntry: Literal["finance_signal"] = "finance_signal"
    researchEntry: Literal["finance_next"] = "finance_next"
    paperIocDiscovery: Literal["finance_universe"] = "finance_universe"
    publicSubscription: Literal["finance_universe_focus"] = "finance_universe_focus"


@server.tool()
def finance_discover() -> Catalog:
    """Discover supported queries, Paper strategy and current owner policy."""
    from ordivon_capital.applications.equity_perp_paper_product import RunConfig

    runs = []
    for sym in registered_equity_perpetuals():
        cfg = RunConfig.load(ROOT / "config/equity_perp_paper" / (sym + ".json"))
        runs.append(
            PaperRun(
                symbol=sym,
                stream=cfg.stream,
                signal=cfg.signal,
                unit=Decimal(cfg.lot),
                clipLots=cfg.clip_lots,
                mode="TECHNICAL_PAPER" if cfg.signed else "RECOVERY_ONLY",
            )
        )
    return Catalog(
        products=list(get_args(Product)),
        actions=list(get_args(Action)),
        paperEquityPerpetuals=runs,
        **effect_policy(ROOT).model_dump(),
    )


class AccountGrants(BaseModel):
    enableReading: bool | None = None
    enableFutures: bool | None = None
    enableSpotAndMarginTrading: bool | None = None
    enableInternalTransfer: bool | None = None
    permitsUniversalTransfer: bool | None = None
    enableWithdrawals: bool | None = None


class Observation(BaseModel):
    grants: AccountGrants = Field(default_factory=AccountGrants)
    family: Literal["spot", "usdm"]
    status: Literal["OBSERVED", "UNAVAILABLE"]
    observedAt: str | None = None
    signedReads: dict[str, Literal["OK", "ERROR"]] = Field(default_factory=dict)


# Each MCP process owns its observation cache; reads never refresh order-test evidence.
recent_reads = {}


@server.tool()
def finance_observe_account(
    family: Literal["spot", "usdm"],
    symbols: Annotated[list[Symbol], Field(max_length=8)] | None = None,
) -> Observation:
    """Refresh signed Binance reads through the shared account binding. No order endpoint or raw balances."""
    requested = list(dict.fromkeys(symbols or []))
    if len(requested) > 8 or any(
        not re.fullmatch("[A-Z0-9]{2,40}", x) or x == "ACCOUNT" for x in requested
    ):
        raise ValueError("invalid instrument selection")
    args = [arg for symbol in requested for arg in ("--symbol", symbol)]
    python = {
        "spot": "/root/external/binance-sdk-spot/.venv/bin/python",
        "usdm": "/root/external/binance-sdk-usdm/17.4.0/.venv/bin/python",
    }[family]
    try:
        proc = subprocess.run(
            [python, str(ROOT / "tools/observe_binance_capabilities.py"), family, *args],
            capture_output=True,
            check=True,
            timeout=45,
            env=worker_env(),
        )
        snap = json.loads(proc.stdout)
        results = {
            key: (v.get("accountRead") or v["openOrdersRead"])["result"]
            for key, v in snap["instruments"].items()
        }
        view = Observation(
            family=family,
            status="OBSERVED",
            observedAt=snap["observedAt"],
            signedReads=results,
            grants=snap.get("grants", {}),
        )
        recent_reads[family] = snap
        return view
    except OSError, ValueError, KeyError, subprocess.SubprocessError:
        recent_reads.pop(family, None)
        return Observation(family=family, status="UNAVAILABLE")


class Reachability(BaseModel):
    executionLane: str | None = None
    orderSubmissionAdmission: str | None = None
    standingCapQuote: str | None = None
    availableWithinBudgetUSDT: str | None = None
    submissionAllowed: Literal[False] = False
    product: Product
    action: Action
    referenceSymbol: str | None
    quoteBudget: Decimal
    status: Literal["OBSERVED_OK", "BLOCKED", "UNKNOWN", "UNSUPPORTED", "PREFLIGHT_REQUIRED"]
    reasons: list[Reason]
    observedAt: str | None = None
    providerCode: int | None = None
    providerHttpStatus: int | None = None
    marketStatus: str | None = None
    testedNotional: str | None = None
    minimumQuote: str | None = None
    providerTradeFlag: bool | None = None
    hasInventoryOrPosition: bool | None = None
    accountCanTrade: bool | None = None
    positiveMargin: bool | None = None
    hedgeMode: bool | None = None
    multiAsset: bool | None = None
    grants: AccountGrants = Field(default_factory=AccountGrants)
    positionSides: list[str] | None = None
    openOrderCount: int | None = None
    algoOrderCount: int | None = None


@server.tool()
def finance_reachability(
    product: Product,
    action: Action,
    quote_budget: Annotated[Decimal, Field(gt=0, max_digits=24, decimal_places=12)] = Decimal("1"),
    symbol: Symbol | None = None,
) -> Reachability:
    """Assess one venue symbol from its own signed observation. No submission."""
    family = FAMILIES.get(product)
    if symbol == "ACCOUNT":
        raise ValueError("reserved account key")
    if symbol is None and (
        action == "account_read" or product == "us_equity" and action == "open_orders_read"
    ):
        symbol = "ACCOUNT"
    out = Reachability(
        product=product,
        action=action,
        referenceSymbol=symbol,
        quoteBudget=quote_budget,
        status="UNKNOWN",
        reasons=[],
    )
    if not family:
        out.status, out.reasons = "UNSUPPORTED", ["NO_REGISTERED_PRODUCT_ROUTE"]
        return out
    if not symbol:
        out.reasons.append("SYMBOL_REQUIRED")
        return out
    if family == "spot" and action in (
        "cancel_algo",
        "open_long",
        "close_long",
        "open_short",
        "close_short",
        "recent_trades_read",
        "recent_income_read",
        "algo_orders_read",
        "position_read",
    ):
        out.status, out.reasons = "UNSUPPORTED", ["NO_REGISTERED_PRODUCT_ROUTE"]
        return out
    if action == "order_test" and quote_budget != 1:
        out.reasons.append("UNPROBED_QUOTE_BUDGET")
        return out
    row = {}
    try:
        snap = recent_reads.get(family) if action != "order_test" else None
        if snap is None:
            snap = json.loads(Path(os.environ["ORDIVON_FINANCE_OBSERVATIONS"]).read_text())[family]
        stamp = datetime.fromisoformat(snap["observedAt"])
        age = (datetime.now(UTC) - stamp).total_seconds()
        out.observedAt = stamp.isoformat()
        if 0 <= age <= 900:
            grants = AccountGrants.model_validate(snap.get("grants", {}), strict=True)
            row = snap["instruments"][symbol]
            out.grants = grants
        else:
            out.reasons.append("STALE_OBSERVATION")
            if action == "order_test":
                previous = snap["instruments"][symbol].get("orderTest", {})
                out.providerCode = previous.get("code")
                out.testedNotional = previous.get("quoteNotional")
    except OSError, KeyError, TypeError, ValueError:
        out.reasons.append("NO_USABLE_OBSERVATION")
    if symbol != "ACCOUNT" and row:
        catalog = finance_list_instruments(
            market="usd_m" if family == "usdm" else "spot", symbol=symbol, limit=1
        )
        instrument = next((x for x in catalog.instruments if x.symbol == symbol), None)
        if instrument is None:
            out.reasons.append("NO_USABLE_OBSERVATION")
            row = {}
        elif (
            (
                product == "equity_perp"
                and (instrument.underlying_type != "EQUITY" or instrument.form != "perpetual")
            )
            or (product == "bstock" and not instrument.tokenized)
            or product == "us_equity"
        ):
            out.status, out.reasons = "UNSUPPORTED", ["SYMBOL_PRODUCT_MISMATCH"]
            return out
    for field in (
        "hedgeMode",
        "multiAsset",
        "positiveMargin",
        "accountCanTrade",
        "positionSides",
        "openOrderCount",
        "algoOrderCount",
    ):
        setattr(out, field, row.get(field))
    out.minimumQuote = row.get("minimum")
    out.marketStatus = row.get("marketStatus")
    if family == "usdm":
        out.providerTradeFlag = out.grants.enableFutures
    elif product == "spot":
        out.providerTradeFlag = out.grants.enableSpotAndMarginTrading
    out.hasInventoryOrPosition = row.get("hasPosition", row.get("hasBaseInventory"))
    if action in (
        "account_read",
        "open_orders_read",
        "order_test",
        "position_read",
        "recent_trades_read",
        "recent_income_read",
        "algo_orders_read",
    ):
        field = {
            "account_read": "accountRead",
            "open_orders_read": "openOrdersRead",
            "order_test": "orderTest",
            "position_read": "positionRead",
            "algo_orders_read": "algoOrdersRead",
            "recent_trades_read": "recentTradesRead",
            "recent_income_read": "recentIncomeRead",
        }[action]
        if action == "order_test" and not effect_policy(ROOT).nonMatchingValidationAuthorized:
            out.status, out.reasons = "BLOCKED", ["OWNER_PRECHECK_DISABLED"]
            return out
        obs = row.get(field, {})
        if obs:
            out.providerCode = obs.get("code")
            out.providerHttpStatus = obs.get("http")
            out.testedNotional = obs.get("quoteNotional")
        if obs.get("result") == "OK":
            out.status = "OBSERVED_OK"
        elif obs.get("result") == "ERROR":
            out.status = "BLOCKED" if out.providerCode is not None else "UNKNOWN"
            out.reasons.append(
                "VENUE_REJECTED_PROBE" if out.providerCode is not None else "PROBE_FAILED"
            )
        else:
            out.reasons.append("NO_ACTION_SPECIFIC_PROBE")
        return out
    policy = effect_policy(ROOT)
    canceling = action in ("cancel_order", "cancel_algo")
    if policy.sessionClock != "FRESH":
        out.reasons.append("CLOCK_RECHECK_REQUIRED")
    if canceling:
        count = out.openOrderCount if action == "cancel_order" else out.algoOrderCount
        if count == 0:
            out.reasons.append("NO_OBSERVED_OPEN_ORDER")
    scoped = (
        family == "usdm"
        and symbol in policy.binanceUsdm.symbols
        and action in ("open_long", "open_short", "close_long", "close_short", "cancel_order")
    )
    out.executionLane = policy.binanceUsdm.executionLane if scoped else policy.executionLane
    out.orderSubmissionAdmission = (
        policy.binanceUsdm.orderSubmissionAdmission if scoped else policy.generalOrderAdmission
    )
    out.standingCapQuote = None if scoped else policy.standingCapQuote
    if out.orderSubmissionAdmission != "ADMITTED":
        out.reasons.append("GENERAL_ORDER_NOT_ADMITTED")
    if scoped and out.orderSubmissionAdmission == "ADMITTED":
        recovery = finance_usdm_recovery()
        if (
            recovery.ownerPresent
            and recovery.phase == "READY"
            and recovery.reinvestableMinor is not None
        ):
            from ordivon_capital.risk.risk_limit_evaluation import reinvested_budget

            out.standingCapQuote = format(
                reinvested_budget(
                    Decimal(policy.binanceUsdm.initialRiskUSDT), recovery.reinvestableMinor
                ),
                "f",
            )
        if (
            not recovery.ownerPresent
            or recovery.phase != ("OPEN" if canceling else "READY")
            or (action in ("open_long", "open_short") and out.standingCapQuote is None)
        ):
            out.reasons.append("SESSION_RECONCILIATION_REQUIRED")
        elif action in ("open_long", "open_short"):
            out.availableWithinBudgetUSDT = recovery.availableWithinBudgetUSDT
            if out.availableWithinBudgetUSDT is None or recovery.positions is None:
                out.reasons.append("SESSION_RECONCILIATION_REQUIRED")
            else:
                if quote_budget > Decimal(out.availableWithinBudgetUSDT):
                    out.reasons.append("INSUFFICIENT_AVAILABLE_BUDGET")
                opposite = "SHORT" if action == "open_long" else "LONG"
                if Decimal(recovery.positions.get(symbol + ":" + opposite, "0")):
                    out.reasons.append("FLATTEN_OPPOSITE_LEG_FIRST")
        if out.hedgeMode is False:
            out.reasons.append("HEDGE_MODE_REQUIRED")
    if not scoped and not policy.providerWriterBound:
        out.reasons.append("PROVIDER_WRITER_UNBOUND")
    if not scoped and policy.effectVerifier != "IMPLEMENTED_BOUND_CURRENT":
        out.reasons.append("EFFECT_VERIFIER_UNAVAILABLE")
    if out.providerTradeFlag is False:
        out.reasons.append("TRADE_GRANT_DISABLED")
    opening = action in ("open", "open_long", "open_short")
    closing = action in ("close", "close_long", "close_short")
    if row and out.providerTradeFlag is None:
        out.reasons.append("TRADE_GRANT_UNVERIFIED")
    if out.accountCanTrade is False:
        out.reasons.append("ACCOUNT_TRADE_DISABLED")
    if opening and out.positiveMargin is False:
        out.reasons.append("NO_FREE_MARGIN")
    if out.marketStatus and out.marketStatus != "TRADING":
        out.reasons.append("INSTRUMENT_NOT_TRADING")
    if out.hedgeMode and action in ("open", "close", "buy", "sell"):
        out.reasons.append("POSITION_SIDE_REQUIRED")
    if out.hedgeMode and out.positionSides is not None and action in ("close_long", "close_short"):
        out.hasInventoryOrPosition = action.split("_")[1].upper() in out.positionSides
    if (
        not closing
        and not canceling
        and out.standingCapQuote is not None
        and quote_budget > Decimal(out.standingCapQuote)
    ):
        out.reasons.append("ABOVE_STANDING_OWNER_CAP")
    spot_product = family == "spot" and product != "us_equity"
    if (
        not canceling
        and out.minimumQuote
        and (spot_product or opening)
        and quote_budget < Decimal(out.minimumQuote)
    ):
        out.reasons.append("BELOW_VENUE_MINIMUM")
    if (closing or (action == "sell" and spot_product)) and out.hasInventoryOrPosition is False:
        out.reasons.append("NO_POSITION_OR_FREE_BASE_TO_CLOSE")
    if any(reason not in {"NO_USABLE_OBSERVATION", "STALE_OBSERVATION"} for reason in out.reasons):
        out.status = "BLOCKED"
    elif not out.reasons and scoped and out.orderSubmissionAdmission == "ADMITTED":
        out.status = "PREFLIGHT_REQUIRED"
    elif not out.reasons:
        out.reasons.append("WRITE_AUTHORITY_UNVERIFIED")
    return out


class Cursor(BaseModel):
    sequence: int
    eventId: str


class Recovery(BaseModel):
    deployedServiceActive: bool | None = None
    stream: str
    status: Literal["VERIFIED", "EMPTY", "UNKNOWN", "INCONSISTENT"]
    nextAction: Literal[
        "REPLAY_THEN_COMPLETE_FROZEN_INTENT",
        "REPLAY_THEN_REFRESH_POLICY",
        "CHECK_DATABASE",
        "BOOTSTRAP_PAPER",
        "STOP_AND_RECONCILE",
    ]
    policyCursor: Cursor | None = None
    executionCursor: Cursor | None = None
    pendingIntent: str | None = None
    settledFills: int | None = None
    cashMinor: int | None = None
    cashScale: int | None = None
    positionLots: int | None = None
    nextCloseMs: int | None = None


@server.tool()
def finance_paper_recovery() -> Recovery:
    """Read configured Paper deployment in one PG snapshot. Return both committed cursors and next restart action."""
    try:
        completed = subprocess.run(
            ["/usr/bin/bash", str(ROOT / "scripts/read-finance-paper-recovery")],
            capture_output=True,
            timeout=15,
            check=True,
            env=worker_env(
                "ORDIVON_FINANCE_PAPER_PYTHON",
                "ORDIVON_CAPITAL_PAPER_PG_DSN",
                "ORDIVON_FINANCE_STREAM",
            ),
        )
        view = Recovery.model_validate_json(completed.stdout)
        if (
            not os.getenv("ORDIVON_CAPITAL_PAPER_PG_DSN")
            and view.stream == "finance-eth-spot-hourly-v1"
            and Path("/etc/ordivon-capital-paper/service.conf").is_file()
        ):
            try:
                service = subprocess.run(
                    ["systemctl", "is-active", "ordivon-capital-paper.service"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                state = service.stdout.strip()
                view.deployedServiceActive = (
                    True
                    if state == "active"
                    else (False if state in {"failed", "inactive"} else None)
                )
            except OSError, subprocess.SubprocessError:
                pass
        return view
    except OSError, subprocess.SubprocessError, ValueError:
        return Recovery(
            stream=os.getenv("ORDIVON_FINANCE_STREAM", "finance-eth-spot-hourly-v1"),
            status="UNKNOWN",
            nextAction="CHECK_DATABASE",
        )


def register_diagnostics():
    from finance_goal_mcp import register_goal
    from finance_lab_mcp import register_lab
    from finance_runtime import register
    from finance_tape_mcp import register_tape

    register_goal(server)
    register_lab(server)
    register_tape(server)

    register(server, finance_usdm_recovery, finance_reachability)


register_diagnostics()


if __name__ == "__main__":
    server.run()
