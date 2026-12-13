"""Research-only MCP views over immutable portfolio and execution evidence."""

from collections.abc import Callable
from time import time_ns
from typing import Annotated, Literal, NotRequired, TypedDict, get_args

import finance_lab_mcp
from finance_goal_mcp import Again, Experiment, Inspect, Query, Resume, SyncArgs
from finance_goal_mcp import Sync as SyncPreview
from finance_universe_mcp import Symbol
from mcp.types import ToolAnnotations
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    ValidationInfo,
    model_validator,
    with_config,
)

from ordivon_capital.research.execution_realism import Replay, State
from ordivon_capital.research.ioc_journal import ExecutionLedger
from ordivon_capital.research.opportunity import Side, Window
from ordivon_capital.research.opportunity_execution import Plan
from ordivon_capital.research.opportunity_resume import ResumeAction, decision
from ordivon_capital.research.signal_admission import SignalProof

Key = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]
Amount = Annotated[str, Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,8})?$")]
Ratio = Annotated[str, Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,16})?$")]
TimeMs = Annotated[int, Field(gt=0)]
NonNegative = Annotated[int, Field(ge=0)]


@with_config(ConfigDict(extra="allow"))
class IOCEvidence(Replay):
    tapeDigest: str
    contractDigest: str | None
    feeObservedMs: int | None
    frameCount: int


