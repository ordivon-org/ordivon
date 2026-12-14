import re
from enum import IntEnum
from typing import TypedDict

from ordivon_capital.research.freeze_evidence import Source
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.signal_execution import window


class Decision(IntEnum):
    BLOCKED = 0
    RECOVER = 1
    INSPECT = 2
    REGISTER = 3


def decide(exists, same, paper, verified, ready, depth, pg, lease) -> Decision:
    if any(type(x) is not bool for x in (exists, same, paper, verified, ready, depth, pg, lease)):
        raise ValueError("INVALID_SIGNAL_FACTS")
    if exists:
        return Decision.RECOVER if same else Decision.BLOCKED
    if not (paper and verified and ready and depth):
        return Decision.BLOCKED
    return Decision.REGISTER if pg and lease else Decision.INSPECT


def permits(effects):
    if (
        type(effects) is not list
        or not all(isinstance(x, str) for x in effects)
        or len(effects) != len(set(effects))
        or set(effects) - set(REQUIRED)
    ):
        raise ValueError("INVALID_SIGNAL_EFFECTS")
    return set(REQUIRED) <= set(effects)


REQUIRED = ("PUBLIC_CAPTURE", "RESEARCH_PG")


class SignalProof(TypedDict):
    binding: str
    experimentReceipt: str
    planDigest: str
    configDigest: str
    signalCloseMs: int
    target: int
    forwardLedgerDigest: str
    source: Source
    oracleDigest: str


def check_proof(proof, spec):
    if proof is None:
        return
    if not (
        type(proof) is dict
        and set(proof) == SignalProof.__required_keys__
        and all(
            type(proof[key]) is str and re.fullmatch("[0-9a-f]{64}", proof[key])
            for key in (
                "binding",
                "experimentReceipt",
                "planDigest",
                "forwardLedgerDigest",
                "oracleDigest",
                "configDigest",
            )
        )
        and proof["planDigest"] == digest(spec)
        and type(proof["signalCloseMs"]) is int
        and proof["signalCloseMs"] < spec["entry_ms"]
        and type(proof["target"]) is int
        and proof["target"] == (1 if spec["side"] == "LONG" else -1)
        and proof["source"] in ("UNATTESTED", "BINANCE_UM_1H_AND_FUNDING")
    ):
        raise ValueError("CORRUPT_SIGNAL_PROOF")
    start, stop = window(proof["signalCloseMs"])
    if (
        spec["entry_ms"] < start
        or spec["exit_ms"] + spec["latency_ms"] + spec["max_gap_ms"] >= stop
    ):
        raise ValueError("CORRUPT_SIGNAL_WINDOW")
