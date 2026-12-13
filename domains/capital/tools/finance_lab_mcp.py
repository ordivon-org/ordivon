"""Hermes research tools with exact identities and no order endpoint."""

import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import BaseModel, BeforeValidator, Field

from ordivon_capital.research import strategy_program as lang
from ordivon_capital.research.freeze_evidence import DataEvidence
from ordivon_capital.research.independent_windows import Attestation
from ordivon_capital.research.perp_experiment import (
    EDGES,
    FORWARD,
    HISTORY,
    SLIP,
    TRAIN,
    UNIVERSE,
    VALID,
    Action,
    Hypothesis,
    Phase,
)

ROOT = Path(__file__).resolve().parents[1]
Key = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


ProgramInput = Annotated[lang.Program, BeforeValidator(lang.normalize)]


class Edge(BaseModel):
    action: Action
    possible: list[Phase]


class Catalog(BaseModel):
    universe: list[str]
    hypotheses: dict[str, str]
    trainDays: int
    validationDays: int
    historicalOOSDays: int
    forwardPaperDays: int
    start: Phase = Phase.PROPOSED
    transitions: dict[str, Edge]
    terminals: list[Phase]
    slippagePerSide: str
    gates: list[str]
    execution: Literal["RESEARCH_ONLY"] = "RESEARCH_ONLY"


class Metrics(BaseModel):
    netUSDT: str
    grossUSDT: str
    feesUSDT: str
    slippageUSDT: str
    fundingUSDT: str
    turnoverUSDT: str
    trades: int
    maxDrawdown: str
    stressedNetUSDT: str
    tradeDigest: Key


class Evaluation(BaseModel):
    startMs: int
    endMs: int
    candidate: Metrics
    hold: Metrics
    directional: Metrics


class Entry(BaseModel):
    experiment: Key
    phase: Phase
    receipt: Key
    sequence: int


class Index(BaseModel):
    entries: list[Entry]


class Experiment(Entry):
    program: lang.Program | None = None
    programDigest: Key | None = None
    dataEvidence: DataEvidence | None = None
    protocol: Literal["finance.experiment.v1"] | None = None
    validationSeal: Key | None = None
    testSeal: Key | None = None
    hypothesis: Hypothesis
    revision: str
    contractDigest: Key
    historyEndMs: int
    nextAction: Action | None
    nextActionScope: Literal["PHASE_EDGE_ONLY"] = "PHASE_EDGE_ONLY"
    reasons: list[str]
    trialScope: str
    snapshotDigest: Key | None = None
    planDigest: str | None = None
    modelDigest: Key | None = None
    validation: Evaluation | None = None
    historicalOOS: Evaluation | None = None
    paperStartMs: int | None = None
    paperDays: int | None = None
    nextObservationMs: int | None = None
    forwardPaper: Evaluation | None = None
    financialWrites: Literal[False] = False
    submissionAllowed: Literal[False] = False
    paperMode: Literal["FORWARD_BAR_SIMULATION"] = "FORWARD_BAR_SIMULATION"
    forwardTimerActive: bool | None = None
    lastSweepResult: str | None = None
    observationDue: bool | None = None
    executionAdapter: Literal["SIGNED_DIRECTIONAL", "UNBOUND"] = "UNBOUND"


class Reproduction(BaseModel):
    experiment: Key
    receipt: Key
    matched: bool
    historicalDigest: Key
    independentReproduction: bool
    independent: Attestation
    financialWrites: Literal[False]


class Contribution(BaseModel):
    netUSDT: str
    grossUSDT: str
    feesUSDT: str
    slippageUSDT: str
    fundingUSDT: str
    turnoverUSDT: str
    trades: int


class Breakdown(BaseModel):
    largestContributor: str
    largestShareOfNet: str | None
    excludingLargestNetUSDT: str
    maxDrawdown: str
    symbols: dict[str, Contribution]


class Audit(Entry):
    independent: Attestation
    hypothesis: Hypothesis
    revision: str
    currentRevision: str
    archivedEngine: bool
    snapshotDigest: Key
    matched: bool
    registeredAtSameCut: int
    independentCandidate: bool
    independentAttribution: bool
    attribution: dict[str, Breakdown]
    paperMode: Literal["FORWARD_BAR_SIMULATION"] = "FORWARD_BAR_SIMULATION"
    financialWrites: Literal[False]
    submissionAllowed: Literal[False] = False


