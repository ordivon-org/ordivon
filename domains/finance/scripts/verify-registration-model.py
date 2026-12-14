"""Differential check of every knowledge, lease and fence case against the SMT model."""

import json
import subprocess
import sys
from itertools import product
from pathlib import Path

from ordivon_capital.research.registration_protocol import (
    Knowledge,
    Phase,
    binding,
    effect_witness,
    transition,
)


def samples():
    spec = dict(
        experiment="a" * 64,
        symbol="BUSDT",
        side="SHORT",
        quantity="0.1",
        entry_ms=1800000000500,
        exit_ms=1800000006000,
        entry_limit="99.99",
        exit_limit="100.02",
        max_gap_ms=2000,
        latency_ms=100,
        depth_fraction="1",
        planned_risk_usdt="1",
    )
    head = dict(spec=spec)
    prepared = binding(spec) | dict(phase="PENDING")
    committed = prepared | dict(phase="CONFIRMED")
    return {
        name: effect_witness(row, claim)
        for name, row, claim in [
            ("interrupted", None, prepared),
            ("receiptOnly", head, None),
            ("preConfirmation", head, prepared),
            ("mismatch", head, committed | dict(until_ms=prepared["until_ms"] + 1)),
            ("complete", head, committed),
        ]
    }


if sys.argv[1:] == ["--witness-cases"]:
    print(json.dumps(samples()))
    raise SystemExit(0)

smt = (Path(__file__).resolve().parents[1] / "formal/RegistrationClaimR1.smt2").read_text()
cases = list(product(list(Knowledge), list(Phase), [False, True]))
if len(cases) != 24:
    raise ValueError("MODEL_DOMAIN_CHANGED")
checks = []
for pg, local, fenced in cases:
    expected = transition(pg, local, fenced=fenced)
    checks.append(
        f"(push) (assert (distinct (action {pg.value} {local.value} {str(fenced).lower()}) {expected.value})) (check-sat) (pop)"
    )
r = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=smt + "\n" + "\n".join(checks),
    text=True,
    capture_output=True,
    check=True,
)
expected = ["sat", *(["unsat"] * 5), "sat", *(["unsat"] * len(cases))]
if r.stdout.splitlines() != expected:
    raise ValueError(("PROTOCOL_DIVERGENCE", r.stdout))
print(
    f"registration: old counterexample and committed witness SAT, 5 violations UNSAT, {len(cases)} action checks UNSAT"
)
