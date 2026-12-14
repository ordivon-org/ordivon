"""Market screening, capture capacity and research execution are distinct states."""

from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ordivon_capital.applications.usdm_readiness import Action
from ordivon_capital.markets.usdm_public import SYMBOL_PATTERN
from ordivon_capital.markets.usdm_universe import Policy

Symbol = Annotated[str, Field(pattern=SYMBOL_PATTERN)]
Selection = Literal["RANKED", "FOCUS", "CONTINUITY"]


class Counts(BaseModel):
    total: int
    valid: int
    eligible: int
    eligibleByType: dict[str, int]
    exclusions: dict[str, int]


class Candidate(BaseModel):
    symbol: str
    kind: str
    contractType: str
    status: str
    productValid: bool
    eligible: bool
    reasons: list[str]
    capture: Selection | None
    reservedUntilMs: int | None
    depthState: str | None
    tradeState: str | None
    blockers: list[str]
    nextAction: Action
    takerFee: str | None = None
    feeSource: Literal["PAPER_ASSUMPTION", "FROZEN_PAPER_CONFIG"] | None = None
    quoteVolume: str | None = None
    tradeCount: int | None = None
    spreadBps: str | None = None
    topPerSideUSDT: str | None = None
    minNotionalUSDT: str | None = None
    minQuantity: str | None = None
    ticketUSDT: str | None = None
    tick: str | None = None
    step: str | None = None
    bid: str | None = None
    ask: str | None = None
    quoteMs: int | None = None
    tickerMs: int | None = None


class FrozenPage(BaseModel, extra="forbid"):
    symbol: str | None
    kind: str | None
    eligible: bool | None
    at_ms: int
    offset: int
    limit: int


class Universe(BaseModel):
    nextArgs: FrozenPage | None = None
    observedMs: int
    expiresMs: int
    policy: Policy
    snapshotDigest: str
    contractDigest: str
    state: Literal["CURRENT", "STALE", "HISTORICAL"]
    counts: Counts
    selected: dict[str, Selection]
    matched: int
    entries: list[Candidate]
    nextOffset: int | None
    financialWrites: Literal[False]
    scope: Literal["USDT_LINEAR_PAPER_IOC"]
    liveAuthorization: Literal["NOT_EVALUATED"]


class Focus(BaseModel):
    state: Literal["REQUESTED", "RELEASED", "CAPACITY", "EXCLUDED"]
    symbol: Symbol
    untilMs: int | None
    reasons: list[str]
    selected: dict[str, Selection]
    financialWrites: Literal[False]


def register_universe(server, request):
    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=True, open_world_hint=False, destructive_hint=False
        )
    )
    def finance_universe(
        symbol: str | None = None,
        kind: str | None = None,
        eligible: bool | None = None,
        active_only: bool = False,
        at_ms: Annotated[int, Field(gt=0)] | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Universe:
        """Find any screened USD-M product. active_only shows capture slots. Inspect nextAction for Paper IOC; check tradeState separately for tick research. at_ms freezes a historical page, incompatible with active_only. No live authority."""
        page = Universe(
            **request(
                "universe",
                symbol=symbol.upper() if symbol else None,
                kind=kind,
                eligible=eligible,
                active_only=active_only,
                at_ms=at_ms,
                limit=limit,
                offset=offset,
            )
        )

        if page.nextOffset is not None and not active_only:
            page.nextArgs = FrozenPage(
                symbol=symbol,
                kind=kind,
                eligible=eligible,
                at_ms=page.observedMs,
                limit=limit,
                offset=page.nextOffset,
            )
        return page

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False,
            open_world_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
        )
    )
    def finance_universe_focus(
        symbol: Symbol, minutes: Annotated[int, Field(ge=0, le=360)] = 30
    ) -> Focus:
        """Reserve public capture for an eligible symbol. Use 0 to release optional focus. Check finance_universe for PAPER_IOC after fresh L2 arrives. Open experiment windows retain their slots. No orders."""
        return Focus(**request("focus", symbol=symbol, minutes=minutes))
