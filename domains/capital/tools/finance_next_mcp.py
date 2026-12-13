"""Typed, read-only projections of existing calls. No automatic dispatch."""

from typing import Annotated, Literal

from finance_opportunity_mcp import Amount, Key, NonNegative, Ratio, Side, State, TimeMs
from finance_universe_mcp import Selection, Symbol
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, model_validator

from ordivon_capital.markets.usdm_coverage import Coverage, CoverageState
from ordivon_capital.markets.usdm_universe import Policy
from ordivon_capital.research.opportunity_resume import ResumeAction

Seconds = Annotated[int, Field(ge=1, le=300)]


class Model(BaseModel, extra="forbid"):
    pass


class Overview(Model):
    goal: Literal["OVERVIEW"]
    seconds: Seconds = 30


class Depth(Model):
    goal: Literal["DEPTH"]
    symbol: Symbol


class Trades(Model):
    goal: Literal["TRADES"]
    symbol: Symbol
    seconds: Seconds = 30


class Terms(Model):
    experiment: Key
    side: Side
    quantity: Amount
    entry_ms: TimeMs
    exit_ms: TimeMs
    entry_limit: Amount
    exit_limit: Amount
    planned_risk_usdt: Ratio
    latency_ms: NonNegative = 0
    depth_fraction: Ratio = "1"
    max_gap_ms: TimeMs = 2000


class Paper(Model):
    goal: Literal["PAPER_IOC"]
    symbol: Symbol
    terms: Terms | None = None


class Recover(Model):
    goal: Literal["RECOVER"]
    experiment: Key | None = None
    opportunity: Key | None = None
    pending_only: bool = False
    limit: Annotated[int, Field(ge=1, le=50)] = 5
    offset: NonNegative = 0
    revision: Key | None = None


Query = Annotated[Overview | Depth | Trades | Paper | Recover, Field(discriminator="goal")]


class Ask(Model):
    query: Query


class ReadNext(Model):
    tool: Literal["finance_next"]
    effect: Literal["READ"]
    args: Ask


class AsOf(Model):
    eligible: Literal[True]
    at_ms: TimeMs


class ReadUniverse(Model):
    tool: Literal["finance_universe"]
    effect: Literal["READ"]
    args: AsOf


class Screen(Model):
    observedMs: int
    expiresMs: int
    digest: Key
    state: Literal["CURRENT", "STALE"]
    tickerBasis: Literal["AT_SCREEN"] = "AT_SCREEN"
    bookBasis: Literal["LATEST_RECEIVED"] = "LATEST_RECEIVED"
    policy: Policy
    total: int
    ranking: Literal["QUOTE_VOLUME_DESC_SYMBOL_ASC"] = "QUOTE_VOLUME_DESC_SYMBOL_ASC"
    eligible: int
    valid: int
    reservedUntilMs: dict[Symbol, int]
    previousMs: int | None
    entered: int | None
    exited: int | None


class Blocked(Model):
    paper: dict[Symbol, list[str]] = Field(default_factory=dict)
    trades: dict[Symbol, CoverageState | Literal["COLLECTOR_OFFLINE"]] = Field(default_factory=dict)


class Summary(Model):
    goal: Literal["OVERVIEW"]
    screen: Screen
    collectorRunning: bool
    selected: dict[Symbol, Selection]
    paperCandidates: list[Symbol]
    depthReady: list[Symbol]
    contiguousLocalTrades: list[Symbol]
    seconds: Seconds
    blocked: Blocked
    canRequestFocus: list[Symbol]
    focusSampleLimit: Literal[3] = 3
    calls: list[ReadNext]
    compare: ReadUniverse
    previous: ReadUniverse | None


class Ticket(Model):
    opportunity: Key


class ReadStatus(Model):
    tool: Literal["finance_opportunity_status"]
    effect: Literal["READ"]
    args: Ticket


class Settle(Model):
    tool: Literal["finance_opportunity_settle"]
    effect: Literal["RESEARCH_PG"]
    args: Ticket


class Head(Model):
    symbol: Symbol
    state: State | Literal["REGISTERED"]
    reason: str | None
    nextAction: ResumeAction
    retryAtMs: int | None
    retryUntilMs: int | None
    call: Annotated[ReadStatus | Settle, Field(discriminator="tool")]


