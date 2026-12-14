import subprocess
from typing import Annotated, Literal, TypedDict, get_type_hints

from finance_goal_mcp import Failure, Model
from finance_lab_mcp import Key
from finance_signal_mcp import Effects, Ledger, Recover
from finance_signal_mcp import Status as Inspect
from mcp.types import ToolAnnotations
from pydantic import Field, model_validator

from ordivon_capital.markets import coverage_rotation, usdm_universe
from ordivon_capital.research import adaptive_paper as ap
from ordivon_capital.research import execution_routing as routing
from ordivon_capital.research import flow_holdout, flow_wake, stopping_study
from ordivon_capital.research.flow_contract import Config, Ranked, Scan, normalize
from ordivon_capital.research.flow_credibility import Report
from ordivon_capital.research.flow_lifecycle import BOUNDS
from ordivon_capital.research.ioc_journal import ExecutionLedger
from ordivon_capital.research.opportunity_execution import Plan
from ordivon_capital.research.signal_admission import REQUIRED, permits


def options():
    fields = get_type_hints(Config, include_extras=True)
    for k, (lo, hi) in BOUNDS.items():
        fields[k] = Annotated[int, Field(ge=lo, le=hi, strict=True)]
    fields["depthFraction"] = Literal["0.1", "0.25", "0.5", "1"]
    t = TypedDict("FlowOptions", fields, total=False)
    t.__pydantic_config__ = {"strict": True, "extra": "forbid"}
    return t


Options = options()


class FlowQuery(Model):
    model_config = {
        "json_schema_extra": {
            "x-mode": "CONTINUOUS_L2_IOC_PAPER",
            "x-defaults": normalize({}),
            "x-actions": {
                "DISCOVER": "SCAN_AND_PREVIEW",
                "RECOVER": "READ_EXISTING",
                "RESUME": "ENABLE_SCHEDULE",
                "PAUSE": "HALT_NEW_ROUNDS",
            },
            "x-execution": {
                "TAKER": "REGISTER",
                "MAKER": "QUEUE",
                "ABSTAIN": "SAMPLE",
                "probeRoutes": "REPEAT_IN_ORDER",
                "basis": "REQUESTED_QUANTITY_X_DECISION_MID",
                "makerFee": "ASSUMPTION",
            },
            "x-deadlines": {
                "nextMs": "EARLIEST_ROUND",
                "readyMs": "EARLIEST_WORK",
                "workerActive": "NOTIFY",
                "timerActive": "FALLBACK",
            },
            "x-ranking": "OOS_QUALIFIED_THEN_SEQUENTIAL_EXPLORATION",
            "x-stopping": {
                "entry": "PRECOMMITTED_CONDITIONAL_POLICY",
                "read": "history.labels.study.receipt.trace",
                "plan": "last.adaptive.study",
                "evaluation": "PREQUENTIAL_BEFORE_WINDOW_WITH_EMBARGO",
                "state": ["SPLIT_WINDOW", "REGIME", "SIDE", "VISIBLE_LIQUIDATION_BPS", "HOLD_MS"],
                "actions": {"OBSERVE": "SHADOW_ONLY", "ENTER": "STOP_POLICY"},
                "execution": "TAKER_IOC",
                "stop": ["HOLD", "EXIT", "CENSORED"],
                "cash": "stoppingLedger",
                "funding": "BINANCE_USDM_PUBLIC_FUNDING_HISTORY",
                "unknown": "CENSORED",
                "effects": list(REQUIRED),
                "fixedExecution": "PROBES_ONLY",
                "eligibilityRequires": ["IOC_JOURNAL_COMPLETE", "ALL_ENTRIES_SETTLED"],
                "queueProbeGaps": "EVIDENCE_INCOMPLETE",
                "fundingPrefix": "EXIT_FILL_BEFORE_UNCONFIRMED_BOUNDARY",
                "live": False,
            },
            "x-autoReduction": {
                "actions": ["PLAN", "SETTLE"],
                "ledger": "SEPARATE",
                "disable": {"reduceAttempts": 0},
            },
            "x-trials": {
                "basis": "PROSPECTIVE_SHADOW_IOC",
                "ledger": "EXCLUDED",
                "missing": "VETO_SAME_BUCKET_HORIZON",
                "maker": "COUNTERFACTUAL",
                "probe": "SPARSE_ONLY",
                "minHoldMs": 2000,
                "maxHoldMs": 30000,
                "maxAlternativeHolds": 6,
                "probeRounds": [0, 10080],
            },
            "x-dispatch": "call",
            "x-permissions": {
                "START": list(REQUIRED),
                "RESUME": list(REQUIRED),
                "PAUSE": ["RESEARCH_PG"],
            },
            "if": {
                "properties": {"goal": {"enum": ["RECOVER", "PAUSE", "RESUME"]}},
                "required": ["goal"],
            },
            "then": {"required": ["experiment"], "properties": {"experiment": {"type": "string"}}},
        }
    }
    goal: Literal["DISCOVER", "RECOVER", "PAUSE", "RESUME"] = "DISCOVER"
    experiment: Key | None = None
    config: Options | None = None
    ordinal: Annotated[int, Field(strict=True, ge=1)] | None = None
    allowedEffects: Effects = Field(default_factory=list)

    @model_validator(mode="after")
    def check(self):
        permits(self.allowedEffects)
        if self.ordinal is not None and self.goal != "RECOVER":
            raise ValueError("INVALID_ROUND")
        normalize(self.config or {})
        if self.goal != "DISCOVER" and not self.experiment:
            raise ValueError("MISSING_EXPERIMENT")
        return self


