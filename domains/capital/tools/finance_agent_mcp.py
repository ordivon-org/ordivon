"""Read-only Finance capability and recovery interface for MCP clients."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, get_args

from finance_agent_catalog import finance_list_instruments
from finance_catalog_ops import finance_catalog_status
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ordivon_capital.governance.policy_decision import evaluate_execution_policy  # noqa: E402

server = MCPServer("ordivon-finance")
server.tool()(finance_list_instruments)
server.tool()(finance_catalog_status)
Product = Literal["spot", "bstock", "usd_m", "equity_perp", "us_equity", "options", "coin_m"]
Action = Literal["account_read", "open_orders_read", "open", "close", "buy", "sell", "order_test"]
SAMPLES = {
    "spot": ("spot", "BTCUSDT"),
    "bstock": ("spot", "KORUBUSDT"),
    "usd_m": ("usdm", "DOGEUSDT"),
    "equity_perp": ("usdm", "SNDKUSDT"),
    "us_equity": ("spot", "ACCOUNT"),
    "options": (None, None),
    "coin_m": (None, None),
}


Reason = Literal[
    "NO_REGISTERED_PRODUCT_ROUTE",
    "STALE_OBSERVATION",
    "NO_USABLE_OBSERVATION",
    "OWNER_PRECHECK_DISABLED",
    "UNPROBED_QUOTE_BUDGET",
    "VENUE_REJECTED_PROBE",
    "PROBE_FAILED",
    "NO_ACTION_SPECIFIC_PROBE",
    "GENERAL_ORDER_NOT_ADMITTED",
    "PROVIDER_WRITER_UNBOUND",
    "EFFECT_VERIFIER_UNAVAILABLE",
    "GENERAL_EXTERNAL_WRITER_UNIMPLEMENTED",
    "ABOVE_STANDING_OWNER_CAP",
    "BELOW_VENUE_MINIMUM",
    "NO_POSITION_OR_FREE_BASE_TO_CLOSE",
]


def worker_env(*allowed):
    return {
        **{name: os.environ[name] for name in allowed if name in os.environ},
        "PYTHONPATH": str(ROOT / "src"),
    }


def config(name):
    return json.loads((ROOT / "config" / name).read_text())


class Catalog(BaseModel):
    products: list[Product]
    actions: list[Action]
    paperStrategy: str
    paperEffect: Literal["SIMULATED_ONLY"]
    executionLane: str
    paperLaneAdmitted: bool
    providerWriterBound: bool
    effectVerifier: str
    executorBindingStanding: str
    generalOrderAdmission: str
    standingCapQuote: str
    nonMatchingValidationAuthorized: bool
    smokeSymbols: list[str]
    smokeScope: str
    smokeMaxQuote: str


@server.tool()
def finance_discover() -> Catalog:
    """Discover supported queries, Paper strategy and current owner policy."""
    p = config("live_test_account_policy.json")
    governance = evaluate_execution_policy(ROOT, ROOT / "config/execution_policy.json")
    smoke = p["canaryModes"]["liveSmokeTest"]
    return Catalog(
        products=list(SAMPLES),
        actions=list(get_args(Action)),
        paperStrategy="finance-eth-spot-hourly-v1",
        paperEffect="SIMULATED_ONLY",
        executionLane=governance["currentLane"],
        paperLaneAdmitted=governance["allowNonLive"],
        providerWriterBound=governance["providerWriteCapabilityBound"],
        effectVerifier=governance["externalWriteVerifier"],
        executorBindingStanding=(
            "BOUND"
            if p["venues"]["BINANCE"]["executorCredentialBinding"].startswith("/")
            else p["venues"]["BINANCE"]["executorCredentialBinding"]
        ),
        generalOrderAdmission=p["orderSubmissionAdmission"],
        standingCapQuote=p["maxTestNotionalQuote"],
        nonMatchingValidationAuthorized=p["canaryModes"]["nonMatchingValidation"]["authorized"],
        smokeSymbols=smoke["allowedSymbols"] if smoke["authorized"] else [],
        smokeScope=smoke["scope"],
        smokeMaxQuote=smoke["maxNotionalQuote"],
    )


class Observation(BaseModel):
    family: Literal["spot", "usdm"]
    status: Literal["OBSERVED", "UNAVAILABLE"]
    observedAt: str | None = None
    signedReads: dict[str, Literal["OK", "ERROR"]] = Field(default_factory=dict)


# Each MCP process owns its observation cache; reads never refresh order-test evidence.
recent_reads = {}


@server.tool()
def finance_observe_account(family: Literal["spot", "usdm"]) -> Observation:
    """Refresh signed Binance reads through the bound local observer. No order endpoint or raw balances."""
    python = {
        "spot": "/root/external/binance-sdk-spot/.venv/bin/python",
        "usdm": "/root/external/binance-sdk-usdm/17.4.0/.venv/bin/python",
    }[family]
    try:
        proc = subprocess.run(
            [python, str(ROOT / "tools/observe_binance_capabilities.py"), family],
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
            family=family, status="OBSERVED", observedAt=snap["observedAt"], signedReads=results
        )
        recent_reads[family] = snap
        return view
    except OSError, ValueError, KeyError, subprocess.SubprocessError:
        recent_reads.pop(family, None)
        return Observation(family=family, status="UNAVAILABLE")


class Reachability(BaseModel):
    product: Product
    action: Action
    referenceSymbol: str | None
    quoteBudget: Decimal
    status: Literal["OBSERVED_OK", "BLOCKED", "UNKNOWN", "UNSUPPORTED"]
    reasons: list[Reason]
    observedAt: str | None = None
    providerCode: int | None = None
    providerHttpStatus: int | None = None
    marketStatus: str | None = None
    testedNotional: str | None = None
    minimumQuote: str | None = None
    providerTradeFlag: bool | None = None
    hasInventoryOrPosition: bool | None = None


@server.tool()
def finance_reachability(
    product: Product,
    action: Action,
    quote_budget: Annotated[Decimal, Field(gt=0, max_digits=24, decimal_places=12)] = Decimal("1"),
) -> Reachability:
    """Assess a reference instrument for a quote-notional budget (USDT for spot/USD-M). Never submits or refreshes orders."""
    family, symbol = SAMPLES[product]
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
            row = snap["instruments"][symbol]
        else:
            out.reasons.append("STALE_OBSERVATION")
            if action == "order_test":
                previous = snap["instruments"][symbol].get("orderTest", {})
                out.providerCode = previous.get("code")
                out.testedNotional = previous.get("quoteNotional")
    except OSError, KeyError, TypeError, ValueError:
        out.reasons.append("NO_USABLE_OBSERVATION")
    out.minimumQuote = row.get("minimum")
    out.marketStatus = row.get("marketStatus")
    out.providerTradeFlag = (
        row.get("tradeGrant") if family == "usdm" else row.get("accountCanTrade")
    )
    out.hasInventoryOrPosition = row.get("hasPosition", row.get("hasBaseInventory"))
    if action in ("account_read", "open_orders_read", "order_test"):
        field = {
            "account_read": "accountRead",
            "open_orders_read": "openOrdersRead",
            "order_test": "orderTest",
        }[action]
        if action == "order_test" and not finance_discover().nonMatchingValidationAuthorized:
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
    policy = finance_discover()
    out.status = "BLOCKED"
    if policy.generalOrderAdmission != "ADMITTED":
        out.reasons.append("GENERAL_ORDER_NOT_ADMITTED")
    if not policy.providerWriterBound:
        out.reasons.append("PROVIDER_WRITER_UNBOUND")
    if policy.effectVerifier != "IMPLEMENTED_BOUND_CURRENT":
        out.reasons.append("EFFECT_VERIFIER_UNAVAILABLE")
    out.reasons.append("GENERAL_EXTERNAL_WRITER_UNIMPLEMENTED")
    if quote_budget > Decimal(policy.standingCapQuote):
        out.reasons.append("ABOVE_STANDING_OWNER_CAP")
    spot_product = family == "spot" and product != "us_equity"
    if (
        out.minimumQuote
        and (spot_product or action == "open")
        and quote_budget < Decimal(out.minimumQuote)
    ):
        out.reasons.append("BELOW_VENUE_MINIMUM")
    if (
        action == "close" or (action == "sell" and spot_product)
    ) and out.hasInventoryOrPosition is False:
        out.reasons.append("NO_POSITION_OR_FREE_BASE_TO_CLOSE")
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
    python = os.getenv("ORDIVON_FINANCE_PAPER_PYTHON", str(ROOT / ".venv/bin/python"))
    try:
        completed = subprocess.run(
            [python, "-m", "ordivon_capital.applications.finance_paper_recovery"],
            capture_output=True,
            timeout=15,
            check=True,
            env=worker_env("ORDIVON_CAPITAL_PAPER_PG_DSN", "ORDIVON_FINANCE_STREAM"),
        )
        view = Recovery.model_validate_json(completed.stdout)
        if os.getenv("ORDIVON_FINANCE_PAPER_SERVICE") == "ordivon-capital-paper.service":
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


if __name__ == "__main__":
    server.run()
