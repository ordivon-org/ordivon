"""Typed, side-effect-bounded Paper goals. No dynamic dispatch."""

from typing import Annotated, Literal

from finance_lab_mcp import Hypothesis, Key, Phase, ProgramInput, request
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, model_validator

from ordivon_capital.research.freeze_evidence import Source
from ordivon_capital.research.independent_windows import Attestation
from ordivon_capital.research.paper_goal import WRITE, Effect, Step, Target, effects
from ordivon_capital.research.paper_intent import Intent
from ordivon_capital.research.perp_experiment import FORWARD

Days = Annotated[int, Field(ge=1, le=FORWARD, strict=True)]
Action = Literal["FREEZE", "VALIDATE", "TEST", "ADMIT_PAPER", "OBSERVE_PAPER"]


class Model(BaseModel, extra="forbid"):
    pass


class Query(Model):
    model_config = {
        "json_schema_extra": {
            "anyOf": [
                {"required": [key], "properties": {key: {"type": "string"}}}
                for key in ("hypothesis", "experiment")
            ],
            "if": {"properties": {"target": {"const": "PAPER"}}},
            "then": {"properties": {"closedDays": {"const": 1}}},
            "allOf": [
                {
                    "if": {"required": ["program"], "properties": {"program": {"type": "object"}}},
                    "then": {
                        "required": ["hypothesis"],
                        "properties": {"hypothesis": {"const": "PROGRAM_V1"}},
                    },
                },
                {
                    "if": {
                        "required": ["hypothesis"],
                        "properties": {"hypothesis": {"const": "PROGRAM_V1"}},
                    },
                    "then": {
                        "anyOf": [
                            {"required": [k], "properties": {k: {"type": t}}}
                            for k, t in (("program", "object"), ("experiment", "string"))
                        ]
                    },
                },
            ],
            "x-preview": {"allowedEffects": [], "intent": "PRECOMMIT", "dispatch": False},
            "x-program": {
                "notation": "POSTFIX",
                "input": "CLOSED_HOURLY_CLOSE",
                "finalStackDepth": 1,
                "arity": {
                    "ABOVE": 0,
                    "BELOW": 0,
                    "BREAK_HIGH": 0,
                    "BREAK_LOW": 0,
                    "Z_ABOVE": 0,
                    "Z_BELOW": 0,
                    "NOT": 1,
                    "AND": 2,
                    "OR": 2,
                },
                "comparison": "STRICT",
                "deviation": {
                    "ddof": 0,
                    "includeCurrent": True,
                    "zeroVariancePredicate": False,
                    "reachableOnlyIf": "sigma^2 < hours-1",
                },
                "breakoutIncludesCurrent": False,
                "warmup": "FLAT_UNTIL_ALL_WINDOWS",
                "rebalance": "(i+1)%rebalanceHours==0",
                "indexOrigin": 0,
            },
        }
    }
    hypothesis: Hypothesis | None = None
    program: ProgramInput | None = None
    experiment: Key | None = None
    target: Target
    allowedEffects: list[Effect] = Field(
        default_factory=list, max_length=2, json_schema_extra={"uniqueItems": True}
    )
    closedDays: Days = 1

    @model_validator(mode="after")
    def validate_goal(self):
        if self.hypothesis == Hypothesis.PROGRAM and self.program is None and not self.experiment:
            raise ValueError("MISSING_PROGRAM")
        if self.hypothesis != Hypothesis.PROGRAM and self.program is not None:
            raise ValueError("UNEXPECTED_PROGRAM")
        if not (self.hypothesis or self.experiment):
            raise ValueError("MISSING_SUBJECT")
        if len(set(self.allowedEffects)) != len(self.allowedEffects):
            raise ValueError("DUPLICATE_EFFECT")
        if self.target == "PAPER" and self.closedDays != 1:
            raise ValueError("INVALID_HORIZON")
        return self


class Again(Model):
    query: Query


class Resume(Model):
    tool: Literal["finance_goal"] = "finance_goal"
    args: Again
    effects: list[Literal["READ"]] = Field(min_length=1, max_length=1)