def request(operation, **params):
    if not os.environ.get("ORDIVON_RESEARCH_DSN"):
        raise ValueError("RESEARCH_PG_UNCONFIGURED")
    env = dict(
        PATH="/usr/bin:/bin",
        PYTHONPATH=str(ROOT / "src"),
        PYTHONDONTWRITEBYTECODE="1",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        ORDIVON_RESEARCH_DSN=os.environ["ORDIVON_RESEARCH_DSN"],
    )
    if params.get("action") == Action.REVIEW_LIVE and os.getenv("ORDIVON_CAPITAL_USDM_PG_DSN"):
        env["ORDIVON_CAPITAL_USDM_PG_DSN"] = os.environ["ORDIVON_CAPITAL_USDM_PG_DSN"]
    try:
        proc = subprocess.run(
            [str(ROOT / ".venv/bin/python"), "-m", "ordivon_capital.applications.research_lab"],
            input=json.dumps([operation, params]),
            capture_output=True,
            text=True,
            timeout=85,
            env=env,
            check=True,
        )
        result = json.loads(proc.stdout)
    except OSError, ValueError, subprocess.SubprocessError:
        raise ValueError("LAB_UNAVAILABLE_CHECK_STATUS_BEFORE_RETRY") from None
    if "error" in result:
        raise ValueError(result["error"])
    if "hypothesis" in result and operation not in ("goal", "audit"):
        import time

        if result.get("nextObservationMs"):
            result["observationDue"] = time.time_ns() // 1000000 >= result["nextObservationMs"]
        result["executionAdapter"] = (
            "SIGNED_DIRECTIONAL" if result["hypothesis"] == Hypothesis.CURRENT else "UNBOUND"
        )
        if ROOT != Path("/opt/ordivon/capital-agent/current/domains/capital").resolve():
            return result
        try:
            result["forwardTimerActive"] = (
                subprocess.run(
                    ["systemctl", "is-active", "--quiet", "ordivon-capital-research-paper.timer"],
                    timeout=3,
                ).returncode
                == 0
            )
        except OSError, subprocess.SubprocessError:
            result["forwardTimerActive"] = None
        try:
            props = subprocess.check_output(
                [
                    "systemctl",
                    "show",
                    "ordivon-capital-research-paper.service",
                    "-p",
                    "Result",
                    "-p",
                    "ExecMainStartTimestampMonotonic",
                ],
                timeout=3,
                text=True,
            )
            fields = dict(line.split("=", 1) for line in props.splitlines())
            if fields.get("ExecMainStartTimestampMonotonic", "0") != "0":
                result["lastSweepResult"] = fields.get("Result")
        except OSError, ValueError, subprocess.SubprocessError:
            result["lastSweepResult"] = None
    return result


