"""Owner-bound historical test and prospective Paper acceptance predicates."""

from typing import Literal, TypedDict

from ordivon_capital.research import freeze_evidence
from ordivon_capital.research.perp_experiment import (
    DAY,
    HISTORY,
    TRAIN,
    VALID,
    Action,
    Hypothesis,
    Phase,
    digest,
    verdict,
)
from ordivon_capital.trading.usdm_protocol import require

SOURCE_FILE = "src/ordivon_capital/research/experiment_gate.py"
VERSION = "finance.experiment.v1"


class HistoricalProof(TypedDict):
    experiment: str
    receipt: str
    matched: Literal[True]
    historicalDigest: str
    independentReproduction: Literal[False]
    financialWrites: Literal[False]


def proof(eid: str, head: str, metrics: dict) -> HistoricalProof:
    return HistoricalProof(
        experiment=eid,
        receipt=head,
        matched=True,
        historicalDigest=digest(metrics),
        independentReproduction=False,
        financialWrites=False,
    )


def validation_seal(frozen_receipt: str, model: dict, metrics: dict) -> str:
    return digest([VERSION, Action.VALIDATE, frozen_receipt, model, metrics])


def test_seal(validation_receipt: str, metrics: dict, reasons: list[str]) -> str:
    return digest([VERSION, Action.TEST, validation_receipt, metrics, reasons])


def _partition(spec: dict, metrics: dict, left: int, right: int):
    start = spec["cut"] - HISTORY * DAY
    require(
        metrics.get("startMs") == start + left * DAY
        and metrics.get("endMs") == start + right * DAY - 1,
        "EXPERIMENT_PARTITION_MISMATCH",
    )


def verify(rows: list) -> None:
    if not rows:
        return
    spec = rows[0][2]["data"]
    # Earlier releases verify and replay their own immutable schema.
    if SOURCE_FILE not in spec["contract"]["sources"]:
        require("protocol" not in spec, "EXPERIMENT_PROTOCOL_MISMATCH")
        return
    require(spec.get("protocol") == VERSION, "EXPERIMENT_PROTOCOL_MISMATCH")
    require(
        spec["hypothesis"] in Hypothesis
        and digest(spec["contract"]) == spec["contractDigest"]
        and spec["cut"] == rows[0][2]["recordedMs"] // DAY * DAY,
        "INVALID_PROPOSAL",
    )
    if spec["hypothesis"] == Hypothesis.PROGRAM:
        from ordivon_capital.research.strategy_program import normalize

        require(
            "src/ordivon_capital/research/strategy_program.py" in spec["contract"]["sources"]
            and digest(normalize(spec.get("program"))) == spec.get("programDigest"),
            "PROGRAM_MISMATCH",
        )
    else:
        require("program" not in spec and "programDigest" not in spec, "UNEXPECTED_PROGRAM")
    if len(rows) < 3:
        return
    validation = rows[2][2]["data"]
    _partition(spec, validation["metrics"], TRAIN, VALID)
    require(
        validation.get("validationSeal")
        == validation_seal(rows[1][1], validation["model"], validation["metrics"]),
        "VALIDATION_SEAL_MISMATCH",
    )
    if len(rows) < 4:
        return
    test = rows[3][2]["data"]
    _partition(spec, test["metrics"], VALID, HISTORY)
    reasons = verdict(validation["metrics"], test["metrics"])
    require(
        rows[3][2]["phase"] == (Phase.ELIMINATED if reasons else Phase.OOS_PASSED)
        and test["reasons"] == reasons,
        "VERDICT_MISMATCH",
    )
    require(
        test.get("testSeal") == test_seal(rows[2][1], test["metrics"], reasons),
        "TEST_SEAL_MISMATCH",
    )
    if len(rows) > 4 and rows[4][2]["phase"] == Phase.PAPER:
        saved = rows[4][2]["data"].get("proof")
        expected = proof(rows[0][2]["experiment"], rows[3][1], test["metrics"])
        require(digest(saved) == digest(expected), "PAPER_PROOF_MISMATCH")


def observed_sources(rows: list) -> bool:
    measurements = [
        e["data"] for _, _, e in rows if e["action"] in (Action.FREEZE, Action.OBSERVE_PAPER)
    ]
    return len(measurements) >= 2 and all(
        d.get("dataEvidence", {}).get("source") == freeze_evidence.PUBLIC for d in measurements
    )