class ProposeArgs(Model):
    program: ProgramInput | None = None
    hypothesis: Hypothesis
    expected_experiment: Key


class Propose(Model):
    tool: Literal["finance_lab_propose"]
    args: ProposeArgs
    effects: list[Effect]


class SyncArgs(Model):
    experiment: Key
    expected: Key


class AdvanceArgs(SyncArgs):
    action: Action


class Advance(Model):
    tool: Literal["finance_lab_advance"]
    args: AdvanceArgs
    effects: list[Effect]


class Sync(Model):
    tool: Literal["finance_opportunity_sync"]
    args: SyncArgs
    effects: list[Effect]


class Experiment(Model):
    experiment: Key


Window = Literal["validation", "historicalOOS", "forwardPaper"]


class Book(Experiment):
    window: Window = "forwardPaper"


class Inspect(Model):
    tool: Literal["finance_lab_status", "finance_lab_replay"]
    args: Experiment
    effects: tuple[Literal["READ"]] = ("READ",)


class Distribution(Model):
    tool: Literal["finance_opportunity_distribution"] = "finance_opportunity_distribution"
    args: Book
    effects: tuple[Literal["READ"]] = ("READ",)


class Signals(Model):
    tool: Literal["finance_signal"] = "finance_signal"
    args: Experiment
    effects: tuple[Literal["READ"]] = ("READ",)


class Plan(Model):
    dispatchField: Literal["call"] = "call"
    metricsTradesUnit: Literal["NONZERO_QUANTITY_CHANGE"] = "NONZERO_QUANTITY_CHANGE"
    ledgerTradeCountUnit: Literal["CLOSED_ROUND_TRIP"] = "CLOSED_ROUND_TRIP"
    intent: Intent | None
    target: Target
    hypothesis: Hypothesis
    experiment: Key
    phase: Phase | None
    state: Literal["BLOCKED", "WAIT", "ELIMINATED", "SATISFIED", "OFFERED"]
    step: Literal[
        "STOP",
        "PROPOSE",
        "FREEZE",
        "VALIDATE",
        "TEST",
        "ADMIT_PAPER",
        "OBSERVE_PAPER",
        "SYNC",
        "WAIT",
        "SATISFIED",
        "ELIMINATED",
        "DENIED",
    ]
    receipt: Key | None
    sequence: int | None
    call: Annotated[Propose | Advance | Sync, Field(discriminator="tool")] | None
    resume: Resume
    missingEffects: list[Effect]
    reasons: list[str]
    snapshotDigest: Key | None
    modelDigest: Key | None
    replayMatched: bool
    independent: Attestation | None = None
    dataSource: Source | None
    validationSeal: Key | None
    testSeal: Key | None
    paperStartMs: int | None
    nextObservationMs: int | None
    paperDays: int
    ledgerDigest: Key | None
    ledgerDigests: dict[Window, Key] = Field(default_factory=dict)
    missingLedgers: list[Window] = Field(
        default_factory=list, json_schema_extra={"uniqueItems": True}
    )
    financialWrites: Literal[False]
    submissionAllowed: Literal[False]
    automaticRetryAdmissible: Literal[False]

    readbacks: list[Inspect | Distribution | Signals]

    @model_validator(mode="after")
    def bound(self):
        if self.replayMatched != bool(self.independent):
            raise ValueError("INDEPENDENT_PROOF_MISMATCH")
        step = Step[self.step]
        q = self.resume.args.query
        missing = set(self.missingLedgers)
        if (
            len(missing) != len(self.missingLedgers)
            or missing.intersection(self.ledgerDigests)
            or self.ledgerDigest != self.ledgerDigests.get("forwardPaper")
            or (step == Step.SYNC and not missing)
            or (step in (Step.WAIT, Step.SATISFIED) and missing)
        ):
            raise ValueError("LEDGER_WITNESS_MISMATCH")
        if self.target == "PAPER_LEDGER" and self.phase in (
            Phase.PAPER,
            Phase.LIVE_REVIEW,
            Phase.LIVE_ELIGIBLE,
        ):
            windows = {"validation", "historicalOOS"}
            if self.paperDays:
                windows.add("forwardPaper")
            if set(self.ledgerDigests) | missing != windows:
                raise ValueError("LEDGER_WINDOWS_MISMATCH")
        if (q.target, q.experiment, q.hypothesis) != (
            self.target,
            self.experiment,
            self.hypothesis,
        ):
            raise ValueError("RESUME_MISMATCH")
        if (step in WRITE) != (self.call is not None) or (self.state == "OFFERED") != (
            step in WRITE
        ):
            raise ValueError("ILLEGAL_GOAL_STEP")
        if any(link.args.experiment != self.experiment for link in self.readbacks):
            raise ValueError("READBACK_MISMATCH")
        if self.intent is not None and self.intent["signal"]["family"] != self.hypothesis:
            raise ValueError("SIGNAL_MISMATCH")
        if step == Step.PROPOSE and self.intent is None:
            raise ValueError("MISSING_PRECOMMIT_INTENT")
        if self.call:
            args = self.call.args
            if isinstance(self.call, Propose):
                valid = (
                    step == Step.PROPOSE
                    and args.expected_experiment == self.experiment
                    and args.hypothesis == self.hypothesis
                    and args.program == q.program
                )
            else:
                valid = (args.experiment, args.expected) == (self.experiment, self.receipt)
                valid = valid and (
                    (isinstance(self.call, Sync) and step == Step.SYNC)
                    or (isinstance(self.call, Advance) and args.action == step.name)
                )
            if (
                not valid
                or self.call.effects != effects(step)
                or set(self.call.effects) - set(q.allowedEffects)
            ):
                raise ValueError("CALL_BINDING_MISMATCH")
        if self.state == "SATISFIED":
            if (
                not self.replayMatched
                or self.phase not in (Phase.PAPER, Phase.LIVE_REVIEW, Phase.LIVE_ELIGIBLE)
                or (
                    self.target == "PAPER_LEDGER"
                    and (self.paperDays < q.closedDays or not self.ledgerDigest)
                )
            ):
                raise ValueError("EVIDENCE_REQUIRED")
        return self


