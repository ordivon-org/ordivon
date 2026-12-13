"""Read-only MCP view of a registered equity-perpetual Paper journal."""

from __future__ import annotations

import json
import os
import re
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]


def registered_equity_perpetuals() -> list[str]:
    return sorted(p.stem for p in (ROOT / "config/equity_perp_paper").glob("*.json"))


class SharedBudget(BaseModel):
    limit_minor: int
    used_minor: int
    pending_minor: int
    available_minor: int


class PerpetualPaperReadback(BaseModel):
    shared_budget: SharedBudget | None = None
    exposure_minor: int | None = None
    symbol: str
    status: Literal["VERIFIED", "UNINITIALIZED", "UNREGISTERED", "UNKNOWN"]
    service_active: bool | None = None
    quantity: Decimal | None = None
    stream: str | None = None
    execution_cursor: tuple[int, str] | None = None
    policy_cursor: tuple[int, str] | None = None
    target: int | None = None
    target_lots: int | None = None
    canceled_lots: int | None = None
    resume: Literal["MATCH_FROZEN_PAPER_INTENT", "CHECK_FUNDING_THEN_SYNC_BARS"] | None = None
    lots: int | None = None
    cash_minor: int | None = None
    average_entry: str | None = None
    fees_minor: int | None = None
    maker_fee: str | None = None
    taker_fee: str | None = None
    fees_observed_at_ms: int | None = None
    funding_minor: int | None = None
    realized_minor: int | None = None
    fills: int | None = None
    fill_times_ms: list[int] = Field(default_factory=list, exclude=True)
    settled_rates: int | None = None
    last_funding_ms: int | None = None
    next_funding_ms: int | None = None
    pending: bool | None = None
    cash_scale: Literal[8] = 8


def finance_equity_perp_paper_recovery(
    symbol: Annotated[str, Field(pattern=r"^[A-Z0-9]+USDT$", max_length=40)],
) -> PerpetualPaperReadback:
    """Verify a registered Binance equity-perpetual Paper stream from PostgreSQL. No Binance access."""
    if not re.fullmatch(r"[A-Z0-9]+USDT", symbol) or symbol not in registered_equity_perpetuals():
        return PerpetualPaperReadback(symbol=symbol, status="UNREGISTERED")
    try:
        view = subprocess.run(
            ["/usr/bin/bash", str(ROOT / "scripts/read-finance-paper-recovery"), symbol],
            env={k: os.environ[k] for k in ("ORDIVON_CAPITAL_PAPER_PG_DSN",) if k in os.environ},
            capture_output=True,
            check=True,
            timeout=15,
        )
        raw = json.loads(view.stdout)
        raw["symbol"] = symbol
        row = PerpetualPaperReadback.model_validate(raw)
        if row.lots is not None:
            config = json.loads((ROOT / "config/equity_perp_paper" / f"{symbol}.json").read_text())
            row.quantity = row.lots * Decimal(config["lot"])
    except OSError, ValueError, KeyError, subprocess.SubprocessError:
        return PerpetualPaperReadback(symbol=symbol, status="UNKNOWN")
    try:
        unit = subprocess.run(
            ["systemctl", "is-active", f"ordivon-capital-equity-perp-paper@{symbol}.service"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        status = unit.stdout.strip()
        if status in {"active", "inactive", "failed", "activating"}:
            row.service_active = status == "active"
    except OSError, subprocess.SubprocessError:
        pass
    return row


class UsdmRecovery(BaseModel):
    phase: Literal[
        "UNCONFIGURED", "UNAVAILABLE", "EMPTY", "DISCONNECTED", "RECONCILE", "READY", "OPEN"
    ]
    cursorMs: int | None = None
    ownerPresent: bool = False
    unknownOrders: int | None = None
    pendingFills: int | None = None
    reinvestableMinor: int | None = None
    reasons: list[str] = Field(default_factory=list)
    openCapacityUSDT: str | None = None
    availableWithinBudgetUSDT: str | None = None
    positions: dict[str, str] | None = None
    confirmedFills: int | None = None
    feesMinor: int | None = None
    realizedMinor: int | None = None
    fundingMinor: int | None = None
    capitalFlowMinor: int | None = None
    financialWrites: Literal[False] = False
    resume: Literal[
        "CONFIGURE_PG", "CHECK_PG", "BOOTSTRAP_FLAT", "RECONNECT_AND_RECONCILE", "OBSERVE_OWNER"
    ]
