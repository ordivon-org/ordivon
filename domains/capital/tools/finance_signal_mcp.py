from typing import Annotated, Literal

from finance_goal_mcp import Failure, Model, Resume
from finance_lab_mcp import Key
from finance_opportunity_mcp import Registration
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, model_validator

from ordivon_capital.research.freeze_evidence import Source
from ordivon_capital.research.opportunity_execution import Plan
from ordivon_capital.research.signal_admission import REQUIRED, SignalProof, permits
from ordivon_capital.research.signal_execution import Config

Effect = Literal["PUBLIC_CAPTURE", "RESEARCH_PG"]
Effects = Annotated[list[Effect], Field(max_length=2, json_schema_extra={"uniqueItems": True})]
Grant = Annotated[
    list[Effect], Field(min_length=2, max_length=2, json_schema_extra={"uniqueItems": True})
]


class Commit(Model):
    experiment: Key
    expected: Key
    binding: Key
    config: Config
    allowedEffects: Grant


class Register(Model):
    tool: Literal["finance_signal_register"]
    args: Commit
    effects: Grant


class Ticket(Model):
    opportunity: Key


class Status(Model):
    tool: Literal["finance_opportunity_status"]
    args: Ticket
    effects: tuple[Literal["READ"]]


class Book(Model):
    experiment: Key
    window: Literal["executionPaper"]


class Ledger(Model):
    tool: Literal["finance_opportunity_distribution"]
    args: Book
    effects: tuple[Literal["READ"]]


class Review(Model):
    goal: Literal["RECOVER"]
    experiment: Key


class ResumeIOC(Model):
    query: Review


class Recover(Model):
    tool: Literal["finance_next"]
    args: ResumeIOC
    effects: tuple[Literal["READ"]]


class Route(Model):
    experiment: Key
    receipt: Key
    source: Source | None
    state: Literal["CONFIG_REQUIRED", "BLOCKED", "RECOVER", "INSPECT", "REGISTER"]
    reasons: list[str]
    readbacks: list[Status | Ledger | Recover]
    resume: Resume
    targets: dict[str, Literal[-1, 0, 1]]
    observedMs: int
    signalCloseMs: int | None
    entryFromMs: int | None
    exitBeforeMs: int | None
    plan: Plan | None
    opportunity: Key | None
    binding: Key | None
    call: Register | None
    proof: SignalProof | None = None
    missingEffects: Effects
    fundingIncluded: Literal[False] = False
    riskUnit: Literal["NORMALIZATION_USDT"] = "NORMALIZATION_USDT"
    executionModel: Literal["L2_IOC_PAPER"] = "L2_IOC_PAPER"
    financialWrites: Literal[False]
    automaticRetryAdmissible: Literal[False]
    submissionAllowed: Literal[False]

    @model_validator(mode="after")
    def validate_binding(self):
        if self.resume.args.query.experiment != self.experiment:
            raise ValueError("RESUME_MISMATCH")
        if (self.state == "REGISTER") != (self.call is not None):
            raise ValueError("UNEXPECTED_CALL")
        if self.call:
            a = self.call.args
            if not (
                permits(a.allowedEffects)
                and self.call.effects == list(REQUIRED)
                and self.experiment == a.experiment
                and self.receipt == a.expected
                and self.proof
                and self.proof["binding"] == self.binding == a.binding
                and self.proof["experimentReceipt"] == self.receipt
                and self.plan
                and self.plan["symbol"] == a.config["symbol"]
                and self.plan["experiment"] == self.experiment
            ):
                raise ValueError("CALL_BINDING_MISMATCH")
        return self


class Result(BaseModel):
    version: Literal["finance.signal.v1"] = "finance.signal.v1"
    result: Route | Failure


class Accepted(BaseModel):
    result: Registration | Failure


def register_signal(server, request):
    read = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
    commit = ToolAnnotations(
        read_only_hint=False, destructive_hint=False, open_world_hint=False, idempotent_hint=True
    )

    @server.tool(annotations=read)
    def finance_signal(
        experiment: Key, config: Config | None = None, allowedEffects: Effects | None = None
    ) -> Result:
        effects = allowedEffects or []
        try:
            permits(effects)
            data = request("signal", experiment=experiment, config=config, allowedEffects=effects)
            route = Route(**data)
            if route.experiment != experiment or (
                route.call
                and (route.call.args.config != config or route.call.args.allowedEffects != effects)
            ):
                return Result(result=Failure(reason="SIGNAL_QUERY_MISMATCH"))
            return Result(result=route)
        except ValueError as exc:
            return Result(
                result=Failure(
                    reason=str(exc) if str(exc).isidentifier() else "INVALID_SIGNAL_RESPONSE"
                )
            )

    @server.tool(annotations=commit)
    def finance_signal_register(
        experiment: Key, config: Config, expected: Key, binding: Key, allowedEffects: Grant
    ) -> Accepted:
        try:
            if not permits(allowedEffects):
                return Accepted(result=Failure(reason="EFFECT_OUTSIDE_GOAL"))
            row = request(
                "signal_register",
                experiment=experiment,
                config=config,
                expected=expected,
                binding=binding,
                allowedEffects=allowedEffects,
            )
            proof = row.get("signalProof") or {}
            if (
                row.get("experiment") != experiment
                or proof.get("binding") != binding
                or proof.get("experimentReceipt") != expected
            ):
                return Accepted(result=Failure(reason="CHECK_REGISTRATION_RECEIPT"))
            return Accepted(result=Registration(**row))
        except ValueError as exc:
            return Accepted(
                result=Failure(
                    reason=str(exc) if str(exc).isidentifier() else "CHECK_REGISTRATION_RECEIPT"
                )
            )
