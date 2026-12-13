"""Typed, read-only projections of existing calls. No automatic dispatch."""

from typing import Annotated, Literal

from finance_opportunity_mcp import Amount, Key, NonNegative, Ratio, Side, State, TimeMs
from finance_universe_mcp import Selection, Symbol
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, model_validator

from ordivon_capital.markets.usdm_coverage import Coverage, CoverageState
from ordivon_capital.markets.usdm_universe import Policy
from ordivon_capital.research.opportunity_resume import ResumeAction
from ordivon_capital.research.registration_protocol import binding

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


class Effects(Model):
    goal: Literal["EFFECTS"]
    experiment: Key | None = None
    opportunity: Key | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10
    offset: NonNegative = 0
    revision: Key | None = None


Query = Annotated[
    Overview | Depth | Trades | Paper | Recover | Effects, Field(discriminator="goal")
]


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
    pendingCapture: NonNegative = 0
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


class EffectsArgs(Ask):
    query: Effects


class ReadEffects(ReadNext):
    args: EffectsArgs


ClaimState = Literal[
    "PENDING_RECHECK", "CONFIRM_REQUIRED", "CONFIRMED", "MISSING_CAPTURE", "CONFLICTING", "EXPIRED"
]


WitnessDigest = Annotated[str, Field(pattern=r"^sha256:[a-f0-9]{64}$")]
OperationRef = Annotated[str, Field(pattern=r"^finance:ioc:[a-f0-9]{64}$")]
EffectRef = Annotated[
    str, Field(pattern=r"^effect:finance:ioc:[a-f0-9]{64}:(registration|capture)$")
]


class EffectWitness(Model):
    operationRef: OperationRef
    effects: dict[EffectRef, WitnessDigest]
    observed: dict[EffectRef, WitnessDigest | None]
    goalRefs: list[EffectRef] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def bound_roles(self):
        expected = {f"effect:{self.operationRef}:{role}" for role in ("registration", "capture")}
        if (
            set(self.effects) != expected
            or not set(self.observed) <= expected
            or not set(self.goalRefs) <= expected
            or len(self.goalRefs) != len(set(self.goalRefs))
        ):
            raise ValueError("EFFECT_BINDING_MISMATCH")
        return self


class Claim(Model):
    opportunity: Key
    specDigest: Key
    symbol: Symbol
    untilMs: TimeMs
    phase: Literal["PENDING", "CONFIRMED", "MISSING"]
    ledger: Literal["COMMITTED", "UNOBSERVED", "CONFLICTING"]
    state: ClaimState
    nextAction: Literal["WAIT_FOR_SWEEP", "REVIEW_BINDING", "NONE"]
    receipt: Key | None
    witness: EffectWitness | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def bound_witness(self):
        if self.witness and self.witness.operationRef != "finance:ioc:" + self.opportunity:
            raise ValueError("OPERATION_REF_MISMATCH")
        return self


class CaptureCounts(Model):
    counts: dict[ClaimState, NonNegative]
    legacyActive: NonNegative


class CaptureSummary(CaptureCounts):
    inspect: ReadEffects


class EffectsPage(CaptureCounts):
    goal: Literal["EFFECTS"]
    revision: Key
    nowMs: int
    total: NonNegative
    entries: list[Claim]
    nextPage: ReadEffects | None
    automaticRetryAdmissible: Literal[False]


class Recovery(Model):
    goal: Literal["RECOVER"]
    revision: Key
    nowMs: int
    counts: dict[ResumeAction, int]
    total: int
    matched: int
    entries: list[Head]
    nextPage: ReadNext | None
    capture: CaptureSummary | None = Field(default=None, exclude_if=lambda v: v is None)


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
    effect: Literal["CAPTURE_AND_RESEARCH_PG"]
    effects: tuple[Literal["PUBLIC_CAPTURE"], Literal["RESEARCH_PG"]]
    args: RegisterArgs


class Operation(Model):
    opportunity: Key
    specDigest: Key
    inspect: ReadEffects

    @model_validator(mode="after")
    def bound_inspection(self):
        if self.inspect.args.query.opportunity != self.opportunity:
            raise ValueError("OPPORTUNITY_MISMATCH")
        return self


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
    operation: Operation
    requestedEntryNotionalUSDT: str
    pgAdmission: Literal["RECHECK_ON_REGISTER"] = "RECHECK_ON_REGISTER"

    @model_validator(mode="after")
    def bound_terms(self):
        expected = binding(self.call.args.model_dump())
        if (self.symbol, self.operation.opportunity, self.operation.specDigest) != (
            expected["symbol"],
            expected["opportunity"],
            expected["spec_digest"],
        ):
            raise ValueError("REGISTRATION_BINDING_MISMATCH")
        return self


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
        | EffectsPage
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
        """Read-only. Start with no arguments. EFFECTS checks capture claims against PG. Preview labels suggested effects without dispatch."""
        goal = query or Overview(goal="OVERVIEW")
        op = "next_recovery" if goal.goal in {"RECOVER", "EFFECTS"} else "next_market"
        try:
            value = request(op, **goal.model_dump(exclude_none=True))
        except ValueError as exc:
            value = dict(goal="UNAVAILABLE", reason=str(exc))
        return Reply(result=value)
