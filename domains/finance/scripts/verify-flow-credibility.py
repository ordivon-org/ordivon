import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.flow_credibility import verdict

model = (Path(__file__).resolve().parents[1] / "formal/FlowCredibilityR1.smt2").read_text()
states = ("INSUFFICIENT", "REJECTED", "PAPER_ONLY")
cases = []
for bits in product((False, True), repeat=10):
    args = " ".join(str(b).lower() for b in bits)
    state, _ = verdict(*bits)
    cases.append(f"(distinct (evidence {args}) {states.index(state)})")
result = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if result.stdout.split() != ["unsat"] * 2 + ["sat"] * 2 + ["unsat"] * 3:
    raise ValueError("FLOW_EVIDENCE_DIVERGENCE", result.stdout)
print("flowCredibility", len(cases), "divergence UNSAT")