class Failure(Model):
    state: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    reason: str
    automaticRetryAdmissible: Literal[False] = False
    financialWrites: Literal[False] = False
    submissionAllowed: Literal[False] = False


class Result(Model):
    version: Literal["finance.goal.v1"] = "finance.goal.v1"
    result: Plan | Failure


def register_goal(server):
    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, open_world_hint=False
        )
    )
    def finance_goal(query: Query) -> Result:
        """Project one Paper step or recover from its immutable experiment. No dispatch."""
        try:
            raw = request("goal", **query.model_dump(exclude_none=True))
        except ValueError as exc:
            return Result(result=Failure(reason=str(exc)))
        subject = Experiment(experiment=raw["experiment"])
        links: list[Inspect | Distribution | Signals] = []
        if raw["receipt"]:
            links.append(Inspect(tool="finance_lab_status", args=subject))
        if raw["replayMatched"]:
            links.append(Inspect(tool="finance_lab_replay", args=subject))
            for window in ("validation", "historicalOOS"):
                links.append(Distribution(args=Book(experiment=subject.experiment, window=window)))
        if raw["phase"] == Phase.PAPER:
            links.append(Signals(args=subject))
        if raw["ledgerDigest"]:
            links.append(Distribution(args=Book(experiment=subject.experiment)))
        plan = Plan(**raw, readbacks=links)
        q = plan.resume.args.query
        if (
            (q.target, q.closedDays, q.allowedEffects)
            != (query.target, query.closedDays, query.allowedEffects)
            or (query.experiment and query.experiment != q.experiment)
            or (query.hypothesis and query.hypothesis != q.hypothesis)
            or (query.program is not None and query.program != q.program)
        ):
            raise ValueError("GOAL_BINDING_MISMATCH")
        return Result(result=plan)