Query = FlowQuery


class Commit(Model):
    action: Literal["START", "PAUSE", "RESUME"]
    experiment: Key
    expected: Key
    config: Config
    allowedEffects: Effects

    @model_validator(mode="after")
    def check(self):
        normalize(self.config)
        if self.allowedEffects != (["RESEARCH_PG"] if self.action == "PAUSE" else list(REQUIRED)):
            raise ValueError("EFFECT_OUTSIDE_GOAL")
        return self


class Call(Model):
    tool: Literal["finance_flow_apply"]
    args: Commit
    effects: Effects


class FlowArgs(Model):
    query: Query


class FlowResume(Model):
    tool: Literal["finance_flow"]
    args: FlowArgs
    effects: tuple[Literal["READ"]]


Resume = FlowResume


class Round(Model):
    ordinal: int
    action: Literal["REGISTER", "QUEUE", "SAMPLE", "REFRESH", "STOP_POLICY"]
    atMs: int
    nextMs: int
    screen: Key | None
    total: int
    eligible: int
    selected: dict[str, str]
    measured: list[str]
    blocked: dict[str, list[str]]
    ranked: list[str]
    selection: Ranked | None
    plan: Plan | None
    opportunity: Key | None
    rotation: str | None
    coverage: coverage_rotation.Report | None = None
    capture: usdm_universe.CaptureBudget | None = None
    adaptive: ap.Panel | None = None
    reasons: list[str]


Step = Literal[
    "DENIED",
    "START",
    "PAUSED",
    "VERSION",
    "RECOVER",
    "COMPLETE",
    "WAIT",
    "REFRESH",
    "SAMPLE",
    "REGISTER",
]


class History(Model):
    round: Round
    decisionReceipt: Key
    queue: routing.QueueReceipt | None = None
    errors: list[str]
    previous: Resume | None
    labels: ap.Labels | None = None
    registered: Inspect | None
    latestReceipt: Key | None


class HoldoutQuery(Model):
    experiment: Key
    trainBeforeMs: int = Field(gt=0, lt=2**63, strict=True)
    endExclusiveMs: int = Field(gt=0, lt=2**63, strict=True)
    folds: int = Field(default=3, ge=1, le=64, strict=True)

    @model_validator(mode="after")
    def validate_dates(self):
        if self.trainBeforeMs >= self.endExclusiveMs:
            raise ValueError("OOS_CUT")
        return self


class HoldoutArgs(Model):
    query: HoldoutQuery


class HoldoutRead(Model):
    tool: Literal["finance_flow_holdout"]
    args: HoldoutArgs
    effects: tuple[Literal["READ"]]