class Registration(BaseModel, extra="allow"):
    signalProof: SignalProof | None = None
    window: Literal["executionPaper"] = "executionPaper"
    experiment: Key
    opportunity: Key
    sequence: int
    previous: Key | None
    state: State | Literal["REGISTERED"]
    spec: Plan
    registeredMs: int
    readyMs: int | None = None
    settledMs: int | None
    evidence: IOCEvidence | None
    receipt: Key
    financialWrites: Literal[False]

    nextAction: ResumeAction
    retryAtMs: int | None
    retryUntilMs: int | None

    @model_validator(mode="before")
    @classmethod
    def project_resume(cls, row, info: ValidationInfo):
        if not isinstance(row, dict):
            return row
        now = (info.context or {}).get("now_ms")
        return row | decision(row, time_ns() // 1_000_000 if now is None else now)


class Registrations(BaseModel):
    experiment: Key | None
    entries: list[Registration]
    nextOffset: int | None
    financialWrites: Literal[False]


class WindowTotals(BaseModel):
    sourceReceipt: Key
    ledgerDigest: Key
    groupCount: int
    tradeCount: int
    netUSDT: str


class Sync(BaseModel):
    experiment: Key
    receipt: Key
    windows: dict[str, WindowTotals]
    financialWrites: Literal[False]


class Turnover(TypedDict):
    grossUSDT: str
    feesUSDT: str
    slippageUSDT: str
    fundingUSDT: str
    turnoverUSDT: str


class Cash(Turnover):
    netUSDT: str


class Trade(Cash):
    source: str
    symbol: Symbol
    side: Side
    startNs: int
    endExclusiveNs: int
    signedQuantity: str
    entryPrice: str
    exitPrice: str
    exitReason: str


class RiskGroup(Cash):
    groupId: Key
    startNs: int
    endExclusiveNs: int
    symbols: list[Symbol]
    trades: list[Trade]


class DeletionStress(TypedDict):
    omitGroups: int
    windows: int
    lowestMeanUSDT: str
    highestMeanUSDT: str
    spansZero: bool
    mostInfluentialStartNs: int


@with_config(ConfigDict(extra="allow"))
class Distribution(Turnover):
    netUSDT: str | None
    consecutiveDeletionStress: list[DeletionStress]
    groupCount: int
    tradeCount: int
    independentGroupsAssumed: Literal[False]
    wins: int
    losses: int
    winRate: str | None
    meanUSDT: str | None
    payoffRatio: str | None
    quantilesUSDT: dict[str, str | None]
    quantileMethod: Literal["INVERTED_EMPIRICAL_CDF"]
    tailStatus: Literal["EMPTY", "INSUFFICIENT_GROUPS", "DESCRIPTIVE_ONLY"]
    minimumGroupsForTail: int
    expectedShortfall95USDT: str | None
    bestUSDT: str | None
    worstUSDT: str | None
    shareOfNetBestTwo: str | None
    excludingBestTwoUSDT: str | None


@with_config(ConfigDict(extra="allow"))
class Projection(TypedDict):
    experiment: Key
    window: Window
    sourceReceipt: Key
    snapshotDigest: Key
    ledgerDigest: Key
    tradeDigest: NotRequired[Key]
    origin: Literal["RECONSTRUCTED", "PRE_REGISTERED"]
    fundingIncluded: bool
    executionOnly: NotRequired[Literal[True]]
    slippageEmbeddedInFills: NotRequired[Literal[True]]
    distributionScope: NotRequired[Literal["CLOSED_CONDITIONAL"]]
    executionCounts: NotRequired[dict[str, int]]
    executionTotal: NotRequired[int]
    executionLedger: NotRequired[ExecutionLedger]
    unresolved: NotRequired[int]
    distribution: Distribution
    groups: list[RiskGroup]
    nextOffset: int | None
    selection: Literal["WHOLE_GROUP_CONTAINING_MATCHING_LEG"]
    financialWrites: Literal[False]


ProjectionAbsence = Literal[
    "UNAVAILABLE_WINDOW",
    "SYNC_OPPORTUNITIES_REQUIRED",
    "TEST_REQUIRED",
    "UNKNOWN_EXPERIMENT",
    "UNKNOWN_EXECUTION_EXPERIMENT",
]


class ProjectionGap(BaseModel, extra="forbid"):
    experiment: Key
    window: Window | None
    state: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    reason: ProjectionAbsence
    resume: Resume | Inspect | None
    syncPreview: SyncPreview | None
    automaticRetryAdmissible: Literal[False] = False
    financialWrites: Literal[False] = False


class ReadProjection(RootModel[Projection | ProjectionGap]):
    model_config = ConfigDict(json_schema_extra={"type": "object"})


def register_opportunities(server, request: Callable[..., dict]) -> None:
    read = ToolAnnotations(read_only_hint=True, open_world_hint=False, destructive_hint=False)
    commit = ToolAnnotations(
        read_only_hint=False, open_world_hint=False, destructive_hint=False, idempotent_hint=True
    )

    @server.tool(annotations=commit)
    def finance_opportunity_sync(experiment: Key, expected: Key | None = None) -> Sync:
        """After lab TEST or new forward evidence, project frozen trades into PG. Idempotent by receipt."""
        return Sync(**request("sync", experiment=experiment, expected=expected))

    @server.tool(annotations=read)
    def finance_opportunity_distribution(
        experiment: Key,
        window: Window | None = None,
        symbol: Symbol | None = None,
        side: Side | None = None,
        limit: Annotated[int, Field(ge=0, le=100)] = 10,
        offset: NonNegative = 0,
    ) -> ReadProjection:
        """Default is historicalOOS for lab experiments and executionPaper for standalone registrations. Filters retain whole overlapping groups. executionPaper is conditional on closed simulations and excludes funding."""
        try:
            doc = request(
                "query",
                experiment=experiment,
                window=window,
                symbol=symbol,
                side=side,
                limit=limit,
                offset=offset,
            )
        except ValueError as exc:
            reason = str(exc)
            if reason not in get_args(ProjectionAbsence):
                raise
            resume = None
            preview = None
            if window == "forwardPaper":
                resume = Resume(
                    args=Again(query=Query(experiment=experiment, target="PAPER_LEDGER")),
                    effects=["READ"],
                )
            elif reason == "SYNC_OPPORTUNITIES_REQUIRED":
                resume = Inspect(tool="finance_lab_status", args=Experiment(experiment=experiment))
                try:
                    head = finance_lab_mcp.request("status", experiment=experiment)
                except ValueError:
                    head = None
                if head and head["experiment"] == experiment and head["sequence"] >= 3:
                    preview = SyncPreview(
                        tool="finance_opportunity_sync",
                        args=SyncArgs(experiment=experiment, expected=head["receipt"]),
                        effects=["RESEARCH_PG"],
                    )
            return ReadProjection(
                ProjectionGap(
                    experiment=experiment,
                    window=window,
                    reason=reason,
                    resume=resume,
                    syncPreview=preview,
                )
            )
        return ReadProjection(doc)

    @server.tool(annotations=commit)
    def finance_opportunity_register(
        experiment: Key,
        symbol: Symbol,
        side: Side,
        quantity: Amount,
        entry_ms: TimeMs,
        exit_ms: TimeMs,
        entry_limit: Amount,
        exit_limit: Amount,
        planned_risk_usdt: Ratio,
        latency_ms: NonNegative = 0,
        depth_fraction: Ratio = "1",
        max_gap_ms: TimeMs = 2000,
    ) -> Registration:
        """Reserve public L2 capture and precommit Paper IOC in PG. A PG receipt alone cannot confirm capture. Inspect EFFECTS by opportunity after interruption. Times are Unix ms, depth_fraction is 0..1, planned risk defines R. No orders."""
        return Registration(
            **request(
                "register",
                experiment=experiment,
                symbol=symbol,
                side=side,
                quantity=quantity,
                entry_ms=entry_ms,
                exit_ms=exit_ms,
                entry_limit=entry_limit,
                exit_limit=exit_limit,
                planned_risk_usdt=planned_risk_usdt,
                latency_ms=latency_ms,
                depth_fraction=depth_fraction,
                max_gap_ms=max_gap_ms,
            )
        )

    @server.tool(annotations=commit)
    def finance_opportunity_settle(opportunity: Key) -> Registration:
        """Settle a READY_TO_SETTLE simulation against the local tape. Only CLOSED has realized simulated P&L."""
        return Registration(**request("settle", opportunity=opportunity))

    @server.tool(annotations=read)
    def finance_opportunity_list(
        experiment: Key | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 10,
        offset: NonNegative = 0,
    ) -> Registrations:
        """Find registered execution opportunities after restart, newest first without experiment. Follow nextOffset."""
        result = request("list_registrations", experiment=experiment, limit=limit, offset=offset)
        return Registrations.model_validate(result, context={"now_ms": time_ns() // 1_000_000})

    @server.tool(annotations=read)
    def finance_opportunity_status(opportunity: Key) -> Registration:
        """Verify one registration chain. Check state, remaining inventory and evidence before retrying settlement."""
        return Registration(**request("inspect_registration", opportunity=opportunity))

    @server.tool(annotations=read)
    def finance_ioc_replay(
        symbol: Symbol,
        side: Side,
        quantity: Amount,
        entry_ms: TimeMs,
        exit_ms: TimeMs,
        entry_limit: Amount,
        exit_limit: Amount,
        planned_risk_usdt: Ratio,
        latency_ms: NonNegative = 0,
        depth_fraction: Ratio = "1",
        max_gap_ms: TimeMs = 2000,
        experiment: Key = "0" * 64,
    ) -> IOCEvidence:
        """Replay a registration spec including its experiment for digest comparison, or simulate a standalone hedge LIMIT IOC on archived L2. Unix ms, depth_fraction 0..1. No funding or orders."""
        return request(
            "replay",
            experiment=experiment,
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_ms=entry_ms,
            exit_ms=exit_ms,
            entry_limit=entry_limit,
            exit_limit=exit_limit,
            planned_risk_usdt=planned_risk_usdt,
            latency_ms=latency_ms,
            depth_fraction=depth_fraction,
            max_gap_ms=max_gap_ms,
        )