class Recovery(Model):
    goal: Literal["RECOVER"]
    revision: Key
    nowMs: int
    counts: dict[ResumeAction, int]
    total: int
    matched: int
    entries: list[Head]
    nextPage: ReadNext | None


class TapeArgs(Model):
    symbol: Symbol
    kind: Literal["depth20@100ms", "trade"]
    start_ns: str
    end_ns: str
    limit: int


class ReadTape(Model):
    tool: Literal["finance_tape_read"]
    effect: Literal["READ"]
    args: TapeArgs


class Lease(Model):
    symbol: Symbol
    minutes: Literal[30]


class Focus(Model):
    tool: Literal["finance_universe_focus"]
    effect: Literal["PUBLIC_CAPTURE"]
    args: Lease


class RegisterArgs(Terms):
    symbol: Symbol


class Register(Model):
    tool: Literal["finance_opportunity_register"]
    effect: Literal["RESEARCH_PG"]
    args: RegisterArgs


class Reference(Model):
    tickerMs: int
    quoteMs: int
    bid: str
    ask: str
    minQuantity: str
    minimumTicketUSDT: str
    tick: str
    step: str


class Subject(Model):
    symbol: Symbol
    screenDigest: Key
    reasons: list[str]


class Held(Subject):
    goal: Literal["DEPTH", "TRADES", "PAPER_IOC"]
    state: Literal["BLOCKED"]
    call: None
    window: Coverage | None = None


class NeedFocus(Subject):
    goal: Literal["DEPTH", "TRADES", "PAPER_IOC"]
    state: Literal["FOCUS_REQUIRED"]
    call: Focus


class DepthReady(Subject):
    goal: Literal["DEPTH"]
    state: Literal["READY"]
    epoch: str
    call: ReadTape


class TradesReady(Subject):
    goal: Literal["TRADES"]
    state: Literal["READY"]
    window: Coverage
    call: ReadTape

    @model_validator(mode="after")
    def same_window(self):
        args = self.call.args
        if self.window["state"] != "CONTIGUOUS" or (
            self.symbol,
            "trade",
            self.window["startNs"],
            self.window["endNs"],
        ) != (args.symbol, args.kind, args.start_ns, args.end_ns):
            raise ValueError("TRADE_EVIDENCE_MISMATCH")
        return self


class NeedsTerms(Subject):
    goal: Literal["PAPER_IOC"]
    state: Literal["NEEDS_TERMS"]
    quote: Reference
    call: None
    required: list[str] = Field(
        default_factory=lambda: [k for k, v in Terms.model_fields.items() if v.is_required()]
    )


class Preview(Subject):
    goal: Literal["PAPER_IOC"]
    state: Literal["PREVIEW"]
    quote: Reference
    call: Register
    requestedEntryNotionalUSDT: str
    pgAdmission: Literal["RECHECK_ON_REGISTER"] = "RECHECK_ON_REGISTER"


class Unavailable(Model):
    goal: Literal["UNAVAILABLE"]
    reason: str
    restart: ReadNext | None = None


class Reply(Model):
    scope: Literal["USDT_LINEAR_PAPER_IOC"] = "USDT_LINEAR_PAPER_IOC"
    version: Literal["finance.next.v1"] = "finance.next.v1"
    financialWrites: Literal[False] = False
    liveAuthorization: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    result: (
        Summary
        | Recovery
        | Unavailable
        | Held
        | NeedFocus
        | DepthReady
        | TradesReady
        | NeedsTerms
        | Preview
    )


def register_next(server, request):
    read = ToolAnnotations(read_only_hint=True, open_world_hint=False, destructive_hint=False)

    @server.tool(annotations=read)
    def finance_next(query: Query | None = None) -> Reply:
        """Start with no arguments. Follow result.calls via tool and args. Preview only; effects label the suggested call."""
        goal = query or Overview(goal="OVERVIEW")
        op = "next_recovery" if goal.goal == "RECOVER" else "next_market"
        try:
            value = request(op, **goal.model_dump(exclude_none=True))
        except ValueError as exc:
            value = dict(goal="UNAVAILABLE", reason=str(exc))
        return Reply(result=value)