def register_lab(server):
    read = ToolAnnotations(read_only_hint=True, open_world_hint=False, destructive_hint=False)
    commit = ToolAnnotations(
        read_only_hint=False, open_world_hint=True, destructive_hint=False, idempotent_hint=True
    )

    @server.tool(annotations=read)
    def finance_lab_catalog() -> Catalog:
        """Start here. Choose one falsifiable hypothesis, then propose. Historical OOS is exploratory. Only later UTC days count as forward Paper."""
        return Catalog(
            universe=UNIVERSE,
            hypotheses={
                Hypothesis.PROGRAM: "PROGRAM_V1",
                Hypothesis.RIDGE: "Six-hour standardized return features predict subsequent direction above two-sided costs. Train-only ridge.",
                Hypothesis.CHANNEL: "72h breakouts persist until a 24h channel exit.",
                Hypothesis.REVERT: "Two-sigma deviations from a 24h window reverse over six hours.",
                Hypothesis.CURRENT: "Existing signed 24h/168h momentum with risk exits outperforms passive holding.",
            },
            trainDays=TRAIN,
            validationDays=VALID - TRAIN,
            historicalOOSDays=HISTORY - VALID,
            forwardPaperDays=FORWARD,
            slippagePerSide=str(SLIP),
            transitions={
                k: Edge(action=a, possible=list(states)) for k, (a, states) in EDGES.items()
            },
            terminals=[p for p in Phase if p not in EDGES],
            gates=[
                "POSITIVE_VALIDATION",
                "POSITIVE_OOS",
                "POSITIVE_DOUBLE_COST",
                "BEAT_HOLD",
                "MATCH_OR_BEAT_DIRECTIONAL",
                "FORWARD_PAPER",
                "MATCHING_ADAPTER_AND_LIVE_READINESS",
            ],
        )

    @server.tool(annotations=commit)
    def finance_lab_propose(
        hypothesis: Hypothesis,
        expected_experiment: Key | None = None,
        program: ProgramInput | None = None,
    ) -> Experiment:
        """Precommit one family over the three contracts. Same family, revision and UTC cut resume the same experiment."""
        return Experiment(
            **request(
                "propose",
                hypothesis=hypothesis,
                **({"program": program} if program is not None else {}),
                **({"expected_experiment": expected_experiment} if expected_experiment else {}),
            )
        )

    @server.tool(annotations=read)
    def finance_lab_list() -> Index:
        """Find the latest 32 experiment identifiers and receipts after a restart."""
        return Index(**request("list"))

    @server.tool(annotations=read)
    def finance_lab_status(experiment: Key) -> Experiment:
        """Verify the entire journal chain and return nextAction. A null action is terminal. Respect nextObservationMs."""
        return Experiment(**request("status", experiment=experiment))

    @server.tool(annotations=commit)
    def finance_lab_advance(experiment: Key, expected: Key, action: Action) -> Experiment:
        """Use the last receipt as expected and nextAction as action. No agent-supplied scores. ELIMINATED is final. LIVE_ELIGIBLE records a review only, never sends orders."""
        return Experiment(
            **request("advance", experiment=experiment, expected=expected, action=action)
        )

    @server.tool(annotations=read)
    def finance_lab_replay(experiment: Key) -> Reproduction:
        """Verify frozen inputs and reconcile all measured windows with the independent interpreter."""
        return Reproduction(**request("replay", experiment=experiment))

    @server.tool(annotations=read)
    def finance_lab_audit(experiment: Key) -> Audit:
        """Verify receipts, timing, replay and verdict after TEST. Reversal also has an independent exact cash ledger by symbol. Same-cut count covers this registry only."""
        return Audit(**request("audit", experiment=experiment))


def observed_fills(journal, start, end):
    return (
        sum(start <= t < end for t in journal.fill_times_ms) if journal.status == "VERIFIED" else 0
    )


def live_checks(start, end):
    from finance_agent_mcp import (
        finance_clock_refresh,
        finance_discover,
        finance_observe_account,
        finance_usdm_recovery,
    )
    from finance_runtime import PAPER, active_revision, inspect_paper, revision

    rev = revision()
    blocks = []
    counts = {}
    if active_revision("ordivon-capital-usdm-observe.service") != rev:
        blocks.append("STALE_OBSERVER")
    for symbol in UNIVERSE:
        state = inspect_paper(symbol, rev, PAPER.resolve().name)
        blocks.extend(state.blockers)
        counts[symbol] = observed_fills(state.journal, start, end)
        if not counts[symbol]:
            blocks.append("NO_NATIVE_PAPER_FILLS_IN_WINDOW:" + symbol)
    obs = finance_observe_account("usdm", UNIVERSE)
    if not (
        obs.grants
        and obs.grants.enableFutures
        and all(obs.signedReads.get(s) == "OK" for s in ["ACCOUNT", *UNIVERSE])
    ):
        blocks.append("ACCOUNT_RECHECK_REQUIRED")
    clock = finance_clock_refresh()
    view = finance_usdm_recovery()
    policy = finance_discover().binanceUsdm
    if (
        policy.executionLane != "LIVE"
        or policy.orderSubmissionAdmission != "ADMITTED"
        or sorted(policy.symbols) != UNIVERSE
    ):
        blocks.append("NOT_ADMITTED")
    if clock.standing != "FRESH":
        blocks.append("CLOCK_RECHECK_REQUIRED")
    if (
        view.phase != "READY"
        or not view.ownerPresent
        or view.positions != {}
        or view.unknownOrders != 0
        or view.pendingFills != 0
    ):
        blocks.append("RECONCILE_FLAT_ACCOUNT")
    if Decimal(view.availableWithinBudgetUSDT or "0") <= 0:
        blocks.append("NO_AVAILABLE_BUDGET")
    return dict(
        revision=rev,
        blockers=sorted(set(blocks)),
        checkpoint=view.cursorMs,
        clockMs=clock.observedAtMs,
        nativePaperFills=counts,
        startMs=start,
        endMs=end,
    )


if __name__ == "__main__":
    import sys

    print(json.dumps(live_checks(**json.load(sys.stdin))))