class FlowStatus(Model):
    holdoutEntry: HoldoutRead | None = None
    historyEntry: Resume | None
    history: History | None
    experiment: Key
    revision: str
    receipt: Key
    sequence: int
    config: Config
    exists: bool
    enabled: bool
    cycles: int
    nextMs: int | None
    step: Step
    state: Step | Literal["OFFERED"]
    call: Call | None
    missingEffects: Effects
    reasons: list[str]
    readbacks: list[Ledger | Recover]
    resume: Resume
    registered: list[Key]
    last: Round | None
    market: Scan | None
    preview: ap.Panel | None
    learning: ap.Learning
    residuals: list[ap.Residual]
    pendingWork: list[Literal["IOC_SETTLEMENT", "SHADOW_REPLAY", "QUEUE_SETTLEMENT", "RESIDUAL"]]
    strategyCredibility: Report
    eligibilityBasis: Literal["SELECT_ONLY_OR_LEGACY", "STOP_ENTER_ONLY"] = "SELECT_ONLY_OR_LEGACY"
    strategyCostBasis: Literal["INTENDED_SIZE_MISSES_CHARGED_IN_STRESS", "LEGACY_IOC"]
    outcomes: dict[str, int]
    unregistered: int
    measuredSymbols: list[str]
    rotationAttempts: list[str]
    serviceEffects: Effects
    eligibility: Literal["INCOMPLETE", "INSUFFICIENT", "REJECTED", "PAPER_ONLY"]
    review: list[Key]
    evidenceComplete: bool
    credibility: Report
    executionLedger: ExecutionLedger | None
    financialWrites: Literal[False]
    submissionAllowed: Literal[False]
    timerActive: bool
    workerActive: bool
    schedule: flow_wake.Schedule
    researchComplete: bool
    queueLedger: routing.QueueLedger
    stoppingLedger: stopping_study.Ledger
    mode: Literal["CONTINUOUS_L2_IOC_PAPER"] = "CONTINUOUS_L2_IOC_PAPER"
    fundingIncluded: Literal[False] = False
    enrollment: Literal["FREEZE_POLICY_RESCAN_EACH_ROUND"] = "FREEZE_POLICY_RESCAN_EACH_ROUND"
    stress: Literal["DOUBLE_FEE_AND_ADVERSE_SPREAD_IMPACT_TIMING"] = (
        "DOUBLE_FEE_AND_ADVERSE_SPREAD_IMPACT_TIMING"
    )
    sampleBasis: Literal["CLOSED_PREFIX_EXCLUDES_NO_ENTRY"] = "CLOSED_PREFIX_EXCLUDES_NO_ENTRY"
    automaticRetryAdmissible: Literal[False] = False

    @model_validator(mode="after")
    def bound(self):
        if self.holdoutEntry and self.holdoutEntry.args.query.experiment != self.experiment:
            raise ValueError("OOS_BINDING")
        if self.experiment != self.resume.args.query.experiment or (self.call is not None) != (
            self.state == "OFFERED"
        ):
            raise ValueError("FLOW_RESPONSE_MISMATCH")
        if self.call:
            a = self.call.args
            if (a.experiment, a.expected, a.config, a.allowedEffects) != (
                self.experiment,
                self.receipt,
                self.config,
                self.call.effects,
            ):
                raise ValueError("FLOW_BINDING_MISMATCH")
        return self


class Result(Model):
    version: Literal["finance.flow.v1"] = "finance.flow.v1"
    result: FlowStatus | Failure


class HoldoutResult(Model):
    version: Literal["finance.flow.holdout.v1"] = "finance.flow.holdout.v1"
    result: flow_holdout.Readback | Failure


def register_flow(server, request):
    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def finance_flow_holdout(query: HoldoutQuery) -> HoldoutResult:
        try:
            data = request("flow_holdout", **query.model_dump())
            result = HoldoutResult(result=data)
            report = data["result"]
            if data["designDigest"] != flow_holdout.design_digest(
                query.experiment, query.trainBeforeMs, query.endExclusiveMs, query.folds
            ):
                raise ValueError("OOS_BINDING")
            if data["experiment"] != query.experiment or any(
                report[key] != getattr(query, key)
                for key in ("trainBeforeMs", "endExclusiveMs", "folds")
            ):
                raise ValueError("OOS_BINDING")
            return result
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as error:
            code = str(error)
            return HoldoutResult(
                result=Failure(reason=code if code.isidentifier() else "OOS_READBACK_REQUIRED")
            )

    def execute(operation, q):
        try:
            data = q.model_dump(exclude_none=True)
            response = request(operation, **data)
            active = (
                subprocess.run(
                    ["systemctl", "is-active", "--quiet", "ordivon-capital-opportunities.timer"],
                    timeout=3,
                ).returncode
                == 0
            )
            worker = (
                subprocess.run(
                    ["systemctl", "is-active", "--quiet", "ordivon-capital-opportunities.service"],
                    timeout=3,
                ).returncode
                == 0
            )
            status = FlowStatus(**response, timerActive=active, workerActive=worker)
            if (
                isinstance(q, Query)
                and q.ordinal is not None
                and (not status.history or status.history.round.ordinal != q.ordinal)
            ):
                raise ValueError("ROUND_MISMATCH")
            if q.experiment and q.experiment != status.experiment:
                raise ValueError("FLOW_RESPONSE_MISMATCH")
            if status.call and set(status.call.effects) - set(q.allowedEffects):
                raise ValueError("FLOW_EFFECT_MISMATCH")
            return Result(result=status)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            code = str(error)
            return Result(
                result=Failure(reason=code if code.isidentifier() else "FLOW_READBACK_REQUIRED")
            )

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def finance_flow(query: Query) -> Result:
        return execute("flow", query)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=False
        )
    )
    def finance_flow_apply(
        action: Literal["START", "PAUSE", "RESUME"],
        experiment: Key,
        expected: Key,
        config: Config,
        allowedEffects: Effects,
    ) -> Result:
        return execute(
            "flow_apply",
            Commit(
                action=action,
                experiment=experiment,
                expected=expected,
                config=config,
                allowedEffects=allowedEffects,
            ),
        )
