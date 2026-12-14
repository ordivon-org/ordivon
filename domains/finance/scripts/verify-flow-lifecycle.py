import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.flow_lifecycle import Backlog, advance, finished

model = (Path(__file__).resolve().parents[1] / "formal/FlowLifecycleR1.smt2").read_text()
cases = []
for flags in product((False, True), repeat=10):
    args = " ".join(str(f).lower() for f in flags)
    cases.append(f"(distinct (advance {args}) {advance(*flags).value})")
for ioc, shadow, residual, spent, due in product((False, True), repeat=5):
    args = " ".join(str(f).lower() for f in (ioc, shadow, residual, spent, due))
    actual = Backlog(shadow, residual).recover(ioc, spent, due)
    cases.append(f"(distinct (recover {args}) {str(actual).lower()})")
for flags in product((False, True), repeat=4):
    args = " ".join(str(f).lower() for f in flags)
    cases.append(f"(distinct (finished {args}) {str(finished(*flags)).lower()})")
output = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n",
    capture_output=True,
    text=True,
    check=True,
)
expected = ["unsat"] * 3 + ["sat"] * 2
expected += ["unsat", "sat", "unsat", "sat"]
expected += ["unsat", "unsat", "sat", "unsat"]
if output.stdout.split() != expected:
    raise ValueError("FLOW_DIVERGENCE", output.stdout)
print("FlowLifecycle", len(cases), "divergence UNSAT")
